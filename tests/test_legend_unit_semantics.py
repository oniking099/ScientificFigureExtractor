"""Ten focused A-round checks. Model transport is offline, never acceptance evidence."""
from copy import deepcopy
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import Workbook

from app.workbench.models import AxisGroup, DataPoint, ExtractionTarget, Panel, Series, WorkbenchProject
from app.workbench.figure_schema import FigureSchema
from app.workbench.project_store import load_project, save_project

ROOT = Path(__file__).resolve().parents[1]
PAPERS = Path(r'D:\project\ACP文献\高亮标记PDF')


def api():
    spec = importlib.util.find_spec('app.workbench.legend_unit_semantics')
    assert spec is not None, '缺少按稳定 ID 绑定图例与逐轴审核单位的实现'
    return importlib.import_module(spec.name)


@pytest.fixture(scope='module')
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    import requests
    def forbidden(*args, **kwargs):
        raise AssertionError('本轮离线检查禁止外部请求')
    monkeypatch.setattr(requests.Session, 'request', forbidden)


def project4():
    return load_project(PAPERS/'2026-4 Vougeleka V et al.2026.sfeproj')


def numeric(target):
    result = []
    for panel in target.panels:
        axes = [(a.group_id, a.model_type, a.model_params, [t.to_dict() for t in a.ticks]) for a in panel.axis_groups]
        points = []
        for series in panel.series:
            for point in series.points:
                data = deepcopy(point.to_dict())
                data['extra'].pop('legend_semantics', None)
                table = data['extra'].get('table_values', {})
                if 'series' not in data['extra'].get('manual_fields', []):
                    table.pop('series', None)
                if not table:
                    data['extra'].pop('table_values', None)
                points.append((series.series_id, series.axis_group_id, data))
        result.append((panel.panel_id, axes, points))
    return result


def binding(panel, series, legend, *, point='', refs=None, status='supported'):
    return dict(panel_id=panel, series_id=series, point_id=point, legend_id=legend,
                status=status, evidence_refs=refs or ['figure'])


def legend(key, label, panels, *, scope='shared', refs=None):
    return dict(legend_id=key, label=label, title='', scope=scope,
                applies_to_panel_ids=panels, style={}, evidence_refs=refs or ['figure'])


def unit(panel, axis, label, value, *, status='corrected'):
    return dict(panel_id=panel, axis_group_id=axis, role='y', side='left',
                metric_raw=label, unit_raw=value, unit_display=value,
                ocr_status='present', review_status=status,
                evidence_refs=[f'axis:{panel}:{axis}'], conflicts=[])


def responses4(target):
    a, b = 'pan-9f601a13', 'pan-f41b2043'
    names = dict(target_id=target.target_id,
                 legends=[legend('green', 'CF-air', [a,b]), legend('blue', 'eO₃', [a,b])],
                 bindings=[binding(a,'ser-590c9690','green'), binding(a,'ser-c9cbd63b','blue'),
                           binding(b,'ser-97574798','green'), binding(b,'ser-ff113334','blue'),
                           binding(b,'ser-c162d9ff','green',point='pt-2cb72a80'),
                           binding(b,'ser-c162d9ff','blue',point='pt-518c0034')],
                 unresolved=[], conflicts=[])
    units = dict(target_id=target.target_id, axes=[
        unit(a,'axg-481c74b2','A','μmol CO₂ m⁻² s⁻¹'),
        unit(b,'axg-dc95cead','gs','mol H₂O m⁻² s⁻¹')])
    return names, units


def evidence(target, tmp_path, project=None):
    from app.io.document import Document
    document = None
    if project:
        path = tmp_path/'source.pdf'
        path.write_bytes(project.source_document_bytes)
        document = Document(path)
    try:
        return api().build_evidence(target, document=document,
                                    source_hash=project.document_hash if project else 'synthetic')
    finally:
        if document:
            document.close()


def run(target, bundle, responses, monkeypatch, *, reject_images=False):
    from app.semantics.llm_resolver import LLMResolver
    calls = []
    def reply(self, prompt, image_png=None, **kwargs):
        calls.append((prompt, image_png))
        if reject_images and image_png:
            self.last_error_text = 'HTTP 400: model does not support image_url input'
            return None
        return deepcopy(responses[0 if 'P8' in prompt else 1])
    monkeypatch.setattr(LLMResolver, '_chat_json', reply)
    result = api().recognize(target, bundle, {'enabled':True,'base_url':'https://invalid.test',
                              'model':'offline-fixture','max_retries':0}, {})
    return result, calls


