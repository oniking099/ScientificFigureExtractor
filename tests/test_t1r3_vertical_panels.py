"""Two stacked plots: independent frames, real body identities, and observed endpoints."""
import json
from pathlib import Path
import cv2
import numpy as np
import pytest
import pymupdf
from app.models.schemas import BBox
from app.ocr.ocr_result import OCRItem,OCRPageResult
from app.workbench.engine import WorkbenchEngine
from app.v3.panel_seg import independent_xy_frames

FIXTURE=Path(__file__).parent/'fixtures/t1r3'

@pytest.fixture
def recorded_target(tmp_path,monkeypatch):
    image=cv2.imdecode(np.fromfile(FIXTURE/'stacked_bars.png',dtype=np.uint8),cv2.IMREAD_COLOR)
    h,w=image.shape[:2]; pdf=tmp_path/'stacked.pdf'
    with pymupdf.open() as doc:
        page=doc.new_page(width=w,height=h); page.insert_image(page.rect,filename=str(FIXTURE/'stacked_bars.png')); doc.save(pdf)
    engine=WorkbenchEngine(); engine.load_document(pdf)
    target=engine.create_manual_target(1,(0,0,w,h)); target.analysis_dpi=72
    recorded=OCRPageResult.from_dict(json.loads((FIXTURE/'stacked_bars_ocr.json').read_text(encoding='utf-8')))
    monkeypatch.setattr(engine,'_ocr_page',lambda *a:recorded)
    yield engine,target
    engine.document.close()

def test_original_stacked_bitmap_gets_separate_y_scales_and_point_regions(recorded_target):
    engine,target=recorded_target; engine.analyze_target(target)
    assert len(target.panels)==2
    upper,lower=target.panels
    assert upper.bbox_analysis[3]<=lower.bbox_analysis[1]
    for panel,lo,hi in [(upper,0,615),(lower,615,1246)]:
        assert all(lo<=t.pixel<=hi for g in panel.axis_groups if g.role=='y' for t in g.ticks)
        assert all(panel.bbox_analysis[0]<=t.pixel<=panel.bbox_analysis[2]
                   for g in panel.axis_groups if g.role=='x' for t in g.ticks)
        assert all(lo<=p.pixel_y<=hi for s in panel.series for p in s.points)
        assert all(s.axis_group_id==panel.group('y').group_id for s in panel.series)
    assert max(t.value for t in upper.group('y').ticks)==20
    assert max(t.value for t in lower.group('y').ticks)==pytest.approx(.12)

def test_real_40_bodies_no_outline_duplicates_and_correct_panel_values(recorded_target):
    engine,target=recorded_target; engine.analyze_target(target)
    reference=json.loads((FIXTURE/'stacked_bars_reference.json').read_text(encoding='utf-8'))['objects']
    assert len(target.panels)==2
    for panel,label,zero,scale in zip(target.panels,['A','B'],[(537,540),(1170,1171)],[(22.225,22.334),(4082.5,4157.5)]):
        actual=sorted([(s,p) for s in panel.series for p in s.points],key=lambda sp:sp[1].pixel_x)
        expected=sorted([r for r in reference if r['panel']==label],key=lambda r:r['pixel_x_candidate'])
        assert len(actual)==20, 'every colored body once; outlines and stems are not additional bars'
        for (s,p),r in zip(actual,expected):
            assert r['pixel_x_interval'][0]-1<=p.pixel_x<=r['pixel_x_interval'][1]+1
            assert r['bar_top_interval'][0]-1<=p.pixel_y<=r['bar_top_interval'][1]+1
            wanted=(159,255,159) if r['fill']=='green' else (102,51,0)
            assert np.linalg.norm(np.array(s.color_bgr)-wanted)<20
            low=(zero[0]-r['bar_top_interval'][1]-1)/scale[1]
            high=(zero[1]-r['bar_top_interval'][0]+1)/scale[0]
            assert low<=p.y_value<=high, 'value must belong to this plot, with source-pixel uncertainty'

def test_x_groups_are_complete_or_explicitly_pending_without_wrong_category(recorded_target):
    engine,target=recorded_target; engine.analyze_target(target)
    assert len(target.panels)==2
    for panel in target.panels:
        x=panel.group('x')
        assert len(x.ticks)==10
        assert [t.text.upper().replace(' ','') for t in x.ticks]==['PI','PI/PI','PI/R','PI/ZK','R','R/R','R/PI','ZK','ZK/ZK','ZK/PI']
        for s in panel.series:
            points=sorted(s.points,key=lambda p:p.pixel_x)
            assert [p.x_value for p in points]==pytest.approx(list(range(10)),abs=.12)

