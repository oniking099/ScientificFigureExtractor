"""柱体背景门、真实轴锚定及悬空图例的离线症状回归。"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from app.axes.axis_detector import AxisDetectionResult
from app.axes.axis_model import AxisModel
from app.charts.bar_chart_parser import BarChartParser, bar_values
from app.charts.bar_structure import bar_structure_evidence
from app.charts.base_parser import ParseContext
from app.models.schemas import BBox
from app.reconstruction.coordinate_mapper import CoordinateMapper


NARROW_BARS = [(70, 160, 100, 350), (200, 180, 230, 350), (330, 220, 360, 350)]
WIDE_BARS = [(40, 80, 160, 350), (230, 80, 350, 350), (420, 80, 540, 350)]


def _color(saturation=45, hue=15, value=230):
    return tuple(int(v) for v in cv2.cvtColor(
        np.uint8([[[hue, saturation, value]]]), cv2.COLOR_HSV2BGR,
    )[0, 0])


def _image(rectangles, color=None, legends=False, scale=1):
    image = np.full((420, 640, 3), 255, dtype=np.uint8)
    for x1, y1, x2, y2 in rectangles:
        image[y1:y2, x1:x2] = color or _color()
    if legends:
        for x in (50, 130, 210, 290, 370):
            image[40:58, x:x + 18] = color or _color()
    if scale != 1:
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
    return image


def _context(image, axis_y=350, scale=1):
    x_model = AxisModel(axis="x", axis_type="linear", a=1 / scale)
    y_model = AxisModel(axis="y", axis_type="linear", a=-1 / scale, b=350)
    return ParseContext(
        image=image, region_bbox=BBox(0, 0, image.shape[1], image.shape[0]),
        page=1, source_file="offline-bar-regression.png", items=[],
        axis_detection=AxisDetectionResult(
            plot_bbox=BBox(20 * scale, 20 * scale, 620 * scale, 410 * scale),
            x_axis_y=axis_y * scale if axis_y is not None else None,
            y_axis_x=20 * scale, confidence=0.9,
        ),
        x_model=x_model, y_model=y_model, mapper=CoordinateMapper(x_model, y_model),
    )


def _assert_bars(result, expected, scale=1):
    assert len(result.bars) == len(expected)
    bars = sorted(result.bars, key=lambda bar: (bar.bbox[0], -bar.bottom_y))
    for bar, bbox in zip(bars, expected):
        assert bar.bbox == pytest.approx(tuple(v * scale for v in bbox), abs=2 * scale)


def test_low_saturation_three_bars_remain_detectable():
    _assert_bars(BarChartParser().parse(_context(_image(NARROW_BARS))), NARROW_BARS)


@pytest.mark.parametrize("scale", [1, 2])
def test_two_bars_anchor_to_detected_axis_inside_loose_plot(scale):
    image = _image(NARROW_BARS[:2], scale=scale)
    ctx = _context(image, scale=scale)
    result = BarChartParser().parse(ctx)
    _assert_bars(result, NARROW_BARS[:2], scale)
    assert [v["height_value"] for v in bar_values(ctx, result.bars)] == pytest.approx(
        [190, 170], abs=2,
    )


def test_wide_low_saturation_bars_do_not_raise_own_background_gate():
    image = _image(WIDE_BARS)
    _assert_bars(BarChartParser().parse(_context(image)), WIDE_BARS)


def test_wide_low_saturation_bars_provide_structure_evidence():
    assert bar_structure_evidence(_image(WIDE_BARS)) is True


@pytest.mark.parametrize("axis_y", [350, None])
@pytest.mark.parametrize("scale", [1, 2])
def test_more_legend_squares_than_bars_cannot_hijack_baseline(axis_y, scale):
    rectangles = [(70, 190, 100, 350), (200, 220, 230, 350), (330, 250, 360, 350)]
    image = _image(rectangles, color=_color(120), legends=True, scale=scale)
    _assert_bars(BarChartParser().parse(_context(image, axis_y, scale)), rectangles, scale)


def test_legend_row_does_not_hide_real_bar_structure():
    assert bar_structure_evidence(_image(NARROW_BARS, color=_color(120), legends=True)) is True


def test_stacked_segments_still_attach_above_detected_axis():
    image = _image([(70, 250, 100, 350), (200, 270, 230, 350)], color=_color(120))
    upper_color = _color(160, hue=100)
    image[160:250, 70:100] = upper_color
    image[180:270, 200:230] = upper_color
    expected = [(70, 250, 100, 350), (70, 160, 100, 250),
                (200, 270, 230, 350), (200, 180, 230, 270)]
    result = BarChartParser().parse(_context(image))
    _assert_bars(result, expected)
    assert [b.stack_index for b in result.bars] == [0, 1, 0, 1]


def test_dark_bars_keep_independent_channel_with_loose_plot():
    image = _image(NARROW_BARS, color=(30, 30, 30))
    _assert_bars(BarChartParser().parse(_context(image)), NARROW_BARS)
    assert bar_structure_evidence(image) is True


def test_tinted_background_is_not_detected_as_a_bar():
    image = np.empty((420, 640, 3), dtype=np.uint8)
    image[:] = _color(70, hue=40, value=240)
    image[180:350, 70:100] = _color(125, hue=15)
    image[200:350, 200:230] = _color(125, hue=15)
    _assert_bars(BarChartParser().parse(_context(image)),
                 [(70, 180, 100, 350), (200, 200, 230, 350)])


def test_legend_only_does_not_become_baseline_without_axis():
    assert BarChartParser().parse(_context(_image([], legends=True), axis_y=None)).bars == []


@pytest.mark.parametrize("scale", [1, 2])
def test_aligned_dark_axis_frames_are_not_solid_bars(scale):
    image = np.full((420, 640, 3), 255, dtype=np.uint8)
    for x in (60, 240, 420):
        cv2.line(image, (x, 180), (x, 350), (0, 0, 0), 2)
        cv2.line(image, (x, 350), (x + 100, 350), (0, 0, 0), 2)
    if scale != 1:
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
    assert bar_structure_evidence(image) is False


@pytest.mark.parametrize("bottom", [465, 515])
def test_real_marker_line_with_caption_is_not_bar_structure(bottom):
    from app.io.document import Document

    paper = (Path(__file__).resolve().parents[1] / "数据汇总20250606"
             / "2025-1 Alonso et al.2014" / "2025-1 Alonso et al.2014.pdf")
    if not paper.is_file():
        pytest.skip("本地真实 marker-line PDF 测试文献未安装")
    document = Document(paper)
    try:
        image = document.render_crop(5, (263, 265, 557, bottom), dpi=300)
        assert bar_structure_evidence(image) is False
    finally:
        document.close()
