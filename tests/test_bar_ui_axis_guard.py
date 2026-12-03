"""Invalid automatic transforms must not become confirmed/exportable numbers."""
import copy
import pytest
from PySide6.QtWidgets import QApplication, QDialog
from app.gui.pages.axis_page import AxisPage
from app.workbench.models import AxisGroup, AxisTick, DataPoint, ExtractionTarget, Panel, Series, WorkbenchProject
from app.workbench.recalc import RecalcEngine, validate_axis_group
from app.workbench.engine import WorkbenchEngine
from app.workbench.project_store import save_project, load_project
from test_project_history_gui import make_window


def axis(role, positions=(0, 100), values=(0, 10), a=.1, b=0, **kw):
    return AxisGroup(role=role, ticks=[AxisTick(pixel=p, value=v, text=str(v)) for p,v in zip(positions,values)],
                     model_params={'a':a,'b':b}, **kw)


def bad_y():
    # Saved Hoshika lower subplot: preceding panel zero mixed into this axis.
    return axis('y',(1118.5,1211.5,1304,1397.5,1492.5),(0,8,6,4,2),
                a=-5.731460444902452e-5,b=4.074784095885086,
                fit_error={'r2':.0000071643,'normalized_rmse':.353552,'monotonic':False})


@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])


def test_bad_auto_axis_blanks_only_unreliable_values_retains_pixels_and_previous_candidate(tmp_path):
    x,y=axis('x'),bad_y()
    point=DataPoint(pixel_x=50,pixel_y=1397.5,x_value=5,y_value=3.99,error=.005,
                    error_pixel_upper=1350,error_pixel_lower=1586)
    RecalcEngine().recompute_point(point,x,y)
    assert point.y_value is None and point.error is None
    assert point.x_value == 5
    assert point.extra['calibration_pending'] == ['Y']
    assert point.pixel_y == 1397.5 and point.error_pixel_upper is point.error_pixel_lower is None
    assert point.extra['uncalibrated_values']['error_pixel_lower'] == 1586
    assert point.extra['uncalibrated_values']['error_pixel_upper'] == 1350
    assert point.extra['uncalibrated_values']['y_value'] == 3.99
    panel=Panel(axis_groups=[x,y],series=[Series(axis_group_id=y.group_id,points=[point])])
    path=tmp_path/'pending.sfeproj'
    save_project(WorkbenchProject(targets=[ExtractionTarget(panels=[panel])]),path)
    restored=load_project(path).targets[0].panels[0].series[0].points[0]
    assert restored.y_value is None and restored.extra['uncalibrated_values']['y_value']==3.99
    y.ticks=[AxisTick(pixel=p,value=v,text=str(v)) for p,v in [(1211.5,8),(1397.5,4),(1583.5,0)]]
    RecalcEngine().refit_axis_group(y)
    RecalcEngine().recompute_point(point,x,y)
    assert point.y_value == pytest.approx(4,abs=.01)
    assert 'calibration_pending' not in point.extra


def test_invalid_axis_keeps_explicit_human_values():
    p=DataPoint(pixel_x=50,pixel_y=1397.5,x_value=5,y_value=2.3,error=.2,source='manual',
                extra={'manual_y_value':2.3,'manual_error_value':.2})
    RecalcEngine().recompute_point(p,axis('x'),bad_y())
    assert p.y_value==2.3 and p.error==.2
    assert p.extra['calibration_pending']==['Y']


def test_non_monotonic_and_poor_fit_axes_cannot_confirm(qapp):
    engine=WorkbenchEngine(); page=AxisPage(engine)
    for y in (bad_y(), axis('y',fit_error={'r2':.4,'normalized_rmse':.2,'monotonic':True})):
        target=ExtractionTarget(panels=[Panel(axis_groups=[axis('x'),y])])
        page._target=target;page._panel=target.panels[0]
        assert not page.calibration_ready()
    page.close()


def test_auto_calibration_prompt_detects_invalid_five_tick_axis_and_can_close(qapp,tmp_path):
    target=ExtractionTarget(panels=[Panel(label='C',axis_groups=[axis('x'),bad_y()])])
    window=make_window(WorkbenchProject(targets=[target]),tmp_path)
    window._maybe_prompt_manual_calibration(target);qapp.processEvents()
    dialogs=[d for d in window.findChildren(QDialog) if d.isVisible()]
    assert dialogs
    dialogs[0].close();qapp.processEvents()
    assert not dialogs[0].isVisible()
    window.close()


@pytest.mark.parametrize('kind,vals,a,b',[('linear',(10,0),-.1,10),('log10',(1,100),.02,0)])
def test_valid_reversed_and_log_axes_remain_usable(kind,vals,a,b):
    g=axis('y',values=vals,a=a,b=b,model_type=kind)
    assert validate_axis_group(g)[0]


def adjacent_panels():
    upper=Panel(label='upper',plot_bbox_analysis=(10,0,110,100),
        axis_groups=[axis('y',(0,50,100),(20,10,0),a=-.2,b=20)])
    lower=Panel(label='lower',plot_bbox_analysis=(10,100,110,200),
        axis_groups=[axis('y',(100,125,150,175,200),(0,6,4,2,0),a=-.01,b=3)])
    return [upper,lower]


