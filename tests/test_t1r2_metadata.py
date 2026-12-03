"""Metadata may fill independent fields, never overwrite manual coordinates or layouts."""
import copy

import pytest
from PySide6.QtWidgets import QApplication
from app.workbench.figure_schema import FigureSchema
from app.workbench.history import prepare_candidate, verify_history
from test_project_history_gui import setup_page, make_window
from test_t1r2_panels import real_target


@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])


def test_schema_response_survives_independent_edits_and_preserves_conflicts(qapp,tmp_path):
    project,page,panel=setup_page();win=make_window(project,tmp_path)
    target=project.targets[0]
    target.figure_schema=FigureSchema(metrics=[{'name':'gsw','unit':'','axis':'left'}])
    candidate=prepare_candidate(project,target)
    candidate.figure_schema.metrics[0]['unit']='mol H2O m-2 s-1'
    candidate.figure_schema.x_var={'name':'Automatic time'}
    candidate.figure_schema.replication='5'
    candidate.panels[0].series[0].name='Automatic rename'
    candidate.panels[0].series[1].name='Final'
    # A concurrent numeric correction and header edits are independent of missing unit metadata.
    point=panel.series[0].points[0];point.y_value=123.456789
    point.extra['manual_y_value']=point.y_value
    panel.point_table={'deleted':['y_value'],'headers':{'x_value':'我的时间'},'order':['x_value','series']}
    target.figure_schema.x_var={'name':'Manual time'}
    panel.series[0].name='Manual name'
    before=copy.deepcopy(panel.to_dict())
    win._on_llm_semantics_ready(candidate,{'candidate_evidence':{'schema':{'replication':'5'}}})
    assert target.figure_schema.metrics[0]['unit']=='mol H2O m-2 s-1'
    assert target.figure_schema.replication=='5'
    assert target.figure_schema.x_var=={'name':'Manual time'}
    assert panel.series[0].name=='Manual name' and panel.series[1].name=='Final'
    assert panel.series[0].points[0].to_dict()==before['series'][0]['points'][0]
    assert panel.point_table==before['point_table']
    assert verify_history(project)['valid']
    assert any(e['details'].get('outcome')=='applied_partial' for e in project.operation_history['events'])
    page.close();win.close()


def test_numeric_only_candidate_is_not_a_semantic_update(qapp,tmp_path):
    project,page,panel=setup_page();win=make_window(project,tmp_path)
    target=project.targets[0];candidate=prepare_candidate(project,target)
    before=copy.deepcopy(target.to_dict())
    candidate.panels[0].series[0].points[0].y_value=999
    win._on_llm_semantics_ready(candidate,{'candidate_evidence':{'schema':{}}})
    assert target.to_dict()==before
    page.close();win.close()


@pytest.mark.parametrize('legacy',[False,True])
def test_confirming_unchanged_series_name_protects_against_late_candidate(qapp,tmp_path,legacy):
    from app.workbench.semantic_capture import apply_proposals
    project,page,panel=setup_page();win=make_window(project,tmp_path)
    target=project.targets[0];target.figure_schema=FigureSchema()
    candidate=prepare_candidate(project,target)
    series=panel.series[0];name=series.name
    candidate.panels[0].series[0].name='Automatic rename'
    candidate.figure_schema.replication='5'
    apply_proposals(target,{'id':'human-confirmation'},[{
        'field':'series_name','value':name,'panel_id':panel.panel_id,
        'series_id':series.series_id,'evidence':'Human confirmed existing legend text'}])
    if legacy:
        for record in target.figure_schema.sources['semantic_capture'].values():
            record.pop('source',None)
    before=copy.deepcopy(series.to_dict())
    win._on_llm_semantics_ready(candidate,{'candidate_evidence':{'schema':{}}})
    assert series.to_dict()==before
    assert target.figure_schema.replication=='5'
    page.close();win.close()


