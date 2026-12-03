"""Gray capless error strokes must be read on both white and dark body backgrounds."""
import json
from pathlib import Path
import cv2
import numpy as np
import pytest
from app.errorbars.errorbar_detector import ErrorbarDetector
from app.models.schemas import BBox
from test_t1r3_vertical_panels import recorded_target

FIXTURE=Path(__file__).parent/'fixtures/t1r3'
REFERENCES=json.loads((FIXTURE/'stacked_bars_reference.json').read_text(encoding='utf8'))['objects']
# Append-only source review: the original neutral-color gate missed tinted stroke ends.
for change in json.loads((FIXTURE/'stacked_bars_reference_addendum.json').read_text(encoding='utf8'))['changes']:
    selector=change['selector']
    fill='green' if selector['series']=='CF-air' else 'blue'
    ref=next(r for r in REFERENCES if (r['panel'],r['category'],r['fill'])==(selector['panel'],selector['category'],fill))
    assert ref[change['field']]==change['old']
    ref[change['field']]=change['revised']

@pytest.mark.parametrize('ref',REFERENCES,ids=lambda r:f"{r['panel']}-{r['category']}-{r['fill']}")
def test_original_stem_endpoints_are_observed_not_inferred(ref):
    image=cv2.imdecode(np.fromfile(FIXTURE/'stacked_bars.png',dtype=np.uint8),cv2.IMREAD_COLOR)
    plot=BBox(125,93,1092,538.5) if ref['panel']=='A' else BBox(175,678,1092,1170.5)
    error=ErrorbarDetector().detect_bar(image,ref['fill_bbox'],plot)
    if ref['error_upper_interval'] is None:
        assert error is None, 'unresolvable tiny gray trace must not become zero or invented error'
        return
    assert error is not None
    for field,key in [('upper_y','error_upper_interval'),('lower_y','error_lower_interval')]:
        value=getattr(error,field); low,high=ref[key]
        assert value is not None and low<=value<=high

def test_all_extracted_errors_belong_to_their_body_and_axis(recorded_target):
    engine,target=recorded_target;engine.analyze_target(target)
    assert len(target.panels)==2
    for panel,label in zip(target.panels,['A','B']):
        expected=sorted([r for r in REFERENCES if r['panel']==label],key=lambda r:r['pixel_x_candidate'])
        actual=sorted([p for s in panel.series for p in s.points],key=lambda p:p.pixel_x)
        assert len(actual)==20
        for p,r in zip(actual,expected):
            if r['error_upper_interval'] is None:
                assert p.error is None
                continue
            active = [(px, interval) for px, interval in (
                (p.error_pixel_upper, r['error_upper_interval']), (p.error_pixel_lower, r['error_lower_interval']))
                if px is not None]
            if not active:
                assert p.error is None and p.extra.get('error_review_reason')
                continue
            assert len(active) == 1
            px, (low, high) = active[0]
            assert low <= px <= high, (label, r['category'], r['fill'], px, (low, high))
            a=abs(panel.group('y').model_params['a'])
            assert p.error==pytest.approx(abs(p.pixel_y-px)*a)
            assert p.error_upper is p.error_lower is None

@pytest.mark.parametrize('fill',[(159,255,159),(102,51,0)])
@pytest.mark.parametrize('scale',[.75,1,2])
@pytest.mark.parametrize('kind',['capless','capped','none'])
def test_stroke_ends_scale_with_image_and_plain_body_is_not_error(fill,scale,kind):
    image=np.full((210,240,3),255,np.uint8)
    cv2.rectangle(image,(100,80),(129,179),fill,-1)
    if kind!='none':
        cv2.line(image,(115,60),(115,100),(128,128,128),2)
    if kind=='capped':
        for y in [60,100]:cv2.line(image,(111,y),(119,y),(128,128,128),2)
    image=cv2.resize(image,None,fx=scale,fy=scale,interpolation=cv2.INTER_NEAREST)
    error=ErrorbarDetector().detect_bar(image,tuple(v*scale for v in (100,80,130,180)),BBox(40*scale,20*scale,200*scale,190*scale))
    if kind=='none':
        assert error is None
    else:
        assert error is not None
        assert error.upper_y==pytest.approx(60*scale,abs=1.5*scale)
        assert error.lower_y==pytest.approx(100*scale,abs=1.5*scale)
        if kind=='capped':assert error.has_caps

@pytest.mark.parametrize('ends',[(20,200),(20,100),(60,200)])
def test_scan_boundary_is_not_an_observed_capless_endpoint(ends):
    image=np.full((240,240,3),255,np.uint8)
    cv2.rectangle(image,(100,80),(129,179),(159,255,159),-1)
    cv2.line(image,(115,ends[0]),(115,ends[1]),(0,0,0),2)
    error=ErrorbarDetector().detect_bar(image,(100,80,130,180),BBox(40,20,200,200))
    assert error is None, 'a clipped/grid stroke needs real termination evidence at both ends'
