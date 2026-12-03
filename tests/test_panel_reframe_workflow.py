"""Offline workbench checks on the saved Fig. 2, using disposable project copies."""
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.vlm.calibration_context import SmartImageContext
from app.workbench.project_store import load_project
from tests.test_document_target_delete import open_copy
from tests.panel_reframe_preservation_case import test_reframe_preserves_manual_data_and_roundtrips
from tests.panel_reframe_task_case import test_reframe_owns_panel_during_and_after_late_worker


@pytest.fixture
def window51(tmp_path):
    app = QApplication.instance() or QApplication([])
    original_dir = Path(r"D:\project\ACP文献\工程文件\高亮标记邓")
    assert next(original_dir.glob("2026-51 *.sfeproj"), None), "缺少指定的工程 51 原件"
    # Event 3 is the actual first automatic split. Later edits repaired other groups.
    window = open_copy(51, tmp_path, through=3)
    window.show()
    target = window.project.targets[0]
    window._select_panel(target, 0)
    window._switch_stage("axis")
    window.axis_page.load_panel(target, target.panels[0], restore_snapshot=True)
    app.processEvents()
    try:
        yield window
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def drag_on_image(view, start, end):
    first = view.mapFromScene(QPointF(*start))
    last = view.mapFromScene(QPointF(*end))
    QTest.mousePress(view.viewport(), Qt.LeftButton, pos=first)
    QTest.mouseMove(view.viewport(), last)
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=last)


def test_a1_reframe_same_panel_from_outside_with_real_viewport(window51):
    win = window51
    target = win._active_target
    panel = win._current_panel()
    ids = [p.panel_id for p in target.panels]
    original = panel.bbox_analysis
    assert panel.panel_id == "pan-d1596085" and original == (0, 0, 334.25, 549)
    page = win.axis_page
    view = page.image_view
    assert view.image_size() == (1470, 549)
    page.btn_confirm_crop.click()
    view.fitInView(view.sceneRect(), Qt.KeepAspectRatio)
    tolerance = 1.5 / view.transform().m11()

    drag_on_image(view, (700, 480), (28, 10))
    assert page._crop_rect_item.rect().getCoords() == pytest.approx((28, 10, 700, 480), abs=tolerance)
    # Starting inside the draft draws a replacement. Only the handles resize it.
    drag_on_image(view, (135, 100), (650, 450))
    assert page._crop_rect_item.rect().getCoords() == pytest.approx((135, 100, 650, 450), abs=tolerance)
    drag_on_image(view, (700, 530), (28, 10))
    draft = page._crop_rect_item.rect()
    drag_on_image(view, (draft.right(), draft.center().y()), (741, draft.center().y()))
    assert panel.bbox_analysis == original
    page.btn_confirm_crop.click()
    assert win._current_panel() is panel and [p.panel_id for p in target.panels] == ids
    assert panel.bbox_analysis == pytest.approx((28, 10, 741, 530), abs=tolerance)
    assert panel.isolation_bbox == panel.bbox_analysis
    # The request argument and its clean selection image use the committed outer box.
    # The fixture disables the model transport.
    requested = []
    page.smart_calibration_requested.connect(lambda owner, scope: requested.append((owner, scope)))
    page._request_smart_calibration()
    assert len(requested) == 1 and requested[0][0] is target
    assert requested[0][1] == panel.bbox_analysis
    context = SmartImageContext(target, win._engine)
    selection = context.add_crop("analysis", requested[0][1], "selection")
    assert context.images[selection].shape[:2] == pytest.approx((520, 713), abs=2 * tolerance + 1)
    changes = [e for e in win.project.operation_history["events"] if e["action"] == "panel.reframe"]
    assert len(changes) == 1 and changes[0]["actor"] == "human"
    assert changes[0]["details"]["panel_id"] == ids[0]
    assert changes[0]["details"]["target_id"] == target.target_id

    for source in ("document", "points"):
        if source == "document":
            win._switch_stage(source)
        else:
            win._show_points()
        win.btn_reframe.click()
        assert win._current_stage() == "axis" and page.is_panel_reframing()
        if source == "points":
            official = panel.bbox_analysis
            # Save between move and release, before the new frame becomes official.
            start = view.mapFromScene(QPointF(805, 495))
            end = view.mapFromScene(QPointF(40, 25))
            QTest.mousePress(view.viewport(), Qt.LeftButton, pos=start)
            QTest.mouseMove(view.viewport(), end)
            assert win._autosave.save()
            saved = load_project(win._project_file_path)
            assert saved.targets[0].panels[0].bbox_analysis == official
            draft = saved.view_state["pending_reframe"]
            assert draft["rect"] == pytest.approx((40, 25, 805, 495), abs=tolerance)
            assert draft["owner"]["panel_id"] == ids[0] and draft["return_view"]["stage"] == source
            QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=end)
            win.load_project_file(win._project_file_path)
            assert page.is_panel_reframing() and win._current_panel().bbox_analysis == official
            assert page.panel_reframe_draft()["rect"] == pytest.approx(draft["rect"], abs=tolerance)
            QTest.keyClick(page.image_view.viewport(), Qt.Key_Escape)
        else:
            page.btn_cancel_crop.click()
        assert win._current_stage() == source and win._current_panel().panel_id == ids[0]
