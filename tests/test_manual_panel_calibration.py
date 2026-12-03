"""Independent manual geometry/calibration, sharing the existing data model."""
import copy
import numpy as np
import pytest

from app.workbench.engine import WorkbenchEngine
from app.workbench.models import AxisGroup, CropTransform, DataPoint, ExtractionTarget, Panel, WorkbenchProject


def blank_target(monkeypatch):
    engine = WorkbenchEngine()
    target = ExtractionTarget(extraction_mode='manual', bbox_pt=(10,20,154,164))
    target.transform = CropTransform(page_no=1, bbox_pt=target.bbox_pt, dpi=300)
    target._analysis_image = np.full((600,600,3),255,dtype=np.uint8)
    def forbidden(*args, **kwargs):
        raise AssertionError('manual structure invoked image recognition')
    for name in ('analyze_target','_ocr_page','_pdf_text_items','_reextract_panel'):
        monkeypatch.setattr(engine,name,forbidden)
    return engine,target


def initialize(engine,target):
    method = getattr(engine,'initialize_manual_target',None)
    assert callable(method), 'manual target initializer is missing'
    return method(target)


def add_panel(engine,target,box,label='b'):
    method = getattr(engine,'add_manual_panel',None)
    assert callable(method), 'manual panel creator is missing'
    return method(target,box,label)


def test_blank_manual_target_has_empty_axes_and_bound_series_without_recognition(monkeypatch):
    engine,target=blank_target(monkeypatch)
    before_transform=copy.deepcopy(target.to_dict()['transform'])
    assert initialize(engine,target) is target
    assert len(target.panels)==1
    panel=target.panels[0]
    assert panel.bbox_analysis==(0,0,600,600)
    assert [(g.role,g.side) for g in panel.axis_groups]==[('x','bottom'),('y','left')]
    assert all(g.ticks==[] and g.model_params=={} and g.manual_model_type=='linear'
               for g in panel.axis_groups)
    assert len(panel.series)==1 and panel.series[0].points==[]
    assert panel.series[0].axis_group_id==panel.group('y','left').group_id
    assert target.to_dict()['transform']==before_transform


def test_manual_panels_have_distinct_ids_and_share_unchanged_image_coordinates(monkeypatch):
    engine,target=blank_target(monkeypatch); initialize(engine,target)
    first=copy.deepcopy(target.panels[0].to_dict())
    image=target._analysis_image
    panel=add_panel(engine,target,(320,30,580,570),'B')
    assert panel is target.panels[1] and panel.label=='B'
    assert panel.bbox_analysis==(320,30,580,570)
    assert target.panels[0].to_dict()==first
    assert target._analysis_image is image
    assert target.panels[0].panel_id!=panel.panel_id
    assert {g.group_id for g in target.panels[0].axis_groups}.isdisjoint(
        {g.group_id for g in panel.axis_groups})
    assert panel.series[0].axis_group_id==panel.group('y','left').group_id


@pytest.mark.parametrize('bounds',[(0,0,0,50),(30,40,20,60),(-1,0,50,50),
    (0,0,601,600),(0,0,float('nan'),500),(0,0,50)])
def test_invalid_new_panel_bounds_are_atomic(monkeypatch,bounds):
    engine,target=blank_target(monkeypatch); initialize(engine,target)
    before=copy.deepcopy(target.to_dict())
    with pytest.raises(ValueError,match='范围'):
        add_panel(engine,target,bounds)
    assert target.to_dict()==before


def test_initializer_cannot_convert_or_clear_existing_target(monkeypatch):
    engine,target=blank_target(monkeypatch)
    target.extraction_mode='auto'
    assert callable(getattr(engine,'initialize_manual_target',None))
    before=copy.deepcopy(target.to_dict())
    with pytest.raises(ValueError): engine.initialize_manual_target(target)
    assert target.to_dict()==before
    target.extraction_mode='manual'; target.panels=[Panel(label='existing')]
    before=copy.deepcopy(target.to_dict())
    with pytest.raises(ValueError): engine.initialize_manual_target(target)
    assert target.to_dict()==before


