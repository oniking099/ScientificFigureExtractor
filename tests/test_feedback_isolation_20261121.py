"""Controlled delivery checks against project 2's two archived failure states."""
import json
from copy import deepcopy
from pathlib import Path
from zipfile import ZipFile

from app.workbench.history import commit_candidate, prepare_candidate, replay_history
from app.workbench.models import WorkbenchProject
from app.workbench.smart_calibration import SmartCalibrationEdit


def _history():
    folder = Path(__file__).resolve().parents[1] / '测试产物/开发回归/20261121_01_子图隔离自动保存/原始工程'
    with ZipFile(next(folder.glob('2026-2 Longxin He*.sfeproj'))) as archive:
        return json.loads(archive.read('manifest.json'))['operation_history']


def _encoded(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()


def test_isolation_smart_ocr_cancel_preserves_siblings(monkeypatch):
    import pytest
    from app.gui.smart_calibration import SmartCalibrationJobs
    from app.vlm import calibration_layout, model_calibration
    from app.workbench.calibration_adoption import take_over_smart_ocr
    from app.workbench.smart_calibration import calibration_digest, STATE
    history = _history()
    failures = []
    snapshots = {}
    for seq, source_index in ((128, 0), (175, 1)):
        project = WorkbenchProject.from_dict(replay_history(history, seq))
        snapshots[seq] = deepcopy(project.targets[1])
        target = project.targets[1]
        source, current = target.panels[source_index:source_index + 2]
        points = [p for series in source.series for p in series.points]
        assert len(points) == 25
        assert all(p.error_pixel_upper is not None or p.error_pixel_lower is not None for p in points)
        lost = replay_history(history, seq + 1)['targets'][1]['panels'][source_index]
        assert not any(s['points'] for s in lost['series'])

        before = _encoded(target.to_dict())
        edit = SmartCalibrationEdit(project, target, current.bbox_analysis, image_id='offline')
        if _encoded(target.to_dict()) != before:
            failures.append((seq, 'start'))
        edit.cancel()
        if _encoded(target.to_dict()) != before:
            failures.append((seq, 'cancel'))
        take_over_smart_ocr(project, target, current)
        actual = target.to_dict()
        expected = json.loads(before)
        actual['panels'].pop(source_index + 1)
        expected['panels'].pop(source_index + 1)
        if _encoded(actual) != _encoded(expected):
            failures.append((seq, 'takeover'))
        assert not edit.install_units([deepcopy(current)])
    assert failures == [], failures

    project.targets = [snapshots[128]]
    target = project.targets[0]
    current = target.panels[1]
    before = deepcopy(target.to_dict())
    edit = SmartCalibrationEdit(project, target, current.bbox_analysis, image_id='offline', panel_id=current.panel_id)
    observed = deepcopy(current)
    observed.bbox_analysis = current.plot_bbox_analysis
    observed.collection['smart_layout'] = {'unit': {'id': current.label}}

    def read_structure(detached, engine, config, scope, cancelled):
        assert detached is not target and len(detached.panels) == 4
        assert tuple(scope) == current.bbox_analysis
        return [observed]

    monkeypatch.setattr(calibration_layout, 'recognize_smart_layout', read_structure)
    monkeypatch.setattr(model_calibration, 'smart_configuration_error', lambda *_: '')
    stages = model_calibration._run_smart_calibration(
        deepcopy(target), None, {}, {}, current.bbox_analysis, 'offline', edit.request_id,
        lambda: False, panel_id=current.panel_id)
    stage, units = next(stages)
    assert stage == 'layout' and len(units) == 1
    assert edit.install_units(units)
    stages.close()
    with pytest.raises(ValueError):
        edit.install_units([deepcopy(target.panels[0])])
    revised = units[0]
    for original, new in zip(snapshots[175].panels[1].axis_groups, revised.axis_groups):
        new.ticks = deepcopy(original.ticks)
        new.model_type = original.model_type
        new.model_params = deepcopy(original.model_params)
        new.label, new.unit = original.label, original.unit
    identity = calibration_digest(revised)
    revised.collection[STATE].update(status='reviewed', candidate_digest=identity,
        review={'candidate_digest': identity, 'visual': {'status': 'passed',
               'passed_axes': [{'axis_id': g.group_id} for g in revised.axis_groups]}})
    jobs = SmartCalibrationJobs()
    jobs.jobs[id(target)] = edit
    ready = []
    jobs.review_ready.connect(lambda _, result: ready.append(result))
    jobs._receive(edit, 'unit', revised)
    jobs._receive(edit, 'done', '')
    assert ready == [edit] and _encoded(target.to_dict()) == _encoded(before)
    assert jobs.adopt(edit) is current
    assert _encoded([p.to_dict() for p in target.panels if p is not current]) == _encoded(
        [p for p in before['panels'] if p['panel_id'] != current.panel_id])
    after = deepcopy(target.to_dict())
    for state in (before, after):
        state['panels'].pop(1)
        state['figure_schema']['metrics'] = [
            m for m in state['figure_schema']['metrics'] if m.get('panel_id') != current.panel_id]
    assert _encoded(before) == _encoded(after)
    assert [g.model_params for g in current.axis_groups] == [g.model_params for g in revised.axis_groups]

    from types import SimpleNamespace
    from PySide6.QtWidgets import QInputDialog
    from app.gui.pages.axis_page import AxisPage
    from app.workbench.history import transaction
    from app.workbench.session_undo import SessionUndo
    outcomes = []
    for label, replay in [('人工指标', ''), ('', 'redo'), ('曾人工指定', 'undo'), ('', 'already_blank')]:
        original = deepcopy(target)
        doc = WorkbenchProject(targets=[original])
        receiver = original.panels[1]
        axis = receiver.group('y')
        if replay == 'already_blank':
            receiver.collection.pop(STATE, None)
            receiver.collection.pop('calibration_state_v1', None)
        axis.label = '' if replay == 'already_blank' else '原有自动名称'
        session = SessionUndo(doc, dict, lambda: None)
        if replay in ('undo', 'redo'):
            # Saved by the older UI, where cancelling the subsequent unit box
            # left only this label event and no durable per-axis provenance.
            with transaction(doc, 'axis.label.edit', details={'axis_id': axis.group_id}):
                axis.label = label
        else:
            dialogs = iter([(label, True), ('', False)])
            monkeypatch.setattr(QInputDialog, 'getText', lambda *args, **kwargs: next(dialogs))
            AxisPage._edit_label(SimpleNamespace(project=doc, _target=original, _panel=receiver), axis)
        assert axis.label == label
        if replay in ('undo', 'redo'):
            session.undo()
            if replay == 'redo':
                session.redo()
        attempt = SmartCalibrationEdit(doc, original, receiver.bbox_analysis,
                                      image_id='offline', panel_id=receiver.panel_id)
        proposed = deepcopy(revised)
        proposed.group('y').label = '候选模型名称'
        identity = calibration_digest(proposed)
        proposed.collection[STATE].update(request_id=attempt.request_id, candidate_digest=identity)
        proposed.collection[STATE]['review']['candidate_digest'] = identity
        original_bytes = _encoded(original.to_dict())
        assert attempt.publish_unit(proposed) and _encoded(original.to_dict()) == original_bytes
        try:
            attempt.adopt()
        except ValueError as exc:
            assert '人工轴名' in str(exc)
            assert _encoded(original.to_dict()) == original_bytes
            attempt.cancel()
            outcomes.append('rejected')
        else:
            assert axis.label == '候选模型名称'
            outcomes.append('applied')
    assert outcomes == ['rejected', 'rejected', 'applied', 'rejected']


def test_isolation_normal_commit_rejects_other_panels():
    project = WorkbenchProject.from_dict(replay_history(_history(), 128))
    target = project.targets[1]
    # Ordinary identification is also available in projects without a previous
    # smart reset. Retain the original objects, numeric values and bindings.
    for panel in target.panels:
        panel.collection.pop('smart_calibration_v1', None)
    before = _encoded(target.to_dict())
    candidate = prepare_candidate(project, target)
    candidate._history_job['panel_id'] = target.panels[1].panel_id
    candidate.panels[1].title = '当前候选'
    candidate.panels[0].point_table['headers'] = {'series': '越界修改'}
    assert commit_candidate(project, candidate, 'isolation.fixture') is None
    assert _encoded(target.to_dict()) == before
    assert project.operation_history['events'][-1]['details']['outcome'] == 'discarded_panel_scope'
    fresh = prepare_candidate(project, target, panel_id=target.panels[1].panel_id)
    fresh.panels[1].title = '局部变更'
    assert commit_candidate(project, fresh, 'isolation.fixture') is target
    expected = json.loads(before)
    expected['panels'][1]['title'] = '局部变更'
    assert _encoded(target.to_dict()) == _encoded(expected)

    # Deliver a scoped P8/P9 report just as the legend controller does. Its
    # figure-wide diagnostic must never replace a prior report for another unit.
    from app.gui.legend_units_controller import _receiver_view, _stage_report
    pid = target.panels[1].panel_id
    candidate = prepare_candidate(project, target, panel_id=pid)
    view = _receiver_view(candidate, pid)
    assert [p.panel_id for p in view.panels] == [pid]
    report = {'panel_id': pid, 'applied': []}
    view.figure_schema.sources['legend_units'] = report
    _stage_report(candidate, view, view.panels[0], report)
    assert commit_candidate(project, candidate, 'semantic.legend_units', {'report': report}) is target
    expected['panels'][1].setdefault('collection', {})['legend_units'] = report
    assert _encoded(target.to_dict()) == _encoded(expected)
