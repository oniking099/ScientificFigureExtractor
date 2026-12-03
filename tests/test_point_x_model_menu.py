"""Changing the displayed panel's X calibration is a measurement edit in one undo step."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook
from PySide6.QtCore import QPoint, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from app.core.config_manager import ConfigManager
from app.gui.workbench_window import WorkbenchWindow
from app.gui.pages.axis_page import AXIS_TYPES
from app.workbench.project_store import load_project, save_project_pair


ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / '测试产物/人工验收/20261120_02_工程89取点联动/原始副本'


def open_points(tmp_path, monkeypatch):
    monkeypatch.setattr(QMessageBox, 'critical', lambda *args: pytest.fail(str(args[-1])))
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: pytest.fail(str(args[-1])))
    config = ConfigManager(default_path=ROOT/'config/default.yaml', user_path=tmp_path/'no-user.yaml')
    config.set('tasks.work_root', str(tmp_path/'work'))
    config.set('llm.enabled', False)
    window = WorkbenchWindow(SimpleNamespace(config=config, compute=None))
    window.load_project_file(next(SAMPLE.glob('2026-89 *.sfeproj')))
    target = window.project.targets[0]
    panel = target.panels[0]
    window._select_panel(target, 0)
    window._show_points()
    return window, target, panel


def x_actions(page):
    found = {}
    def inspect():
        menu = QApplication.activePopupWidget()
        sub = next((a.menu() for a in menu.actions() if a.menu() and a.text() == '修改 X 轴坐标类型'), None)
        found['menu'] = menu
        if sub:
            found.update((a.text(),a) for a in sub.actions())
        menu.close()
    QTimer.singleShot(0, inspect)
    page._table_content_menu(QPoint(5,5))
    assert set(AXIS_TYPES) == set(found) - {'menu'}
    return found


def test_real_89_point_menu_changes_only_x_and_roundtrips(tmp_path, monkeypatch):
    application = QApplication.instance() or QApplication([])
    window, target, panel = open_points(tmp_path, monkeypatch)
    page = window.points_page
    try:
        assert page._panel is panel
        window.axis_page.load_panel(target,panel,restore_snapshot=True)
        axis = panel.group('x')
        original = deepcopy(panel.to_dict())
        neighbours = [p.to_dict() for p in target.panels[1:]]
        protected = [(q.point_id,q.pixel_x,q.pixel_y,q.y_value,q.error,q.error_pixel_upper,q.error_pixel_lower)
                     for s in panel.series for q in s.points]
        before = len(window.project.operation_history['events'])
        actions = x_actions(page)
        assert actions['linear'].isChecked()
        actions['category'].trigger()
        assert axis.model_type == axis.manual_model_type == 'category'
        assert window.axis_page._group_widgets[axis.group_id]['model_combo'].currentText() == 'category'
        xcol = page._table_fields.index('x_value')
        assert [page.table.item(i,xcol).text() for i in range(6)] == ['4','4','8','8','12','12']
        assert [(q.point_id,q.pixel_x,q.pixel_y,q.y_value,q.error,q.error_pixel_upper,q.error_pixel_lower)
                for s in panel.series for q in s.points] == protected
        assert [p.to_dict() for p in target.panels[1:]] == neighbours
        measures = [e for e in window.project.operation_history['events'][before:] if e['action'] == 'axis.model.edit']
        assert len(measures) == 1
        path, xlsx = save_project_pair(window.project,tmp_path/'review.sfeproj')
        assert load_project(path).targets[0].panels[0].group('x').model_type == 'category'
        wb = load_workbook(xlsx)
        try:
            rows = [r for r in wb.active.iter_rows(min_row=5) if any(
                c.comment and any(q[0] in c.comment.text for q in protected) for c in r)]
            assert len(rows) == 6
            assert [next(c.value for c in r if c.value in ('4','8','12')) for r in rows] == ['4','4','8','8','12','12']
        finally:
            wb.close()
        window.project._session_undo.undo()
        assert panel.to_dict() == original
    finally:
        window._document.close()
        window.deleteLater()


def test_bad_type_and_stale_menu_preserve_live_panel(tmp_path, monkeypatch):
    application = QApplication.instance() or QApplication([])
    window, target, panel = open_points(tmp_path, monkeypatch)
    page = window.points_page
    try:
        before = [p.to_dict() for p in target.panels]
        actions = x_actions(page)
        actions['datetime'].trigger()
        assert [p.to_dict() for p in target.panels] == before
        page.load_panel(target, target.panels[1])
        actions['category'].trigger()
        assert [p.to_dict() for p in target.panels] == before
        # A previously typed numeric X remains anchored to the actual bar
        # pixel on a category axis; an explicit blank stays blank.
        page.load_panel(target, panel)
        points = panel.series[0].points
        points[0].extra['manual_x_value'] = points[0].x_value = 4.
        points[1].extra['manual_x_value'] = points[1].x_value = None
        pixels = [point.pixel_x for point in points]
        x_actions(page)['category'].trigger()
        assert [p.pixel_x for p in points] == pixels
        assert points[0].x_value == 4. and points[1].x_value is None
    finally:
        window._document.close()
        window.deleteLater()
