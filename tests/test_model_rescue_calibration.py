"""Ten offline contracts; fixed replies are not model accuracy evidence."""
from copy import deepcopy
import importlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import numpy as np
import pytest

from app.workbench.models import AxisGroup, AxisTick, DataPoint, Panel, Series, ExtractionTarget, WorkbenchProject
from app.workbench.recalc import RecalcEngine, axis_model_of

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / '测试产物/开发回归/20261106_模型重新定标'
CONFIG = dict(enabled=True, base_url='https://invalid.local', model='offline-vision')


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    import socket
    monkeypatch.setattr(socket.socket, 'connect', lambda *a, **k: pytest.fail('offline tests must not use network'))


def module():
    assert importlib.util.find_spec('app.vlm.model_calibration'), 'missing explicit model recalibration path'
    return importlib.import_module('app.vlm.model_calibration')


def scene():
    recalc = RecalcEngine()
    groups = [AxisGroup(role=role, side=side, ticks=[
        AxisTick(pixel=px, value=v, text=str(v)) for px, v in ((20, 0), (60, 5), (100, 10))])
        for role, side in [('x', 'bottom'), ('y', 'left'), ('y', 'right')]]
    for group in groups:
        recalc.refit_axis_group(group)
    panel = Panel(bbox_analysis=(0, 0, 120, 120), plot_bbox_analysis=(20, 20, 100, 100), axis_groups=groups,
                  series=[Series(axis_group_id=group.group_id, points=[DataPoint(pixel_x=60, pixel_y=60,
                    x_value=5, y_value=5, error_pixel_upper=40, error_pixel_lower=80)]) for group in groups[1:]])
    target = ExtractionTarget(panels=[panel])
    image = np.full((120, 120, 3), 255, dtype=np.uint8)
    engine = SimpleNamespace(recalc=recalc, get_analysis_image=lambda t: image,
                             _reextract_panel=lambda *a: pytest.fail('model calibration must not reextract points'))
    return target, panel, engine


def reply_for(group, labels=('0', '10', '20')):
    return dict(axis_id=group.group_id, role=group.role, side=group.side,
                complete=True, axis_type=group.manual_model_type or group.model_type,
                ticks=[dict(text=s, axis_pixel=p) for p, s in zip((20, 60, 100), labels)])


def respond(monkeypatch, replies):
    mod = module()
    calls = []
    class Resolver:
        enabled = True
        last_error_text = ''
        def _chat_json(self, prompt, **kwargs):
            data = json.loads(prompt.split('<context>')[1].split('</context>')[0])
            calls.append((data, kwargs))
            value = replies[data['axis_id']]
            if isinstance(value, Exception):
                raise value
            return deepcopy(value)
    monkeypatch.setattr(mod, 'build_resolver', lambda *a, **k: Resolver())
    return calls


def test_normal_real_projects_and_automatic_entry_preserved(tmp_path, monkeypatch):
    from app.workbench.project_store import load_project, save_project
    from app.gui.workbench_window import WorkbenchWindow
    import app.vlm.autofix as autofix
    # The recognized core has not been replaced by the new model path.
    import hashlib
    manifest = json.loads((EVIDENCE / '安装基线/build-info.json').read_text(encoding='utf-8-sig'))
    for name in ('app/workbench/engine.py', 'app/workbench/recalc.py', 'app/axes/axis_calibrator.py', 'app/vlm/propose.py'):
        assert hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == manifest['app_sources'][name]
    for path in (EVIDENCE / '原始工程').glob('*.sfeproj'):
        project = load_project(path)
        baseline = [t.to_dict() for t in project.targets]
        restored = load_project(save_project(project, tmp_path / path.name))
        assert [t.to_dict() for t in restored.targets] == baseline
        monkeypatch.setattr(autofix, 'autofix_target', lambda *a, **k: pytest.fail('automatic model review must not run'))
        fake = SimpleNamespace(_VLM_ENHANCE_BUDGET_S=90, project=project,
                               _ctx=SimpleNamespace(config={'v4.bpath': True}),
                               _engine=SimpleNamespace(), _analysis_step_changed=SimpleNamespace(emit=lambda *a: None),
                               _vlm_enhance_done=SimpleNamespace(emit=lambda *a: None))
        WorkbenchWindow._v4_enhance_worker(fake, deepcopy(project.targets[0]), CONFIG)