def test_manual_model_intent_roundtrips_without_changing_old_axis_wire_shape(monkeypatch):
    old=AxisGroup()
    assert getattr(old,'manual_model_type',None)==''
    assert 'manual_model_type' not in old.to_dict()
    assert AxisGroup.from_dict(old.to_dict()).to_dict()==old.to_dict()
    engine,target=blank_target(monkeypatch); initialize(engine,target)
    saved=target.to_dict(); restored=ExtractionTarget.from_dict(saved)
    assert restored.to_dict()==saved
    assert all(g.manual_model_type=='linear' for g in restored.panels[0].axis_groups)


def update_bounds(engine,target,panel,bounds):
    method=getattr(engine,'update_manual_panel_bounds',None)
    assert callable(method), 'manual panel bounds editor is missing'
    return method(target,panel,bounds)


def test_manual_crop_preserves_all_coordinates_values_and_axes_and_reports_outside(monkeypatch):
    engine,target=blank_target(monkeypatch); initialize(engine,target)
    panel=target.panels[0]
    panel.series[0].points=[DataPoint(pixel_x=100,pixel_y=200,x_value=17,y_value=37,
        error=4,error_pixel_upper=150,source='manual'),
        DataPoint(pixel_x=500,pixel_y=500,x_value=88,y_value=99,source='manual')]
    panel.warnings=[{'code':'KEEP_ME','level':'WARNING','message':'existing warning'}]
    before_series=copy.deepcopy([s.to_dict() for s in panel.series])
    before_axes=copy.deepcopy([g.to_dict() for g in panel.axis_groups])
    before_transform=copy.deepcopy(target.to_dict()['transform'])
    stats=engine.apply_panel_crop(target,panel,(50,50,300,400))
    assert stats.get('manual_geometry') is True and stats['outside_points']==1
    assert panel.bbox_analysis==panel.isolation_bbox==panel.plot_bbox_analysis==(50,50,300,400)
    assert [s.to_dict() for s in panel.series]==before_series
    assert [g.to_dict() for g in panel.axis_groups]==before_axes
    assert target.to_dict()['transform']==before_transform
    warning=next(w for w in panel.warnings if w['code']=='MANUAL_POINTS_OUTSIDE_PANEL')
    assert warning['point_ids']==[panel.series[0].points[1].point_id]
    # Expansion is allowed in the fixed target image, not clamped to the old panel.
    engine.apply_panel_crop(target,panel,(0,0,600,600))
    assert panel.warnings==[{'code':'KEEP_ME','level':'WARNING','message':'existing warning'}]
    assert [s.to_dict() for s in panel.series]==before_series


def test_manual_crop_with_no_ticks_and_no_points_does_not_require_reextraction(monkeypatch):
    engine,target=blank_target(monkeypatch); initialize(engine,target)
    panel=target.panels[0]
    stats=engine.apply_panel_crop(target,panel,(80,50,500,550))
    assert stats['removed']==0 and stats['outside_points']==0
    assert panel.bbox_analysis==(80,50,500,550)
    assert panel.series[0].points==[] and all(g.ticks==[] for g in panel.axis_groups)


@pytest.mark.parametrize('bounds',[(0,0,601,500),(0,0,0,500),(0,0,float('inf'),500),(10,20,5,40)])
def test_invalid_manual_bounds_do_not_change_existing_structure(monkeypatch,bounds):
    engine,target=blank_target(monkeypatch); initialize(engine,target)
    before=copy.deepcopy(target.to_dict())
    assert callable(getattr(engine,'update_manual_panel_bounds',None))
    with pytest.raises(ValueError,match='范围'):
        update_bounds(engine,target,target.panels[0],bounds)
    assert target.to_dict()==before


def test_bounds_cannot_edit_a_panel_from_another_target(monkeypatch):
    engine,target=blank_target(monkeypatch); initialize(engine,target)
    foreign=copy.deepcopy(target.panels[0]); before=copy.deepcopy(foreign.to_dict())
    assert callable(getattr(engine,'update_manual_panel_bounds',None))
    with pytest.raises(ValueError,match='当前目标'):
        update_bounds(engine,target,foreign,(50,50,400,400))
    assert foreign.to_dict()==before


