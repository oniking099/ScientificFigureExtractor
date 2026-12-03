"""Calibration and point entry on disposable copies of the saved Fig. 2 workbench."""
from copy import deepcopy
from pathlib import Path
from shutil import copyfile
from time import monotonic

import pytest
from PySide6.QtCore import QEventLoop
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog

from app.workbench.models import ReviewState
from app.workbench.project_store import load_project
from tests.test_workbench_recovery_20261121 import qt, window


SNAPSHOT = (Path(__file__).resolve().parents[1] / '测试产物/人工验收'
            / '20261201_04_工程125重新定标与删轴/开发核验/工程125原始快照.sfeproj')


def open_group(window, tmp_path, index):
    path = tmp_path / '125.sfeproj'
    copyfile(SNAPSHOT, path)
    window.load_project_file(path)
    target = window.project.targets[0]
    window._select_panel(target, index)
    window._enter_panel_stage()
    return target, target.panels[index], window.axis_page


def test_existing_points_open_with_copied_region(window, tmp_path):
    _, panel, page = open_group(window, tmp_path, 3)
    assert panel.collection['needs_region']
    before = deepcopy([s.to_dict() for s in panel.series])
    assert sum(len(s.points) for s in panel.series) == 16
    assert page.btn_confirm.isEnabled(), page.conf_label.text()
    page.btn_confirm.click()
    assert window.stack.currentWidget() is window.points_page
    assert window.points_page._panel is panel
    assert [s.to_dict() for s in panel.series] == before


def test_empty_right_axis_allows_range_job_and_left_axis_input(window, tmp_path):
    _, panel, page = open_group(window, tmp_path, 4)
    x_axis, left, right = panel.axis_groups
    assert panel.collection['range_reextract_pending'] and not right.ticks
    assert [t.text for t in x_axis.ticks] == ['10', '11']
    assert [t.text for t in left.ticks] == ['0.1', '0.2']
    results = []
    window._panel_jobs.finished.connect(results.append)
    assert page.btn_confirm.isEnabled(), page.conf_label.text()
    page.btn_confirm.click()
    points = window.points_page
    assert window.stack.currentWidget() is points and points._panel is panel
    assert right.review_state != ReviewState.CONFIRMED
    wait_for_extraction(results)
    assert results and results[0]['operation'] == 'extract_range'
    assert results[0].get('outcome_status') == '完成', results[0].get('outcome_detail')
    assert any(s.points for s in panel.series)
    for series in panel.series:
        for measured in series.points:
            assert series.axis_group_id == left.group_id
            for axis, pixel, value in ((x_axis, measured.pixel_x, measured.x_value),
                                       (left, measured.pixel_y, measured.y_value)):
                first, second = axis.ticks
                expected = first.value + (pixel - first.pixel) * (second.value - first.value) / (second.pixel - first.pixel)
                assert value == pytest.approx(expected)
    assert window.stack.currentWidget() is points
    assert not points.input_y_axis.isVisible() and points.btn_add.isEnabled()
    x = sum(t.pixel for t in x_axis.ticks) / 2
    y = sum(t.pixel for t in left.ticks) / 2
    before_ids = {p.point_id for s in panel.series for p in s.points}
    points.table.clearSelection()
    points.btn_add.click()
    points.image_view.clicked.emit(x, y)
    [(owner, point)] = [(s, p) for s in panel.series for p in s.points if p.point_id not in before_ids]
    assert owner.axis_group_id == left.group_id
    assert (point.x_value, point.y_value) == pytest.approx((10.5, 0.15))


def wait_for_extraction(results):
    deadline = monotonic() + 50
    while not results and monotonic() < deadline:
        QApplication.processEvents(QEventLoop.AllEvents, 50)
        QTest.qWait(20)
    assert results, '取点任务未结束'