def test_existing_ticks_can_be_redone_in_manual_mode_with_fresh_request(monkeypatch, tmp_path):
    target, panel, engine = scene()
    target.extraction_mode = 'manual'
    x = panel.group('x')
    before = deepcopy(panel.to_dict())
    calls = respond(monkeypatch, {x.group_id: reply_for(x)})
    result = module().recalibrate_axes(target, panel, engine, CONFIG, [x.group_id])
    assert panel.to_dict() == before
    assert result.group('x').model_params['a'] == pytest.approx(.25)
    assert result.series[0].points[0].x_value == pytest.approx(10)
    module().recalibrate_axes(target, panel, engine, CONFIG, [x.group_id])
    assert len(calls) == 2
    assert 'automatic_ticks' not in calls[0][0] and calls[0][0]['manual_ticks'] == []
    assert calls[0][1]['image_png']
    assert result.collection['model_calibration']['source'] == 'fresh_model_response'
    from app.workbench.project_store import save_project, load_project
    saved_target = deepcopy(target)
    saved_target.panels[0] = result
    saved = save_project(WorkbenchProject(targets=[saved_target]), tmp_path / 'model_result.sfeproj')
    assert load_project(saved).targets[0].panels[0].to_dict() == result.to_dict()


def test_manual_constraints_preserved_and_conflict_rejects_entire_axis(monkeypatch):
    target, panel, engine = scene()
    x = panel.group('x')
    x.manual_model_type = 'category'
    x.model_type = 'category'
    for i, (tick, text) in enumerate(zip(x.ticks, ('A', 'B', 'A'))):
        tick.text, tick.value, tick.kind = text, float(i), 'category'
    x.ticks[0].source = 'manual'
    x.ticks[0].manual_fields = ['pixel', 'value']
    saved = deepcopy(x.ticks[0].to_dict())
    replies = {x.group_id: reply_for(x, ('A', 'B', 'A'))}
    calls = respond(monkeypatch, replies)
    result = module().recalibrate_axes(target, panel, engine, CONFIG, [x.group_id])
    assert result.group('x').ticks[0].to_dict() == saved
    assert result.group('x').manual_model_type == 'category'
    assert len(result.group('x').ticks) == 3 and calls[0][0]['manual_ticks']
    replies[x.group_id]['ticks'][0]['text'] = 'C'
    before = deepcopy(panel.to_dict())
    with pytest.raises(ValueError, match='人工'):
        module().recalibrate_axes(target, panel, engine, CONFIG, [x.group_id])
    assert panel.to_dict() == before


def test_selected_right_axis_only_updates_bound_series(monkeypatch):
    target, panel, engine = scene()
    right = panel.group('y', 'right')
    respond(monkeypatch, {right.group_id: reply_for(right)})
    result = module().recalibrate_axes(target, panel, engine, CONFIG, [right.group_id])
    assert result.group('x').to_dict() == panel.group('x').to_dict()
    assert result.group('y', 'left').to_dict() == panel.group('y', 'left').to_dict()
    assert result.series[0].to_dict() == panel.series[0].to_dict()
    assert result.series[1].points[0].y_value == pytest.approx(10)
    assert result.series[1].points[0].error == pytest.approx(5)


