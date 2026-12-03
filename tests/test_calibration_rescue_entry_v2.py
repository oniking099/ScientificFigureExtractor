"""Ten bounded real-project contracts. No online-model or human-acceptance claim."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import json
import socket
import time
import pytest
from PySide6.QtWidgets import QApplication
from app.io.document import Document
from app.workbench.engine import WorkbenchEngine
from app.workbench.project_store import load_project, save_project_pair
from app.workbench.history import transaction
from app.workbench.session_undo import SessionUndo

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT/'测试产物/开发回归/20261107_范围定标首轮接续'
INPUTS = ROOT/'测试产物/开发回归/20261107_范围识别双模型定标首轮/输入原件'
CONFIG = dict(enabled=True, base_url='https://offline.invalid', model='fixture-flash')

@pytest.fixture
def real(tmp_path):
    project = load_project(INPUTS/'2026-2 Longxin He et al.2025.sfeproj')
    pdf = tmp_path/'original.pdf'; pdf.write_bytes(project.source_document_bytes)
    engine = WorkbenchEngine(); engine.document = Document(pdf)
    engine._llm_config_provider = lambda: CONFIG
    yield project, engine, project.targets[0], project.targets[0].panels[0]
    engine.document.close()

def selected_real(real):
    from app.vlm.calibration_layout import geometry_layout, preferred_candidate, adopt_structure
    project, engine, target, original = real
    layout = geometry_layout(target, engine)
    panel = adopt_structure(target, original, layout, preferred_candidate(layout, original.isolation_bbox), engine)
    return project, engine, target, panel

def test_real_layout_conflict(real, qapp, monkeypatch):
    from app.gui.pages.axis_page import AxisPage
    project, engine, target, original = real
    before = deepcopy(original.to_dict())
    page = AxisPage(engine); page._history_project_provider = lambda: project
    page.load_panel(target, original)
    monkeypatch.setattr(page, '_choose_structure_candidate', lambda layout, preferred:preferred, raising=False)
    emitted = []; page.model_calibration_requested.connect(lambda *args:emitted.append(args))
    page._request_model_calibration(all_axes=True)
    assert len(target.panels) == 2, page.model_calibration_status.text()
    assert original.to_dict() == before
    panel = target.panels[1]
    assert not any(s.points for s in panel.series)
    assert panel.isolation_bbox == original.isolation_bbox
    assert panel.panel_id != original.panel_id and emitted[0][1] is panel
    assert len(panel.collection['calibration_layout']['panels']) == 4
    page.deleteLater()

def test_single_panel_context_ownership(real):
    from app.vlm.calibration_context import CalibrationContext
    project, engine, target, panel = selected_real(real)
    ctx = CalibrationContext(target, panel, panel.group('y'), engine)
    local = [c for c in ctx.candidates if c['source_id'] == 'local']
    assert len(local) == 6
    assert all(c['label_bbox'][2] < panel.bbox_analysis[0] for c in local)
    assert not [s for s in ctx.sources if s['kind'] == 'shared']
    x = CalibrationContext(target, panel, panel.group('x'), engine)
    shared = [s for s in x.sources if s['kind'] == 'shared']
    assert len(shared) == 1 and len(shared[0]['pairs']) == 5
    assert all(p['receiver_pixel'] in x.positions for p in shared[0]['pairs'])

def test_review_bound_before_publish(real,monkeypatch):
    import re
    from app.vlm.model_calibration import recalibrate_axes
    from app.vlm.calibration_review import FIELDS
    from app.workbench.calibration_adoption import panel_revision,candidate_digest
    from app.semantics.llm_resolver import LLMResolver
    project,engine,target,panel=selected_real(real)
    # Existing unit conflicts with a protocol-only no-unit observation.
    panel.group('y').unit='previous-unit'
    before=deepcopy(panel.to_dict()); calls=[]
    engine._verify_config_provider=lambda:dict(CONFIG,model='fixture-pro')
    def chat(self,prompt,**kwargs):
        assert panel.to_dict()==before
        if '<evidence>' in prompt:
            packet=json.loads(re.search(r'<evidence>(.*?)</evidence>',prompt,re.S)[1])
            assert not kwargs.get('image_png')
            calls.append(('text',self._model))
            return dict(candidate_digest=packet['candidate_digest'],fields={k:dict(status='supported',reason='Protocol fixture only; not a model accuracy result') for k in FIELDS})
        context=json.loads(re.search(r'<context>(.*?)</context>',prompt,re.S)[1])
        if calls:assert all('text_hint' not in c for c in context['candidates'])
        calls.append(('visual',self._model))
        candidates=sorted([c for c in context['candidates'] if c['source_id']=='local'],key=lambda c:c['pixel'])
        return dict(axis_id=context['axis_id'],role='y',side='left',axis_type='linear',source_id='local',
            ticks=[dict(candidate_id=c['id'],text=t) for c,t in zip(candidates,['25','20','15','10','5','0'])],
            unit_evidence=dict(status='no_unit',text='',metric_text='protocol-only fixture'))
    monkeypatch.setattr(LLMResolver,'_chat_json',chat)
    ids=[panel.group('y').group_id]
    candidate=recalibrate_axes(target,panel,engine,CONFIG,ids)
    assert calls==[('visual','fixture-flash'),('visual','fixture-flash'),('text','fixture-pro')]
    review=candidate.collection['calibration_state_v1']['review']
    assert review['status']=='incomplete' and review['candidate_digest']==candidate_digest(candidate,ids)
    with pytest.raises(ValueError,match='候选|复核'):panel_revision(panel,candidate,'model_calibrate',ids)
    from app.vlm.model_calibration import source_candidate,reuse_candidate
    record=source_candidate(target,panel,engine,ids)
    record['axes']=[candidate.group('y').to_dict()]
    record['axes'][0]['unit']=''
    result=reuse_candidate(target,panel,engine,record)
    assert result.group('x').to_dict()==panel.group('x').to_dict()
    result.group('y').ticks[0].value+=1
    with pytest.raises(ValueError,match='候选|复核'):panel_revision(panel,result,'model_calibrate',ids,human=True)

def test_new_background_job_cannot_replace_adoption(real):
    from app.gui.workbench_window import WorkbenchWindow
    from app.workbench.history import prepare_candidate,commit_candidate
    project,engine,target,panel=real
    panel.collection['calibration_state_v1']={'axes':{g.group_id:dict(source='model',adopted_by='explicit_request') for g in panel.axis_groups}}
    before=deepcopy(target.to_dict());target._semantic_jobs_pending=1;target._legend_units_auto_requested=True;results=[]
    def request(original,automatic=False):
        assert original is target and automatic
        candidate=prepare_candidate(project,target)
        candidate.panels[0].axis_groups[0].unit='unauthorized'
        results.append(commit_candidate(project,candidate,'semantic.legend_units'))
    win=SimpleNamespace(_commit_llm_semantics=lambda *args:None,legend_units=SimpleNamespace(request=request))
    WorkbenchWindow._on_llm_semantics_ready(win,target,{})
    assert results==[None] and target.to_dict()==before

def test_configuration_change_expires_task(real,monkeypatch):
    from app.gui.workbench_window import WorkbenchWindow
    import app.gui.dialogs.llm_settings_dialog as settings
    from app.workbench.calibration_adoption import dependencies,dependencies_valid
    from contextlib import nullcontext
    project,engine,target,panel=real;token=dependencies(project,target);callbacks=[]
    class Config:
        def user_sections(self,sections):return sections
        def save_user_sections(self,sections):pass
    class Dialog:
        saved_change=({'llm_verify':{'model':'before'}},{'llm_verify':{'model':'after'}})
        def __init__(self,*args):pass
        def exec(self):return True
        def deleteLater(self):pass
    monkeypatch.setattr(settings,'LLMSettingsDialog',Dialog)
    project._session_undo=SimpleNamespace(push_external=lambda a,restore:callbacks.append(restore),tracking=lambda *a:nullcontext())
    win=SimpleNamespace(project=project,_ctx=SimpleNamespace(config=Config()),_refresh_ai_status=lambda:None,
                        axis_page=SimpleNamespace(refresh_model_calibration_status=lambda:None))
    WorkbenchWindow._llm_settings(win);callbacks[0]()
    assert not dependencies_valid(project,target,token)

def test_save_retires_before_event_delivery(real,tmp_path,monkeypatch):
    from contextlib import contextmanager
    import app.gui.workbench_window as window
    from app.workbench.history import prepare_candidate,commit_candidate
    project,engine,target,panel=real
    queued=prepare_candidate(project,target);queued.caption='must not publish';before=deepcopy(target.to_dict());results=[]
    @contextmanager
    def busy(*args):
        results.append(commit_candidate(project,queued,'semantic.schema'));yield
    monkeypatch.setattr(window,'save_project_pair',lambda *a,**k:(_ for _ in ()).throw(OSError('controlled failure')))
    monkeypatch.setattr(window.QMessageBox,'critical',lambda *a:None)
    win=SimpleNamespace(project=project,_project_file_path=tmp_path/'copy.sfeproj',_migration_copy=False,
        _log_correction_snapshot=lambda:None,_capture_project_view=lambda:None,_busy=busy,
        _engine=SimpleNamespace(paper_chart_evidence=None),_retire_target_jobs=lambda t:None)
    assert window.WorkbenchWindow._save_project(win) is False
    assert results==[None] and target.to_dict()==before
    assert commit_candidate(project,queued,'semantic.schema') is None

def test_recorded_wrong_positions_rejected(tmp_path):
    import zipfile
    from app.workbench.models import ExtractionTarget
    from app.vlm.model_calibration import _read_ticks
    path=ROOT/'测试产物/问题分析/20261106_范围救援人工失败复核/2026-2 Longxin He et al.2025.sfeproj'
    raw=json.loads(zipfile.ZipFile(path).read('manifest.json'));target=ExtractionTarget.from_dict(raw['targets'][0]);panel=target.panels[0]
    response=panel.collection['model_calibration']['axes'][0]['response'];before=deepcopy(panel.to_dict())
    project=load_project(path);pdf=tmp_path/'original.pdf';pdf.write_bytes(project.source_document_bytes)
    engine=WorkbenchEngine();engine.document=Document(pdf)
    try:
        with pytest.raises(ValueError):_read_ticks(response,panel.group('x'),panel,engine.get_analysis_image(target))
        assert panel.to_dict()==before
    finally:engine.document.close()

def test_recorded_empty_read_keeps_axes(tmp_path,monkeypatch):
    from app.vlm.model_calibration import recalibrate_axes
    from app.semantics.llm_resolver import LLMResolver
    project=load_project(INPUTS/'2026-2_上轮独立图_33c591c3.sfeproj');target=project.targets[0];panel=target.panels[1]
    pdf=tmp_path/'original.pdf';pdf.write_bytes(project.source_document_bytes)
    engine=WorkbenchEngine();engine.document=Document(pdf)
    report=json.loads((ROOT/'测试产物/问题分析/20261107_二次修复人工失败复核/只读核实结果.json').read_text(encoding='utf-8-sig'))
    monkeypatch.setattr(LLMResolver,'_chat_json',lambda *a,**k:deepcopy(report['request_and_response']['response']))
    before=deepcopy(panel.to_dict());attempt={}
    try:
        with pytest.raises(ValueError):recalibrate_axes(target,panel,engine,CONFIG,[panel.group('x').group_id],attempt=attempt)
        assert attempt['failure_type']=='unreadable' and panel.to_dict()==before
    finally:engine.document.close()

@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*a, **k): pytest.fail('Network forbidden in bounded development checks')
    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(socket, 'getaddrinfo', forbidden)

@pytest.fixture(scope='session')
def qapp(): return QApplication.instance() or QApplication([])

def rows(path):
    from openpyxl import load_workbook
    book = load_workbook(path, data_only=True)
    result = [tuple(r) for r in book.worksheets[0].values]
    book.close()
    return result

def baseline(project, tmp_path):
    # Official paper export, including its original layout/overrides/filtering.
    _, sheet = save_project_pair(project, tmp_path/'before.sfeproj')
    expected = rows(sheet)
    assert expected[3][:2] == (None, None), 'Original A/B blanks must remain'
    return deepcopy([t.to_dict() for t in project.targets]), expected

def roundtrip(project, tmp_path, before, expected, count):
    assert [t.to_dict() for t in project.targets] == before
    saved, sheet = save_project_pair(project, tmp_path/'after.sfeproj')
    restored = load_project(saved)
    assert [t.to_dict() for t in restored.targets] == before
    assert sum(len(s.points) for t in restored.targets for p in t.panels for s in p.series) == count
    assert rows(sheet) == expected, 'Compare formal paper export to its pre-edit snapshot, by the same headers/order'
    import shutil
    dest = OUT/f'工程{3 if count == 16 else 4}兼容产物'
    dest.mkdir(exist_ok=True)
    for path in (saved, sheet): shutil.copy2(path, dest/path.name)

def source_step(project, target, panel, engine):
    from app.vlm.model_calibration import source_candidate, reuse_candidate
    from app.workbench.history import _merge_revision
    record=source_candidate(target,panel,engine)
    revision=reuse_candidate(target,panel,engine,record)
    with transaction(project, 'calibration.source.selection', 'human'):
        _merge_revision(panel,revision)
    assert panel.collection['calibration_state_v1']['review']['status']=='human_checked'

def test_project3_confirmed_source_roundtrip(tmp_path,qapp,monkeypatch):
    project = load_project(next(INPUTS.glob('2026-3 *.sfeproj')))
    target, panel = project.targets[0], project.targets[0].panels[1]
    before, expected = baseline(project, tmp_path)
    session = SessionUndo(project, lambda: {'target_id':target.target_id,'panel_id':panel.panel_id}, lambda:None)
    pdf=tmp_path/'original.pdf';pdf.write_bytes(project.source_document_bytes)
    engine=WorkbenchEngine();engine.document=Document(pdf)
    # Exercise the real candidate dialog's adoption slot, without desktop interaction.
    from app.gui.pages.axis_page import AxisPage
    from PySide6.QtWidgets import QDialog,QCheckBox,QTableWidget
    from PySide6.QtCore import Qt
    from app.workbench.metric_units import axis_unit_is_manual,series_metric
    def accept(dialog):
        for check in dialog.findChildren(QCheckBox):check.setChecked(True)
        for table in dialog.findChildren(QTableWidget):
            for row in range(table.rowCount()):table.item(row,3).setCheckState(Qt.CheckState.Checked)
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(QDialog,'exec',accept)
    page=AxisPage(engine);page._history_project_provider=lambda:project
    try:
        page.load_panel(target,panel)
        page._review_calibration_candidates()
        assert all(axis_unit_is_manual(target,panel,g) for g in panel.axis_groups), page.model_calibration_status.text()
        assert series_metric(target,panel,panel.series[0])['unit']==''
        assert panel.collection['calibration_state_v1']['review']['status']=='human_checked'
    finally:engine.document.close()
    assert panel.to_dict()['axis_groups'] == before[0]['panels'][1]['axis_groups']
    assert panel.to_dict()['series'] == before[0]['panels'][1]['series']
    assert session.undo() is not None
    roundtrip(project, tmp_path, before, expected, 16)

def test_project4_explicit_cv_and_undo(tmp_path, qapp):
    from app.gui.panel_jobs import PanelJobs
    from app.gui.workbench_window import WorkbenchWindow
    project = load_project(next(INPUTS.glob('2026-4 *.sfeproj')))
    target, panel = project.targets[0], project.targets[0].panels[0]
    before, expected = baseline(project, tmp_path)
    session = SessionUndo(project, lambda: {'target_id':target.target_id,'panel_id':panel.panel_id}, lambda:None)
    pdf = tmp_path/'original.pdf'; pdf.write_bytes(project.source_document_bytes)
    engine = WorkbenchEngine(); engine.document = Document(pdf)
    jobs = PanelJobs(); finished = []; messages = []
    fake = SimpleNamespace(project=project, _engine=engine, _panel_jobs=jobs,
        _active_target=target, _current_panel=lambda:panel,
        stack=SimpleNamespace(isHidden=lambda:True), _refresh_problems=lambda:None,
        statusBar=lambda:SimpleNamespace(showMessage=lambda text,*args:messages.append(text)))
    def done(result):
        assert result['pending_edit'].token is not None
        # Fault injection checks publication permissions, not extraction accuracy.
        result['candidate'].axis_groups[0].unit='must-not-publish'
        WorkbenchWindow._on_panel_job_finished(fake, result)
        finished.append(result)
    jobs.finished.connect(done)
    try:
        source_step(project, target, panel, engine)
        adopted = deepcopy(panel.to_dict())
        WorkbenchWindow._reextract_current_panel(fake, target, panel)
        until = time.monotonic()+20
        while not finished and time.monotonic()<until:
            qapp.processEvents(); time.sleep(.005)
        assert len(finished) == 1, messages
        assert finished[0].get('success') and not finished[0].get('error'), finished[0].get('error')
        assert panel.to_dict()['axis_groups'] == adopted['axis_groups']
        assert session.top_step.action == 'analysis.panel.extract'
        assert session.undo() is not None
        assert panel.to_dict() == adopted
        assert session.undo() is not None
        roundtrip(project, tmp_path, before, expected, 40)
    finally: engine.document.close()
