"""Ten offline checks for the explicit reset flow; never model-accuracy evidence."""
from copy import deepcopy
from pathlib import Path
import socket
import json
import re
import sys
import time
from types import SimpleNamespace

import pytest

from app.workbench.history import transaction
from app.workbench.models import AxisTick, Panel, ReviewState
from app.workbench.project_store import load_project
from app.workbench.session_undo import SessionUndo


ROOT = Path(__file__).resolve().parents[1]
INPUTS = ROOT / '测试产物/开发回归/20261107_手动智能定标/输入原件'


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    import multiprocessing.process
    import requests
    from app.vlm import calibration_client
    def denied(*args, **kwargs):
        raise AssertionError('This test must not access a remote service')
    monkeypatch.setattr(socket, 'create_connection', denied)
    monkeypatch.setattr(socket.socket, 'connect', denied)
    monkeypatch.setattr(requests.sessions.Session, 'request', denied)
    # Windows spawn starts a fresh interpreter: a parent socket patch alone
    # cannot isolate it. Client lifecycle tests supply a controlled process.
    monkeypatch.setattr(multiprocessing.process.BaseProcess, 'start', denied)
    monkeypatch.setattr(calibration_client, '_worker', denied)


@pytest.fixture
def real():
    project = load_project(INPUTS / '工程2_当前.sfeproj')
    target = project.targets[0]
    session = SessionUndo(project, lambda: {'target_id': target.target_id,
                         'panel_id': target.panels[0].panel_id}, lambda: None)
    return project, target, session


@pytest.fixture(scope='session')
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def begin(project, target):
    from app.workbench.smart_calibration import SmartCalibrationEdit
    return SmartCalibrationEdit(project, target, target.panels[0].isolation_bbox,
                                image_id='offline-real-document')


def test_smart_preflight_config(real, document, qapp, monkeypatch):
    # One scenario: a missing visual Key must not clear the user's real data.
    from app.gui.pages.axis_page import AxisPage
    from app.gui.smart_calibration import SmartCalibrationJobs
    from app.gui.workbench_window import WorkbenchWindow
    import app.gui.smart_calibration as jobs_module
    project, target, session = real
    before = deepcopy(target.to_dict())
    previous_step = session.top_step
    starts, retired = [], []
    monkeypatch.setattr(jobs_module.threading.Thread, 'start', lambda thread: starts.append(thread))
    jobs = SmartCalibrationJobs()
    page = AxisPage(document)
    page._target, page._panel = target, target.panels[0]
    config = dict(enabled=True, base_url='https://offline.invalid/v1', model='fixture-vision', api_key='')
    window = SimpleNamespace(project=project, _active_target=target, _engine=document,
        axis_page=page, _v4_llm_cfg=lambda: config, _ctx=SimpleNamespace(config={'llm_verify': {'enabled': False}}),
        _retire_target_jobs=lambda t: retired.append('target'),
        _panel_jobs=SimpleNamespace(invalidate=lambda *a: retired.append('panel')),
        _smart_calibration_jobs=jobs)
    page.smart_calibration_requested.connect(lambda t, scope: WorkbenchWindow._smart_calibration_requested(window, t, scope))
    try:
        page.btn_model_calibrate.click()
        assert 'Key' in page.model_calibration_status.text(), 'Missing Key was not rejected before starting the job'
        assert target.to_dict() == before
        assert session.top_step is previous_step
        assert not starts and not jobs.jobs
        assert not retired, 'Failed preflight retired the original workflow'
    finally:
        jobs.cancel(target)
        if session.top_step is not previous_step:
            session.undo()
        page.deleteLater()
        jobs.deleteLater()


def test_reset_scope(real, document, qapp):
    # Failure oracle: failing to remove any old point, or changing another target.
    project, target, session = real
    other = load_project(next(INPUTS.glob('2026-3 *.sfeproj'))).targets[0]
    project.targets.append(other)
    original_other = deepcopy(other.to_dict())
    image = document.get_analysis_image(target)
    height, width = image.shape[:2]
    # A stale subgroup ROI must not become the default whole-figure reset scope.
    target.panels[0].isolation_bbox = (10., 10., width/2., height/2.)
    original = deepcopy(target.to_dict())
    assert sum(len(s.points) for p in target.panels for s in p.series) == 100
    from app.gui.pages.axis_page import AxisPage
    from app.workbench.smart_calibration import SmartCalibrationEdit
    from PySide6.QtCore import QRectF
    page = AxisPage(document)
    page._target, page._panel = target, target.panels[0]
    requests = []
    scopes = []
    def requested(t, scope):
        scopes.append(tuple(scope))
        requests.append(SmartCalibrationEdit(project, t, scope, image_id='offline-real-document'))
    page.smart_calibration_requested.connect(requested)
    assert not requests and target.to_dict() == original
    page.btn_model_calibrate.click()
    assert len(requests) == 1
    assert scopes == [(0., 0., float(width), float(height))]
    edit = requests[0]
    assert not any(s.points for p in target.panels for s in p.series)
    assert all(not g.ticks and not g.model_params for p in target.panels for g in p.axis_groups)
    assert all(g.review_state == ReviewState.PENDING for p in target.panels for g in p.axis_groups)
    assert other.to_dict() == original_other
    assert target.caption == original['caption'] and target.figure_no == original['figure_no']
    assert session.top_step.action == 'calibration.smart'
    assert edit.valid()
    session.undo()
    assert target.to_dict() == original
    page._panel = target.panels[0]
    page._pending_crop_rect = QRectF(10., 20., 300., 400.)
    page.btn_model_calibrate.click()
    assert scopes[-1] == (10., 20., 310., 420.)
    assert len(requests) == 2 and requests[-1].valid()
    session.undo()
    assert target.to_dict() == original and other.to_dict() == original_other
    page.deleteLater()


def test_reset_pending(real):
    # Undo cancels the actual pending token, including otherwise valid late payloads.
    project, target, session = real
    before = deepcopy(target.to_dict())
    edit = begin(project, target)
    late = deepcopy(target.panels)
    session.undo()
    assert target.to_dict() == before
    assert not edit.valid()
    assert edit.install_units(late) is False
    assert target.to_dict() == before and not session.can_undo


def test_reset_completed_undo(real):
    # The reset and delayed publication are one action between real human actions.
    project, target, session = real
    original = deepcopy(target.to_dict())
    with transaction(project, 'axis.text.edit'):
        target.panels[0].group('x').ticks[0].text = '人工保留证据'
        target.panels[0].group('x').review_state = ReviewState.CONFIRMED
    before = deepcopy(target.to_dict())
    edit = begin(project, target)
    unit = deepcopy(target.panels[0])
    unit.panel_id = 'offline-new-unit'
    assert edit.install_units([unit])
    edit.finish()
    with transaction(project, 'axis.tick.add'):
        target.panels[0].group('y').ticks.append(AxisTick(text='0', pixel=600, value=0, source='manual'))
    session.undo()
    assert not target.panels[0].group('y').ticks
    session.undo()
    assert target.to_dict() == before
    session.undo()
    assert target.to_dict() == original and not session.can_undo


@pytest.fixture
def document(real, tmp_path):
    from app.io.document import Document
    from app.workbench.engine import WorkbenchEngine
    project, target, session = real
    path = tmp_path / 'source.pdf'
    path.write_bytes(project.source_document_bytes)
    engine = WorkbenchEngine()
    engine.document = Document(path)
    engine.get_analysis_image(target)
    yield engine
    engine.document.close()


def layout_fixture(target, engine):
    # A protocol fixture anchored to real PDF geometry, NOT a VLM success record.
    from app.vlm.calibration_layout import geometry_layout
    frames = geometry_layout(target, engine)['panels']
    assert len(frames) == 4
    units = []
    for label, frame in zip('abcd', frames):
        axes = [dict(role='x', side='bottom'), dict(role='y', side='left')]
        if label in 'ab':
            axes[0]['shared'] = dict(source_id='c' if label == 'a' else 'd',
                                     role='x', side='bottom', mode='categories')
        units.append(dict(id=label, label=label, image_id='analysis', bbox=frame['bbox'],
                          axes=axes, legend_ids=[]))
    return dict(kind='multi', units=units, references=[], legends=[], uncertainties=[])


def layout_transport(monkeypatch, response, calls):
    """Transport substitution only; exercise the actual scope/layout adapter."""
    from app.semantics.llm_resolver import LLMResolver
    def request(config, prompt, image_png, cancelled, record=None):
        assert not cancelled()
        calls.append(dict(prompt=prompt, images=image_png))
        if record is not None:
            record.update(model='offline-protocol-fixture', prompt_sha256='offline')
        return deepcopy(response)
    # Before B2 the old resolver returns the same protocol; it must fail parsing,
    # rather than accidentally make a network request in a RED reproduction.
    monkeypatch.setattr(LLMResolver, '_chat_json',
                        lambda self, prompt, **kw: request({}, prompt, kw['image_png'], lambda: False))
    client_path = ROOT / 'app/vlm/calibration_client.py'
    if client_path.exists():
        from app.vlm import calibration_client
        monkeypatch.setattr(calibration_client, 'request_json', request)
    else:
        monkeypatch.setitem(sys.modules, 'app.vlm.calibration_client', SimpleNamespace(request_json=request))


