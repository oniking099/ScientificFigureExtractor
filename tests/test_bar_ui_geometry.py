"""Original-image objects, not detector output, define the oracle.

Hoshika positions were read from the source raster (4 px tolerance).
Engela coordinates/values come from the independent 2026-10-27 audit.
These tests exercise the shared point pipeline with known calibration,
not OCR/online semantic quality or desktop acceptance.
"""
import csv
import json
from pathlib import Path
import cv2
import numpy as np
import pytest
from app.axes.axis_detector import AxisDetectionResult
from app.charts.bar_chart_parser import BarChartParser
from app.charts.base_parser import ParseContext
from app.models.schemas import BBox
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import AxisTick, ExtractionTarget
from app.workbench.recalc import RecalcEngine, axis_model_of

DATA=Path(__file__).parent/'fixtures/bar_ui'
# (top, upper cap, lower cap), in original target pixels. No predicted coordinates.
HOSHIKA=[[(405,395,415),(423,413,435),(370,351,391),(451,441,462),(457,438,476),(545,530,560)],
         [(972,961,984),(944,925,965),(1009,996,1023),(932,919,944),(1027,1016,1038),(946,919,974)],
         [(1375,1356,1392),(1405,1392,1416),(1388,1376,1399),(1420,1415,1426),(1423,1405,1440),(1516,1503,1530)]]


def original(name,index):
    target=ExtractionTarget.from_dict(json.loads((DATA/f'{name}_target.json').read_text('utf8')))
    target.chart_type='bar'
    image=cv2.imdecode(np.fromfile(DATA/f'{name}.png',dtype=np.uint8),cv2.IMREAD_COLOR)
    panel=target.panels[index];panel.series=[]
    if name=='hoshika':
        anchors=[[(177,20),(648,0)],[(742,4),(1117,0)],[(1212,8),(1587,0)]][index]
        yg=panel.group('y');yg.ticks=[AxisTick(pixel=p,value=v,text=str(v)) for p,v in anchors]
        RecalcEngine().refit_axis_group(yg)
        truth=[dict(x=x,y=top,upper=up,lower=low) for x,(top,up,low) in
               zip((318,420,595,698,871,974),HOSHIKA[index])]
    else:
        rows=list(csv.DictReader((DATA/'engela_objects.csv').open(encoding='utf-8-sig')))
        truth=[dict(x=float(r['analysis_x']),y=float(r['analysis_y']),
                    upper=float(r['analysis_y'])-float(r['top_row'])+float(r['cap_row']),
                    value=float(r['mean']),error=float(r['se'])) for r in rows if r['panel']==('A','B')[index]]
    return target,panel,image,truth


@pytest.mark.parametrize('name,index',[('hoshika',0),('hoshika',1),('hoshika',2),('engela',0),('engela',1)])
def test_real_bars_match_each_object_not_just_count(name,index):
    target,panel,image,truth=original(name,index)
    ctx=ParseContext(image=image,region_bbox=BBox(0,0,image.shape[1],image.shape[0]),page=1,source_file=name,items=[],
        axis_detection=AxisDetectionResult(plot_bbox=BBox(*panel.plot_bbox_analysis),x_axis_y=panel.plot_bbox_analysis[3]),
        x_model=axis_model_of(panel.group('x')),y_model=axis_model_of(panel.group('y')))
    bars=sorted(BarChartParser().parse(ctx).bars,key=lambda b:b.center_x)
    assert len(bars)==len(truth)
    for bar,obj in zip(bars,truth):
        assert bar.center_x==pytest.approx(obj['x'],abs=4)
        assert bar.top_y==pytest.approx(obj['y'],abs=4)


