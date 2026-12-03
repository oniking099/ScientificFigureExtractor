"""Offscreen regression checks for the point deletion gestures and empty-panel ownership."""
from copy import deepcopy
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QPoint, QPointF, QRectF, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.gui.workbench_window import WorkbenchWindow
from app.workbench.collection import reset_manual_controls
from app.workbench.history import start_history
from app.workbench.models import DataPoint, WorkbenchProject
from app.workbench.project_store import load_project, save_project
from tests.test_v4_review_b07_manual import make_page, panel_with_series


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def show_points(qapp, panel):
    page = make_page(panel)
    project = WorkbenchProject(targets=[page._target])
    page._history_project_provider = lambda: project
    start_history(project, "test_start")
    page.resize(1300, 800)
    page.show()
    qapp.processEvents()
    page.image_view.zoom_to(2)
    page.image_view.centerOn(250, 250)
    return page, project


def pos(view, x, y):
    return view.mapFromScene(QPointF(x, y))


def drag(view, start, end):
    QTest.mousePress(view.viewport(), Qt.LeftButton, pos=start)
    QTest.mouseMove(view.viewport(), end)
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=end)


def human_actions(project):
    return [e["action"] for e in project.operation_history["events"] if e["actor"] == "human"]


def test_reverse_drag_from_point_then_repeated_clicks(qapp):
    panel = panel_with_series()
    a, b = panel.series
    a.points.append(DataPoint(pixel_x=230, pixel_y=220))
    b.points.append(DataPoint(pixel_x=330, pixel_y=310))
    page, project = show_points(qapp, panel)
    try:
        view = page.image_view
        page.table.selectRow(0)
        QTest.mouseClick(page.btn_add, Qt.LeftButton)
        QTest.mouseClick(page.btn_delete, Qt.LeftButton)
        assert page.table.rowCount() == 4 and not page.btn_add.isChecked()
        start, end = pos(view, 230, 220), pos(view, 190, 195)
        old_view = view.viewportTransform()
        remaining = deepcopy(b.to_dict())
        drag(view, start, end)
        assert a.points == [] and b.to_dict() == remaining
        assert view.viewportTransform() == old_view
        for x, y in ((300, 300), (330, 310)):
            QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=pos(view, x, y))
        assert b.points == [] and page.table.rowCount() == 0
        assert human_actions(project) == ["point.delete"] * 3
        assert panel.collection["points_user_emptied"] is True
        QTest.mouseClick(page.btn_delete, Qt.LeftButton)
        assert not page.btn_delete.isChecked()
    finally:
        page.close()


def test_one_topmost_overlap_empty_hits_and_cancelled_drag(qapp):
    panel = panel_with_series()
    a, b = panel.series
    b.points[0].pixel_x = b.points[0].pixel_y = 200
    a.points[0].error_pixel_upper = 170
    page, project = show_points(qapp, panel)
    try:
        view = page.image_view
        page.table.setCurrentCell(0, 3)
        QTest.mouseClick(page.btn_add_error, Qt.LeftButton)
        QTest.mouseClick(page.btn_delete, Qt.LeftButton)
        assert not page.btn_add_error.isChecked()
        # Error crosshairs, empty rectangles and labels must never act as records.
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=pos(view, 200, 170))
        drag(view, pos(view, 260, 245), pos(view, 280, 265))
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=pos(view, 210, 194))
        assert not human_actions(project)
        center = pos(view, 200, 200)
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=center + QPoint(5, 0))
        assert len(a.points) == 1 and not b.points
        original = deepcopy(a.points[0].to_dict())
        QTest.mousePress(view.viewport(), Qt.LeftButton, pos=center)
        end = pos(view, 170, 170)
        QTest.mouseMove(view.viewport(), end)
        QTest.keyClick(view.viewport(), Qt.Key_Escape)
        QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=end)
        assert not page.btn_delete.isChecked() and a.points[0].to_dict() == original
        assert human_actions(project) == ["point.delete"]
    finally:
        page.close()


def test_table_delete_all_save_reopen_and_confirm_preserves_empty_panel(qapp, tmp_path, monkeypatch):
    panel = panel_with_series()
    panel.point_mode = "auto"
    page, project = show_points(qapp, panel)
    try:
        page.table.selectAll()

        def choose_delete():
            menu = QApplication.activePopupWidget()
            action = next((a for a in menu.actions() if a.text() == "删除所选点"), None)
            if action:
                menu.setActiveAction(action)
                QTest.keyClick(menu, Qt.Key_Return)
            else:
                menu.close()

        QTimer.singleShot(0, choose_delete)
        page.table.customContextMenuRequested.emit(QPoint(3, 3))
        assert not any(s.points for s in panel.series) and panel.point_mode == "auto"
        restored = load_project(save_project(project, tmp_path / "empty.sfeproj"))
    finally:
        page.close()
    reset_manual_controls(restored)
    config = SimpleNamespace(get={"llm.enabled": False}.get, resolve_path=lambda p: tmp_path / "work")
    win = WorkbenchWindow(SimpleNamespace(config=config, compute=None))
    win.project = restored
    win._active_target = restored.targets[0]
    try:
        target = restored.targets[0]
        target._analysis_image = np.zeros((800, 1000, 3), np.uint8)
        restored_panel = target.panels[0]
        calls = []
        # Observe only the dispatch boundary. No OCR/model worker is started here.
        def submit(project, target, panel, engine, operation, **kwargs):
            calls.append((panel.panel_id, operation))
            return True

        monkeypatch.setattr(win._panel_jobs, "submit", submit)
        win._enter_panel_stage()
        # Confirming an object crop must retain this automatic panel's context
        # frame, axes and user-owned empty series, without running extraction.
        frame = restored_panel.bbox_analysis
        axes = deepcopy([g.to_dict() for g in restored_panel.axis_groups])
        def reject_extraction(*args):
            calls.append(("unexpected crop extraction", "extract"))
            return False
        monkeypatch.setattr(win._engine, "_reextract_panel", reject_extraction)
        win.axis_page.action_isolation.trigger()
        win.axis_page._on_crop_edited(QRectF(100, 100, 500, 450))
        win.axis_page.btn_confirm_secondary_region.click()
        assert not calls and restored_panel.isolation_bbox == (100, 100, 600, 550)
        assert restored_panel.bbox_analysis == frame
        assert [g.to_dict() for g in restored_panel.axis_groups] == axes
        win.axis_page.btn_confirm.click()
        assert not calls and win.stack.currentWidget() is win.points_page
        assert win.points_page.table.rowCount() == 0
        assert len(restored_panel.series) == 2 and restored_panel.collection["points_user_emptied"]
        assert restored_panel.collection["range_reextract_pending"]
        win.points_page.btn_reextract.click()
        assert calls == [(restored_panel.panel_id, "extract_range")]
    finally:
        win.deleteLater()
