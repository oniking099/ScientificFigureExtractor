"""Mechanical VLM input and completion contract; no online quality claim."""
import time
import cv2
import numpy as np
import pytest
from app.workbench.models import DataPoint, Series, Panel, ExtractionTarget
import app.vlm.autofix as module


def setup():
    image=np.full((300,400,3),255,np.uint8)
    cv2.line(image,(40,150),(350,150),(0,0,0),2)
    p=Panel(bbox_analysis=(0,0,400,300),series=[Series(points=[DataPoint(pixel_x=100,pixel_y=100),DataPoint(pixel_x=280,pixel_y=150)])])
    t=ExtractionTarget(panels=[p]);engine=type('Images',(),{'get_analysis_image':lambda self,target:image})()
    return image,t,p,engine


def response():
    return {'scope_complete':True,'inventory':{'data_object_count':2,'series_count':1},
        'judgments':[{'ref':1,'x':.25,'y':1/3,'verdict':'data_marker','confident':True,'reason':'source ink'},
                     {'ref':2,'x':.7,'y':.5,'verdict':'data_marker','confident':True,'reason':'source ink'}]}


def status(panel):
    return next(w for w in panel.warnings if w.get('code')=='VLM_REVIEW_STATUS')


def test_verifier_sends_original_ink_without_painted_markers(monkeypatch):
    image,t,p,engine=setup();seen=[]
    def call(name,xml,version,png,*args,**kw):
        seen.append((cv2.imdecode(np.frombuffer(png,np.uint8),cv2.IMREAD_COLOR),xml,version))
        return response()
    monkeypatch.setattr(module,'vlm_call',call)
    module.verify_panel(t,p,engine,{}, {})
    assert np.array_equal(seen[0][0],image)
    assert '图中已用编号圈标出' not in seen[0][1]
    assert seen[0][2]!='P5-v1'
    assert status(p)['state']=='complete'


@pytest.mark.parametrize('problem',['none','missing','duplicate','mismatch','incomplete','inventory'])
def test_incomplete_or_inconsistent_review_cannot_claim_complete(monkeypatch,problem):
    _,t,p,engine=setup();r=response()
    if problem=='none':r=None
    elif problem=='missing':r['judgments'].pop()
    elif problem=='duplicate':r['judgments']=[r['judgments'][0]]*2
    elif problem=='mismatch':r['judgments'][1]['x']=.1
    elif problem=='incomplete':r['scope_complete']=False
    elif problem=='inventory':r['inventory']['data_object_count']=3
    monkeypatch.setattr(module,'vlm_call',lambda *a,**k:r)
    module.verify_panel(t,p,engine,{}, {})
    assert status(p)['state']!='complete'


def test_budget_expiry_is_persisted_as_unfinished(monkeypatch):
    _,t,p,engine=setup()
    monkeypatch.setattr(module,'vlm_call',lambda *a,**k:pytest.fail('expired task called model'))
    module.verify_panel(t,p,engine,{}, {},deadline=time.monotonic()-1)
    assert status(p)['state']!='complete' and status(p)['reviewed']==0


@pytest.mark.parametrize('bad_ref',[1.1,True,'1',None])
def test_reference_alias_cannot_count_one_object_twice(monkeypatch,bad_ref):
    _,t,p,engine=setup();r=response()
    r['judgments'][1]=dict(r['judgments'][0],ref=bad_ref)
    monkeypatch.setattr(module,'vlm_call',lambda *a,**k:r)
    module.verify_panel(t,p,engine,{}, {})
    assert status(p)['state']!='complete'
    assert status(p)['reviewed']<=1


def test_suspect_bar_never_uses_marker_centroid_relocation(monkeypatch):
    _,t,p,engine=setup();point=p.series[0].points[0];point.extra['layer']='bar';before=(point.pixel_x,point.pixel_y)
    monkeypatch.setattr(module,'verify_panel',lambda *a,**k:[{'point':point,'series':p.series[0],'verdict':'uncertain','reason':'bar top unclear'}])
    monkeypatch.setattr(module,'_relocate',lambda *a,**k:pytest.fail('bar sent to marker relocation'))
    module.autofix_panel(t,p,engine,{}, {})
    assert (point.pixel_x,point.pixel_y)==before


def test_unresolved_bar_proposals_are_preserved_without_marker_centroid_numbers(monkeypatch):
    import app.vlm.propose as propose
    _,t,p,engine=setup();p.series=[]
    monkeypatch.setattr(propose,'vlm_call',lambda *a,**k:{'points':[{'x':.25,'y':.4}]})
    monkeypatch.setattr(propose,'snap_to_ink',lambda *a,**k:pytest.fail('bar sent to marker centroid'))
    propose.propose_for_panel(t,p,engine,{}, {},chart_hint='bar')
    assert not any(s.points for s in p.series)
    warning=next(w for w in p.warnings if w.get('code')=='VLM_BAR_CANDIDATES')
    assert warning['candidates']==[{'x':.25,'y':.4}]