def test_shared_crop_button_records_manual_geometry_without_claiming_reextraction(monkeypatch):
    from PySide6.QtCore import QRectF
    from PySide6.QtWidgets import QApplication
    from app.gui.pages.axis_page import AxisPage
    from app.workbench.history import start_history,verify_history
    app=QApplication.instance() or QApplication([])
    engine,target=blank_target(monkeypatch); initialize(engine,target)
    project=WorkbenchProject(targets=[target]); start_history(project,'test_start')
    page=AxisPage(engine); page._history_project_provider=lambda:project
    page.load_panel(target,target.panels[0])
    messages=[]; monkeypatch.setattr(page,'_page_status',lambda message,*a:messages.append(message))
    page.btn_confirm_crop.click()
    page._on_crop_edited(QRectF(20,30,400,500))
    page.btn_confirm_crop.click()
    assert target.panels[0].bbox_analysis==(20,30,420,530)
    assert page.btn_confirm_crop.isEnabled() and not page.btn_confirm_crop.isChecked()
    assert messages and all('重新取点' not in message for message in messages)
    assert project.operation_history['events'][-1]['action']=='panel.reframe'
    assert verify_history(project)['valid']
    page.deleteLater()


# Draft only: appended to the node tests after T02/B passes all gates.
from app.workbench.models import AxisTick, ReviewState
from app.workbench.recalc import RecalcEngine
import app.workbench.recalc as recalc_module


def manual_axis(role='x', model='linear', pairs=((100,0),(500,40))):
    return AxisGroup(role=role, side='bottom' if role=='x' else 'left',
        manual_model_type=model, ticks=[AxisTick(pixel=p,value=v,text=str(v),source='manual')
                                      for p,v in pairs])


def test_axis_edit_and_point_value_edit_recompute_selected_error(manual_page, tmp_path):
    from app.gui.pages.points_page import PointsPage
    from app.workbench.project_store import save_project_pair, load_project
    from app.workbench.session_undo import SessionUndo
    from openpyxl import load_workbook
    page, project, _ = manual_page
    panel = page._panel
    x, y = panel.group('x'), panel.group('y')
    x.ticks = manual_axis().ticks
    y.ticks = manual_axis('y', pairs=((100,20),(300,0))).ticks
    series = panel.series[0]
    point = DataPoint(pixel_x=200, pixel_y=200, error_pixel_upper=180)
    series.points = [point]
    for axis in (x,y):
        page._engine.recalc.refit_axis_group(axis)
    page._engine.recalc.recompute_panel(panel)
    assert (point.y_value, point.error) == pytest.approx((10,2))
    page.load_panel(page._target,panel)
    table = page._group_widgets[y.group_id]['table']
    row = next(i for i in range(table.rowCount()) if table.item(i,2).text() == '20')
    table.item(row,2).setText('40')
    assert (point.pixel_y,point.y_value,point.error) == pytest.approx((200,20,4))
    pp = PointsPage(page._engine)
    pp._history_project_provider = lambda: project
    pp.load_panel(page._target,panel)
    pp.table.item(0,pp._table_fields.index('y_value')).setText('18')
    assert (point.pixel_y,point.y_value,point.error) == pytest.approx((210,18,6))
    undo = SessionUndo(project, dict, lambda:None)
    table.item(row,2).setText('20')
    assert (point.pixel_y,point.y_value,point.error) == pytest.approx((120,18,6))
    undo.undo()
    assert (point.pixel_y,point.y_value,point.error) == pytest.approx((210,18,6))
    path, xlsx = save_project_pair(project,tmp_path/'recalc.sfeproj')
    saved = load_project(path).targets[0].panels[0].series[0].points[0]
    assert (saved.pixel_y, saved.y_value, saved.error) == pytest.approx((210,18,6))
    book = load_workbook(xlsx, read_only=True)
    try:
        assert any(any(isinstance(v,(float,int)) and v == pytest.approx(6) for v in r)
                   for r in book.active.iter_rows(min_row=5,values_only=True))
    finally:
        book.close()
    pp.close()


