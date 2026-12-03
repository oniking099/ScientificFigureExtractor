"""Independent plot evidence and object-level accuracy, using recorded offline OCR."""
from pathlib import Path
import json

import cv2
import numpy as np
import pytest
import pymupdf

from app.models.schemas import BBox
from app.ocr.ocr_result import OCRItem, OCRPageResult
from app.workbench.engine import WorkbenchEngine

FIXTURE = Path(__file__).parent / "fixtures" / "t1r2"


def recorded_items():
    return [OCRItem(text=r["text"], raw_text=r["text"], bbox=BBox(*r["bbox"]), confidence=1, page=1)
            for r in json.loads((FIXTURE/"paired_gray_bars_ocr.json").read_text(encoding="utf-8"))]


@pytest.fixture
def real_target(tmp_path, monkeypatch):
    image = cv2.imdecode(np.fromfile(FIXTURE/"paired_gray_bars.png", dtype=np.uint8), cv2.IMREAD_COLOR)
    h,w = image.shape[:2]
    pdf = tmp_path/"recorded-chart.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=w, height=h)
        page.insert_image(page.rect, filename=str(FIXTURE/"paired_gray_bars.png"))
        doc.save(pdf)
    engine=WorkbenchEngine(); engine.load_document(pdf)
    target=engine.create_manual_target(1,(0,0,w,h)); target.analysis_dpi=72
    monkeypatch.setattr(engine, "_ocr_page", lambda *a: OCRPageResult(page=1, items=recorded_items()))
    yield engine,target
    engine.document.close()


def test_recorded_whole_bitmap_gets_two_independent_calibrations(real_target):
    engine,target=real_target
    engine.analyze_target(target)
    assert len(target.panels)==2, "a single embedded image can contain two independent plots"
    left,right=target.panels
    assert left.bbox_analysis[2] <= right.bbox_analysis[0]
    assert left.group('x').group_id != right.group('x').group_id
    assert left.group('y').group_id != right.group('y').group_id
    assert sorted(t.value for t in left.group('y').ticks)==pytest.approx([0,.05,.1,.15])
    assert sorted(t.value for t in right.group('y').ticks)==pytest.approx([2,6])
    assert left.plot_bbox_analysis[2] >= 910, "the measured X spine must retain the last whole bar"
    assert right.plot_bbox_analysis[0] >= 1100


def test_explicit_single_panel_still_overrides_repeated_axes(real_target):
    engine,target=real_target; target.no_split=True
    engine.analyze_target(target)
    assert len(target.panels)==1


def test_reextract_keeps_measured_frame_and_manual_calibration(real_target):
    engine,target=real_target;engine.analyze_target(target)
    image=engine.get_analysis_image(target)
    for panel in target.panels:
        frame=panel.plot_bbox_analysis
        before=sorted((p.pixel_x,p.pixel_y) for s in panel.series for p in s.points)
        group=panel.group('y')
        for tick in group.ticks:
            tick.value *= 2;tick.source='manual'
        engine.recalc.refit_axis_group(group)
        assert engine._reextract_panel(target,panel,image)
        assert panel.plot_bbox_analysis==frame
        assert sorted((p.pixel_x,p.pixel_y) for s in panel.series for p in s.points)==before
        assert all(t.source=='manual' for t in group.ticks)


def test_every_real_bar_uses_its_body_top_and_own_error_endpoint(real_target):
    engine,target=real_target;engine.analyze_target(target)
    assert len(target.panels)==2
    # Independent pixel readings from the input image. Each tuple is body center,
    # body top, and upper error cap (not inferred from the extractor's output).
    truth = [
        [(239,531,426),(309,510,422),(417,492,422),(487,369,38),
         (595,480,350),(665,516,454),(773,340,90),(843,358,39)],
        [(1190,416,287),(1263,404,251),(1373,305,172),(1446,380,205),
         (1556,314,105),(1628,342,247),(1738,227,93),(1811,277,41)],
    ]
    for panel,objects in zip(target.panels,truth):
        points=sorted([(s,p) for s in panel.series for p in s.points],key=lambda pair:pair[1].pixel_x)
        assert len(points)==len(objects), "every black and gray body must be present exactly once"
        for (series,point),(x,y,upper) in zip(points,objects):
            assert point.pixel_x==pytest.approx(x,abs=2)
            assert point.pixel_y==pytest.approx(y,abs=2), "a thin error stem is not the bar body"
            assert point.error_pixel_upper==pytest.approx(upper,abs=3)
            assert series.axis_group_id==panel.group('y').group_id
            expected = (.15*(672-y)/(672-49.5) if panel is target.panels[0]
                        else 2+(501.5-y)*4/(501.5-161.5))
            assert point.y_value==pytest.approx(expected,abs=.001 if panel is target.panels[0] else .025)