def test_whole_figure_units(real, document, qapp, monkeypatch):
    from app.vlm.calibration_layout import recognize_smart_layout
    from app.workbench.smart_calibration import SmartCalibrationEdit
    from app.gui.widgets.panel_selector import PanelSelector
    from PySide6.QtWidgets import QWidget, QVBoxLayout
    from PIL import Image
    from io import BytesIO
    project, target, session = real
    packet = layout_fixture(target, document)
    height, width = document.get_analysis_image(target).shape[:2]
    response = dict(grid=dict(rows=2, cols=2), panels=[dict(id=row['id'],
        plot_box=[row['bbox'][i] / (width if i % 2 == 0 else height) * 1000 for i in range(4)],
        axes=['X', 'Y_left']) for row in packet['units']],
        shared=[dict(receiver_panel=a, receiver_axis='X', source_panel=c, source_axis='X',
                     elements=['categories', 'title'], basis='offline real-document protocol')
                for a, c in [('a','c'), ('b','d')]], legends=[], uncertain=[])
    calls = []
    layout_transport(monkeypatch, response, calls)
    edit = SmartCalibrationEdit(project, target, (0., 0., float(width), float(height)), image_id='offline')
    units = recognize_smart_layout(target, document, {'model':'deepseek-flash'}, edit.scope, lambda: False)
    assert len(calls)==1 and len(calls[0]['images'])==1
    assert Image.open(BytesIO(calls[0]['images'][0])).size == (width, height)
    assert 'panels' in calls[0]['prompt'] and '<context>' not in calls[0]['prompt']
    assert edit.install_units(units)
    assert [p.label for p in target.panels] == list('abcd')
    assert not any(s.points for p in target.panels for s in p.series)
    owners = [QWidget(), QWidget()]
    selectors = [PanelSelector(QVBoxLayout(w)) for w in owners]
    for selector in selectors:
        selector.load(target, target.panels[0])
    assert [selectors[0].itemData(i) for i in range(4)] == [selectors[1].itemData(i) for i in range(4)]
    assert len({p.panel_id for p in target.panels}) == 4
    assert target.panels[0].collection['smart_layout']['unit']['axes'][0]['shared']['source_id'] == 'c'
    for owner in owners:
        owner.deleteLater()


def test_single_unit_context(real, document, monkeypatch):
    from app.vlm.calibration_layout import recognize_smart_layout
    from PIL import Image
    from io import BytesIO
    project, target, session = real
    evidence = ROOT / '测试产物/问题分析/20261109_OCR_VLM第三轮实施/B2_P1单图共享实测/工程2_a/parsed.json'
    response = json.loads(evidence.read_text(encoding='utf-8'))
    calls = []
    layout_transport(monkeypatch, response, calls)
    scope = (0., 0., 1000., 635.)
    units = recognize_smart_layout(target, document, {'model':'deepseek-flash'}, scope, lambda: False)
    assert len(calls)==1 and len(calls[0]['images'])==2
    assert [Image.open(BytesIO(png)).size for png in calls[0]['images']] == [(1000,635),(1967,1328)]
    assert len(units) == 1 and units[0].label == 'a'
    assert units[0].collection['smart_layout']['references'][0]['id'] == 'c'
    assert units[0].bbox_analysis == pytest.approx((193.,36.83,960.,599.44))
    assert units[0].isolation_bbox == units[0].bbox_analysis
    assert units[0].collection['reading_bbox'][0] < units[0].bbox_analysis[0]
    assert units[0].collection['smart_layout']['unit']['axes'][0]['shared']['source_id'] == 'c'
    assert 'shared' not in units[0].collection['smart_layout']['unit']['axes'][1]
    assert all(not g.ticks for g in units[0].axis_groups)


def control_fixture(target, engine):
    from app.vlm.calibration_context import CalibrationContext, SmartImageContext
    from app.vlm.calibration_layout import smart_units_from_response
    context = SmartImageContext(target, engine)
    panel = smart_units_from_response(layout_fixture(target, engine), context,
                                     target.panels[0].isolation_bbox, target.panels)[0]
    context.add_detail(panel.collection['reading_bbox'])
    axes, checks = [], {}
    for group in panel.axis_groups:
        measured = CalibrationContext(target, panel, group, engine)
        rows = [c for c in measured.candidates if (c['source_id'] != 'local') == (group.role == 'x')]
        if group.role == 'x':
            source = rows[0]['source_id']
            rows = sorted([r for r in rows if r['source_id'] == source], key=lambda r:r['pixel'])
            labels = ['PC546', 'RP', 'PC107', 'FC', 'PO']
        else:
            rows = sorted(rows, key=lambda r:r['pixel'])
            labels = ['25', '20', '15', '10', '5', '0']
        assert len(rows) == len(labels)
        controls = [dict(image_id='analysis', position=r['tick_position'], text=text,
                         text_image_id='analysis', label_bbox=r['label_bbox']) for r, text in zip(rows, labels)]
        checks[group.group_id] = controls[2:3] if group.role == 'y' else []
        axes.append(dict(axis_id=group.group_id, role=group.role, side=group.side,
                         axis_type='category' if group.role == 'x' else 'linear',
                         controls=controls if group.role == 'x' else [controls[0], controls[-1]],
                         categories_complete=group.role == 'x',
                         shared_source_id='c' if group.role == 'x' else '', scale=None,
                         additional_ticks_visible=group.role == 'y',
                         unit=dict(status='no_unit', text='', metric_text='') if group.role == 'x' else
                         dict(status='visible', text='μmol m-2 s-1', metric_text='Asat',
                              image_id='analysis', bbox=[60, 150, 125, 490])))
    return panel, context, dict(unit_id=panel.panel_id, axes=axes, uncertainties=[]), checks


def visual_fixture(candidate, primary, checks):
    from app.workbench.smart_calibration import calibration_digest
    return dict(candidate_digest=calibration_digest(candidate), axes=[
        dict(deepcopy(a), verdict='pass', issues=[], check_ticks=checks[a['axis_id']], only_two_visible=False)
        for a in primary['axes']])


def candidate_protocol_fixture(target, engine):
    """Production candidates with fixed answers; no model-accuracy claim."""
    panel, context, axes = production_candidates(target, engine)
    for row in axes:
        row['observation'] = fixed_reading(row['candidates'])
    return panel, context, dict(unit_id=panel.panel_id,candidate_axes=axes,uncertainties=[])


def complete_visual_inventory(observation, panel):
    observation['coverage'] = 'complete'
    observation['visible_ticks'] = [
        dict(marker_id=item['marker_id'], text_id=item['text_id'], raw_text=item['raw_text'],
             panel=panel, source_panel=observation.get('source_panel') or panel)
        for item in observation['references']]


def candidate_visual_fixture(candidate, primary):
    from app.workbench.smart_calibration import calibration_digest
    axes = []
    for row in primary['candidate_axes']:
        reading = row['observation']
        observation = {key:deepcopy(value) for key,value in reading.items()
                       if key not in ('ticks','anchors','rejected_text_ids','needs_detail','status')}
        observation['references'] = [dict(marker_id=('DST:' if reading.get('source_panel') else '')+f'R{i}',
            aligned=True,text_id=t['text_id'],raw_text=t['raw_text'],reason='Offline protocol fixture')
            for i,t in enumerate(reading['ticks'],1)]
        observation['evidence_limit'] = ''
        complete_visual_inventory(observation, candidate.label)
        axes.append(dict(axis_id=row['axis_id'],observation=observation))
    return dict(candidate_digest=calibration_digest(candidate),candidate_axes=axes)


def production_candidates(target, engine):
    from app.vlm.calibration_context import SmartImageContext
    from app.vlm.calibration_layout import _smart_layout_packet, smart_units_from_response
    from app.vlm.calibration_candidates import build_axis_candidates
    context = SmartImageContext(target, engine)
    scope = (0., 0., 1000., 635.)
    selection = context.add_crop('analysis', scope, 'selection')
    response = json.loads((ROOT / '测试产物/问题分析/20261109_OCR_VLM第三轮实施/B2_P1单图共享实测/工程2_a/parsed.json').read_text(encoding='utf-8'))
    packet = _smart_layout_packet(response, context, [selection, 'analysis'])
    panel = smart_units_from_response(packet, context, scope, target.panels)[0]
    axes = [dict(axis_id=group.group_id, role=group.role, side=group.side,
                 candidates=build_axis_candidates(panel, group, context)) for group in panel.axis_groups]
    return panel, context, axes


def archive_candidates(axes, context, name, tmp_path):
    import os
    from app.vlm.calibration_candidates import _plain, _png
    destination = Path(os.environ.get('ACP_SMART_EVIDENCE', str(tmp_path))) / name
    destination.mkdir(parents=True, exist_ok=False)
    (destination / 'candidates.json').write_text(json.dumps(_plain(axes), ensure_ascii=False, indent=2), encoding='utf-8')
    (destination / 'transforms.json').write_text(json.dumps(context.manifest(), ensure_ascii=False, indent=2), encoding='utf-8')
    for row in axes:
        candidate = row['candidates']
        (destination / (row['role'] + '_raw.png')).write_bytes(_png(candidate['_raw']))
        if candidate.get('source_axis'):
            (destination / (row['role'] + '_source.png')).write_bytes(_png(candidate['source_axis']['_raw']))