def test_quantitative_y_repair_preserves_measured_pixels_and_overrides(tmp_path):
    import json
    from pathlib import Path
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from app.gui.pages.axis_page import AxisPage
    from app.workbench.project_store import load_project, materialize_project_source

    root = Path(__file__).parents[1]
    folder = root/'测试产物/人工验收/20261119_01_人工编辑联动与单误差/原始副本'
    project = load_project(next(folder.rglob('2026-80 *.sfeproj')))
    oracle = json.loads((root/'测试产物/问题分析/20261119_工程80全工程核查/原图逐柱核对.json').read_text('utf-8'))
    geometry = json.loads((root/'测试产物/问题分析/20261119_工程80全工程核查/框范围与定标位置核对.json').read_text('utf-8'))
    dpi = oracle['工程分析DPI']
    top = oracle['PDF中原始栅格位置pt'][1]
    crop = oracle['工作区框选pt'][1]
    scale = (oracle['PDF中原始栅格位置pt'][3]-top)/oracle['原图内嵌栅格大小'][1]
    def analysis_y(row):
        return (top + (row+.5)*scale-crop)*dpi/72
    app = QApplication.instance() or QApplication([])
    engine = WorkbenchEngine()
    engine.load_document(materialize_project_source(project,tmp_path/'source'))
    page = AxisPage(engine)
    target = project.targets[0]
    original = {p.panel_id:copy.deepcopy(p.to_dict()) for p in target.panels}
    observed = []
    centre_distances = []
    cap_count = 0
    for physical in (p for p in oracle['各物理面板'] if p['原组号'] in (4,5)):
        panel = next(p for p in target.panels if p.panel_id == physical['工程组ID'])
        page.load_panel(target,panel)
        y = panel.group('y')
        assert '20→0' in page._group_widgets[y.group_id]['conf'].text()
        refs = next(r['刻度核对'] for r in geometry['逐组记录'] if r['id']==panel.panel_id)
        saved_ticks = {t.text:t for t in y.ticks}
        table = page._group_widgets[y.group_id]['table']
        if physical['原组号'] == 4:
            for label in ('15','5'):
                tick = saved_ticks[label]
                reference = next(r for r in refs if r['文字']==label)['原图核对行']
                row = next(i for i in range(table.rowCount()) if table.item(i,0).data(Qt.UserRole)==tick.tick_id)
                corrected = analysis_y(sum(reference)/2)
                table.item(row,1).setText(str(corrected))
                assert tick.pixel == corrected and tick in y.ticks
            assert len(target.panels) == len(original) and page._panel is panel
        # Only the two extremes define the initial fit. The three inner ticks are independent checks.
        for name in ('5','10','15'):
            page._remove_tick(y,saved_ticks[name])
        for name in ('0','20'):
            tick = saved_ticks[name]
            row = next(i for i in range(table.rowCount()) if table.item(i,0).data(Qt.UserRole)==tick.tick_id)
            reference = next(r for r in refs if r['文字']==name)['原图核对行']
            table.item(row,1).setText(str(analysis_y(sum(reference)/2)))
        page._set_model_type(y,'linear')
        assert page._panel is panel and len(target.panels) == len(original)
        model = recalc_module.axis_model_of(y)
        for label in ('5','10','15'):
            lo,hi = next(r for r in refs if r['文字']==label)['原图核对行']
            estimate = model.value_to_pixel(float(label))
            assert analysis_y(lo-.5) <= estimate <= analysis_y(hi+.5)
        for bar in physical['逐柱']:
            point = next(p for s in panel.series for p in s.points if p.point_id==bar['工程点ID'])
            assert (point.pixel_x,point.pixel_y) == tuple(bar['工程点像素'])
            row = ((point.pixel_y*72/dpi+crop-top)/scale)-.5
            expected = (283.5-row)*20/(283.5-24.5)
            assert point.y_value == pytest.approx(expected,abs=1e-6)
            low,high = bar['原图柱顶墨线行区间']
            distance = max(low-row, row-high, 0)
            centre_distances.append(distance)
            assert distance <= 1.5  # outer edge of the inked pixel + one native pixel
            if point.error_pixel_upper is not None or point.error_pixel_lower is not None:
                cap = point.error_pixel_upper if point.error_pixel_upper is not None else point.error_pixel_lower
                cap_count += 1
                assert point.error == pytest.approx(abs((cap-point.pixel_y)*model.a))
            observed.append(point.point_id)
    assert len(set(observed)) == 12 and cap_count == 4
    assert sum(d <= 1 for d in centre_distances) == 11
    changed = {p['工程组ID'] for p in oracle['各物理面板'] if p['原组号'] in (4,5)}
    assert all(p.to_dict() == original[p.panel_id] for p in target.panels if p.panel_id not in changed)
    page.close()