def test_new_subplot_enters_after_offline_smart_adoption(window, tmp_path, monkeypatch):
    from app.workbench.smart_calibration import SmartCalibrationEdit, STATE, calibration_digest

    target, source, page = open_group(window, tmp_path, 4)
    page.btn_new_panel.click()
    page.image_view.rubber_selected.emit(*source.bbox_analysis)
    page.btn_confirm_secondary_region.click()
    panel = window._current_panel()
    assert panel is not source and panel.collection['single_panel_rescue']
    # Substitute the external response with controls from the archived panel.
    # Adoption, confirmation, extraction and the pixel conversion run locally.
    edit = SmartCalibrationEdit(window.project, target, panel.bbox_analysis,
                                panel_id=panel.panel_id, image_id='offline-control-fixture')
    candidate = deepcopy(panel)
    for axis in candidate.axis_groups:
        axis.ticks = deepcopy(source.group(axis.role).ticks)
        axis.manual_model_type = 'linear'
        window._engine.recalc.refit_axis_group(axis)
    candidate.collection['smart_layout'] = {'unit': {'label': panel.label}}
    identity = calibration_digest(candidate)
    candidate.collection[STATE] = dict(status='reviewed', candidate_digest=identity,
        request_id=edit.request_id, image_id=edit.image_id, scope=list(edit.scope),
        review={'candidate_digest': identity, 'visual': {'status': 'passed',
                'passed_axes': [{'axis_id': g.group_id} for g in candidate.axis_groups]}})
    assert edit.publish_unit(candidate) and edit.adopt() is panel
    page.load_panel(target, panel)
    monkeypatch.setattr(QInputDialog, 'getItem', lambda *args: ('Y2（右）', True))
    page._add_axis()
    page.chk_manual.click()
    assert panel.calibration_mode == 'manual' and page.btn_confirm.isEnabled()
    results = []
    window._panel_jobs.finished.connect(results.append)
    page.btn_confirm.click()
    assert window.stack.currentWidget() is window.points_page
    assert not window.points_page.calibration_pending
    wait_for_extraction(results)
    assert panel.collection[STATE]['status'] == 'confirmed'
    assert panel.group('y', 'right').review_state != ReviewState.CONFIRMED
    assert results[0].get('outcome_status') == '完成', results[0].get('outcome_detail')
    assert results[0]['smart_calibration_digest'] == calibration_digest(panel)


def test_axis_deletions_survive_reopen_and_readding_preserves_ownership(window, tmp_path, monkeypatch):
    target, panel, page = open_group(window, tmp_path, 3)
    x_axis, left, right = panel.axis_groups
    others = deepcopy([p.to_dict() for p in target.panels if p is not panel])
    points = [(p.point_id, p.pixel_x, p.pixel_y, p.x_value, p.y_value, p.error)
              for s in panel.series for p in s.points]
    assert page.tabs.tabsClosable()
    original = deepcopy(panel.to_dict())
    page.tabs.tabCloseRequested.emit(panel.axis_groups.index(left))
    window.btn_undo.click()
    assert panel.to_dict() == original
    x_axis, left, right = panel.axis_groups
    for axis in (right, left, x_axis):
        page.tabs.tabCloseRequested.emit(panel.axis_groups.index(axis))
        assert axis not in panel.axis_groups
    assert not page.btn_confirm.isEnabled()
    saved = tmp_path / '125.sfeproj'
    window.btn_save.click()
    assert saved.with_suffix('.xlsx').is_file()
    window.load_project_file(saved)
    target = window.project.targets[0]
    window._select_panel(target, 3)
    window._enter_panel_stage()
    panel = target.panels[3]
    assert not panel.axis_groups and page.tabs.count() == 0
    assert [(p.point_id, p.pixel_x, p.pixel_y, p.x_value, p.y_value, p.error)
            for s in panel.series for p in s.points] == points
    assert all(set(p.extra['calibration_pending']) == {'X', 'Y'} for s in panel.series for p in s.points)
    assert [p.to_dict() for p in target.panels if p is not panel] == others
    monkeypatch.setattr(QInputDialog, 'getItem', lambda *args: ('Y1（左）', True))
    page._add_axis()
    assert panel.group('y').group_id == left.group_id
    assert all(s.axis_group_id == left.group_id for s in panel.series if s.points)
    assert not panel.group('y').ticks


def test_text_in_x_table_switches_model_and_remains_editable(window, tmp_path):
    _, panel, page = open_group(window, tmp_path, 4)
    axis = panel.group('x')
    other_axes = deepcopy([g.to_dict() for g in panel.axis_groups if g is not axis])
    refs = page._group_widgets[axis.group_id]
    col = refs['fields'].index('value')
    refs['table'].paste_requested.emit([(0, col, '1e1'), (1, col, '2-4')])
    assert refs['model_combo'].currentText() == axis.model_type == axis.manual_model_type == 'category'
    assert [(t.text, t.value) for t in axis.ticks] == [('1e1', 0), ('2-4', 1)]
    assert [g.to_dict() for g in panel.axis_groups if g is not axis] == other_axes
    window.btn_save.click()
    saved = tmp_path / '125.sfeproj'
    assert saved.with_suffix('.xlsx').is_file()
    assert load_project(saved).targets[0].panels[4].group('x').to_dict() == axis.to_dict()
    refs['table'].item(1, col).setText('11')
    refs['model_combo'].textActivated.emit('linear')
    assert axis.model_type == 'linear' and [t.value for t in axis.ticks] == [10, 11]