def fixed_reading(candidate):
    # Independent labels/ink centres from the original PDF and the retained
    # 20261109 candidate evidence. These ONLY validate/select production IDs.
    from app.vlm.calibration_candidates import canonical
    along = 0 if candidate['role'] == 'x' else 1
    pixels = [269.5,423.5,577.5,731.5,885.5] if along == 0 else [82.35835,189.22493,296.65914,403.52540,510.67453,617.54327]
    labels = ['PC 546','RP','PC 107','FC','PO'] if along == 0 else ['25','20','15','10','5','0']
    ticks = []
    for pixel,label in zip(pixels,labels):
        position = min(candidate['positions'], key=lambda row: abs(row['pixel_analysis']-pixel))
        # No model fit or candidate-declared tolerance can enlarge this bound.
        assert abs(position['pixel_analysis']-pixel) <= 2.25
        texts = [t for t in candidate['texts'] if along == 0 or (t['box_analysis'][0]+t['box_analysis'][2])/2 < candidate['axis_line_analysis'][0][0]]
        text = min(texts, key=lambda t: abs((t['box_analysis'][along]+t['box_analysis'][along+2])/2-pixel))
        assert abs((text['box_analysis'][along]+text['box_analysis'][along+2])/2-pixel) < 20
        ticks.append(dict(text_id=text['id'],position_id=position['id'],raw_text=label))
    assert len({t['text_id'] for t in ticks}) == len(labels)
    reading = dict(status='ok',axis_type='category' if along == 0 else 'numeric',
                   scale='category' if along == 0 else 'linear',title='Species' if along == 0 else 'Asat',
                   unit='' if along == 0 else 'μmol m-2 s-1',multiplier=1,
                   increases_toward='' if along == 0 else 'top',ticks=ticks,
                   anchors=[] if along == 0 else [ticks[0]['position_id'],ticks[-1]['position_id']],
                   categories_complete=along == 0,rejected_text_ids=[],rejected_position_ids=[],needs_detail=[])
    if along == 0:
        reading.update(source_panel='c',receiver_panel='a',shared_elements=['categories','title'])
    return reading


def test_control_mapping(real, document, tmp_path):
    from app.vlm.model_calibration import fit_smart_unit
    from app.vlm.calibration_review import check_smart_visual
    from app.workbench.recalc import axis_model_of
    project,target,session = real
    panel,context,axes = production_candidates(target, document)
    archive_candidates(axes, context, 'production_before_binding', tmp_path)
    before = deepcopy(panel.to_dict())
    for row in axes:
        row['observation'] = fixed_reading(row['candidates'])
    x = next(row for row in axes if row['role'] == 'x')
    assert x['candidates']['shared_source_id'] == 'c'
    assert all(t['text_id'].startswith('SRC:') and t['position_id'].startswith('DST:') for t in x['observation']['ticks'])
    assert x['candidates']['positions'][0]['position_analysis'][1] != x['candidates']['source_axis']['positions'][0]['position_analysis'][1]
    y = next(row for row in axes if row['role'] == 'y')
    assert not y['candidates']['shared_source_id']
    assert y['candidates']['positions'][0]['pixel_analysis'] > y['candidates']['frame']['box_analysis'][1] + 30
    # Independently inspect the native zero-tick ink, including below the frame.
    # This fixed original-image window is never supplied to the production code.
    ink = [yy for yy in range(610,625) if context.images['analysis'][yy,188].max() < 130]
    assert ink and ink == list(range(min(ink),max(ink)+1))
    assert y['candidates']['positions'][-1]['pixel_analysis'] == (min(ink)+max(ink))/2, 'The frame edge clipped the real zero-tick stroke'
    # Shape returned by the actual c-axis request: identities, never new values.
    selected = set(y['observation']['anchors'])
    y['observation']['anchors'] = [dict(text_id=t['text_id'],position_id=t['position_id'])
                                  for t in y['observation']['ticks'] if t['position_id'] in selected]
    y['observation']['title'] = 'Asat (μmol m-2 s-1)'
    # The one synthetic boundary case is explicitly false; none of the real
    # positions or OCR records above are supplied by the fixture.
    extra = dict(x['candidates']['positions'][0], id='DST:P_false', pixel_analysis=200., position_analysis=[200.,617.])
    x['candidates']['positions'].append(extra)
    x['observation']['rejected_position_ids'] = ['DST:P_false']
    x['observation']['position_rejections'] = [dict(position_id='DST:P_false',reason='Injected false position; original image has no category tick here')]
    primary = dict(unit_id=panel.panel_id,candidate_axes=axes,uncertainties=[])
    candidate = fit_smart_unit(panel, primary, context, document)
    assert panel.to_dict() == before
    assert len(candidate.group('x').ticks) == 5 and len(candidate.group('y').ticks) == 2
    assert set(candidate.group('y').calibration_evidence['anchors']) == selected
    assert candidate.group('y').unit == 'μmol m-2 s-1' and candidate.group('y').label == 'Asat'
    assert [tick.text for tick in candidate.group('x').ticks] == ['PC 546','RP','PC 107','FC','PO']
    # Retained real ticks that were not fit must agree through the original model.
    model = axis_model_of(candidate.group('y'))
    for pixel,value in zip([189.22493,296.65914,403.52540,510.67453],[20.,15.,10.,5.]):
        assert abs(float(model.value_to_pixel(value))-pixel) <= 2.25
    assert check_smart_visual(candidate, candidate_visual_fixture(candidate, primary), context)['status'] == 'passed'
    from app.vlm.calibration_candidates import reference_details,project_bound_axis
    from PIL import Image
    from io import BytesIO
    import os
    output=Path(os.environ.get('ACP_SMART_EVIDENCE',str(tmp_path)))
    from app.vlm.calibration_client import request_trace
    y_refs = project_bound_axis(candidate.group('y'))
    with request_trace('printed-ticks', directory=output) as trace:
        png=reference_details(y['candidates'], y_refs)
    (output/'reference_sheet.png').write_bytes(png)
    sheet=Image.open(BytesIO(png))
    assert sheet.height<=6*sheet.width
    layout, = trace.glob('reference_detail_layout-*.json')
    views = json.loads(layout.read_text(encoding='utf-8'))['panels']
    texts = {t['id']:t for t in y['candidates']['texts']}
    for ref, view in zip(y_refs, views, strict=True):
        assert view['reference_id'] == ref['id']
        l,t,r,b = view['bounds_image']
        box = texts[ref['text_id']]['box_image']
        assert l <= box[0] and t <= box[1] and r >= box[2] and b >= box[3], (
            'Reference window clips printed tick',ref['raw_text'],box,view['bounds_image'])
        x0,y0 = view['panel_origin']
        expected = y['candidates']['_full'].crop((l,t,r,b)).resize(((r-l)*4,(b-t)*4),Image.Resampling.NEAREST)
        actual = sheet.crop((x0,y0+34,x0+expected.width,y0+34+expected.height))
        assert actual.tobytes() == expected.tobytes()
    # The immediately adjacent panel has its own 0.025. Its full printed
    # label must be visible alongside the actual zero rather than a clipped 5.
    adjacent = next(w for w in texts.values() if w['ocr_draft']=='0.025')
    edge_view = views[-1]['bounds_image']
    assert edge_view[0] <= adjacent['box_image'][0] and edge_view[3] >= adjacent['box_image'][3]
    # Independently compare displayed X ink centres with displayed references.
    import numpy as np
    png=reference_details(x['candidates'],project_bound_axis(candidate.group('x')))
    (output/'x_reference_sheet.png').write_bytes(png)
    rendered=np.asarray(Image.open(BytesIO(png)).convert('RGB'))
    original_width=(rendered.shape[1]-20)//2
    original_window=rendered[:,:original_width]
    reference_window=rendered[:,original_width+20:]
    spine_rows=np.flatnonzero((original_window.max(axis=2)<130).mean(axis=1)>.9)
    spines=np.split(spine_rows,np.flatnonzero(np.diff(spine_rows)>1)+1)
    assert len(spines)==5
    display_errors=[]
    for spine in spines:
        yy=int(spine[-1])+2
        ink=np.flatnonzero(original_window[yy].max(axis=1)<130)
        line=np.flatnonzero(np.all(reference_window[yy]==[173,0,96],axis=1))
        assert len(ink) and len(line)
        display_errors.append(abs((float(ink[0])+float(ink[-1]))/2-(float(line[0])+float(line[-1]))/2))
    (output/'x_render_alignment.json').write_text(json.dumps(dict(display_errors=display_errors,display_scale=4)),encoding='utf-8')
    assert max(display_errors)<=.25, 'Displayed reference centre lost a half display pixel'
    response=candidate_visual_fixture(candidate,primary)
    x_review=next(r['observation'] for r in response['candidate_axes'] if r['axis_id']==candidate.group('x').group_id)
    complete_id = x_review['references'][0]['text_id']
    x_review['references'][0]['text_id'] = 'SRC:T'
    with pytest.raises(ValueError) as unbound:
        check_smart_visual(candidate,response,context)
    assert unbound.value.kind == 'text_binding' and '编号' in str(unbound.value)
    x_review['references'][0]['text_id'] = complete_id
    x_review.update(source_panel='C',receiver_panel='A')
    assert check_smart_visual(candidate,response,context)['status']=='passed'
    # Case aliases are safe only when the actual graph catalog is unambiguous.
    candidate.collection['smart_layout']['references'].append(dict(id='C'))
    from app.workbench.smart_calibration import calibration_digest
    response['candidate_digest']=calibration_digest(candidate)
    with pytest.raises(ValueError,match='共享来源'):
        check_smart_visual(candidate,response,context)