def synthetic():
    panels = []
    for pid in ('p1','p2'):
        axis = AxisGroup(group_id=pid+'y',role='y',label='Length',unit='')
        series = Series(series_id=pid+'s',name='系列 1',axis_group_id=axis.group_id,
                        color_bgr=(50,50,50), points=[DataPoint(point_id=pid+'pt',x_value=1,y_value=5)])
        panels.append(Panel(panel_id=pid,label='a',axis_groups=[axis],series=[series]))
    return ExtractionTarget(target_id='target',figure_no='Fig. 2',panels=panels,figure_schema=FigureSchema())


def test_reject_invalid_response(tmp_path):
    t = synthetic()
    bundle = evidence(t,tmp_path)
    before = deepcopy(t.to_dict())
    invalid = {'target_id':t.target_id,'legends':[legend('l','Control',['p1'])],
               'bindings':[dict(binding('p2','p1s','l'), y_value=999)], 'unresolved':[],'conflicts':[]}
    with pytest.raises(ValueError):
        api().apply_results(t,bundle,invalid,{'target_id':t.target_id,'axes':[]})
    assert t.to_dict() == before


def test_project4_legend_units(qapp,tmp_path,monkeypatch):
    p = project4(); t = p.targets[0]
    from app.gui.pages.points_page import PointsPage
    from app.workbench.recalc import RecalcEngine
    page = PointsPage(SimpleNamespace(recalc=RecalcEngine()))
    page._target, page._panel = t,t.panels[0]
    page._reload_table()
    assert page.table.horizontalHeaderItem(0).text() == 'treatment'
    before = numeric(t)
    protected = {pt.point_id:deepcopy(pt.extra) for s in t.panels[1].series for pt in s.points
                 if 'series' in pt.extra.get('manual_fields',[])}
    bundle = evidence(t,tmp_path,p)
    result,calls = run(t,bundle,responses4(t),monkeypatch)
    assert len(calls)==2 and any('CF-air' in text and 'eO3' in text for text,_ in calls)
    assert all(images for _,images in calls), '实际提供原图，不能只有文字 prompt'
    assert result['applied'] and numeric(t)==before
    for panel in t.panels:
        page._panel=panel;page._reload_table()
        assert page.table.horizontalHeaderItem(0).text()=='treatment'
        expected_unit = 'μmol CO₂ m⁻² s⁻¹' if panel.panel_id=='pan-9f601a13' else 'mol H₂O m⁻² s⁻¹'
        headers=[page.table.horizontalHeaderItem(c).text() for c in range(page.table.columnCount())]
        assert expected_unit in headers[2] and expected_unit in headers[3]
        names=[page.table.item(r,0).text() for r in range(page.table.rowCount())]
        assert names.count('CF-air')==names.count('eO₃')==10
        for s in panel.series:
            for pt in s.points:
                if pt.point_id in protected:
                    assert pt.extra==protected[pt.point_id]
    assert t.panels[1].series[-1].points[0].extra['table_values']['series']=='CF-air'
    assert t.panels[1].series[-1].points[1].extra['table_values']['series']=='eO₃'
    page.close()