def test_rebind_selected_series_recalculates_only_its_y_values(manual_page):
    from app.gui.pages.points_page import PointsPage
    from app.workbench.models import Series
    page, project, _ = manual_page
    panel = page._panel
    x, left = panel.group('x'), panel.group('y')
    x.ticks = manual_axis().ticks
    left.ticks = manual_axis('y',pairs=((100,20),(300,0))).ticks
    right = manual_axis('y',pairs=((100,40),(300,0)))
    right.side = 'right'
    panel.axis_groups.append(right)
    for axis in panel.axis_groups:
        page._engine.recalc.refit_axis_group(axis)
    chosen = panel.series[0]
    chosen.points = [DataPoint(pixel_x=200,pixel_y=200,x_value=9,y_value=10,error_pixel_upper=180)]
    other = Series(name='neighbour',axis_group_id=right.group_id,points=[DataPoint(pixel_y=200,y_value=17)])
    panel.series.append(other)
    before = copy.deepcopy(other.to_dict())
    pp = PointsPage(page._engine)
    pp.load_panel(page._target,panel)
    pp._rebind_series([chosen.series_id], right)
    point = chosen.points[0]
    assert chosen.axis_group_id == right.group_id
    assert (point.pixel_y,point.y_value,point.error,point.x_value) == pytest.approx((200,20,4,9))
    assert other.to_dict() == before
    pp.close()


def valid_axis(group):
    validator=getattr(recalc_module,'validate_axis_group',None)
    assert callable(validator), 'manual calibration validator is missing'
    return validator(group)


@pytest.mark.parametrize('model,pairs,expected',[
    ('linear',((100,0),(500,40)),20),
    ('linear',((100,40),(500,0)),20),
    ('log10',((100,1),(500,10000)),100),
    ('ln',((100,1),(500,54.598150033144236)),7.38905609893065),
])
def test_manual_model_intent_and_independent_numeric_oracles(model,pairs,expected):
    recalc=RecalcEngine(); x=manual_axis(model=model,pairs=pairs)
    y=manual_axis('y',pairs=((100,100),(500,0)))
    recalc.refit_axis_group(x); recalc.refit_axis_group(y)
    assert valid_axis(x)==(True,'') and valid_axis(y)==(True,'')
    assert x.model_type==x.manual_model_type==model
    point=DataPoint(pixel_x=300,pixel_y=300,error_pixel_upper=260)
    recalc.recompute_point(point,x,y)
    assert point.x_value==pytest.approx(expected,rel=1e-9,abs=1e-12)
    assert point.y_value==pytest.approx(50,rel=1e-9,abs=1e-12)
    assert point.error==pytest.approx(10,rel=1e-9,abs=1e-12)
    assert point.error_pixel_upper == 260 and point.error_lower is point.error_upper is None
    restored=AxisGroup.from_dict(x.to_dict())
    recalc.refit_axis_group(restored)
    assert restored.model_type==model and valid_axis(restored)[0]


@pytest.mark.parametrize('model,pairs',[
    ('linear',()),('linear',((100,0),)),('linear',((100,0),(100,40))),
    ('linear',((100,5),(500,5))),('linear',((100,0),(500,None))),
    ('linear',((100,0),(500,float('nan')))),
    ('linear',((100,0),(float('inf'),40))),
    ('linear',((100,0),(300,40),(500,20))),
    ('log10',((100,0),(500,100))),('ln',((100,-1),(500,100))),
])
def test_invalid_manual_calibration_clears_stale_fit_but_preserves_stored_values(model,pairs):
    recalc=RecalcEngine(); bad=manual_axis(model=model,pairs=pairs)
    bad.model_params={'a':3,'b':7}; bad.model_type=model
    assert valid_axis(bad)[0] is False
    recalc.refit_axis_group(bad)
    assert bad.model_params=={} and bad.review_state==ReviewState.FORCED_REVIEW
    assert bad.model_type==model
    y=manual_axis('y',pairs=((100,100),(500,0))); recalc.refit_axis_group(y)
    old=DataPoint(pixel_x=300,pixel_y=300,x_value=19,y_value=49,error=8,
                  error_pixel_upper=260)
    recalc.recompute_point(old,bad,y)
    assert (old.x_value,old.y_value,old.error)==(19,49,8)
    assert old.review_state==ReviewState.FORCED_REVIEW
    fresh=DataPoint(pixel_x=300,pixel_y=300)
    recalc.recompute_point(fresh,bad,y)
    assert fresh.x_value is None and fresh.y_value is None