def test_category_and_explicit_log_axes_keep_existing_fit_contract(monkeypatch):
    target, panel, engine = scene()
    x, y = panel.group('x'), panel.group('y', 'left')
    x.manual_model_type, y.manual_model_type = 'category', 'log10'
    x.model_type = 'category'
    respond(monkeypatch, {x.group_id: reply_for(x, ('A', 'B', 'C')),
                          y.group_id: reply_for(y, ('10^0', '10¹', '1×10^2'))})
    result = module().recalibrate_axes(target, panel, engine, CONFIG, [x.group_id, y.group_id])
    assert result.group('x').model_type == 'category'
    assert [t.text for t in result.group('x').ticks] == ['A', 'B', 'C']
    assert result.group('y', 'left').model_type == 'log10'
    assert axis_model_of(result.group('y', 'left')).pixel_to_value(60) == pytest.approx(10)


def test_real_panel_only_recomputes_values_and_preserves_manual_overrides(monkeypatch):
    from app.workbench.project_store import load_project
    project = load_project(next((EVIDENCE / '原始工程').glob('2026-4*')))
    target, panel = project.targets[0], project.targets[0].panels[0]
    y = panel.group('y', 'left')
    labels = [(t.pixel, t.value, t.text) for t in y.ticks]
    # Fixed response uses existing reference coordinates, not a model accuracy assertion.
    response = dict(axis_id=y.group_id, role=y.role, side=y.side, complete=True, axis_type='linear',
                    ticks=[dict(text=str(v * 2), axis_pixel=p) for p, v, _ in labels])
    respond(monkeypatch, {y.group_id: response})
    image = np.full((1240, 1175, 3), 255, dtype=np.uint8)
    engine = SimpleNamespace(recalc=RecalcEngine(), get_analysis_image=lambda t: image)
    point = panel.series[0].points[0]
    point.extra['manual_y_value'], point.extra['manual_error_value'] = 123, 7
    before = deepcopy(panel.to_dict())
    result = module().recalibrate_axes(target, panel, engine, CONFIG, [y.group_id])
    assert panel.to_dict() == before
    assert result.series[0].points[0].y_value == 123
    assert result.series[0].points[0].error == 7
    for old, new in zip(panel.series, result.series):
        assert old.series_id == new.series_id
        for a, b in zip(old.points, new.points):
            assert (a.point_id, a.pixel_x, a.pixel_y, a.x_value, a.error_pixel_upper, a.error_pixel_lower) == (
                b.point_id, b.pixel_x, b.pixel_y, b.x_value, b.error_pixel_upper, b.error_pixel_lower)


def test_failure_or_ambiguous_axis_never_submits_partial_calibration(monkeypatch):
    target, panel, engine = scene()
    x, y = panel.group('x'), panel.group('y', 'left')
    responses = {x.group_id: reply_for(x), y.group_id: dict(reply_for(y), side='right')}
    respond(monkeypatch, responses)
    before = deepcopy(panel.to_dict())
    with pytest.raises(ValueError, match='归属'):
        module().recalibrate_axes(target, panel, engine, CONFIG, [x.group_id, y.group_id])
    assert panel.to_dict() == before
    responses[y.group_id] = TimeoutError('timeout')
    with pytest.raises(ValueError):
        module().recalibrate_axes(target, panel, engine, CONFIG, [y.group_id])
    assert panel.to_dict() == before