def test_project3_shared_legend(qapp,tmp_path,monkeypatch):
    p=load_project(PAPERS/'2026-3 Anselmo-Moreira F et al.2026.sfeproj');t=p.targets[0]
    a,b='pan-c930634a','pan-4a738813'
    # The same real legend may already have been recognised as a schema factor.
    # Keep the separate X-category factor; collapse only the identical legend source.
    t.figure_schema.experiment_factors = [
        {'name':'Time','levels':['Initial','Final'],'value_source':'legend',
         'series_id_map':{a:{'ser-efadcfb1':'Initial','ser-ad50e12a':'Final'},
                          b:{'ser-e1b694db':'Initial','ser-a91fbf9d':'Final'}}},
        {'name':'Exposure','levels':['C','D','O','DO'],'value_source':'x_category'}]
    names={'target_id':t.target_id,'legends':[legend('i','Initial',[a,b]),legend('f','Final',[a,b])],
           'bindings':[binding(a,'ser-efadcfb1','i'),binding(a,'ser-ad50e12a','f'),
                       binding(b,'ser-e1b694db','i'),binding(b,'ser-a91fbf9d','f')],
           'unresolved':[],'conflicts':[]}
    units={'target_id':t.target_id,'axes':[unit(a,'axg-b92ff960','gsw','mol H₂O m⁻² s⁻¹'),
                                         unit(b,'axg-012d3a3a','A','μmol m⁻² s⁻¹')]}
    before=numeric(t);bundle=evidence(t,tmp_path,p)
    result,_=run(t,bundle,(names,units),monkeypatch)
    assert result['applied'] and numeric(t)==before
    for panel in t.panels:
        values=[pt.extra['table_values']['series'] for s in panel.series for pt in s.points]
        assert values.count('Initial')==values.count('Final')==4
    assert t.panels[0].group('y').unit=='mol H₂O m⁻² s⁻¹'
    assert t.panels[1].group('y').unit=='μmol m⁻² s⁻¹'
    from app.gui.pages.points_page import PointsPage
    from app.workbench.recalc import RecalcEngine
    page=PointsPage(SimpleNamespace(recalc=RecalcEngine()))
    page._target,page._panel=t,t.panels[0]
    page._focus_mode=False;page._reload_table()
    headers=[page.table.horizontalHeaderItem(c).text() for c in range(page.table.columnCount())]
    assert headers.count('treatment')==1 and 'Time' not in headers and 'Exposure' in headers
    from app.io.exporter import build_user_sheet
    cells=[c.value for row in build_user_sheet(Workbook(),p) for c in row]
    assert 'Time' not in cells and 'Exposure' in cells and 'Initial' in cells and 'Final' in cells
    assert len(t.figure_schema.experiment_factors)==2, '只折叠投影，保留原始语义'
    page.close()


def test_local_legend_overrides_shared_scope(tmp_path):
    t=synthetic();bundle=evidence(t,tmp_path)
    names={'target_id':t.target_id,'legends':[legend('shared','Shared',['p1','p2']),
          legend('local','Local',['p2'],scope='local')],
          'bindings':[binding('p1','p1s','shared'),binding('p2','p2s','shared'),binding('p2','p2s','local')],
          'unresolved':[],'conflicts':[]}
    result=api().apply_results(t,bundle,names,{'target_id':t.target_id,'axes':[]})
    assert result['applied']
    assert t.panels[0].series[0].points[0].extra['table_values']['series']=='Shared'
    # Two applicable, contradictory sources are not an authorised local override.
    assert not t.panels[1].series[0].points[0].extra.get('table_values')
    assert any(r.get('panel_id')=='p2' and r.get('evidence_refs') for r in result['unresolved'])


def test_monochrome_ambiguous_legend(tmp_path):
    t=synthetic();bundle=evidence(t,tmp_path);before=numeric(t)
    names={'target_id':t.target_id,'legends':[legend('a','Alpha',['p1','p2']),legend('b','Beta',['p1','p2'])],
           'bindings':[binding('p1','p1s','a',status='ambiguous'),binding('p1','p1s','b',status='ambiguous')],
           'unresolved':[{'panel_id':'p1','reason':'相同黑色外观，无法区分'}],'conflicts':[]}
    result=api().apply_results(t,bundle,names,{'target_id':t.target_id,'axes':[]})
    assert not result['applied'] and result['unresolved']
    assert numeric(t)==before and not t.panels[0].series[0].points[0].extra.get('table_values')


def test_missing_ocr_dual_axis_units(tmp_path,monkeypatch):
    t=synthetic();t.panels=t.panels[:1];panel=t.panels[0]
    panel.axis_groups.append(AxisGroup(group_id='right',role='y',side='right',label='Mass'))
    t.caption='Panel p1: left Length axis unit mm; right Mass axis unit g.'
    bundle=evidence(t,tmp_path)
    units={'target_id':t.target_id,'axes':[unit('p1','p1y','Length','mm'),unit('p1','right','Mass','g')]}
    for item in units['axes']:
        item['ocr_status']='absent';item['evidence_refs'].append('caption')
    units['axes'][1]['side']='right'
    # Explicit image evidence stands in for the OCR-empty axis crops, not a numeric oracle.
    for item in bundle['evidence']:
        if item['kind']=='axis':item['has_image']=True
    bundle['images']=[b'offline-image-fixture']
    result,calls=run(t,bundle,({'target_id':t.target_id,'legends':[],'bindings':[],
                          'unresolved':[],'conflicts':[]},units),monkeypatch,reject_images=True)
    assert result['applied'] and [a.unit for a in panel.axis_groups]==['mm','g']
    assert calls[0][1] and all(images is None for _,images in calls[1:])
    assert not any(e['has_image'] for e in result['evidence'])