def test_explicit_model_choice_survives_add_delete_move_and_reopen():
    recalc=RecalcEngine(); group=manual_axis(pairs=((100,1),(500,10000)))
    recalc.refit_axis_group(group,force_type='log10')
    assert group.manual_model_type=='log10'
    group.ticks.append(AxisTick(pixel=300,value=100,text='100',source='manual'))
    recalc.refit_axis_group(group)
    assert group.model_type=='log10'
    group.ticks.pop(); group.ticks[1].pixel=600
    recalc.refit_axis_group(group)
    point=DataPoint(pixel_x=350,pixel_y=300)
    y=manual_axis('y'); recalc.refit_axis_group(y)
    recalc.recompute_point(point,group,y)
    assert point.x_value==pytest.approx(100,rel=1e-9)
    group.ticks.pop(); recalc.refit_axis_group(group)
    assert group.model_type=='log10' and not valid_axis(group)[0]


def test_explicit_category_keeps_label_position_mapping_even_when_labels_are_numeric():
    group=manual_axis(model='category',pairs=((500,2026),(100,2021),(300,2024)))
    RecalcEngine().refit_axis_group(group)
    assert valid_axis(group)[0] and group.model_type=='category'
    assert [(t.pixel,t.value,t.text,t.kind) for t in group.ticks]==[
        (100,0,'2021','category'),(300,1,'2024','category'),(500,2,'2026','category')]
    from app.io.exporter import _point_x_for_export
    panel=Panel(axis_groups=[group])
    assert _point_x_for_export(panel,DataPoint(pixel_x=300,x_value=1))=='2024'


def test_automatic_coordinate_refit_force_does_not_become_a_human_choice():
    # The automatic engine uses force_type for coordinate shifts and log rescue.
    group=manual_axis(pairs=((100,1),(500,10000))); group.manual_model_type=''
    for tick in group.ticks: tick.source='auto'
    RecalcEngine().refit_axis_group(group,force_type='log10')
    assert group.model_type=='log10' and group.manual_model_type==''
    assert 'manual_model_type' not in group.to_dict()


@pytest.fixture
def manual_page(monkeypatch):
    from PySide6.QtWidgets import QApplication
    from app.gui.pages.axis_page import AxisPage
    from app.workbench.history import start_history
    app=QApplication.instance() or QApplication([])
    engine,target=blank_target(monkeypatch); initialize(engine,target)
    project=WorkbenchProject(targets=[target]); start_history(project,'test_start')
    page=AxisPage(engine); page._history_project_provider=lambda:project
    page.load_panel(target,target.panels[0]); messages=[]
    monkeypatch.setattr(page,'_page_status',lambda message,*a:messages.append(message))
    yield page,project,messages
    page.deleteLater()


def test_blank_and_invalid_axes_cannot_be_confirmed(manual_page):
    page,project,messages=manual_page; emitted=[]
    page.confirmed.connect(lambda:emitted.append(True))
    page.btn_confirm.click()
    assert emitted==[] and messages and '定标' in messages[-1]
    panel=page._panel
    for group in panel.axis_groups:
        group.ticks=manual_axis(group.role).ticks
        page._engine.recalc.refit_axis_group(group)
    page.btn_confirm.click()
    assert emitted==[True] and all(g.review_state==ReviewState.CONFIRMED for g in panel.axis_groups)


def test_loading_auto_axes_never_records_a_manual_model_choice(manual_page):
    page,project,messages=manual_page
    group=manual_axis(model='log10',pairs=((100,1),(500,10000)))
    page._engine.recalc.refit_axis_group(group); group.manual_model_type=''
    page._target.extraction_mode='auto'; page._panel.axis_groups=[group]
    before=copy.deepcopy(group.to_dict())
    page.load_panel(page._target,page._panel)
    assert group.to_dict()==before
    combo=page._group_widgets[group.group_id]['model_combo']
    combo.textActivated.emit('log10')
    assert group.manual_model_type=='log10'


def test_manual_tick_value_edit_retains_the_human_pixel_coordinate(manual_page):
    page,project,messages=manual_page; group=page._panel.group('x')
    group.ticks=manual_axis(pairs=((100,0),(300,20),(500,40))).ticks
    page._engine.recalc.refit_axis_group(group); page.load_panel(page._target,page._panel)
    page._group_widgets[group.group_id]['table'].item(1,2).setText('22')
    assert [(t.pixel,t.value) for t in group.ticks]==[(100,0),(300,22),(500,40)]