@pytest.mark.parametrize('field',['isolation_bbox','plot_bbox_analysis'])
def test_changed_panel_geometry_rejects_late_schema_candidate(qapp,tmp_path,field):
    project,page,panel=setup_page();win=make_window(project,tmp_path)
    target=project.targets[0];target.figure_schema=FigureSchema()
    candidate=prepare_candidate(project,target)
    candidate.panels[0].series[0].name='Wrong region name'
    candidate.figure_schema.replication='5'
    setattr(panel,field,(10,20,300,400))
    before=copy.deepcopy(target.to_dict())
    win._on_llm_semantics_ready(candidate,{'candidate_evidence':{'schema':{}}})
    assert target.to_dict()==before
    assert project.operation_history['events'][-1]['details']['outcome']=='discarded_geometry'
    page.close();win.close()


def test_prior_manual_series_field_survives_independent_late_schema(qapp,tmp_path):
    project,page,panel=setup_page();win=make_window(project,tmp_path)
    target=project.targets[0];target.figure_schema=FigureSchema()
    series=panel.series[0]
    series.points[0].extra['manual_fields']=['series']
    before=copy.deepcopy(series.to_dict())
    candidate=prepare_candidate(project,target)
    candidate.panels[0].series[0].name='Automatic rename'
    candidate.figure_schema.replication='5'
    win._on_llm_semantics_ready(candidate,{'candidate_evidence':{'schema':{}}})
    assert series.to_dict()==before
    assert target.figure_schema.replication=='5'
    page.close();win.close()


def test_shared_external_legend_names_both_panels_by_measured_fill(real_target):
    engine,target=real_target;engine.analyze_target(target)
    import json
    json.dumps(target.to_dict(), ensure_ascii=False)
    assert len(target.panels)==2
    for panel in target.panels:
        assert {s.name for s in panel.series}=={'Initial','Final'}
        for series in panel.series:
            assert len(series.points)==4
            assert max(series.color_bgr)<90 if series.name=='Initial' else min(series.color_bgr)>130


@pytest.mark.parametrize('readings,name,unit',[
    (['A (umol m-2 s-1','A (umol m-2 s-1)'],'A','umol m-2 s-1'),
    (['Rate (mmol m-2 s-1)','Rate (mol m-2 s-1)'],'Rate',''),
    (['gsw (mol H20 m-2 s-1)','gsw (mol H20 m-2 s-1)'],'gsw',''),
    (['Height (cm)','Height (cm)'],'Height','cm'),
])
def test_rotated_title_consensus_requires_matching_valid_units(readings,name,unit):
    from app.workbench import figure_schema
    resolve=getattr(figure_schema,'rotated_title_consensus',None)
    assert callable(resolve)
    result=resolve(readings)
    assert result['name']==name and result['unit']==unit
    assert result['uncertain_unit']==(not unit)


def test_recorded_schema_unit_fills_matching_local_left_axis_only():
    from app.workbench.figure_schema import apply_llm_schema
    schema=FigureSchema(metrics=[
        {'name':'gsw','unit':'','axis':'Y(left)','panel_id':'a','axis_group_id':'ya'},
        {'name':'A','unit':'umol m-2 s-1','axis':'Y(left)','panel_id':'b','axis_group_id':'yb'}])
    apply_llm_schema(schema,{'metrics':[{'name':'gsw','unit':'mol H2O m-2 s-1','axis':'left'},
                                      {'name':'A','unit':None,'axis':'left'}]})
    assert schema.metrics[0]['unit']=='mol H2O m-2 s-1'
    assert schema.metrics[1]['unit']=='umol m-2 s-1'


def test_bitmap_ocr_unit_candidate_is_not_an_established_conversion_unit(real_target,monkeypatch):
    from app.workbench import bitmap_semantics
    from app.workbench.metric_units import series_metric
    engine,target=real_target
    monkeypatch.setattr(bitmap_semantics,'rotated_y_title',lambda *a: {
        'name':'Measured','unit':'mol m-2 s-1','uncertain_unit':False,'readings':['Measured (mol m-2 s-1)']*4})
    engine.analyze_target(target)
    for panel in target.panels:
        assert panel.group('y').label=='Measured' and panel.group('y').unit==''
        assert series_metric(target,panel,panel.series[0])['unit']==''
        assert any(w['code']=='AXIS_TITLE_UNCERTAIN' for w in panel.warnings)
