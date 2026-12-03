"""Eight bounded checks. Real images/geometry; transport fixtures are NOT model acceptance."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
from copy import deepcopy
from types import SimpleNamespace
import importlib.util,json,socket
import cv2,numpy as np,pytest
from app.io.document import Document
from app.workbench.project_store import load_project,save_project
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import Panel,AxisGroup,AxisTick,ExtractionTarget
from app.workbench.recalc import RecalcEngine
from app.vlm.model_calibration import recalibrate_axes

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'测试产物/开发回归/20261107_通用定标A轮'
CONFIG=dict(enabled=True,base_url='https://offline.invalid',model='offline-contract',supports_vision=True)

@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(socket.socket,'connect',lambda *a,**k: pytest.fail('network forbidden'))
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**k: pytest.fail('network forbidden'))

@pytest.fixture
def real(tmp_path):
    project=load_project(next(OUT.glob('2026-2*.sfeproj')))
    pdf=tmp_path/'embedded.pdf';pdf.write_bytes(project.source_document_bytes)
    engine=WorkbenchEngine();engine.document=Document(pdf)
    yield project,engine,project.targets[0],project.targets[0].panels[1]
    engine.document.close()

def context_class():
    assert importlib.util.find_spec('app.vlm.calibration_context'), 'Missing evidence-first context builder'
    from app.vlm.calibration_context import CalibrationContext
    return CalibrationContext

def context(engine,target,panel,group):
    return context_class()(target,panel,group,engine)

def test_01_range_preserves_real_data_and_optional_evidence(real,tmp_path):
    project,engine,target,panel=real
    old=deepcopy(target.panels[0].to_dict())
    before=deepcopy(panel.to_dict())
    engine.confirm_panel_region(target,panel,panel.bbox_analysis)
    assert target.panels[0].to_dict()==old
    assert panel.to_dict()['axis_groups']==before['axis_groups']
    assert hasattr(panel.group('x'),'calibration_evidence')
    panel.group('x').calibration_evidence={'source':'developer-contract'}
    saved=tmp_path/'roundtrip.sfeproj';save_project(project,saved)
    assert load_project(saved).targets[0].panels[1].group('x').calibration_evidence=={'source':'developer-contract'}

def test_02_real_pdf_builds_shared_positions_without_supplied_answers(real):
    project,engine,target,panel=real
    ctx=context(engine,target,panel,panel.group('x'))
    desc=ctx.describe()
    shared=[s for s in desc['sources'] if s['kind']=='shared']
    assert shared
    source=next(s for s in shared if len(s['pairs'])==5)
    # Independent truth is asserted only here, never passed to the builder.
    expected=[288.276672,442.514547,596.473757,750.147883,904.389954]
    assert [p['receiver_pixel'] for p in source['pairs']]==pytest.approx(expected,abs=.002)
    assert max(abs(p['receiver_pixel']-p['source_pixel']) for p in source['pairs'])<.002
    assert all(c['label_bbox'][1]>1200 for c in ctx.candidates if c['source_id']==source['id'])
    assert all('PC 546' not in json.dumps(c) for c in ctx.candidates), 'Outlined PDF labels must be read, not injected'
    (OUT/'真实工程2请求证据.json').write_text(json.dumps(desc,ensure_ascii=False,indent=2),encoding='utf8')
    for i,img in enumerate(ctx.images(focused=True)):
        cv2.imencode('.png',img)[1].tofile(str(OUT/f'真实工程2输入_{i}.png'))
    # A missed glyph at the first shared receiver cannot shift all categories.
    shared_rows=[c for c in ctx.candidates if c['source_id']==source['id']]
    ctx.candidates.remove(shared_rows[0])
    data=dict(axis_id=ctx.group.group_id,role='x',side=ctx.group.side,axis_type='category',
        source_id=source['id'],shared_relation=True,
        ticks=[dict(candidate_id=c['id'],text=t) for c,t in zip(shared_rows[1:],['RP','PC 107','FC','PO'])])
    with pytest.raises(ValueError,match='类别|位置'):ctx.resolve(data)

def test_03_actual_empty_response_never_commits_and_followup_is_specific(real,monkeypatch):
    project,engine,target,panel=real
    context_class()
    evidence=json.loads((ROOT/'测试产物/问题分析/20261107_二次修复人工失败复核/只读核实结果.json').read_text(encoding='utf-8-sig'))
    actual=evidence['request_and_response']['response'];calls=[]
    def chat(self,prompt,**kwargs):
        calls.append((prompt,kwargs['image_png']))
        return deepcopy(actual)
    from app.semantics.llm_resolver import LLMResolver
    monkeypatch.setattr(LLMResolver,'_chat_json',chat)
    before=deepcopy(panel.to_dict());attempt={}
    with pytest.raises(ValueError):recalibrate_axes(target,panel,engine,CONFIG,[panel.group('x').group_id],attempt=attempt)
    assert panel.to_dict()==before
    assert len(calls)==2 and calls[0]!=calls[1]
    assert 'receiver_pixel' in calls[0][0] and '缺项补读' in calls[1][0]
    assert attempt['failure_type']=='unreadable'

def numeric_fixture():
    img=np.full((360,500,3),255,np.uint8)
    cv2.line(img,(100,30),(100,310),(0,0,0),2);cv2.line(img,(100,310),(460,310),(0,0,0),2)
    for y,text in [(60,'100'),(160,'10'),(260,'1')]:
        cv2.line(img,(90,y),(100,y),(0,0,0),2)
        cv2.putText(img,text,(40,y+6),cv2.FONT_HERSHEY_SIMPLEX,.6,(0,0,0),1)
    cv2.line(img,(95,110),(100,110),(0,0,0),1)
    panel=Panel(bbox_analysis=(20,10,480,340),axis_groups=[AxisGroup(role='y',side='left')])
    target=ExtractionTarget(panels=[panel]);engine=WorkbenchEngine();engine.get_analysis_image=lambda _:img
    return engine,target,panel

def reading(ctx,labels,axis_type='linear',**extra):
    local=[c for c in ctx.candidates if c['source_id']=='local']
    local=sorted(local,key=lambda c:c['pixel'])
    return dict(axis_id=ctx.group.group_id,role=ctx.group.role,side=ctx.group.side,axis_type=axis_type,
                ticks=[dict(candidate_id=c['id'],text=label) for c,label in zip(local,labels)],**extra)

def test_04_numeric_partial_and_two_point_type_ambiguity():
    engine,target,panel=numeric_fixture();ctx=context(engine,target,panel,panel.group('y'))
    data=reading(ctx,['100','10','1'],'log10',complete=False)
    resolved=ctx.resolve(data)
    assert len(resolved['ticks'])==3
    data['ticks']=data['ticks'][:2]
    with pytest.raises(ValueError,match='类型|尺度'):ctx.resolve(data)
    panel.group('y').manual_model_type='log10'
    assert len(ctx.resolve(data)['ticks'])==2
    # The same numeric boundary: normalize a visible exponent in program code.
    cv2.putText(ctx.evidence.gray,'x10^3',(120,24),cv2.FONT_HERSHEY_SIMPLEX,.5,0,1)
    data.update(scale_note='×10^3',scale_bbox=[115,10,190,30],coordinate_space='target_analysis')
    from app.vlm.model_calibration import _read_ticks
    resolved=ctx.resolve(data)
    ticks,_,_=_read_ticks(resolved,ctx.group,panel,ctx.image,evidence=ctx.evidence)
    assert [t.value for t in ticks]==[100000.,10000.]
    # Without a tick/grid anchor, a shifted coordinate inside a wide label box
    # is not positional evidence, even when a spine exists.
    ctx.positions=[]
    row=ctx.candidates[0];p=list(row['tick_position']);b=row['label_bbox']
    p[1]=b[3]-2
    with pytest.raises(ValueError,match='位置|控制点'):
        ctx._proposed(dict(tick_position=p,label_bbox=b),dict(coordinate_space='target_analysis'))

def test_05_right_axis_cannot_borrow_left_labels(real):
    engine,target,panel=numeric_fixture()
    panel.axis_groups.append(AxisGroup(role='y',side='right'))
    ctx=context(engine,target,panel,panel.axis_groups[1])
    assert not [c for c in ctx.candidates if c['source_id']=='local' and c['label_bbox'][0]<100]
    assert not [s for s in ctx.sources if s['kind']=='shared' and s.get('confirmed')]
    project,engine,target,panel=real
    ctx=context(engine,target,panel,panel.group('x'))
    source=next(s for s in ctx.sources if s['kind']=='shared')
    source['origin_in_analysis']=[-100,-100]  # another same-page selection, no human consent
    data=dict(axis_id=ctx.group.group_id,role='x',side=ctx.group.side,axis_type='category',source_id=source['id'],shared_relation=True,
        ticks=[dict(candidate_id=c['id'],text=t) for c,t in zip([c for c in ctx.candidates if c['source_id']==source['id']],['PC 546','RP','PC 107','FC','PO'])])
    with pytest.raises(ValueError,match='来源|图组'):ctx.resolve(data)

def test_06_manual_constraints_and_stale_dependency_transaction(real,tmp_path,monkeypatch):
    project,engine,target,panel=real
    ctx=context(engine,target,panel,panel.group('y'))
    result=ctx.resolve(reading(ctx,['25','20','15','10','5','0'],'linear'))
    from app.vlm.model_calibration import _read_ticks,_merge_manual
    ticks,kind,_=_read_ticks(result,panel.group('y'),panel,engine.get_analysis_image(target),evidence=ctx.evidence)
    assert kind=='linear'
    locked=deepcopy(ticks[0]);locked.source='manual';locked.value+=1
    panel.group('y').ticks=[locked]
    with pytest.raises(ValueError,match='人工'): _merge_manual(panel.group('y'),ticks)
    panel.group('y').ticks=[]
    # Recognition fixture only: the real PDF supplied all input geometry. This
    # verifies the complete submit/math contract, never model reading accuracy.
    from app.semantics.llm_resolver import LLMResolver
    import re
    calls=[]
    def contract_response(self,prompt,**kwargs):
        desc=json.loads(re.search(r'<context>(.*?)</context>',prompt,re.S)[1])
        role=desc['role'];calls.append(role)
        source=next(s['id'] for s in desc['sources'] if s['kind']==('shared' if role=='x' else 'local'))
        candidates=sorted([c for c in desc['candidates'] if c['source_id']==source],key=lambda c:c['pixel'])
        labels=['PC 546','RP','PC 107','FC','PO'] if role=='x' else ['25','20','15','10','5','0']
        assert len(candidates)==len(labels)
        rows=[dict(candidate_id=c['id'],text=t) for c,t in zip(candidates,labels)]
        if role=='x':
            if calls.count('x')==1:rows=rows[:-1]
            else:
                assert desc['missing_candidate_ids']==[rows[-1]['candidate_id']]
                assert len(desc['previous_readings'])==4
                rows=rows[-1:]
        return dict(axis_id=desc['axis_id'],role=role,side=desc['side'],axis_type='category' if role=='x' else 'linear',
            source_id=source,shared_relation=role=='x',ticks=rows)
    monkeypatch.setattr(LLMResolver,'_chat_json',contract_response)
    old_group=deepcopy(target.panels[0].to_dict())
    candidate=recalibrate_axes(target,panel,engine,CONFIG,[g.group_id for g in panel.axis_groups])
    assert calls==['x','x','y']
    from app.workbench.recalc import axis_model_of,validate_axis_group
    assert all(validate_axis_group(g)[0] for g in candidate.axis_groups)
    for t in candidate.group('y').ticks:
        assert abs(axis_model_of(candidate.group('y')).pixel_to_value(t.pixel)-t.value)<.02
    assert target.panels[0].to_dict()==old_group and not panel.group('x').ticks
    calls.clear()
    with pytest.raises(ValueError,match='取消'):
        recalibrate_axes(target,panel,engine,CONFIG,[g.group_id for g in panel.axis_groups],cancelled=lambda:bool(calls))
    assert calls==['x'] and not panel.group('x').ticks
    from app.gui.panel_jobs import calibration_dependencies,apply_panel_result
    dep=calibration_dependencies(target)
    ref=target.panels[0].axis_groups[0]
    old_params=deepcopy(ref.model_params)
    ref.model_params['a']=float(ref.model_params.get('a',0))+1
    assert calibration_dependencies(target)!=dep
    ref.model_params=old_params
    before=deepcopy(panel.to_dict())
    target.panels[0].axis_groups[0].label='Edited while model was running'
    payload=dict(project=project,target=target,panel=panel,before=before,candidate=candidate,
        operation='model_calibrate',success=True,context={},reference_dependencies=dep)
    assert apply_panel_result(project,payload) is False
    assert panel.to_dict()==before
    target.panels[0].axis_groups[0].label=dep[target.panels[0].panel_id]['axis_groups'][0]['label']
    from app.workbench.history import checkpoint,replay_history
    checkpoint(project,'state.sync','system')
    assert apply_panel_result(project,payload)
    saved=tmp_path/'transaction.sfeproj';save_project(project,saved)
    reopened=load_project(saved)
    assert reopened.targets[0].panels[1].to_dict()==panel.to_dict()
    events=project.operation_history['events']
    n=next(i for i in reversed(range(len(events))) if events[i]['action']=='analysis.panel.model_calibrate')
    assert replay_history(project.operation_history,n)['targets'][0]['panels'][1]==before

def normal_case(number,tmp_path):
    from openpyxl import Workbook
    from app.io.exporter import build_user_sheet
    base=json.loads((OUT/f'工程{number}基线.json').read_text(encoding='utf8'))
    project=load_project(next(OUT.glob(f'2026-{number} *.sfeproj')))
    assert [p.to_dict() for t in project.targets for p in t.panels]==base['before']
    for t in project.targets:
        for p in t.panels:RecalcEngine().recompute_panel(p)
    assert [p.to_dict() for t in project.targets for p in t.panels]==base['recalculated']
    book=Workbook();build_user_sheet(book,project)
    assert [list(r) for r in book.worksheets[0].values]==base['rows']
    save_project(project,tmp_path/f'project{number}.sfeproj');book.save(tmp_path/f'project{number}.xlsx')

def test_07_project3_original_measurement_and_export_path(tmp_path):normal_case(3,tmp_path)
def test_08_project4_original_measurement_and_export_path(tmp_path):normal_case(4,tmp_path)
