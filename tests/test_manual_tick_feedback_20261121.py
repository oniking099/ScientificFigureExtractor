from copy import deepcopy
from pathlib import Path

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

from app.gui.pages.axis_page import AxisPage
from app.workbench.engine import WorkbenchEngine
from app.workbench.project_store import load_project


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / '测试产物/开发回归/20261121_02_智能定标启动与醒目提示'
          / '2026-2 Longxin He et al.2025.sfeproj')


def test_manual_x_tick_click_accepts_text_and_switches_to_category(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    project = load_project(SOURCE)
    target = next(target for target in project.targets if target.target_id == 'tgt-8225d166')
    panel = next(panel for panel in target.panels if panel.label == 'b')
    axis = panel.group('x')
    assert axis.model_type == 'linear' and not axis.ticks
    other_panels = [other for other in target.panels if other is not panel]
    assert [other.label for other in other_panels] == ['a', 'c', 'd']
    siblings_before = deepcopy([other.to_dict() for other in other_panels])
    label = other_panels[0].group('x').ticks[0].text
    assert label == 'PC 546'

    pdf = tmp_path / 'embedded.pdf'
    pdf.write_bytes(project.source_document_bytes)
    engine = WorkbenchEngine()
    engine.load_document(pdf)
    page = AxisPage(engine)
    page._history_project_provider = lambda: project
    prompts = []
    warnings = []

    def enter_label(_parent, title, prompt):
        prompts.append((title, prompt))
        return label, True

    def record_warning(_parent, title, message):
        warnings.append((title, message))
        return QMessageBox.StandardButton.Ok

    monkeypatch.setattr(QInputDialog, 'getText', enter_label)
    monkeypatch.setattr(QMessageBox, 'warning', record_warning)
    try:
        page.load_panel(target, panel, restore_snapshot=True)
        page.resize(1400, 850)
        page.show()
        app.processEvents()
        view = page.image_view
        view.reset_zoom()
        refs = page._group_widgets[axis.group_id]
        table = refs['table']
        combo = refs['model_combo']
        assert page.tabs.tabText(page.tabs.currentIndex()) == 'X 轴'
        assert table.rowCount() == 0 and combo.currentText() == 'linear'
        x1, y1, x2, y2 = panel.bbox_analysis
        position = view.mapFromScene(QPointF(x1 + (x2 - x1) * 0.2, y2 - (y2 - y1) * 0.08))
        assert view.viewport().rect().contains(position)
        click = view.mapToScene(position)

        assert page.btn_add_tick.isVisible() and page.btn_add_tick.isEnabled()
        QTest.mouseClick(page.btn_add_tick, Qt.MouseButton.LeftButton)
        assert page.btn_add_tick.isChecked()
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=position)
        assert len(prompts) == 1 and not warnings, page.operation_status.text()
        assert combo.currentText() == 'category'
        assert axis.manual_model_type == 'category'
        assert page.btn_add_tick.isChecked()
        assert table.rowCount() == 1 and table.item(0, 2).text() == label
        assert len(axis.ticks) == 1
        tick = axis.ticks[0]
        assert tick.kind == 'category' and tick.text == label and tick.source == 'manual'
        assert tick.pixel == pytest.approx(click.x())
        assert tick.image_position == pytest.approx((click.x(), click.y()))
        assert all(text in page.operation_status.text() for text in ('已添加', 'X 轴', '1 个刻度'))
        assert [other.to_dict() for other in other_panels] == siblings_before
    finally:
        page.close()
        engine.document.close()
