"""Open-frame axis measurement for the manual smart-calibration candidates.

Three crops were baked from the analysis images that the released EXE really sent to the
model (tests/fixtures/smart_open_frame/fixtures.json).  They pin the L-shaped axes that
never received a measured frame; the expected rows and columns come from the pixel
profiles of those images and from manual ticks on a twin panel, not from any model answer.
"""
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from app.vlm import calibration_candidates as cc
from app.workbench.models import AxisGroup, CropTransform, Panel


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests' / 'fixtures' / 'smart_open_frame'
MANIFEST = json.loads((FIXTURES / 'fixtures.json').read_text(encoding='utf-8'))


class Context:
    """The four SmartImageContext interfaces that _prepare_axis reads; identity transform."""

    def __init__(self, image):
        self.images = {'analysis': image}
        self.transforms = {'analysis': CropTransform(1, (0, 0, 100, 100), 300.0)}
        self.target = None

    def point(self, key, position):
        x, y = map(float, position)
        height, width = self.images[key].shape[:2]
        assert 0 <= x <= width and 0 <= y <= height
        return self.transforms[key].to_analysis(x, y)

    def box(self, key, bounds):
        a, b = self.point(key, bounds[:2]), self.point(key, bounds[2:])
        assert a[0] < b[0] and a[1] < b[1]
        return [*a, *b]

    def visible_box(self, key, bounds):
        mapped = self.box(key, bounds)
        x1, y1, x2, y2 = bounds
        crop = self.images[key][int(y1):int(np.ceil(y2)), int(x1):int(np.ceil(x2))]
        assert crop.size and np.any(crop < 180)
        return mapped


def candidate(name, role='x', side='bottom'):
    image = cv2.imdecode(np.fromfile(str(FIXTURES / name), dtype=np.uint8), cv2.IMREAD_COLOR)
    return cc._prepare_axis(Context(image), dict(id='1', bbox=MANIFEST[name]['nominal_in_crop']),
                            AxisGroup(role=role, side=side))


def test_open_frame_with_dark_ticks():
    x, y = candidate('pinto_bean.png'), candidate('pinto_bean.png', 'y', 'left')
    for row in (x, y):
        assert row['frame']['open_frame'] and not row['frame'].get('geometry_pending')
        # Spine column 273.59, spine top 162, baseline end 751, baseline row 481 (crop origin 140, 125).
        assert row['frame']['box'] == pytest.approx([133.59, 37, 611, 356], abs=.5)
        assert {p['source'] for p in row['positions']} == {'axis_connected_original_ink'}
    # Rows 37.5 and 356 are the 15 and 0 ticks: the same rows as the manual ticks of the twin panel.
    assert [p['pixel_analysis'] for p in y['positions']] == pytest.approx([37.5, 144, 250, 356], abs=1)
    assert [p['pixel_analysis'] for p in x['positions']] == pytest.approx([193, 312, 431, 550], abs=1)
    assert len(x['texts']) == 4 and len(y['texts']) == 5


def test_open_frame_with_grey_baseline():
    x, y = candidate('project20_left.png'), candidate('project20_left.png', 'y', 'left')
    for row in (x, y):
        # Spine column 214.42, spine top 123, baseline end 927, grey baseline row 583.46 (origin 25, 85).
        assert row['frame']['box'] == pytest.approx([189.42, 38, 902, 498.46], abs=.5)
    ticks = [p['pixel_analysis'] for p in y['positions']]
    assert len(ticks) == 7 and {p['source'] for p in y['positions']} == {'axis_connected_lenient_ink'}
    assert ticks == pytest.approx([38, 114.5, 191.5, 268.5, 344.5, 422, 498.5], abs=1)
    assert len(x['positions']) == 15 and {p['source'] for p in x['positions']} == {'axis_connected_original_ink'}


def test_open_frame_never_reads_bar_outlines_as_ticks():
    x, y = candidate('stage_b.png'), candidate('stage_b.png', 'y', 'left')
    # Spine column 899.5, spine top 194, baseline end 1524, baseline row 525.67 (origin 760, 160).
    assert x['frame']['box'] == pytest.approx([139.5, 34, 764, 365.67], abs=.5)
    assert x['positions'] == []  # no printed X ticks although six bar outlines meet the baseline
    assert all(p.get('sampling_direction') != 'inward' for p in y['positions'])
    positions = [p['pixel_analysis'] for p in y['positions']]
    assert positions[:6] == pytest.approx([36.5, 90.5, 145.5, 201.5, 256.5, 311.5], abs=1)
    # The frozen crop also prints 0 beside the short outward stroke at the
    # baseline (source y=525.7, crop origin y=160). Keep that real seventh tick.
    assert positions[6:] == pytest.approx([365.7], abs=1)


def reading(candidates, ticks):
    panel = Panel(panel_id='pan-1', axis_groups=[AxisGroup(group_id='axg-x', role='x', side='bottom')])
    response = dict(unit_id='pan-1', uncertainties=[], candidate_axes=[dict(
        axis_id='axg-x', role='x', side='bottom', candidates=candidates,
        observation=dict(status='ok', axis_type='category', scale='category', multiplier=1, ticks=ticks))])
    return panel, response


def test_empty_positions_name_the_real_cause():
    empty = candidate('stage_b.png')
    panel, response = reading(empty, [dict(text_id='T1', position_id='P1')])
    with pytest.raises(ValueError, match='本轴未检出任何刻度短线位置'):
        cc.fit_bound_unit(panel, response, empty['_context'], None)
    measured = candidate('pinto_bean.png')
    panel, response = reading(measured, [dict(text_id='T1', position_id='P9')])
    with pytest.raises(ValueError, match='模型指认了未知文字或位置候选'):
        cc.fit_bound_unit(panel, response, measured['_context'], None)


def test_measure_spines_needs_a_real_corner():
    image = np.full((150, 200, 3), 255, np.uint8)
    image[10:101, 20] = 90        # spine
    image[100, 20:181] = 150      # grey baseline
    image[50:100, 150] = 90       # a bar outline meeting the baseline is never a right spine
    measured = cc._measure_spines(image, [15, 5, 190, 110])
    assert measured['box'] == pytest.approx([20, 10, 180, 100], abs=.5)
    assert set(measured['spines']) == {'left', 'bottom'}
    # A lone vertical line crosses nothing: the coarse box stays pending exactly as before.
    lone = np.full((150, 200, 3), 255, np.uint8)
    lone[10:101, 20] = 90
    assert cc._measure_spines(lone, [15, 5, 190, 110]) == {}
    _, frame = cc._measured_frame(Context(lone), dict(id='1', bbox=[15, 5, 190, 110]))
    assert frame['geometry_pending'] and 'open_frame' not in frame


def test_small_frame_with_its_own_ticks_remains_ambiguous():
    image = np.full((360, 480, 3), 255, np.uint8)
    image[40:321, 40] = 70
    image[320, 40:441] = 70
    for y in (100, 180, 260):
        image[y, 32:40] = 70
    inset = [260, 60, 390, 160]
    cv2.rectangle(image, inset[:2], inset[2:], (70, 70, 70))
    measured = cc._measure_spines(image, [40, 40, 440, 320])
    assert measured and cc._independent_open_frame(image, measured, inset)
    for y in (80, 110, 140):
        image[y, 261:265] = 70
    assert not cc._independent_open_frame(image, measured, inset)
