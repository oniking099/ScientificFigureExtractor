from copy import deepcopy
from pathlib import Path

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QGraphicsLineItem, QMessageBox, QStyleOptionViewItem

from app.gui.pages.axis_page import AxisPage
from app.workbench.engine import WorkbenchEngine
from app.workbench.project_store import load_project, materialize_project_source, save_project_pair
from app.workbench.recalc import axis_model_of


@pytest.fixture
def session(tmp_path):
    archive = Path(__file__).resolve().parents[1] / "测试产物/开发回归/20261101_T20/原始工程"
    source = next(archive.glob("*.sfeproj"), None)
    if source is None:
        pytest.skip("需要本轮保存的工程 5")
    app = QApplication.instance() or QApplication([])
    project = load_project(source)
    target = project.targets[0]
    engine = WorkbenchEngine()
    engine.load_document(materialize_project_source(project, tmp_path / "source"))
    page = AxisPage(engine)
    page._history_project_provider = lambda: project
    page.load_panel(target, target.panels[0], restore_snapshot=True)
    page.show()
    app.processEvents()
    yield project, target, page
    page.close()
    engine.document.close()


def answer(page, text, inspect):
    failures = []
    def respond():
        box = QApplication.activeModalWidget()
        try:
            assert isinstance(box, QMessageBox)
            inspect(box)
            next(b for b in box.buttons() if b.text() == text).click()
        except BaseException as exc:
            failures.append(exc)
            box.reject()
    QTimer.singleShot(100, respond)
    page.btn_delete_panel.trigger()
    if failures:
        raise failures[0]


def test_cell_style_selection_and_provenance_survive_save(session, tmp_path):
    project, target, page = session
    group = page._panel.group("y")
    ref = page._group_widgets[group.group_id]
    page.tabs.setCurrentIndex(page._panel.axis_groups.index(group))
    table = ref["table"]
    tick = next(t for t in group.ticks if t.source == "auto")
    stable = deepcopy([p.to_dict() for p in target.panels[1:]])
    row = ref["rows"].index(tick)
    pixel = tick.pixel
    table.setCurrentCell(row, 2)
    table.item(row, 2).setText(str(tick.value + 0.1))
    row = ref["rows"].index(tick)
    assert table.item(row, 1).background().color().name() == "#303030"
    assert table.item(row, 2).background().color().name() == "#ffffff"
    assert table.currentColumn() == 2 and table.item(row, 2).isSelected()
    def paint(r, c):
        opt = QStyleOptionViewItem()
        table.itemDelegate().initStyleOption(opt, table.model().index(r, c))
        return opt.backgroundBrush.color().name()
    assert paint(row, 2) == "#b71c1c"
    assert paint(row, 1) == paint((row+1) % table.rowCount(), 2) == "#ffebee"
    table.clearSelection()
    assert paint(row, 2) == "#ffffff"
    file, _ = save_project_pair(project, tmp_path / "edit.sfeproj")
    reloaded = load_project(file).targets[0]
    saved = next(t for t in reloaded.panels[0].group("y").ticks if t.tick_id == tick.tick_id)
    assert saved.pixel == pixel and saved.manual_fields == ["value"]
    assert [p.to_dict() for p in reloaded.panels[1:]] == stable


def test_delete_preview_cancel_and_confirm_same_label(session, tmp_path):
    project, target, page = session
    panel = target.panels[2]
    assert panel.label == target.panels[3].label
    page.load_panel(target, panel, restore_snapshot=True)
    before = deepcopy([p.to_dict() for p in target.panels])
    group = panel.group("y")
    table = page._group_widgets[group.group_id]["table"]
    page.tabs.setCurrentIndex(panel.axis_groups.index(group))
    table.setCurrentCell(0,2)
    assert page.btn_delete_panel in page.btn_panel.menu().actions()
    assert page.btn_delete_panel.text() == "删除当前子图…"
    guides = lambda: [i for i in page.image_view.scene().items() if isinstance(i,QGraphicsLineItem) and i.zValue()==30]
    previous = len(guides())
    def inspect(box):
        assert "3/6" in box.text() and not box.iconPixmap().isNull()
        assert box.defaultButton().text() == "取消"
        strokes = [(g.role, t.pixel) for g in panel.axis_groups for t in g.ticks if t.pixel is not None]
        lines = [i.line() for i in guides()]
        assert len(lines) == len(strokes)
        for role, pixel in strokes:
            assert any(l.x1()==l.x2()==pixel if role=="x" else l.y1()==l.y2()==pixel for l in lines)
        assert [p.to_dict() for p in target.panels] == before
    answer(page,"取消",inspect)
    assert len(guides()) == previous
    assert [p.to_dict() for p in target.panels] == before
    answer(page,"确认删除",inspect)
    assert page._panel is target.panels[2] and page._panel.panel_id != panel.panel_id
    file, _ = save_project_pair(project,tmp_path / "deleted.sfeproj")
    remaining = load_project(file).targets[0].panels
    assert [p.to_dict() for p in remaining] == before[:2] + before[3:]


def test_delete_last_blank_panel_requires_confirmation(session, tmp_path):
    project, target, page = session
    panel = target.panels[0]
    target.panels = [panel]
    panel.axis_groups.clear()
    panel.series.clear()
    page.load_panel(target,panel,restore_snapshot=True)
    indexes=[]
    page.panel_switch_requested.connect(indexes.append)
    answer(page,"取消",lambda box: None)
    assert target.panels == [panel]
    answer(page,"确认删除",lambda box: None)
    assert indexes == [-1] and page._panel is None
    file, _ = save_project_pair(project,tmp_path / "empty.sfeproj")
    restored = load_project(file)
    assert restored.targets[0].panels == [] and restored.source_document_bytes


def test_numeric_edits_and_intentional_category(session):
    _, target, page = session
    group = page._panel.group("x")
    assert group.model_type == "category" and not group.manual_model_type
    controls = sorted(group.ticks,key=lambda t:t.pixel)
    assert axis_model_of(group).pixel_to_value(controls[0].pixel) == pytest.approx(0, abs=.02)
    assert controls[0].text == "1"
    ref = page._group_widgets[group.group_id]
    page._paste_ticks(group, [(r,2,t.text) for r,t in enumerate(ref["rows"])])
    model = axis_model_of(group)
    assert group.model_type == "linear"
    assert [model.pixel_to_value(t.pixel) for t in controls] == pytest.approx([1,2,3],abs=.02)
    for series in page._panel.series:
        for pt in series.points:
            assert pt.x_value == pytest.approx(model.pixel_to_value(pt.pixel_x))
    panel = next(p for p in target.panels if p.group("x").manual_model_type=="category")
    page.load_panel(target,panel,restore_snapshot=True)
    group = panel.group("x")
    ref = page._group_widgets[group.group_id]
    ref["table"].item(0,2).setText("12")
    assert group.model_type == "category"
    page._set_model_type(group,"linear")
    assert group.model_type == "linear"
    assert all(axis_model_of(group).pixel_to_value(t.pixel)==pytest.approx(float(t.text)) for t in group.ticks)
