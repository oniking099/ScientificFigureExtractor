"""Offline regression for the existing smart-calibration action.

The layout is the recorded engineering 51 reply. Later model replies are
protocol fixtures: the original request stopped before reading either axis.
Pixel expectations were read from the unmarked 300 dpi source image.
"""
from copy import deepcopy
import json
from pathlib import Path
import re
from shutil import copyfile
import socket
from time import monotonic

import pytest

from app.vlm import calibration_client
from app.vlm.calibration_context import SmartImageContext
from app.vlm.calibration_review import smart_projection
from app.vlm.model_calibration import run_smart_calibration
from app.workbench.engine import WorkbenchEngine
from app.workbench.project_store import load_project, materialize_project_source, save_project
from app.workbench.recalc import axis_model_of
from app.workbench.session_undo import SessionUndo
from app.workbench.smart_calibration import SmartCalibrationEdit, smart_state
from tests.test_workbench_recovery_20261121 import qt, window


ROOT = Path(__file__).resolve().parents[1]
INPUTS = ROOT / '测试产物/人工验收/20261203_02_智能定标逐轴采用/验收输入'
RECORDED = ROOT / '测试产物/人工验收/20261203_03_智能定标轴格式与原框核实/验收输入'
Y_PIXELS = [62, 117, 173, 229, 284, 340, 396, 451.5, 507]
VALUES = list(range(16, -1, -2))
CONFIG = dict(enabled=True, base_url='https://offline.invalid', api_key='offline', model='fixture')
LAYOUT = dict(
    grid=dict(rows=1, cols=1),
    panels=[dict(id='1', image_index=1, plot_box=[145, 103, 1000, 957], axes=['X', 'Y_left'])],
    references=[], shared=[], figure_annotations=[],
    legends=[dict(location='upper right, approx. normalized bbox [573,29,804,246]',
                  image_index=1, applies_to=['1'])],
    uncertain=[dict(receiver_panel='1', axis='X',
                    issue='X轴可见但类别刻度文字及轴标题未显示；第二张完整图左侧同一子图的X轴亦未见可读取的类别刻度文字或轴标题，无法确定其来源。')],
)