def test_panel_job_ui_undo_and_stale_result_guard(monkeypatch, tmp_path):
    from PySide6.QtWidgets import QApplication
    from app.gui.panel_jobs import PanelJobs, apply_panel_result
    from app.gui.pages.axis_page import AxisPage
    from app.workbench.engine import WorkbenchEngine
    from app.workbench.session_undo import SessionUndo
    from app.workbench.undo_job import PendingEdit
    from app.workbench.history import transaction
    app = QApplication.instance() or QApplication([])
    target, panel, dummy = scene()
    project = WorkbenchProject(targets=[target])
    context = dict(stage='axis', target_id=target.target_id, panel_id=panel.panel_id)
    undo = SessionUndo(project, lambda: dict(context), lambda: None)
    engine = WorkbenchEngine()
    engine._llm_config_provider = lambda: CONFIG
    target._analysis_image = dummy.get_analysis_image(target)
    x = panel.group('x')
    calls = respond(monkeypatch, {x.group_id: reply_for(x)})
    page = AxisPage(engine)
    page.load_panel(target, panel)
    seen = []
    page.model_calibration_requested.connect(lambda t, p, ids: seen.append(ids))
    page.btn_model_calibrate.click()
    assert seen == [[x.group_id]]
    # Defer only thread execution; exercise real job snapshots, dispatch and commit.
    queued = []
    import app.gui.panel_jobs as jobs_module
    monkeypatch.setattr(jobs_module.threading, 'Thread', lambda *, target, **k: SimpleNamespace(start=lambda: queued.append(target)))
    jobs = PanelJobs()
    results = []
    jobs.finished.connect(results.append)
    before = deepcopy(panel.to_dict())
    assert jobs.submit(project, target, panel, engine, 'model_calibrate', axis_ids=[x.group_id])
    assert not jobs.submit(project, target, panel, engine, 'model_calibrate', axis_ids=[x.group_id])
    queued.pop()()
    app.processEvents()
    result = results.pop()
    from app.gui.workbench_window import WorkbenchWindow
    visible_values = []
    points = SimpleNamespace(load_panel=lambda t, p: visible_values.append(p.series[0].points[0].x_value))
    win = SimpleNamespace(project=project, _active_target=target, _current_panel=lambda: panel,
        _retire_target_jobs=lambda t: None, _refresh_problems=lambda: None,
        axis_page=page, points_page=points,
        stack=SimpleNamespace(isHidden=lambda: False, currentWidget=lambda: points),
        statusBar=lambda: SimpleNamespace(showMessage=lambda *args: None))
    WorkbenchWindow._on_panel_job_finished(win, result)
    assert visible_values == [pytest.approx(10)]
    assert panel.series[0].points[0].x_value == pytest.approx(10)
    assert undo.undo()['panel_id'] == panel.panel_id
    assert panel.to_dict() == before
    assert jobs.submit(project, target, panel, engine, 'model_calibrate', axis_ids=[x.group_id])
    undo.undo()
    queued.pop()()
    app.processEvents()
    result = results.pop()
    with result['pending_edit'].completing() as live:
        assert not live
    assert not apply_panel_result(project, result)
    assert panel.to_dict() == before
    # Save/version change invalidates the same submitted snapshot even if pixels did not change.
    assert jobs.submit(project, target, panel, engine, 'model_calibrate', axis_ids=[x.group_id])
    target._save_revision = 1
    queued.pop()()
    app.processEvents()
    result = results.pop()
    with result['pending_edit'].completing():
        assert not apply_panel_result(project, result)
    assert panel.to_dict() == before
    page.close()


def test_numeric_axis_four_digit_labels_are_numbers_not_calendar_years(monkeypatch):
    target, panel, engine = scene()
    x = panel.group('x')
    x.manual_model_type = 'linear'
    panel.series[0].points[0].extra['error_x_pixels'] = [40, 80]
    respond(monkeypatch, {x.group_id: reply_for(x, ('2000', '2100', '2200'))})
    result = module().recalibrate_axes(target, panel, engine, CONFIG, [x.group_id])
    assert [t.value for t in result.group('x').ticks] == [2000, 2100, 2200]
    point = result.series[0].points[0]
    assert point.x_value == pytest.approx(2100)
    assert point.extra['error_x_left'] == pytest.approx(2050)
    assert point.extra['error_x_right'] == pytest.approx(2150)


def test_missing_automatic_error_endpoints_block_changed_scale_atomically(monkeypatch):
    target, panel, engine = scene()
    y = panel.group('y', 'left')
    point = panel.series[0].points[0]
    point.error_pixel_upper = point.error_pixel_lower = None
    point.error = point.error_upper = point.error_lower = 2
    before = deepcopy(panel.to_dict())
    respond(monkeypatch, {y.group_id: reply_for(y)})
    with pytest.raises(ValueError, match='误差.*端点'):
        module().recalibrate_axes(target, panel, engine, CONFIG, [y.group_id])
    assert panel.to_dict() == before