def test_smart_geometry_detail(real, document, tmp_path, monkeypatch):
    from app.vlm import calibration_client
    from app.vlm.calibration_candidates import build_axis_candidates, locate_axis
    from app.vlm.calibration_context import SmartImageContext
    from app.vlm.calibration_layout import _smart_layout_packet, smart_units_from_response
    project,target,session = real
    evidence = ROOT/'测试产物/问题分析/20261109_OCR_VLM优化接续_R2'
    layout_call = json.loads((evidence/'R5_工程2整图_生产链_第1次/调用记录.json').read_text(encoding='utf-8'))[0]
    context = SmartImageContext(target, document)
    h,w = context.images['analysis'].shape[:2]
    packet = _smart_layout_packet(layout_call['record']['answer'], context, ['analysis'])
    units = smart_units_from_response(packet, context, (0.,0.,float(w),float(h)), target.panels)
    panel = next(p for p in units if p.label == 'd')
    candidate = build_axis_candidates(panel, panel.group('y'), context)
    assert any(t.get('source')=='local_visible_ink' and t['ocr_draft']=='0'
               and t['box_analysis'][1]>1200 for t in candidate['texts']), 'Initial OCR missed the visible zero region'
    row = dict(role='y', candidates=candidate)
    expected = [(p['pixel_analysis'],p['position_analysis']) for p in candidate['positions']]
    assert len(expected) == 5
    version = candidate.get('version', 0)
    events = json.loads((evidence/'R5_工程2整图_生产链_第2次/调用记录.json').read_text(encoding='utf-8'))
    wrong = next(e['record']['answer'] for e in events if e['record'].get('panel')=='d'
                 and e['record'].get('stage')=='axis_read' and e['record'].get('axis')=='左Y轴')
    calls = []
    def request(config, prompt, images, cancelled, record=None):
        calls.append(prompt)
        if len(calls) == 1:
            return deepcopy(wrong)
        assert len(calls) == 2
        reading = deepcopy(wrong)
        ticks = []
        for position, value in zip(candidate['positions'], [400,300,200,100,0]):
            texts = [t for t in candidate['texts']
                     if (t['box_analysis'][0]+t['box_analysis'][2])/2 < candidate['axis_line_analysis'][0][0]]
            text = min(texts, key=lambda t: abs((t['box_analysis'][1]+t['box_analysis'][3])/2-position['pixel_analysis']))
            assert abs((text['box_analysis'][1]+text['box_analysis'][3])/2-position['pixel_analysis']) < 20
            if value:
                assert re.search(r'\d+', text['ocr_draft'])[0] == str(value)
            else:
                assert text['source'] == 'local_visible_ink'
                assert 1050 < text['box_analysis'][0] < text['box_analysis'][2] < 1120
                assert text['box_analysis'][1] > 1200
            ticks.append(dict(text_id=text['id'], position_id=position['id'], raw_text=str(value)))
        reading.update(ticks=ticks, anchors=[ticks[0]['position_id'],ticks[-1]['position_id']], rejected_text_ids=[])
        return reading
    monkeypatch.setattr(calibration_client, 'request_json', request)
    archive_candidates([row], context, 'detail_before', tmp_path)
    try:
        reading = locate_axis(candidate, panel.group('y'), {'model':'fixture'}, lambda: False)
    finally:
        archive_candidates([row], context, 'detail_after', tmp_path)
    assert len(calls) == 2, 'A real cross-panel text binding did not trigger bounded supplementation'
    assert candidate['positions'], 'Detail OCR did not rebuild missing geometry positions'
    assert not candidate['frame'].get('geometry_pending')
    assert candidate['version'] > version
    assert [(p['pixel_analysis'],p['position_analysis']) for p in candidate['positions']] == expected
    assert candidate['supplement_history'][-1]['transform']['scale'] == 2
    assert candidate['_owner_panel'] is panel
    assert candidate['geometry_image_id'] == 'analysis'
    zero = next(t for t in reading['ticks'] if t['raw_text']=='0')
    box = next(t['box_analysis'] for t in candidate['texts'] if t['id']==zero['text_id'])
    assert box[1] > 1200  # The actual d zero, not the c significance text at y≈975.