@pytest.mark.parametrize('source',['auto','v3-labels'])
def test_shared_boundary_tick_is_owned_by_valid_neighbor_and_evidence_retained(source):
    panels=adjacent_panels();engine=WorkbenchEngine()
    for panel in panels:
        for tick in panel.group('y').ticks:tick.source=source
    engine._resolve_boundary_ticks(panels)
    group=panels[1].group('y')
    assert [t.value for t in group.ticks]==[6,4,2,0]
    assert validate_axis_group(group)[0]
    record=next(w for w in panels[1].warnings if w['code']=='BOUNDARY_TICK_OWNERSHIP')
    assert record['excluded_tick']['pixel']==100
    assert record['owner_panel_id']==panels[0].panel_id


@pytest.mark.parametrize('case',['manual','confirmed','different_column','no_owner','remaining_bad','already_valid'])
def test_boundary_cleanup_requires_unambiguous_automatic_evidence(case):
    panels=adjacent_panels();upper,lower=panels;g=lower.group('y')
    if case=='manual':g.manual_model_type='linear'
    elif case=='confirmed':g.review_state='CONFIRMED'
    elif case=='different_column':upper.plot_bbox_analysis=(150,0,250,100)
    elif case=='no_owner':upper.group('y').ticks[-1].value=1
    elif case=='remaining_bad':g.ticks[2].value=8
    elif case=='already_valid':
        g.ticks=[AxisTick(pixel=p,value=v,text=str(v)) for p,v in [(100,0),(150,-2),(200,-4)]]
        g.model_params={'a':-.04,'b':4}
    before=copy.deepcopy(g.to_dict())
    WorkbenchEngine()._resolve_boundary_ticks(panels)
    assert g.to_dict()==before


def test_legacy_bad_axis_restore_and_direct_export_mask_auto_but_preserve_evidence(tmp_path):
    from openpyxl import Workbook
    from app.io.exporter import build_user_sheet,collect_user_columns
    from app.workbench.history import start_history,replay_history,verify_history
    x,y=axis('x'),bad_y()
    automatic=DataPoint(pixel_x=50,pixel_y=1397.5,x_value=5,y_value=3.99,error=.005)
    manual=DataPoint(pixel_x=50,pixel_y=1397.5,x_value=5,y_value=2.3,error=.2,source='manual')
    panel=Panel(axis_groups=[x,y],series=[Series(name='auto',axis_group_id=y.group_id,points=[automatic]),
        Series(name='human',axis_group_id=y.group_id,points=[manual])])
    project=WorkbenchProject(targets=[ExtractionTarget(panels=[panel])])
    start_history(project,'legacy_import')
    columns=collect_user_columns(project)
    col=columns['metrics'][0]['column']+1
    ws=build_user_sheet(Workbook(),project)
    assert ws.cell(5,col).value in (None,'')
    assert ws.cell(6,col).value==2.3
    assert automatic.y_value==3.99, 'export must not rewrite source evidence'
    path=save_project(project,tmp_path/'old.sfeproj')
    restored=load_project(path)
    points=[s.points[0] for s in restored.targets[0].panels[0].series]
    assert points[0].y_value is None and points[0].error is None
    assert points[0].extra['uncalibrated_values']['y_value']==3.99
    assert points[1].y_value==2.3
    assert replay_history(restored.operation_history,0)['targets'][0]['panels'][0]['series'][0]['points'][0]['y_value']==3.99
    assert verify_history(restored)['valid']
    reopened=load_project(save_project(restored,tmp_path/'guarded.sfeproj'))
    assert reopened.targets[0].panels[0].series[0].points[0].y_value is None


def test_descriptive_edit_cannot_publish_coordinates_on_disproven_axis(qapp):
    from openpyxl import Workbook
    from app.io.exporter import build_user_sheet
    from app.gui.pages.points_page import PointsPage
    from app.workbench.recalc import guard_loaded_project, point_for_export
    from app.workbench.models import ReviewState

    x, y = axis('x'), bad_y()
    s = Series(axis_group_id=y.group_id)
    panel = Panel(axis_groups=[x,y],series=[s])
    target = ExtractionTarget(panels=[panel])
    project = WorkbenchProject(targets=[target])
    page = PointsPage(WorkbenchEngine())
    page._target, page._panel = target, panel
    for state, extra, expected in (
            (ReviewState.AUTO_PASSED, {}, (None,None)),
            (ReviewState.CONFIRMED, {}, (3.99,.005)),
            (ReviewState.MANUAL_CORRECTED, {'manual_x_value':5}, (None,None)),
            (ReviewState.MANUAL_CORRECTED, {'manual_y_value':3.99}, (3.99,None)),
            (ReviewState.MANUAL_CORRECTED, {'manual_error_value':.005}, (None,.005)),
            (ReviewState.MANUAL_CORRECTED, {}, (3.99,.005))):
        p = DataPoint(pixel_x=50,pixel_y=1397.5,x_value=5,y_value=3.99,error=.005,
                      review_state=state, extra=extra)
        s.points = [p]
        before = point_for_export(panel,s,p)
        page._write_description(p,'custom:note','人工备注')
        after = point_for_export(panel,s,p)
        assert (before.y_value,before.error) == (after.y_value,after.error) == expected
        assert (p.x_value,p.y_value,p.error,p.pixel_y) == (5,3.99,.005,1397.5)
        sheet = build_user_sheet(Workbook(),project)
        assert [c.value if c.value != '' else None for c in sheet[5]][-2:] == list(expected)
        guard_loaded_project(project)
        assert (p.x_value,p.y_value,p.error) == (5,*expected)
        assert p.extra['table_values']['custom:note'] == '人工备注'
    page.close()