def test_stale_result_after_manual_edit(tmp_path):
    p=project4();t=p.targets[0];bundle=evidence(t,tmp_path,p)
    before=api().state_digest(t)
    t.panels[0].series[0].points[0].extra.setdefault('table_values',{})['series']='人工内容'
    snapshot=deepcopy(t.to_dict())
    with pytest.raises(ValueError,match='变化|失效'):
        api().apply_results(t,bundle,*responses4(t),expected_digest=before)
    assert t.to_dict()==snapshot


def test_semantic_undo_save_export(tmp_path):
    from app.workbench.history import transaction
    from app.workbench.session_undo import SessionUndo
    from app.io.exporter import build_user_sheet
    p=project4();t=p.targets[0];before=deepcopy(t.to_dict())
    undo=SessionUndo(p,lambda:dict(stage='points',target_id=t.target_id,panel_id=t.panels[0].panel_id),lambda:None)
    bundle=evidence(t,tmp_path,p)
    with transaction(p,'semantic.legend_units','human'):
        api().apply_results(t,bundle,*responses4(t))
    saved=save_project(p,tmp_path/'review.sfeproj');loaded=load_project(saved)
    assert loaded.targets[0].to_dict()==t.to_dict()
    ws=build_user_sheet(Workbook(),loaded)
    cells=[c.value for row in ws for c in row]
    assert 'treatment' in cells and 'eO₃' in cells and 'CF-air' in cells
    assert any(isinstance(c,str) and 'mol' in c and 'gs' in c for c in cells)
    values=[pt.y_value for panel in t.panels for s in panel.series for pt in s.points]
    assert all(any(isinstance(c,(int,float)) and abs(c-v)<1e-12 for c in cells) for v in values)
    undo.undo()
    assert t.to_dict()==before and not undo.can_undo


def test_manual_unit_clear_survives_recognition_and_save(tmp_path):
    from app.workbench import metric_units
    p=project4();t=p.targets[0];panel=t.panels[0];axis=panel.group('y')
    api().apply_results(t,evidence(t,tmp_path,p),*responses4(t))
    setter=getattr(metric_units,'set_manual_axis_unit',None)
    assert callable(setter), '人工清空单位必须有持久字段所有权'
    setter(t,panel,axis,'')
    result=api().apply_results(t,evidence(t,tmp_path,p),*responses4(t))
    assert axis.unit=='' and metric_units.series_metric(t,panel,panel.series[0])['unit']==''
    assert any(c['key']=='axis:'+panel.panel_id+':'+axis.group_id for c in result['candidates'])
    path=save_project(p,tmp_path/'manual_clear.sfeproj');loaded=load_project(path)
    metric_units.enrich_project_units(loaded)
    lt=loaded.targets[0];lp=lt.panels[0]
    assert lp.group('y').unit=='' and metric_units.series_metric(lt,lp,lp.series[0])['unit']==''


def test_controller_rejects_retired_scope(qapp,tmp_path):
    from PySide6.QtWidgets import QMainWindow
    from app.gui.pages.points_page import PointsPage
    from app.gui.legend_units_controller import LegendUnitsController
    from app.workbench.recalc import RecalcEngine
    from app.workbench.history import prepare_candidate
    from app.workbench.undo_job import PendingEdit
    p=project4();t=p.targets[0];before=deepcopy(t.to_dict())
    win=QMainWindow();win.project=p;win._document=object()
    win.points_page=PointsPage(SimpleNamespace(recalc=RecalcEngine()))
    win._refresh_problems=lambda:None;win._refresh_ai_status=lambda:None
    controller=LegendUnitsController(win)
    candidate=prepare_candidate(p,t)
    report=api().apply_results(candidate,evidence(candidate,tmp_path,p),*responses4(candidate))
    key=(id(p),id(t));job={'key':key,'project':p,'target':t,'candidate':candidate,
                         'edit':PendingEdit(p,'semantic.legend_units'),'document':win._document,
                         'scope':0,'report':report}
    controller.jobs[key]=job
    t._scope_revision=2  # select another panel, then return; persisted values are identical
    controller._finished(job)
    assert t.to_dict()==before and not controller.jobs
    win.points_page.close();win.close()
