from copy import deepcopy
import json

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.workbench.project_store import load_project
from tests.test_document_target_delete import open_copy


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def start(win):
    page = win.axis_page
    action = next(a for a in page.btn_axis.menu().actions() if a.text() == "开始新一组定标")
    action.trigger()
    return page


# The original group's scope covers m1–m3. This rectangle covers m4–m5.
NEXT_BOX = (1286., 70., 2159., 510.)


@pytest.mark.parametrize(("step", "points"), [(32, 0), (72, 12)])
def test_explicit_new_group_draw_confirm_roundtrip(qapp, tmp_path, step, points):
    win = open_copy(26, tmp_path, through=step)
    win.show()
    win._enter_panel_stage()
    target = win._active_target
    original = target.panels[0]
    assert sum(len(s.points) for s in original.series) == points
    assert sum(len(g.ticks) for g in original.axis_groups) == 14
    before = deepcopy(original.to_dict())
    page = start(win)
    assert page.image_view._rubber_mode and not page.tabs.isEnabled() and len(target.panels) == 1
    view = page.image_view
    qapp.processEvents()
    view.fitInView(view.sceneRect(), Qt.KeepAspectRatio)
    start_pos = view.mapFromScene(QPointF(*NEXT_BOX[:2]))
    end_pos = view.mapFromScene(QPointF(*NEXT_BOX[2:]))
    QTest.mousePress(view.viewport(), Qt.LeftButton, pos=start_pos)
    QTest.mouseMove(view.viewport(), end_pos)
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=end_pos)
    assert target.panels == [original] and page.btn_confirm_secondary_region.isEnabled()
    drawn = page._new_panel_rect.getCoords()
    assert drawn == pytest.approx(NEXT_BOX, abs=2 / view.transform().m11())
    page.btn_confirm_secondary_region.click()
    new = target.panels[-1]
    assert len(target.panels) == 2 and win._current_panel() is new and page.tabs.isEnabled()
    assert tuple(new.bbox_analysis) == drawn
    assert new.collection["previous_panel_id"] == original.panel_id
    assert not any(g.ticks for g in new.axis_groups) and not any(s.points for s in new.series)
    assert original.to_dict() == before
    changes = [e for e in win.project.operation_history['events'][step:]
               if any(c['path'] == ['targets', 0, 'panels'] for c in e['changes'])]
    assert [e['action'] for e in changes] == ['collection.begin']
    assert win._save_project()
    saved = load_project(win._project_file_path).targets[0].panels
    assert saved[0].to_dict() == before and tuple(saved[1].bbox_analysis) == drawn
    win.close()


def test_new_group_draft_resume_and_cancel(qapp, tmp_path):
    win = open_copy(26, tmp_path, through=72)
    win.load_project_file(win._project_file_path)
    win._enter_panel_stage()
    target = win._active_target
    # The legacy grouping warning stores pairs as tuples in memory and JSON arrays on disk.
    before = json.loads(json.dumps(target.to_dict()))
    page = start(win)
    page.image_view.rubber_selected.emit(*NEXT_BOX)
    assert win._autosave.save()
    win.load_project_file(win._project_file_path)
    assert page.has_pending_region() and page.btn_confirm_secondary_region.isEnabled()
    assert not page.image_view._rubber_mode
    reopened = deepcopy(win.project.targets[0].to_dict())
    assert json.loads(json.dumps(reopened)) == before
    original_draft = page.collection_region_draft()
    page.btn_confirm_crop.click()
    assert page.is_panel_reframing() and page.panel_reframe_draft()['suspended']['kind'] == 'collection'
    page.btn_cancel_crop.click()
    assert page.collection_region_draft() == original_draft and not page.tabs.isEnabled()
    page.btn_cancel_crop.click()
    assert not page.has_pending_region()
    assert win.project.targets[0].to_dict() == reopened
    # The ordinary orange rectangle still edits just the current collection.
    panel = page._panel
    page.action_isolation.trigger()
    rect = page._crop_rect_item.rect().adjusted(2, 2, -2, -2)
    page._on_crop_edited(rect)
    page.btn_confirm_crop.click()
    page.btn_cancel_crop.click()
    assert page._pending_crop_rect == rect
    page.btn_confirm_secondary_region.click()
    assert len(win.project.targets[0].panels) == 1
    assert tuple(panel.isolation_bbox) == rect.getCoords()
    assert panel.to_dict()['axis_groups'] == before['panels'][0]['axis_groups']
    assert panel.to_dict()['series'] == before['panels'][0]['series']
    win.close()