@pytest.fixture(autouse=True)
def isolate_transport(tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        raise AssertionError('offline regression must not connect')

    monkeypatch.setattr(socket.socket, 'connect', offline)
    monkeypatch.setattr(calibration_client, '_trace_root', tmp_path / 'trace')


@pytest.fixture
def case(tmp_path):
    engine = WorkbenchEngine()

    def open_case(step=28):
        files = [step] if isinstance(step, Path) else list(INPUTS.glob(f'工程51_第{step}步_*.sfeproj'))
        if not files:
            pytest.skip('需要工程 51 归档历史副本')
        project = load_project(files[0])
        target = project.targets[0]
        engine.document = engine.load_document(materialize_project_source(project, tmp_path))
        panel = target.panels[0]
        SessionUndo(project, dict, lambda: None)
        edit = SmartCalibrationEdit(project, target, panel.bbox_analysis, image_id='offline')
        return engine, edit

    yield open_case
    if engine.document:
        engine.document.close()


def responses(layout, reject_y=False):
    # T6 is the axis title. The remaining labels are ordered from top to bottom.
    texts = ['T1', 'T2', 'T3', 'T4', 'T5', 'T7', 'T8', 'T9', 'T10']
    ticks = [dict(position_id=f'P{i}', text_id=t, raw_text=str(v))
             for i, (t, v) in enumerate(zip(texts, VALUES), 1)]
    labels = dict(axis_type='numeric', scale='linear', increases_toward='top',
                  title='A', unit='μmol m⁻² s⁻¹', multiplier=1)
    stages = []

    def request(config, prompt, images, cancelled, record=None):
        stage = record['stage']
        stages.append(stage)
        if stage == 'layout':
            return deepcopy(layout)
        if stage == 'axis_read':
            assert all(t['position_id'] in prompt for t in ticks)
            return dict(labels, status='ok', ticks=ticks, anchors=['P1', 'P9'])
        if stage == 'visual_review':
            panel_id = layout['panels'][0]['id']
            assert f'布局编号为 {panel_id} 的子图' in prompt
            refs = [dict(marker_id=f'R{i}', text_id=t['text_id'], raw_text=t['raw_text'],
                         aligned=not reject_y, panel=panel_id, source_panel=panel_id)
                    for i, t in enumerate(ticks, 1)]
            return dict(labels, coverage='complete', visible_ticks=refs, references=refs)
        assert stage == 'text_review'
        evidence = json.loads(re.search(r'<evidence>(.*?)</evidence>', prompt, re.S)[1])
        assert [g['role'] for g in evidence['axes']] == ['y']
        fields = ('axis_ownership', 'sharing', 'axis_type', 'scale_once', 'unit_metric', 'evidence_limits')
        return dict(candidate_digest=evidence['candidate_digest'],
                    fields={key: dict(status='consistent', reason='offline protocol fixture') for key in fields})

    return request, stages


def generate(engine, edit, monkeypatch, layout=LAYOUT, reject_y=False):
    request, stages = responses(layout, reject_y)
    monkeypatch.setattr(calibration_client, 'request_json', request)
    for stage, data in run_smart_calibration(deepcopy(edit.target), engine, CONFIG, CONFIG,
                                             edit.scope, edit.image_id, edit.request_id,
                                             lambda: edit.closed, panel_id=edit.panel_id):
        if stage == 'layout':
            assert edit.install_units(data)
        else:
            assert stage == 'unit' and edit.publish_unit(data)
    assert stages == ['layout', 'axis_read', 'visual_review', 'text_review']


def test_calibrate_independent_axis(case, tmp_path, monkeypatch):
    engine, edit = case()
    panel = edit.panel
    before = deepcopy(panel.to_dict())
    original_x = deepcopy(panel.group('x').to_dict())
    generate(engine, edit, monkeypatch)
    assert panel.to_dict() == before
    edit.adopt()
    assert panel.group('x').to_dict() == original_x
    assert not any(s.points for s in panel.series)
    y = panel.group('y')
    assert set(panel.collection['calibration_state_v1']['axes']) == {y.group_id}
    assert [r['axis_id'] for r in smart_state(panel)['review']['visual']['passed_axes']] == [y.group_id]
    model = axis_model_of(y)
    assert [model.value_to_pixel(v) for v in VALUES] == pytest.approx(Y_PIXELS, abs=1)
    _, rows = smart_projection(panel, SmartImageContext(edit.target, engine))
    assert [r['value'] for r in rows] == VALUES
    after = deepcopy(panel.to_dict())
    edit.project._session_undo.undo()
    assert edit.target.panels[0].to_dict() == before
    edit.project._session_undo.redo()
    assert edit.target.panels[0].to_dict() == after
    path = tmp_path / 'partial.sfeproj'
    save_project(edit.project, path)
    assert load_project(path).targets[0].panels[0].to_dict() == after


@pytest.mark.parametrize(('name', 'filename'), [
    ('manual', '工程51_保留人工X.sfeproj'),
    ('cleared', '工程51_清空后.sfeproj'),
])
def test_recorded_layout_reaches_all_y_ticks(case, monkeypatch, name, filename, tmp_path):
    # Replay each failed layout exactly. The corrected crop needs fresh axis
    # readings, so only the layout comes from the user's actual model session.
    if not (RECORDED / filename).exists():
        pytest.skip('需要工程 51 两次实际失败的归档副本')
    layout = json.loads((RECORDED / f'{name}_layout.json').read_text('utf-8'))
    engine, edit = case(RECORDED / filename)
    before = deepcopy(edit.panel.to_dict())
    original_x = deepcopy(edit.panel.group('x').to_dict())
    generate(engine, edit, monkeypatch, layout)
    assert edit.panel.to_dict() == before
    edit.adopt()
    y = edit.panel.group('y')
    assert edit.panel.group('x').to_dict() == original_x
    assert not y.calibration_cleared
    assert len(edit.panel.axis_groups) == 2
    evidence = y.calibration_evidence
    assert evidence['candidate']['frame']['box_analysis'][3] == pytest.approx(507, abs=1)
    assert [r['pixel'] for r in evidence['observations']] == pytest.approx(Y_PIXELS, abs=1)
    assert [axis_model_of(y).value_to_pixel(v) for v in VALUES] == pytest.approx(Y_PIXELS, abs=1)
    after = deepcopy(edit.panel.to_dict())
    edit.project._session_undo.undo()
    assert edit.target.panels[0].to_dict() == before
    edit.project._session_undo.redo()
    path = tmp_path / 'reopened.sfeproj'
    save_project(edit.project, path)
    assert load_project(path).targets[0].panels[0].to_dict() == after


def test_invalid_axis_flags_are_not_truthy_strings():
    from types import SimpleNamespace
    import numpy as np
    from app.vlm.calibration_layout import _smart_layout_packet

    reply = deepcopy(LAYOUT)
    reply['panels'][0]['axes'] = dict(X=True, Y_left=True, Y_right='false')
    context = SimpleNamespace(images={'analysis': np.zeros((1, 1))})
    with pytest.raises(ValueError, match='轴角色'):
        _smart_layout_packet(reply, context, ['analysis'])


def test_recorded_invented_positions_are_rejected(case, monkeypatch):
    if not (RECORDED / 'cleared_axis_read.json').exists():
        pytest.skip('需要工程 51 清空后实际返回的读轴记录')
    layout = json.loads((RECORDED / 'cleared_layout.json').read_text('utf-8'))
    stale = json.loads((RECORDED / 'cleared_axis_read.json').read_text('utf-8'))
    engine, edit = case(RECORDED / '工程51_清空后.sfeproj')
    before = deepcopy(edit.panel.to_dict())

    def replay(config, prompt, images, cancelled, record=None):
        if record['stage'] == 'layout':
            return layout
        assert record['stage'] in ('axis_read', 'axis_rebuilt_read')
        return stale

    monkeypatch.setattr(calibration_client, 'request_json', replay)
    with pytest.raises(ValueError, match='未读清|未核验|未采用|未检出|无法|不对应'):
        list(run_smart_calibration(deepcopy(edit.target), engine, CONFIG, CONFIG,
                                   edit.scope, edit.image_id, edit.request_id, lambda: False,
                                   panel_id=edit.panel_id))
    assert edit.panel.to_dict() == before


def test_empty_x_stays_empty_and_cancel_is_clean(case, monkeypatch):
    engine, edit = case(19)
    before = deepcopy(edit.target.to_dict())
    generate(engine, edit, monkeypatch)
    assert not edit.candidate.group('x').ticks
    edit.cancel()
    assert edit.target.to_dict() == before


def test_global_layout_doubt_stops_before_adoption(case, monkeypatch):
    engine, edit = case()
    before = deepcopy(edit.target.to_dict())
    with pytest.raises(ValueError, match='结构|范围'):
        generate(engine, edit, monkeypatch, dict(LAYOUT, uncertain=[dict(issue='子图范围存疑')]))
    assert edit.candidate is None and edit.target.to_dict() == before


def test_rejected_remaining_axis_cannot_publish(case, monkeypatch):
    engine, edit = case()
    before = deepcopy(edit.target.to_dict())
    with pytest.raises(ValueError, match='位置有冲突'):
        generate(engine, edit, monkeypatch, reject_y=True)
    assert edit.candidate is None and edit.target.to_dict() == before


def test_partial_candidate_rejects_modified_retained_axis(case, monkeypatch):
    engine, edit = case()
    generate(engine, edit, monkeypatch, dict(LAYOUT, uncertain=[]))
    before = deepcopy(edit.target.to_dict())
    edit.candidate.group('x').label = 'unexpected replacement'
    with pytest.raises(ValueError):
        edit.adopt()
    assert edit.target.to_dict() == before


def test_changed_axis_cannot_move_manual_value(case, monkeypatch):
    from app.workbench.models import DataPoint, Series

    engine, previous = case()
    previous.cancel()
    panel = previous.panel
    y = panel.group('y')
    point = DataPoint(pixel_x=230, pixel_y=284, x_value=0, y_value=5,
                      error_pixel_upper=229, error=1, extra={'manual_y_value': 5})
    panel.series = [Series(axis_group_id=y.group_id, points=[point])]
    edit = SmartCalibrationEdit(previous.project, previous.target, panel.bbox_analysis, image_id='offline')
    generate(engine, edit, monkeypatch)
    before = deepcopy(panel.to_dict())
    with pytest.raises(ValueError, match='人工'):
        edit.adopt()
    assert panel.to_dict() == before


def test_existing_button_offline_partial_adoption(window, tmp_path, monkeypatch):
    """Exercise the shipped action and confirmation with a local transport fixture."""
    from PySide6.QtCore import QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMessageBox

    path = tmp_path / '51.sfeproj'
    copyfile(next(INPUTS.glob('工程51_第28步_*.sfeproj')), path)
    window.load_project_file(path)
    panel = window._current_panel()
    x_before = deepcopy(panel.group('x').to_dict())
    layout = deepcopy(LAYOUT)
    layout['uncertain'][0]['scope'] = 'axis_labels'
    request, stages = responses(layout)
    monkeypatch.setattr(calibration_client, 'request_json', request)
    window._ctx.config.set('llm', CONFIG)
    window._ctx.config.set('llm_verify', CONFIG)
    window.axis_page.refresh_model_calibration_status()
    messages = []
    original_exec = QMessageBox.exec

    def accept(box):
        messages.append((box.windowTitle(), box.text()))
        QTimer.singleShot(0, box.button(QMessageBox.Yes).click)
        return original_exec(box)

    monkeypatch.setattr(QMessageBox, 'exec', accept)
    assert window.axis_page.btn_model_calibrate.isEnabled()
    window.axis_page.btn_model_calibrate.click()
    deadline = monotonic() + 40
    while window._smart_calibration_jobs.jobs and monotonic() < deadline:
        QTest.qWait(20)
    assert len(messages) == 1, (stages, window._operation_status.terminal)
    assert messages[0][0] == '采用当前子图智能定标？'
    assert '拟更新左 Y 轴' in messages[0][1] and '保留 X 轴' in messages[0][1]
    assert stages == ['layout', 'axis_read', 'visual_review', 'text_review']
    assert panel.group('x').to_dict() == x_before
    assert [t.value for t in panel.group('y').ticks] == [16, 0]
    assert not any(s.points for s in panel.series)