@pytest.mark.parametrize('name,index',[('hoshika',0),('hoshika',1),('hoshika',2),('engela',0),('engela',1)])
def test_shared_engine_keeps_bar_centers_groups_series_and_error_caps(name,index):
    target,panel,image,truth=original(name,index)
    x1,y1,x2,y2=map(int,panel.bbox_analysis)
    p=panel.plot_bbox_analysis
    detection=AxisDetectionResult(plot_bbox=BBox(p[0]-x1,p[1]-y1,p[2]-x1,p[3]-y1),
        x_axis_y=p[3]-y1,y_axis_x=p[0]-x1,confidence=.95)
    engine=WorkbenchEngine()
    assert engine._parse_panel_points(image[y1:y2,x1:x2],panel,target,[],detection)
    points=sorted([q for s in panel.series for q in s.points],key=lambda q:q.pixel_x)
    assert len(points)==len(truth)
    assert len(panel.series)==2 and all(len(s.points)==len(truth)//2 for s in panel.series)
    for q,obj in zip(points,truth):
        assert q.extra.get('layer')=='bar'
        assert q.pixel_x==pytest.approx(obj['x'],abs=4)
        assert q.pixel_y==pytest.approx(obj['y'],abs=4)
        assert q.error_upper is q.error_lower is None
        active = [(side, px) for side, px in (('upper', q.error_pixel_upper),
                                               ('lower', q.error_pixel_lower)) if px is not None]
        if not active:
            assert q.error is None and q.extra.get('error_review_reason')
            # Engela's independent audit measured the upper stroke. It remains
            # a detector candidate even when both observable ends have equal support.
            if 'lower' not in obj:
                from app.errorbars.errorbar_detector import ErrorbarDetector
                left, top, right, bottom = q.extra['bar_bbox']
                candidates = ErrorbarDetector().detect_bar(
                    image[y1:y2,x1:x2], (left-x1,top-y1,right-x1,bottom-y1), detection.plot_bbox)
                assert candidates.upper_y + y1 == pytest.approx(obj['upper'], abs=5)
                assert candidates.upper_support == candidates.lower_support
        else:
            assert len(active) == 1
            side, px = active[0]
            assert px == pytest.approx(obj[side], abs=5)
            model = axis_model_of(panel.group('y'))
            assert q.error == pytest.approx(abs(model.pixel_to_value(px)-model.pixel_to_value(q.pixel_y)))
        assert q.y_value==pytest.approx(obj.get('value',axis_model_of(panel.group('y')).pixel_to_value(obj['y'])),
                                       abs=abs(panel.group('y').model_params['a'])*4)
        if 'error' in obj and active:
            assert q.error==pytest.approx(obj['error'],abs=abs(panel.group('y').model_params['a'])*5)
    for a,b in zip(points[::2],points[1::2]):assert a.x_value==pytest.approx(b.x_value)


@pytest.mark.parametrize('scale',[1,2])
@pytest.mark.parametrize('fill',[20,60,90,110,185,230])
def test_outlined_touching_bars_with_no_errors_do_not_invent_errors(scale,fill):
    from app.axes.axis_model import AxisModel
    image=np.full((400,600,3),255,np.uint8)
    expected=[(100,140,150,350),(150,220,200,350),(330,180,380,350),(380,250,430,350)]
    for n,box in enumerate(expected):
        cv2.rectangle(image,box[:2],box[2:],(255,255,255) if n%2==0 else (fill,fill,fill),-1)
        cv2.rectangle(image,box[:2],box[2:],(0,0,0),2)
    cv2.line(image,(40,350),(570,350),(0,0,0),2)
    image=cv2.resize(image,None,fx=scale,fy=scale,interpolation=cv2.INTER_NEAREST)
    ctx=ParseContext(image=image,region_bbox=BBox(0,0,600*scale,400*scale),page=1,source_file='independent',items=[],
        axis_detection=AxisDetectionResult(plot_bbox=BBox(40*scale,30*scale,570*scale,355*scale),x_axis_y=350*scale),
        x_model=AxisModel(axis='x',a=1),y_model=AxisModel(axis='y',a=-1))
    result=BarChartParser().parse(ctx)
    assert len(result.bars)==4
    for bar,box in zip(sorted(result.bars,key=lambda b:b.center_x),expected):
        assert bar.top_y==pytest.approx(box[1]*scale,abs=3*scale)
        from app.errorbars.errorbar_detector import ErrorbarDetector
        assert ErrorbarDetector().detect_bar(image,bar.bbox,ctx.axis_detection.plot_bbox) is None


def test_manually_moved_bar_uses_human_position_instead_of_old_category_anchor():
    from app.workbench.models import DataPoint
    from test_bar_ui_axis_guard import axis
    p=DataPoint(pixel_x=150,pixel_y=50,source='manual',
        extra={'layer':'bar','bar_group_x_pixel':100,'manual_fields':['x_value','y_value']})
    RecalcEngine().recompute_point(p,axis('x'),axis('y'))
    assert p.x_value==15


@pytest.mark.parametrize('thickness',[3,5])
def test_bar_error_endpoint_is_cap_center_not_outer_ink_edge(thickness):
    from app.errorbars.errorbar_detector import ErrorbarDetector
    image=np.full((200,200,3),255,np.uint8)
    cv2.rectangle(image,(70,90),(130,180),(185,185,185),-1)
    cv2.rectangle(image,(70,90),(130,180),(0,0,0),2)
    cv2.line(image,(100,70),(100,110),(0,0,0),1)
    for y in (70,110):cv2.line(image,(94,y),(106,y),(0,0,0),thickness)
    result=ErrorbarDetector().detect_bar(image,(70,90,130,180),BBox(20,20,180,185))
    assert result is not None
    assert result.upper_y==pytest.approx(70,abs=.5)
    assert result.lower_y==pytest.approx(110,abs=.5)


@pytest.mark.parametrize('name,index',[('hoshika',0),('hoshika',1),('hoshika',2),('engela',0),('engela',1)])
@pytest.mark.parametrize('scale',[.5,2])
def test_real_outlines_keep_object_identity_across_resolution(name,index,scale):
    _,panel,image,truth=original(name,index)
    image=cv2.resize(image,None,fx=scale,fy=scale,interpolation=cv2.INTER_LINEAR)
    plot=BBox(*(v*scale for v in panel.plot_bbox_analysis))
    ctx=ParseContext(image=image,region_bbox=BBox(0,0,image.shape[1],image.shape[0]),page=1,source_file=name,items=[],
        axis_detection=AxisDetectionResult(plot_bbox=plot,x_axis_y=plot.y2),
        x_model=axis_model_of(panel.group('x')),y_model=axis_model_of(panel.group('y')))
    bars=sorted(BarChartParser().parse(ctx).bars,key=lambda b:b.center_x)
    assert len(bars)==len(truth)
    for b,q in zip(bars,truth):
        assert b.center_x==pytest.approx(q['x']*scale,abs=4*scale)
        assert b.top_y==pytest.approx(q['y']*scale,abs=4*scale)