def test_manual_tick_input_rejects_nonnumeric_text_and_uses_explicit_click_mode(manual_page,monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    page,project,messages=manual_page; group=page._panel.group('x')
    monkeypatch.setattr(QInputDialog,'getItem',lambda *a,**k:('X 轴',True))
    monkeypatch.setattr(QInputDialog,'getText',lambda *a,**k:('not-a-number',True))
    page.btn_add_tick.setChecked(True)
    assert page.image_view._click_mode is True
    page._on_image_click(100,200)
    assert group.ticks==[] and messages


def test_panel_creation_rename_delete_and_axis_controls_are_available(manual_page,monkeypatch):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QInputDialog
    from app.workbench.history import verify_history
    page,project,messages=manual_page
    assert callable(getattr(page,'_start_manual_panel',None))
    assert callable(getattr(page,'_on_manual_panel_selected',None))
    assert callable(getattr(page,'_rename_manual_panel',None))
    assert callable(getattr(page,'_delete_manual_panel',None))
    assert callable(getattr(page,'_add_axis',None))
    assert callable(getattr(page,'_delete_axis',None))
    monkeypatch.setattr(QInputDialog,'getText',lambda *a,**k:('B',True))
    page._start_manual_panel()
    assert page.image_view._rubber_mode and not page.image_view._click_mode
    page._on_manual_panel_selected(320,30,580,570)
    assert len(page._target.panels)==2 and page._panel.label=='B'
    assert page._panel.bbox_analysis==(320,30,580,570)
    assert not page.image_view._rubber_mode
    monkeypatch.setattr(QInputDialog,'getText',lambda *a,**k:('changed',True))
    panel_id=page._panel.panel_id; page._rename_manual_panel()
    assert page._panel.label=='changed' and page._panel.panel_id==panel_id
    monkeypatch.setattr(QInputDialog,'getItem',lambda parent,title,label,items,*a:(items[0],True))
    page._add_axis()
    right=page._panel.group('y','right')
    assert right is not None and right.ticks==[] and right.manual_model_type=='linear'
    page.tabs.setCurrentIndex(page._panel.axis_groups.index(right)); page._delete_axis()
    assert page._panel.group('y','right') is right and not right.ticks
    left=page._panel.group('y','left')
    page.tabs.setCurrentIndex(page._panel.axis_groups.index(left)); page._delete_axis()
    assert page._panel.group('y','left') is left and not left.ticks
    assert page._panel.series[0].axis_group_id == left.group_id
    page._panel.series[0].points=[DataPoint(pixel_x=400,pixel_y=200,y_value=3)]
    def choose(text):
        box = QApplication.activeModalWidget()
        next(b for b in box.buttons() if b.text() == text).click()
    QTimer.singleShot(0,lambda: choose("取消"))
    page._delete_manual_panel(); assert len(page._target.panels)==2
    QTimer.singleShot(0,lambda: choose("确认删除"))
    page._delete_manual_panel(); assert len(page._target.panels)==1
    assert verify_history(project)['valid']


def test_explicit_manual_target_registers_empty_axes_without_analysis(monkeypatch,tmp_path):
    from PySide6.QtWidgets import QApplication
    from test_project_history_gui import make_window
    from test_manual_mode_entry import EnabledConfig
    from app.workbench.history import start_history,verify_history
    app=QApplication.instance() or QApplication([])
    project=WorkbenchProject(); start_history(project,'test_start')
    win=make_window(project,tmp_path); win._ctx.config=EnabledConfig()
    engine,target=blank_target(monkeypatch)
    win._engine=engine; win.axis_page._engine=engine
    def forbidden(*a,**kw): raise AssertionError('manual entry entered automatic chain')
    for name in ('_analyze_and_register','_on_v4_analysis_ready','_start_bg_semantics',
                 '_start_pending_vlm_enhance','_build_target_schema','_apply_llm_semantics'):
        monkeypatch.setattr(win,name,forbidden)
    target.extraction_mode='manual'
    win._on_manual_target(target)
    assert project.targets==[target] and win._active_target is target
    assert target.extraction_mode=='manual' and target.panels[0].series[0].points==[]
    events=project.operation_history['events']
    assert events[-1]['action']=='target.manual.create' and events[-1]['actor']=='human'
    assert not any(e['action']=='analysis.complete' for e in events)
    assert verify_history(project)['valid']
    assert '自动定标' not in win.statusBar().currentMessage()
    win.deleteLater()