def test_shared_y_source_revision(tmp_path, monkeypatch):
    from app.io.document import Document
    from app.workbench.engine import WorkbenchEngine
    from app.vlm.calibration_context import SmartImageContext
    from app.vlm.calibration_layout import _smart_layout_packet, smart_units_from_response
    from app.vlm import calibration_client
    from app.vlm.calibration_candidates import build_axis_candidates, locate_axis
    project=load_project(next((ROOT/'测试产物/问题分析/20261108_工程1_2_5简化定标Prompt实测/输入/工程5').glob('*.sfeproj')))
    target=project.targets[0]
    original=deepcopy(target.to_dict())
    source=tmp_path/'source5.pdf'; source.write_bytes(project.source_document_bytes)
    engine=WorkbenchEngine(); engine.document=Document(source)
    try:
        context=SmartImageContext(target,engine)
        response=json.loads((ROOT/'测试产物/问题分析/20261109_OCR_VLM第三轮实施/A2_P1超时修复/工程5/parsed.json').read_text(encoding='utf-8'))
        relation=next(r for r in response['shared'] if r['receiver_panel']=='(D)' and r['receiver_axis']=='Y_left')
        relation['source_panel']='(A)'  # Deliberately incorrect P1 relationship.
        packet=_smart_layout_packet(response,context,['analysis'])
        h,w=context.images['analysis'].shape[:2]
        units=smart_units_from_response(packet,context,(0.,0.,float(w),float(h)),target.panels)
        by_label={p.label:p for p in units}
        assert len(units)==6
        assert by_label['A'].point_table==target.panels[0].point_table
        assert not by_label['E'].point_table and not by_label['F'].point_table
        panel=by_label['D']
        candidate=build_axis_candidates(panel,panel.group('y'),context)
        before=candidate.get('version',0)
        calls=[]
        def request(config,prompt,image_png,cancelled,record=None):
            calls.append(prompt)
            assert len(image_png)==5
            if len(calls)==1:
                return dict(status='revise_source',source_panel='C',source_axis='Y_left',receiver_panel='D',
                            shared_elements=['tick_labels','scale','title','unit'],sharing_basis='Offline fixture: same row C provides Y labels; A is a different row')
            assert candidate['shared_source_id']=='C'
            return dict(status='ok',source_panel='C',source_axis='Y_left',receiver_panel='D',needs_detail=[])
        monkeypatch.setattr(calibration_client,'request_json',request)
        reading=locate_axis(candidate,panel.group('y'),{'model':'fixture'},lambda:False)
        archive_candidates([dict(role='y',candidates=candidate)],context,'shared_y_rebuilt',tmp_path)
        assert len(calls)==2 and reading['source_panel']=='C'
        assert candidate['version']>before and candidate['positions']
        assert '同行' in calls[0] and '同列坐标框架与X尺度' not in calls[0]
        assert candidate['positions'][0]['position_analysis'][0] != candidate['source_axis']['positions'][0]['position_analysis'][0]
        assert target.to_dict()==original  # Never writes the live project.
        assert panel.collection['smart_layout']['unit']['axes'][1]['shared']['source_id']=='C'
        # Independent original-ink probe: D has inward ticks even though the
        # shared C labels are outside the left frame. Source-frame translation
        # is not a substitute for these visible local positions.
        import numpy as np
        ink = np.flatnonzero(context.images['analysis'][640:1250,1066].max(axis=1)<130)+640
        bands = np.split(ink,np.flatnonzero(np.diff(ink)>1)+1)
        native = [(float(band[0])+float(band[-1]))/2 for band in bands if len(band)]
        assert len(native)==5
        assert [p['pixel_analysis'] for p in candidate['positions'][:4]]==native[:4]
        assert all(p['source']=='axis_connected_original_ink' for p in candidate['positions'][1:4])
        # Show true native centres without first rounding them to a native
        # raster row. Measure rendered ink and overlay, not renderer math.
        import os
        from io import BytesIO
        from PIL import Image
        from app.vlm.calibration_candidates import reference_details
        refs=[dict(id=f'DST:R{i}',position_id=p['id'],position_analysis=p['position_analysis'])
              for i,p in enumerate(candidate['positions'][:4],1)]
        png=reference_details(candidate,refs)
        output=Path(os.environ.get('ACP_SMART_EVIDENCE',str(tmp_path)))
        (output/'projection_native_centres.png').write_bytes(png)
        sheet=np.asarray(Image.open(BytesIO(png)).convert('RGB'))
        lines=np.flatnonzero(np.all(sheet[:,-1]==[173,0,96],axis=1))
        painted=np.split(lines,np.flatnonzero(np.diff(lines)>1)+1)
        assert len(painted)==4
        original_column=round(.75*((sheet.shape[1]-20)//2))
        errors=[]
        for band in painted:
            colour_center=(float(band[0])+float(band[-1]))/2
            lo,hi=int(colour_center)-10,int(colour_center)+11
            dark=np.flatnonzero(sheet[lo:hi,original_column].max(axis=1)<130)+lo
            assert len(dark)
            ink_center=(float(dark[0])+float(dark[-1]))/2
            errors.append(abs(colour_center-ink_center))
        (output/'render_alignment.json').write_text(json.dumps(dict(display_errors=errors,
            native_pixel_limit=.0625,display_scale=4)),encoding='utf-8')
        assert max(errors)<=.25, 'Projection display displaced the independently measured native centre'
        # The same D has no local X ticks: disclose how its proposals were made,
        # without declaring the program's geometry to be visual truth.
        x_candidate=build_axis_candidates(panel,panel.group('x'),context)
        assert x_candidate.get('registration')
        def registered_request(config,prompt,image_png,cancelled,record=None):
            assert len(image_png)==5
            assert '程序提出连续框架配准候选' in prompt
            assert '不是正确性结论' in prompt and '不能当作原图短刻线' in prompt
            assert '同列水平坐标' in prompt and 'evidence_limit' in prompt
            return dict(status='ok',source_panel='F',receiver_panel='D',needs_detail=[])
        monkeypatch.setattr(calibration_client,'request_json',registered_request)
        locate_axis(x_candidate,panel.group('x'),{'model':'fixture'},lambda:False)
        from app.vlm.calibration_candidates import registration_projection
        x_refs=[dict(id=f'DST:R{i}',position_id=p['id'],position_analysis=p['position_analysis'])
                for i,p in enumerate(x_candidate['positions'],1)]
        png,view=registration_projection(x_candidate,x_refs)
        (output/'registration_projection.png').write_bytes(png)
        (output/'registration_projection_transform.json').write_text(json.dumps(view),encoding='utf-8')
        sheet=np.asarray(Image.open(BytesIO(png)).convert('RGB'))
        native_ink=np.flatnonzero(context.images['analysis'][1800,1100:1850].max(axis=1)<130)+1100
        native_bands=np.split(native_ink,np.flatnonzero(np.diff(native_ink)>1)+1)
        native_centres=[(float(b[0])+float(b[-1]))/2 for b in native_bands if len(b)]
        assert len(native_centres)==4
        for native_y in (1229,1800):
            row=round((native_y-view['bounds_image'][1])*view['display_scale']+.5)
            columns=np.flatnonzero(np.all(sheet[row]==[173,0,96],axis=1))
            bands=np.split(columns,np.flatnonzero(np.diff(columns)>1)+1)
            centres=[(float(b[0])+float(b[-1]))/2 for b in bands if len(b)]
            assert len(centres)==4
            expected=[(x-view['bounds_image'][0])*view['display_scale']+.5 for x in native_centres]
            assert max(abs(a-b) for a,b in zip(centres,expected))<=1
    finally:
        engine.document.close()


def test_multiplier_evidence(real, document, tmp_path):
    from PIL import Image, ImageDraw
    import numpy as np
    from app.workbench.models import CropTransform
    from app.vlm.model_calibration import fit_smart_unit
    from app.vlm.calibration_review import check_smart_visual
    project,target,session=real
    panel,context,primary=candidate_protocol_fixture(target,document)
    row=next(row for row in primary['candidate_axes'] if row['role']=='y')
    candidate=row['candidates']
    h,w=context.images['analysis'].shape[:2]
    image=Image.new('RGB',(w,h),'white')
    ImageDraw.Draw(image).text((141,41),'x10',fill='black')
    image.save(tmp_path/'synthetic_multiplier_protocol_only.png')
    context.images['multiplier_protocol']=np.asarray(image)
    context.transforms['multiplier_protocol']=CropTransform(target.page_no,target.bbox_pt,target.analysis_dpi)
    candidate.update(image_id='multiplier_protocol',_context=context)
    candidate['texts'].append(dict(id='M1',box_image=[140,40,181,60],box_analysis=[140,40,181,60],ocr_draft='xtO'))
    # A reread cannot claim new multiplier ink while retaining multiplier=1.
    unscaled=fit_smart_unit(panel,primary,context,document)
    contradictory=candidate_visual_fixture(unscaled,primary)
    contradictory['candidate_axes'][1]['observation']['multiplier_evidence']=dict(text_id='M1',raw_text='×10')
    before=deepcopy(unscaled.to_dict())
    import os
    if os.environ.get('ACP_SMART_EVIDENCE'):
        output=Path(os.environ['ACP_SMART_EVIDENCE'])
        output.mkdir(parents=True,exist_ok=True)
        (output/'unbound_multiplier_response.json').write_text(json.dumps(contradictory,ensure_ascii=False,indent=2),encoding='utf-8')
        (output/'candidate_before.json').write_text(json.dumps(before,ensure_ascii=False,indent=2),encoding='utf-8')
    with pytest.raises(ValueError,match='倍率'):
        check_smart_visual(unscaled,contradictory,context)
    assert unscaled.to_dict()==before
    row['observation'].update(multiplier=10,multiplier_evidence=dict(text_id='M1',raw_text='×10'))
    fitted=fit_smart_unit(panel,primary,context,document)
    assert sorted(t.value for t in fitted.group('y').ticks)==[0.,250.]
    assert fitted.group('y').calibration_evidence['scale_factor']==10
    response=candidate_visual_fixture(fitted,primary)
    assert check_smart_visual(fitted,response,context)['status']=='passed'
    response['candidate_axes'][1]['observation']['multiplier_evidence']['raw_text']='×100'
    with pytest.raises(ValueError,match='倍率'):
        check_smart_visual(fitted,response,context)


def test_reprojection_rejects(real, document):
    from app.vlm.model_calibration import fit_smart_unit
    from app.vlm.calibration_review import check_smart_visual
    project, target, session = real
    panel, context, primary = candidate_protocol_fixture(target, document)
    candidate = fit_smart_unit(panel, primary, context, document)
    # Keep a matching digest and an affirmative model verdict: math must still veto it.
    candidate.group('y').model_params['a'] *= 10
    candidate.group('y').model_params['b'] *= 10
    response = candidate_visual_fixture(candidate, primary)
    with pytest.raises(ValueError, match='反投影|刻度'):
        check_smart_visual(candidate, response, context)

    # The first read rejected a real end tick. The reread sees its printed
    # zero although no reference line was requested for it.
    y = next(row['observation'] for row in primary['candidate_axes'] if row['role'] == 'y')
    zero = y['ticks'].pop()
    assert zero['raw_text'] == '0'
    y['anchors'][-1] = y['ticks'][-1]['position_id']
    y['rejected_position_ids'] = [zero['position_id']]
    y['position_rejections'] = [dict(position_id=zero['position_id'], reason='First read attributed it to X')]
    incomplete = fit_smart_unit(panel, primary, context, document)
    reread = candidate_visual_fixture(incomplete, primary)
    y_obs = next(row['observation'] for row in reread['candidate_axes']
                 if row['axis_id'] == incomplete.group('y').group_id)
    y_obs['visible_ticks'].append(dict(raw_text='0', marker_id='', text_id=zero['text_id'],
                                       panel=panel.label, source_panel=panel.label))
    with pytest.raises(ValueError, match='漏.*0') as missing:
        check_smart_visual(incomplete, reread, context)
    assert missing.value.kind == 'missing_tick'

    # Changing a production candidate after fitting invalidates the pending
    # visual review even when the fitted axis digest itself has not changed.
    from app.vlm.calibration_candidates import review_bound_unit
    panel,context,axes=production_candidates(target,document)
    for row in axes:
        row['observation']=fixed_reading(row['candidates'])
    current=fit_smart_unit(panel,dict(unit_id=panel.panel_id,candidate_axes=axes,uncertainties=[]),context,document)
    axes[0]['candidates']['version']+=1
    with pytest.raises(ValueError,match='候选.*变化'):
        review_bound_unit(current,context,{},None,lambda:False,axes)


def install_smart_protocol(monkeypatch):
    from app.vlm import calibration_client, calibration_candidates
    # Fixed answers validate protocol/state only; candidates still come from the
    # production builder. No old LLMResolver or pre-filled candidate table.
    packet = json.loads((ROOT / '测试产物/问题分析/20261109_OCR_VLM第三轮实施/B2_P1单图共享实测/工程2_a/parsed.json').read_text(encoding='utf-8'))
    packet['figure_annotations'] = [dict(kind='title', axis='X', image_index=2, raw_text='Species',
        bbox_norm=[480,955,560,997], applies_to=['(a)'], basis='Protocol fixture: figure-wide X title below both bottom panels')]
    built, readings, calls = [], [], []
    build = calibration_candidates.build_axis_candidates
    def capture_candidates(panel, group, context):
        result = build(panel, group, context)
        built.append(result)
        return result
    monkeypatch.setattr(calibration_candidates, 'build_axis_candidates', capture_candidates)
    stages = ['layout', 'read_x', 'read_y', 'review_x', 'review_y', 'text']
    def request(config, prompt, image_png, cancelled, record=None):
        assert not cancelled()
        stage = stages[len(calls)]
        calls.append(stage)
        if record is not None:
            record.update(model=config['model'], protocol_fixture=True)
        if stage == 'layout':
            assert len(image_png) == 2
            assert 'figure_annotations' in prompt
            assert '同一个子图' in prompt and 'source_panel不能等于receiver_panel' in prompt
            return deepcopy(packet)
        if stage == 'text':
            assert not image_png
            assert 'ocr_draft是OCR 草稿' in prompt and 'primary和observations' in prompt
            assert '仍须unknown/conflict' in prompt and '不能只凭模型一致' in prompt
            assert 'axes[].ticks是拟合用刻度' in prompt and 'calibration_evidence.observations' in prompt
            assert 'visual.checks' in prompt and '总观测数、拟合锚点数及留出刻度' in prompt
            data = json.loads(re.search(r'<evidence>(.*?)</evidence>', prompt, re.S)[1])
            return dict(candidate_digest=data['candidate_digest'], fields={key:dict(status='consistent', reason='Offline protocol fixture; not independent visual truth') for key in
                        ('axis_ownership', 'sharing', 'axis_type', 'scale_once', 'unit_metric', 'evidence_limits')})
        assert image_png
        index = 0 if stage.endswith('_x') else 1
        if stage.startswith('read_'):
            assert all(field in prompt for field in ('categories_complete', 'rejected_position_ids', 'position_rejections', 'multiplier_evidence'))
            candidate = built[index]
            labels = ['PC 546', 'RP', 'PC 107', 'FC', 'PO'] if index == 0 else ['25', '20', '15', '10', '5', '0']
            ticks = []
            # A response fixture may bind visible candidate IDs; it never creates
            # or replaces geometry. Accuracy is checked separately against ink.
            for label in labels:
                text = next(t for t in candidate['texts'] if calibration_candidates.canonical(t['ocr_draft']) == calibration_candidates.canonical(label))
                coordinate = (text['box_analysis'][index] + text['box_analysis'][index+2]) / 2
                position = min(candidate['positions'], key=lambda pos: abs(pos['pixel_analysis'] - coordinate))
                ticks.append(dict(text_id=text['id'], position_id=position['id'], raw_text=label))
            reading = dict(status='ok', axis_type='category' if index == 0 else 'numeric',
                           scale='category' if index == 0 else 'linear', title='Species' if index == 0 else 'Asat',
                           unit='' if index == 0 else 'μmol m-2 s-1', multiplier=1,
                           increases_toward='' if index == 0 else 'top', ticks=ticks,
                           anchors=[] if index == 0 else [ticks[0]['position_id'], ticks[-1]['position_id']],
                           categories_complete=index == 0, rejected_text_ids=[], needs_detail=[])
            if index == 0:
                reading.update(source_panel='c', receiver_panel='a', shared_elements=['categories','title'])
            readings.append(reading)
            return deepcopy(reading)
        reading = readings[index]
        assert 'multiplier_evidence' in prompt
        assert len(image_png) == (5 if built[index].get('shared_source_id') else 4)
        if built[index].get('shared_source_id'):
            assert '只填原图子图ID' in prompt and '不得附加轴名' in prompt
            assert '完整SRC:T编号在裁片上方' in prompt and '不能只写SRC:T' in prompt
            import os
            if os.environ.get('ACP_SMART_EVIDENCE'):
                output=Path(os.environ['ACP_SMART_EVIDENCE'])
                output.mkdir(parents=True,exist_ok=True)
                (output/'shared_text_regions.png').write_bytes(image_png[1])
        if not built[index].get('shared_source_id'):
            assert '完整T编号' in prompt and '不能只写T' in prompt
            assert 'Original' in prompt and '短刻线中心' in prompt
        result = {key:deepcopy(value) for key,value in reading.items()
                  if key not in ('ticks','anchors','rejected_text_ids','needs_detail','status')}
        result['references'] = [dict(marker_id=('DST:' if index == 0 else '')+f'R{i}',
                                    aligned=True, text_id=t['text_id'], raw_text=t['raw_text'],
                                    reason='Offline protocol fixture') for i,t in enumerate(reading['ticks'],1)]
        result['evidence_limit'] = 'Fixed response does not prove visual accuracy'
        complete_visual_inventory(result, 'a')
        return result
    monkeypatch.setattr(calibration_client, 'request_json', request)
    return calls, stages


def test_write_authority(real, document, qapp, monkeypatch, tmp_path):
    from app.workbench.history import prepare_candidate, commit_candidate
    from app.workbench.models import DataPoint
    from app.workbench.calibration_adoption import dependencies, dependencies_valid
    from app.gui.smart_calibration import SmartCalibrationJobs
    from app.gui.workbench_window import WorkbenchWindow
    from app.gui.pages.axis_page import AxisPage
    from app.gui.pages.points_page import PointsPage
    from app.vlm import calibration_client, calibration_candidates
    project, target, session = real
    # An explicitly edited table layout survives rebuilding the target's axes.
    table_project = load_project(next(INPUTS.glob('2026-4 *.sfeproj')))
    table = next(p.point_table for t in table_project.targets for p in t.panels
                 if 'series' in p.point_table.get('cleared_fields', []))
    target.panels[0].point_table = deepcopy(table)
    old_background = prepare_candidate(project, target)
    edit = begin(project, target)
    try:
        assert target.panels[0].point_table == table, 'Smart reset changed the existing table layout'
        assert commit_candidate(project, old_background, 'semantic.schema') is None
        fresh = prepare_candidate(project, target)
        fresh.panels[0].series[0].points.append(DataPoint(pixel_x=300, pixel_y=300, y_value=999))
        assert commit_candidate(project, fresh, 'semantic.schema') is None
    finally:
        edit.cancel()
    session.undo()
    before = deepcopy(target.to_dict())
    calls, stages = install_smart_protocol(monkeypatch)
    jobs = SmartCalibrationJobs()
    axis_page, points_page = AxisPage(document), PointsPage(document)
    window = SimpleNamespace(_active_target=target, _selected_panel_id=target.panels[0].panel_id,
                             axis_page=axis_page, points_page=points_page, _refresh_target_list=lambda: None,
                             _refresh_problems=lambda: None, statusBar=lambda: SimpleNamespace(showMessage=lambda *a: None))
    jobs.changed.connect(lambda t, message: WorkbenchWindow._smart_calibration_changed(window, t, message))
    config = dict(enabled=True, base_url='https://offline.invalid/v1', model='fixture-vision', api_key='offline-only')
    job = jobs.start(project, target, (0., 0., 1000., 635.), document, config, dict(config, model='fixture-text'))
    until = time.monotonic() + 20
    while jobs.jobs and time.monotonic() < until:
        qapp.processEvents(); time.sleep(.005)
    assert job.closed and not jobs.jobs
    assert calls == stages
    assert len(target.panels) == 1 and not any(s.points for s in target.panels[0].series)
    assert target.panels[0].point_table == table
    assert target.panels[0].collection['smart_calibration_v1']['status'] == 'reviewed', axis_page.model_calibration_status.text()
    annotation = target.panels[0].collection['smart_layout']['figure_annotations'][0]
    assert annotation['raw_text'] == 'Species' and annotation['image_id'] == 'analysis'
    assert annotation['role'] == 'x' and annotation['applies_to'] == ['a']
    assert axis_page.panel_selector.itemData(0) == points_page.panel_selector.itemData(0)
    from app.gui.panel_jobs import PanelJobs, apply_panel_result
    from app.workbench.calibration_adoption import panel_revision
    from app.workbench.smart_calibration import calibration_digest
    panel = target.panels[0]
    adopted_digest = calibration_digest(panel)
    panel_jobs, delivered = PanelJobs(), []
    panel_jobs.finished.connect(delivered.append)
    assert panel_jobs.submit(project, target, panel, document, 'extract')
    until = time.monotonic() + 45
    while not delivered and time.monotonic() < until:
        qapp.processEvents(); time.sleep(.005)
    assert len(delivered) == 1
    result = delivered[0]
    assert result.get('success') and not result.get('error'), result.get('error')
    assert result['smart_calibration_digest'] == adopted_digest
    assert calibration_digest(result['candidate']) == adopted_digest
    assert any(s.points for s in result['candidate'].series)
    # A corrupted measured value is rejected by the smart commit adapter,
    # without changing the original CV parser or conversion formula.
    corrupted = deepcopy(result['candidate'])
    next(p for s in corrupted.series for p in s.points).y_value += 100
    with pytest.raises(ValueError, match='数值|误差'):
        panel_revision(panel, corrupted, 'extract')
    with result['pending_edit'].completing() as live:
        assert live and apply_panel_result(project, result)
    assert calibration_digest(panel) == adopted_digest
    y = panel.group('y')
    a, b = y.model_params['a'], y.model_params['b']
    points = [p for s in panel.series for p in s.points]
    assert points and any(p.error_pixel_upper is not None or p.error_pixel_lower is not None for p in points)
    for point in points:
        assert point.y_value == pytest.approx(a * point.pixel_y + b)
        for pixel, value in ((point.error_pixel_upper, point.error_upper), (point.error_pixel_lower, point.error_lower)):
            if pixel is not None:
                assert value == pytest.approx(abs(a * pixel + b - point.y_value))
    # Exercise the real value-cell signal on existing CV points and endpoints.
    # Correcting an axis multiplier must not move any measured pixel.
    from PySide6.QtCore import Qt
    axis_page._history_project_provider = lambda: project
    axis_page.load_panel(target, panel)
    window.project = project
    window._current_panel = lambda: target.panels[0]
    window._smart_calibration_jobs = jobs
    window._panel_jobs = panel_jobs
    window._retire_target_jobs = lambda t: None
    axis_page.recalculated.connect(lambda: WorkbenchWindow._axis_calibration_changed(window))
    before_edit = deepcopy(panel.to_dict())
    x_before = deepcopy(panel.group('x').to_dict())
    pixels_before = [(p.point_id,p.pixel_x,p.pixel_y,p.error_pixel_upper,p.error_pixel_lower) for p in points]
    tick_pixels = [(t.tick_id,t.pixel,t.image_position) for t in y.ticks]
    highest = max(y.ticks,key=lambda t:t.value)
    assert highest.value == 25 and min(t.value for t in y.ticks) == 0
    table = axis_page._group_widgets[y.group_id]['table']
    row = next(r for r in range(table.rowCount()) if table.item(r,0).data(Qt.UserRole)==highest.tick_id)
    table.item(row,2).setText('25000')
    assert [(t.tick_id,t.pixel,t.image_position) for t in y.ticks] == tick_pixels
    assert [(p.point_id,p.pixel_x,p.pixel_y,p.error_pixel_upper,p.error_pixel_lower) for p in points] == pixels_before
    assert panel.group('x').to_dict() == x_before
    assert y.model_params['a'] == pytest.approx(a*1000)
    assert y.model_params['b'] == pytest.approx(b*1000)
    for point in points:
        assert point.y_value == pytest.approx(1000*(a*point.pixel_y+b))
        for pixel,value in ((point.error_pixel_upper,point.error_upper),(point.error_pixel_lower,point.error_lower)):
            if pixel is not None:
                assert value == pytest.approx(1000*abs(a*pixel+b-(a*point.pixel_y+b)))
    state = panel.collection['calibration_state_v1']['axes']
    assert state[panel.group('x').group_id]['source'] == 'smart_model'
    assert state[panel.group('x').group_id]['review_current']
    assert state[y.group_id]['source'] == 'human_edit' and not state[y.group_id]['review_current']
    import os
    output = Path(os.environ.get('ACP_SMART_EVIDENCE',str(tmp_path)))
    output.mkdir(parents=True,exist_ok=True)
    (output/'manual_value_edit.json').write_text(json.dumps(dict(before=before_edit,after=panel.to_dict()),ensure_ascii=False,indent=2),encoding='utf-8')
    session.undo()
    panel = target.panels[0]
    (output/'after_undo.json').write_text(json.dumps(panel.to_dict(),ensure_ascii=False,indent=2),encoding='utf-8')
    (output/'undo_native_snapshots.txt').write_text(repr(before_edit)+'\n'+repr(panel.to_dict()),encoding='utf-8')
    # The original undo journal persists tuples in point.extra as JSON lists.
    assert json.loads(json.dumps(panel.to_dict())) == json.loads(json.dumps(before_edit))
    session.undo()
    assert not any(s.points for s in panel.series)
    panel_jobs.deleteLater()
    from app.workbench.project_store import save_project_pair
    saved, _ = save_project_pair(project, tmp_path / 'offline_protocol_only.sfeproj')
    reopened = load_project(saved)
    from app.workbench.smart_calibration import calibration_digest
    assert reopened.targets[0].panels[0].collection['smart_calibration_v1']['candidate_digest'] == calibration_digest(reopened.targets[0].panels[0])
    fresh = prepare_candidate(project, target)
    fresh.panels[0].group('y').unit = 'unauthorized'
    assert commit_candidate(project, fresh, 'semantic.schema') is None
    revision = dependencies(project, target)
    with transaction(project, 'axis.tick.edit'):
        target.panels[0].group('y').ticks[0].value += 1
    assert not dependencies_valid(project, target, revision)
    session.undo()
    session.undo()
    assert target.to_dict() == before
    axis_page.deleteLater(); points_page.deleteLater(); jobs.deleteLater()


def test_smart_state_lifecycle(real, document, qapp, monkeypatch, tmp_path):
    from app.gui.pages.axis_page import AxisPage
    from app.gui.smart_calibration import SmartCalibrationJobs
    from app.gui.workbench_window import WorkbenchWindow
    from app.vlm.model_calibration import run_smart_calibration
    from app.workbench.calibration_adoption import refresh_human_provenance, panel_revision
    project, target, session = real
    original_point = deepcopy(target.panels[0].series[0].points[0])
    calls, stages = install_smart_protocol(monkeypatch)
    config = dict(enabled=True, base_url='https://offline.invalid/v1', model='fixture-vision', api_key='offline-only')
    detached = deepcopy(target)
    output = list(run_smart_calibration(detached, document, config, dict(config, model='fixture-text'),
                                       (0., 0., 1000., 635.), 'offline-image', 'offline-request', lambda: False))
    assert calls == stages
    panel = next(value for stage, value in output if stage == 'unit')
    target.panels = [panel]
    target.selected_panel_ids = [panel.panel_id]
    state = panel.collection['calibration_state_v1']['axes']
    assert all(row.get('effective_digest') for row in state.values()), 'Adopted axes lack their effective digest'
    page = AxisPage(document)
    page._history_project_provider = lambda: project
    page.load_panel(target, panel)
    window = SimpleNamespace(project=project, _active_target=target, _engine=document,
        _current_panel=lambda: target.panels[0], _retire_target_jobs=lambda t: None,
        _log_correction_snapshot=lambda: None, axis_page=page,
        statusBar=lambda: SimpleNamespace(showMessage=lambda *a: None))
    try:
        with transaction(project, 'point.add', 'human'):
            panel.series[0].points.append(original_point)
            WorkbenchWindow._points_changed(window)
        assert all(row['source'] == 'smart_model' and row['review_current'] for row in state.values())
        measurements = [g.to_dict() for g in panel.axis_groups], [s.to_dict() for s in panel.series]
        page.chk_manual.setChecked(True)
        assert len(target.panels) == 1
        assert measurements == ([g.to_dict() for g in panel.axis_groups], [s.to_dict() for s in panel.series])
        with transaction(project, 'axis.label.edit', 'human'):
            panel.group('y').label = 'Asat（人工补充）'
            refresh_human_provenance(panel)
        assert state[panel.group('x').group_id]['source'] == 'smart_model'
        assert state[panel.group('y').group_id]['source'] == 'human_edit'
        assert not state[panel.group('y').group_id]['review_current']
        page.refresh_model_calibration_status()
        assert '人工' in page.model_calibration_status.text() and '模型复核完成' not in page.model_calibration_status.text()
        page.confirm_all()
        assert all(row['human_check'] == 'confirmed' for row in state.values())
        assert '已人工确认' in page.model_calibration_status.text()
        assert all(g.review_state == ReviewState.CONFIRMED for g in panel.axis_groups)

        # Selecting a source records a pending choice, not adopted measurements.
        # Existing confirmations/data stay intact, but the old X review expires.
        measurements = [g.to_dict() for g in panel.axis_groups], [s.to_dict() for s in panel.series]
        y_state = deepcopy(state[panel.group('y').group_id])
        page._apply_calibration_source(panel.group('x').group_id, 'shared-labels-review-choice')
        assert not state[panel.group('x').group_id]['review_current'], 'A source change retained the old smart review'
        assert state[panel.group('x').group_id]['source'] == 'smart_model'
        assert state[panel.group('y').group_id] == y_state
        assert measurements == ([g.to_dict() for g in panel.axis_groups], [s.to_dict() for s in panel.series])
        page.refresh_model_calibration_status()
        assert '尚未采用' in page.model_calibration_status.text()
        assert '已人工确认' in page.model_calibration_status.text()
        page.confirm_all()
        assert '尚未采用' in page.model_calibration_status.text()
        assert not state[panel.group('x').group_id]['review_current']
        assert calls == stages

        # A new empty smart request remains protected until this actual OCR
        # signal retires it. No OCR result is substituted for human acceptance.
        edit = begin(project, target)
        empty = target.panels[0]
        jobs = SmartCalibrationJobs()
        jobs.jobs[id(target)] = edit
        window._smart_calibration_jobs = jobs
        submitted = []
        def submit(*args, **kwargs):
            assert edit.closed and not jobs.jobs
            submitted.append(args)
            return True
        window._panel_jobs = SimpleNamespace(submit=submit, invalidate=lambda *a: None)
        with pytest.raises(ValueError, match='智能|接管'):
            panel_revision(empty, deepcopy(empty), 'calibrate')
        page.load_panel(target, empty)
        page.panel_analysis_requested.connect(lambda t, p: WorkbenchWindow._calibrate_new_panel(window, t, p))
        page._request_ocr_calibration()
        assert len(submitted) == 1
        assert empty.collection['smart_calibration_v1']['status'] == 'ocr_takeover'
        assert empty.collection['smart_calibration_v1']['source'] == 'ocr'
        assert panel_revision(empty, deepcopy(empty), 'calibrate') is not None

        # Replay the archived failure on a new edit. This checks GUI state and
        # evidence identity only; the stored Flash rejection is never changed.
        import hashlib
        import shutil
        import cv2
        import numpy as np
        from PySide6.QtWidgets import QDialog
        from app.gui.widgets.chart_image_view import ChartImageView
        from app.vlm import calibration_client
        from app.vlm.calibration_candidates import SmartReviewIssue
        from app.workbench.smart_calibration import SmartCalibrationEdit, smart_state

        archive = ROOT / '测试产物/问题分析/20261109_OCR_VLM优化接续_R2/R5_工程2整图_生产链_第11次'
        original_call = archive / '专属客户端原始证据/ff3a11180fc5429bbedb242cacde8d81'
        record = json.loads((original_call / 'record.json').read_bytes())
        original_layout = [Panel.from_dict(row) for row in json.loads((archive / 'layout.json').read_bytes())]
        before_failed_job = deepcopy(target.to_dict())
        image = document.get_analysis_image(target)
        scope = (0., 0., float(image.shape[1]), float(image.shape[0]))
        edit = SmartCalibrationEdit(project, target, scope, image_id=hashlib.sha256(image.tobytes()).hexdigest())
        jobs.jobs[id(target)] = edit
        jobs._receive(edit, 'layout', original_layout)
        failed, following = target.panels[:2]
        monkeypatch.setattr(calibration_client, '_trace_root', tmp_path / 'requests')
        with calibration_client.request_trace(edit.request_id) as run_dir:
            call_dir = run_dir / original_call.name
            call_dir.mkdir()
            for file in original_call.glob('image_*.png'):
                shutil.copyfile(file, call_dir / file.name)
        issue = SmartReviewIssue('position_conflict', '零刻度的视觉复核存在争议', dict(
            stage='visual_review', panel_id=failed.panel_id, panel=failed.label,
            axis='Y_left', role='y', side='left', axis_id=failed.group('y').group_id,
            marker_id='R6', text_id='T8', raw_text='0',
            passed_axes=[dict(axis_id=failed.group('x').group_id, axis='X', panel='a')],
            candidate_digest=hashlib.sha256(b'unpublished offline candidate').hexdigest(),
            trace_dir=str(call_dir), image_roles=['current_original', 'current_text', 'reference', 'overview'],
            image_sha256=record['image_sha256'], prompt_sha256=record['prompt_sha256']))
        jobs._receive(edit, 'error', issue)
        assert [smart_state(p).get('status') for p in target.panels[1:]] == ['not_run'] * 3
        assert smart_state(failed)['status'] == 'failed'
        assert all(not g.ticks for p in target.panels for g in p.axis_groups)
        assert all(not s.points for p in target.panels for s in p.series)

        window._selected_panel_id = following.panel_id
        window._refresh_target_list = window._refresh_problems = lambda: None
        window.points_page = SimpleNamespace(load_panel=lambda *args: None)
        WorkbenchWindow._smart_calibration_changed(window, target, str(issue))
        assert '未执行' in page.model_calibration_status.text()
        page.load_panel(target, failed)
        assert all(word in page.model_calibration_status.text() for word in ('R6', 'T8'))
        before_view = deepcopy(target.to_dict())
        shown = []
        monkeypatch.setattr(ChartImageView, 'set_image', lambda self, image: shown.append(image.copy()))
        monkeypatch.setattr(QDialog, 'exec', lambda self: QDialog.DialogCode.Rejected)
        page._show_smart_projection()
        sent_bytes = (original_call / 'image_3.png').read_bytes()
        assert hashlib.sha256(sent_bytes).hexdigest() == record['image_sha256'][2]
        expected = cv2.imdecode(np.frombuffer(sent_bytes, np.uint8), cv2.IMREAD_COLOR)
        assert any(np.array_equal(frame, expected) for frame in shown)
        assert target.to_dict() == before_view
        session.undo()
        assert target.to_dict() == before_failed_job
        with transaction(project, 'axis.label.edit', 'human'):
            target.panels[0].group('y').label = '人工保留'
        after_edit = deepcopy(target.to_dict())
        jobs._receive(edit, 'error', issue)
        assert target.to_dict() == after_edit and calls == stages
        jobs.deleteLater()
    finally:
        page.deleteLater()


def controlled_transport(monkeypatch):
    from app.vlm import calibration_client
    class Pipe:
        closed = False
        def close(self): self.closed = True
        def poll(self, timeout): return False
    class Process:
        pid = None
        running = False
        starts = 0
        terminated = False
        joined = False
        def start(self):
            self.starts += 1; self.pid = 1; self.running = True
        def is_alive(self): return self.running
        def terminate(self): self.terminated = True; self.running = False
        def join(self, timeout): self.joined = True
    receive, send, process = Pipe(), Pipe(), Process()
    context = SimpleNamespace(Pipe=lambda **kwargs: (receive, send), Process=lambda **kwargs: process)
    monkeypatch.setattr(calibration_client.multiprocessing, 'get_context', lambda name: context)
    return receive, send, process


def test_smart_client_cancel(monkeypatch, tmp_path):
    from app.vlm import calibration_client
    receive, send, process = controlled_transport(monkeypatch)
    checks = []
    def cancelled():
        checks.append(True)
        return len(checks) > 1
    record = dict(stage='controlled_cancel')
    config = dict(model='fixture', base_url='https://offline.invalid/v1', api_key='private-test-key')
    with pytest.raises(ValueError, match='取消'):
        calibration_client.request_json(config, 'cancel probe', [b'controlled-image'], cancelled, record)
    assert process.starts == 1 and process.terminated and process.joined
    assert receive.closed and send.closed
    assert record.get('status') == 'cancelled', 'Cancelled request has no retained failure evidence'
    trace = Path(record['trace_dir'])
    assert (trace / 'image_1.png').read_bytes() == b'controlled-image'
    assert 'cancel probe' in (trace / 'request.json').read_text(encoding='utf-8')
    assert all('private-test-key' not in p.read_text(encoding='utf-8') for p in trace.glob('*.json'))


def test_smart_client_deadline(monkeypatch, tmp_path):
    from app.vlm import calibration_client
    receive, send, process = controlled_transport(monkeypatch)
    moments = iter([0., 0., 151.])
    monkeypatch.setattr(calibration_client.time, 'monotonic', lambda: next(moments, 151.))
    record = dict(stage='visual_review')
    config = dict(model='fixture', base_url='https://offline.invalid/v1', api_key='private-test-key')
    with pytest.raises(ValueError, match='150秒'):
        calibration_client.request_json(config, 'deadline probe', [], lambda: False, record)
    assert process.starts == 1 and process.terminated and process.joined
    assert receive.closed and send.closed
    assert record.get('status') == 'deadline', 'Timed out request has no retained failure evidence'
    saved = json.loads((Path(record['trace_dir']) / 'record.json').read_text(encoding='utf-8'))
    assert saved['retries'] == 0 and saved['status'] == 'deadline'
    assert saved['elapsed_seconds'] >= 150
    payload = json.loads((Path(record['trace_dir']) / 'request.json').read_text(encoding='utf-8'))['payload']
    assert payload['max_tokens'] == 24576 and payload['reasoning_effort'] == 'low'
    assert payload['thinking'] == {'type': 'enabled'}


def workbook_state(path):
    from openpyxl import load_workbook
    book = load_workbook(path, data_only=False)
    try:
        return [(sheet.title, list(sheet.values), str(sheet.merged_cells), sheet.freeze_panes,
                 [(k, v.width, v.hidden) for k, v in sheet.column_dimensions.items()],
                 [[cell.style_id for cell in row] for row in sheet]) for sheet in book]
    finally:
        book.close()


def check_saved_pair(project, tmp_path, before, expected, number):
    from app.workbench.project_store import save_project_pair
    import shutil
    saved, sheet = save_project_pair(project, tmp_path / 'after.sfeproj')
    assert [t.to_dict() for t in project.targets] == before
    restored = load_project(saved)
    assert [t.to_dict() for t in restored.targets] == before
    assert workbook_state(sheet) == expected
    out = ROOT / f'测试产物/问题分析/20261109_OCR_VLM第三轮实施/B4工程{number}兼容产物'
    out.mkdir(exist_ok=False)
    for path in (saved, sheet):
        shutil.copy2(path, out / path.name)


def formal_user_baseline(project, tmp_path, number):
    from app.workbench.project_store import save_project_pair
    import shutil
    original = next(INPUTS.glob(f'2026-{number} *.xlsx'))
    expected = workbook_state(original)
    saved, sheet = save_project_pair(project, tmp_path / 'before.sfeproj')
    actual = workbook_state(sheet)
    out = ROOT / f'测试产物/问题分析/20261109_OCR_VLM第三轮实施/B4正式保存基线/工程{number}'
    out.mkdir(parents=True, exist_ok=False)
    for path in (saved, sheet):
        shutil.copy2(path, out / path.name)
    (out/'当前与用户基线.json').write_text(json.dumps(dict(original=str(original),
        current=actual,expected=expected,equal=actual==expected),ensure_ascii=False,default=str,indent=2),encoding='utf-8')
    assert actual == expected, f'工程{number}正式保存与用户原始XLSX不一致，证据：{out}'
    return expected


def test_project3_compatibility(tmp_path, qapp):
    from app.workbench.project_store import save_project_pair
    project = load_project(next(INPUTS.glob('2026-3 *.sfeproj')))
    target = project.targets[0]
    before = deepcopy([t.to_dict() for t in project.targets])
    expected = formal_user_baseline(project,tmp_path,3)
    assert expected[0][1][3][:2] == (None, None)
    assert sum(len(s.points) for p in target.panels for s in p.series) == 16
    session = SessionUndo(project, lambda: {}, lambda: None)
    edit = begin(project, target)
    edit.finish()
    session.undo()
    check_saved_pair(project, tmp_path, before, expected, 3)


def test_project4_compatibility(tmp_path, qapp):
    from app.io.document import Document
    from app.workbench.engine import WorkbenchEngine
    from app.workbench.project_store import save_project_pair
    from app.gui.panel_jobs import PanelJobs
    from app.gui.workbench_window import WorkbenchWindow
    project = load_project(next(INPUTS.glob('2026-4 *.sfeproj')))
    target, panel = project.targets[0], project.targets[0].panels[0]
    before = deepcopy([t.to_dict() for t in project.targets])
    expected = formal_user_baseline(project,tmp_path,4)
    assert sum(len(s.points) for p in target.panels for s in p.series) == 40
    session = SessionUndo(project, lambda: {}, lambda: None)
    edit = begin(project, target)
    edit.finish()
    session.undo()
    panel = target.panels[0]
    path = tmp_path / 'source.pdf'; path.write_bytes(project.source_document_bytes)
    engine = WorkbenchEngine(); engine.document = Document(path)
    jobs, done, messages = PanelJobs(), [], []
    window = SimpleNamespace(project=project, _engine=engine, _panel_jobs=jobs, _active_target=target,
                             _current_panel=lambda: panel, stack=SimpleNamespace(isHidden=lambda: True),
                             _refresh_problems=lambda: None,
                             statusBar=lambda: SimpleNamespace(showMessage=lambda text, *args: messages.append(text)))
    def complete(result):
        result['candidate'].axis_groups[0].unit = 'not-authorized-by-extraction'
        WorkbenchWindow._on_panel_job_finished(window, result)
        done.append(result)
    jobs.finished.connect(complete)
    try:
        WorkbenchWindow._reextract_current_panel(window, target, panel)
        until = time.monotonic() + 20
        while not done and time.monotonic() < until:
            qapp.processEvents(); time.sleep(.005)
        assert len(done) == 1 and done[0].get('success') and not done[0].get('error'), messages
        assert session.top_step.action == 'analysis.panel.extract'
        session.undo()
        check_saved_pair(project, tmp_path, before, expected, 4)
    finally:
        engine.document.close()