@pytest.mark.parametrize('scale',[.75,1,2])
@pytest.mark.parametrize('shape',['pair','single','continuous_baseline','no_second_ticks','bar_stems'])
def test_split_requires_separate_spines_with_local_tick_evidence(scale,shape):
    from app.v3 import panel_seg
    split=getattr(panel_seg,'independent_xy_frames',None)
    assert callable(split), "independent L-shaped axes need an evidence provider"
    image=np.full((400,1000,3),255,np.uint8);items=[]
    for index,start in enumerate([80] if shape=='single' else [80,550]):
        if shape!='bar_stems' or index==0:
            cv2.line(image,(start,30),(start,340),(0,0,0),2)
        cv2.line(image,(start,340),(start+350,340),(0,0,0),2)
        for x,top in [(start+60,170),(start+170,90),(start+280,200)]:
            cv2.rectangle(image,(x-15,top),(x+15,340),(0,0,0),-1)
            cv2.line(image,(x,top-50),(x,top),(0,0,0),1)
            items.append(OCRItem('C','C',1,BBox(x-8,350,x+8,370),1))
        if shape!='no_second_ticks' or index==0:
            for y,text in [(50,'6'),(200,'3'),(335,'0')]:
                items.append(OCRItem(text,text,1,BBox(start-28,y-8,start-8,y+8),1))
    if shape=='continuous_baseline':
        cv2.line(image,(80,340),(900,340),(0,0,0),2)
    image=cv2.resize(image,None,fx=scale,fy=scale)
    items=[OCRItem(i.text,i.raw_text,1,BBox(*(v*scale for v in (i.bbox.x1,i.bbox.y1,i.bbox.x2,i.bbox.y2))),1) for i in items]
    result=split(image,items)
    if shape=='pair':
        assert result and len(result)==2
        assert result[0].x2 < result[1].x1
    else:
        assert not result, "one plot, bars, or unlabeled fragments must not become independent axes"


@pytest.mark.parametrize('gap',[0,1,8])
@pytest.mark.parametrize('dark_first',[False,True])
def test_touching_dark_and_colored_bars_are_both_retained(gap,dark_first):
    from app.axes.axis_detector import AxisDetectionResult
    from app.charts.bar_chart_parser import BarChartParser
    from app.charts.base_parser import ParseContext
    from app.reconstruction.coordinate_mapper import CoordinateMapper
    from app.workbench.recalc import axis_model_of
    from test_v4_review_b07_manual import panel_with_series
    image=np.full((400,600,3),255,np.uint8)
    colors=[(14,127,255),(14,14,14)]
    if dark_first:colors.reverse()
    cv2.rectangle(image,(180,130),(209,349),colors[0],-1)
    cv2.rectangle(image,(210+gap,160),(239+gap,349),colors[1],-1)
    panel=panel_with_series();x=axis_model_of(panel.group('x'));y=axis_model_of(panel.group('y'))
    ctx=ParseContext(image=image,region_bbox=BBox(0,0,600,400),page=1,source_file='synthetic',figure_id='test',items=[],
                     axis_detection=AxisDetectionResult(plot_bbox=BBox(50,20,550,350),x_axis_y=350,y_axis_x=50),
                     x_model=x,y_model=y,mapper=CoordinateMapper(x,y))
    bars=sorted(BarChartParser().parse(ctx).bars,key=lambda b:b.center_x)
    assert len(bars)==2, 'one pixel of bounding-box overlap must not erase an adjacent body'
    assert [b.center_x for b in bars]==pytest.approx([195,225+gap],abs=2)
    assert [b.top_y for b in bars]==pytest.approx([130,160],abs=2)


@pytest.mark.parametrize('shape',['plain','touching_gray','thin_stem'])
def test_body_repair_requires_attached_thin_stem_evidence(shape):
    from app.charts.bar_structure import filled_bar_rectangles
    image=np.full((400,600,3),255,np.uint8)
    cv2.rectangle(image,(180,200),(209,349),(35,35,35),-1)
    cv2.rectangle(image,(350,220),(379,349),(114,114,114),-1)
    if shape=='touching_gray':
        cv2.rectangle(image,(210,180),(239,349),(114,114,114),-1)
    if shape=='thin_stem':
        cv2.line(image,(195,100),(195,200),(35,35,35),2)
        cv2.line(image,(185,100),(205,100),(35,35,35),2)
    bodies=filled_bar_rectangles(image,BBox(50,20,550,350),350)
    if shape=='thin_stem':
        assert len(bodies)==1
        assert bodies[0][0]==pytest.approx((180,200,210,350),abs=1)
    else:
        assert not bodies, 'body repair must not rewrite ordinary or touching filled bars without a stem'