@pytest.mark.parametrize('scale',[.75,1,2])
@pytest.mark.parametrize('shape',['pair','single','continuous_spine','no_lower_ticks','bars_only'])
def test_stacked_frames_need_independent_spines_and_local_ticks(scale,shape):
    image=np.full((850,650,3),255,np.uint8);items=[]
    for index,top in enumerate([35] if shape=='single' else [35,465]):
        bottom=top+300
        if shape!='bars_only' or index==0:cv2.line(image,(85,top),(85,bottom),(0,0,0),2)
        cv2.line(image,(85,bottom),(600,bottom),(0,0,0),2)
        for x in [170,330,490]:
            cv2.rectangle(image,(x-15,top+100),(x+15,bottom),(0,0,0),-1)
            items.append(OCRItem('C','C',1,BBox(x-8,bottom+10,x+8,bottom+30),1))
        if shape!='no_lower_ticks' or index==0:
            for y,text in [(top+10,'6'),(top+150,'3'),(bottom-5,'0')]:
                items.append(OCRItem(text,text,1,BBox(50,y-8,73,y+8),1))
    if shape=='continuous_spine':cv2.line(image,(85,35),(85,765),(0,0,0),2)
    image=cv2.resize(image,None,fx=scale,fy=scale)
    items=[OCRItem(i.text,i.raw_text,1,BBox(*(v*scale for v in (i.bbox.x1,i.bbox.y1,i.bbox.x2,i.bbox.y2))),1) for i in items]
    frames=independent_xy_frames(image,items)
    if shape=='pair':
        assert len(frames)==2 and frames[0].y2<frames[1].y1
    else:assert not frames

@pytest.mark.parametrize('box',[(180,130,210,350),(570,130,600,350),(180,130,210,400),(0,130,30,350),(180,0,210,350)])
def test_color_component_closing_does_not_translate_measured_coordinates(box):
    from app.axes.axis_detector import AxisDetectionResult
    from app.charts.bar_chart_parser import BarChartParser
    from app.charts.base_parser import ParseContext
    from app.reconstruction.coordinate_mapper import CoordinateMapper
    from app.workbench.recalc import axis_model_of
    from test_v4_review_b07_manual import panel_with_series
    image=np.full((400,600,3),255,np.uint8)
    cv2.rectangle(image,box[:2],(box[2]-1,box[3]-1),(0,128,255),-1)
    panel=panel_with_series(); x=axis_model_of(panel.group('x')); y=axis_model_of(panel.group('y'))
    ctx=ParseContext(image=image,region_bbox=BBox(0,0,600,400),page=1,source_file='synthetic',figure_id='test',items=[],
        axis_detection=AxisDetectionResult(plot_bbox=BBox(0,0,600,400),x_axis_y=box[3],y_axis_x=0,
                                           evidence=['independent_xy_frame']),
        x_model=x,y_model=y,mapper=CoordinateMapper(x,y))
    bars=BarChartParser().parse(ctx).bars
    assert len(bars)==1
    assert bars[0].bbox==box

def test_unmeasured_frame_keeps_existing_color_measurement_path():
    """Do not roll coordinate changes into the unverified placeholder/cropped path."""
    from app.axes.axis_detector import AxisDetectionResult
    from app.axes.axis_model import AxisModel
    from app.charts.bar_chart_parser import BarChartParser
    from app.charts.base_parser import ParseContext
    image=np.full((400,600,3),255,np.uint8)
    cv2.rectangle(image,(180,130),(209,349),(0,128,255),-1)
    ctx=ParseContext(image=image,region_bbox=BBox(0,0,600,400),page=1,source_file='unmeasured',items=[],
        axis_detection=AxisDetectionResult(plot_bbox=BBox(0,0,600,400),x_axis_y=350),
        x_model=AxisModel(axis='x',a=1),y_model=AxisModel(axis='y',a=-1))
    bars=BarChartParser().parse(ctx).bars
    assert len(bars)==1
    # Origin path: compatibility assertion, explicitly not a new accuracy oracle.
    assert bars[0].bbox==(181,131,211,351)

@pytest.mark.parametrize('kind',['joined_labels','one_name','inside_plot'])
def test_word_split_requires_visible_gap_in_axis_label_row(kind):
    from app.workbench.bitmap_semantics import split_spaced_axis_labels
    from app.detection.caption_detector import TextItem
    image=np.full((180,280,3),255,np.uint8)
    y=120 if kind!='inside_plot' else 55
    x2=125 if kind=='one_name' else 180
    cv2.putText(image,'AA',(70,y+18),cv2.FONT_HERSHEY_SIMPLEX,.6,(0,0,0),1)
    cv2.putText(image,'BB',(x2,y+18),cv2.FONT_HERSHEY_SIMPLEX,.6,(0,0,0),1)
    if kind=='one_name':
        # No wide inter-word whitespace in a single printed label.
        image[y:y+20,90:x2]=0
    item=TextItem('AA BB',BBox(65,y,210,y+22))
    result=split_spaced_axis_labels(image,[item],BBox(40,20,240,110))
    assert [i.text for i in result]==(['AA','BB'] if kind=='joined_labels' else ['AA BB'])
