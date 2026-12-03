"""矢量柱集合证据：矮柱保留、纹理碎片不得抢先、方形 marker 不被当柱。"""

from pathlib import Path

import pymupdf as fitz
import pytest

from app.axes.axis_detector import AxisDetectionResult
from app.models.schemas import BBox
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import AxisGroup, AxisTick, ExtractionTarget, Panel


BAR_RECTS = [
    (40, 50, 50, 140), (50, 55, 60, 140), (60, 95, 70, 140),
    (100, 90, 110, 140), (110, 75, 120, 140), (120, 90, 130, 140),
    (160, 128, 170, 140), (170, 127, 180, 140), (180, 129, 190, 140),
]


def test_fill_and_stroke_match_one_physical_bar_in_each_panel(tmp_path):
    from tests.real_bar_feedback import automatic_charts
    # Reference native filled bodies, audited against each label and baseline.
    for number, events, panel_paths in (
        (82, [2], [list(range(7,18,2))]),
        (84, [2,100], [list(range(9,70,4)), list(range(166,227,4)), list(range(84,145,4))])):
        with automatic_charts(number, events, tmp_path) as (engine, targets):
            for (target,panel), paths in zip(((t,p) for t in targets for p in t.panels), panel_paths, strict=True):
                drawings = engine.document._doc[target.page_no-1].get_drawings()
                panel.series = []
                assert engine._reextract_panel(target, panel, engine.get_analysis_image(target))
                points = [pt for s in panel.series for pt in s.points]
                _assert_tops(points, [drawings[i]['rect'] for i in paths], target)
                assert sorted(len(s.points) for s in panel.series) == ([3,3] if number == 82 else [4]*4)
                if number == 82:
                    assert [(s.name,len(s.points)) for s in sorted(panel.series,key=lambda s:s.name)] == [
                        ('FCs',3), ('NFCs',3)]
                for series in panel.series:
                    native_colors = set()
                    for pt in series.points:
                        ids = pt.extra['bar_pdf_paths']
                        fill_id = next(i for i in ids if i in paths)
                        assert fill_id + 1 in ids
                        native_colors.add(tuple(drawings[fill_id]['fill']))
                    assert len(native_colors) == 1


def test_closed_outline_bars_keep_textured_clones(tmp_path):
    from tests.real_bar_feedback import automatic_charts
    with automatic_charts(83, [2], tmp_path) as (engine, targets):
        target = targets[0]
        panel = target.panels[0]
        panel.series = []
        assert engine._reextract_panel(target, panel, engine.get_analysis_image(target))
        points = [pt for s in panel.series for pt in s.points]
        drawings = engine.document._doc[target.page_no-1].get_drawings()
        _assert_tops(points, [drawings[i]['rect'] for i in (5,7,9,11,13,14,15,16)], target)
        assert sorted(len(s.points) for s in panel.series) == [4,4]
        hats = [p for p in points if set(p.extra['bar_pdf_paths']) & {13,14,15,16}]
        assert len(hats) == 4 and all(p.extra['bar_pattern'].startswith('diagonal') for p in hats)


def _open_chart(path, dpi, bbox=(0, 0, 240, 180), page=1):
    eng = WorkbenchEngine()
    eng.load_document(path)
    target = ExtractionTarget(page_no=page, bbox_pt=bbox, analysis_dpi=dpi, no_split=True)
    image = eng._build_analysis_image(target)
    h, w = image.shape[:2]
    panel = Panel(bbox_analysis=(0, 0, w, h))
    return eng, target, image, panel


def _dispatch(eng, target, image, panel):
    h, w = image.shape[:2]
    items = eng._pdf_text_items(target, 0, 0, w, h) or []
    detection = eng._axis_detector.detect(image, items)
    if detection.plot_bbox is None:
        detection = AxisDetectionResult(
            plot_bbox=BBox(0, 0, w, h), x_axis_y=0.8 * h, y_axis_x=0,
        )
    assert eng._parse_panel_points(image, panel, target, items, detection)
    return [point for series in panel.series for point in series.points]


def _write_grouped_bar_pdf(path):
    document = fitz.open()
    page = document.new_page(width=240, height=180)
    page.draw_rect(page.rect, color=None, fill=(1, 1, 1))
    for index, rectangle in enumerate(BAR_RECTS):
        shade = ((0.12, 0.12, 0.12), (0.6, 0.6, 0.6), (1, 1, 1))[index % 3]
        page.draw_rect(fitz.Rect(rectangle), color=(0, 0, 0), fill=shade)
        if index % 3 == 2:
            x, top = rectangle[:2]
            # 纹理的短斜条也是闭合四边形，尺寸可落入 marker 判据。
            page.draw_polyline([
                (x + 1, top + 4), (x + 1.1, top + 3.8),
                (x + 3.8, top + 5.69), (x + 3.7, top + 5.89), (x + 1, top + 4),
            ], color=None, fill=(0.1, 0.1, 0.1))
    for x in (30, 50, 70):
        page.draw_rect(fitz.Rect(x, 10, x + 10, 16), fill=(0.1, 0.1, 0.1))
    document.save(path)
    document.close()


def _assert_tops(points, rectangles, target):
    assert len(points) == len(rectangles)
    actual = sorted((p.pixel_x, p.pixel_y) for p in points)
    expected = sorted(target.transform.page_to_analysis((x1 + x2) / 2, y1)
                      for x1, y1, x2, y2 in rectangles)
    for got, want in zip(actual, expected):
        assert got == pytest.approx(want, abs=0.03 * target.transform.scale)
    assert all(point.extra.get("layer") == "bar" for point in points)


@pytest.mark.parametrize("dpi", [300, 600])
def test_nine_coherent_bars_keep_short_members_in_vector_count(tmp_path, dpi):
    path = tmp_path / "coherent-bars.pdf"
    _write_grouped_bar_pdf(path)
    eng, target, image, panel = _open_chart(path, dpi)
    try:
        assert eng._count_vector_bars(target) == 9
        assert eng._try_vector_bars(target, panel)
        _assert_tops([p for s in panel.series for p in s.points], BAR_RECTS, target)
    finally:
        eng.document.close()


@pytest.mark.parametrize("dpi", [300, 600])
def test_coherent_bars_take_priority_over_hatch_fragment_markers(tmp_path, dpi):
    path = tmp_path / "bar-dispatch.pdf"
    _write_grouped_bar_pdf(path)
    eng, target, image, panel = _open_chart(path, dpi)
    try:
        points = _dispatch(eng, target, image, panel)
        _assert_tops(points, BAR_RECTS, target)
        assert any(warning["code"] == "VECTOR_BAR_SOURCE" for warning in panel.warnings)
    finally:
        eng.document.close()


@pytest.mark.parametrize("ys", [(60, 90, 120), (100, 100, 100)])
def test_sparse_square_markers_remain_markers(tmp_path, ys):
    path = tmp_path / "square-markers.pdf"
    document = fitz.open()
    page = document.new_page(width=240, height=180)
    expected = [(50, ys[0]), (110, ys[1]), (170, ys[2])]
    for x, y in expected:
        page.draw_rect(fitz.Rect(x - 2, y - 2, x + 2, y + 2),
                       color=(0, 0, 0), fill=(0.2, 0.2, 0.2))
    document.save(path)
    document.close()
    eng, target, image, panel = _open_chart(path, 300)
    try:
        assert eng._count_vector_bars(target) == 0
        assert eng._try_vector_bars(target, panel) is False
        points = _dispatch(eng, target, image, panel)
        assert len(points) == 3
        for point, xy in zip(sorted(points, key=lambda p: p.pixel_x), expected):
            assert (point.pixel_x, point.pixel_y) == pytest.approx(
                target.transform.page_to_analysis(*xy), abs=0.02,
            )
        assert all(p.extra.get("marker_shape") == "square" for p in points)
        assert all(p.extra.get("layer") != "bar" for p in points)
    finally:
        eng.document.close()


def test_two_tall_bars_with_clipped_bottom_keep_legacy_top_extraction(tmp_path):
    path = tmp_path / "clipped-tall-bars.pdf"
    document = fitz.open()
    page = document.new_page(width=240, height=210)
    rectangles = [(40, 60, 50, 190), (100, 80, 110, 190)]
    for rectangle in rectangles:
        page.draw_rect(fitz.Rect(rectangle), color=None, fill=(0.2, 0.2, 0.2))
    document.save(path)
    document.close()
    eng, target, image, panel = _open_chart(path, 300)
    try:
        assert eng._count_vector_bars(target) == 2
        assert eng._try_vector_bars(target, panel)
        _assert_tops([p for s in panel.series for p in s.points], rectangles, target)
    finally:
        eng.document.close()


def test_stacked_segments_above_coherent_bases_are_preserved(tmp_path):
    path = tmp_path / "stacked-bars.pdf"
    document = fitz.open()
    page = document.new_page(width=240, height=180)
    rectangles = [(40, 100, 50, 140), (40, 80, 50, 100),
                  (100, 100, 110, 140), (100, 80, 110, 100),
                  (160, 100, 170, 140), (160, 80, 170, 100)]
    for index, rectangle in enumerate(rectangles):
        shade = 0.2 if index % 2 == 0 else 0.6
        page.draw_rect(fitz.Rect(rectangle), color=None, fill=(shade, shade, shade))
    document.save(path)
    document.close()
    eng, target, image, panel = _open_chart(path, 300)
    try:
        assert eng._count_vector_bars(target) == 6
        _assert_tops(_dispatch(eng, target, image, panel), rectangles, target)
    finally:
        eng.document.close()


@pytest.mark.parametrize("dpi", [72, 300])
@pytest.mark.parametrize("with_legend", [False, True])
def test_coherent_group_keeps_other_legacy_bars_without_top_legend(tmp_path, dpi, with_legend):
    path = tmp_path / "multiple-bar-bottoms.pdf"
    document = fitz.open()
    page = document.new_page(width=240, height=180)
    rectangles = [(30, 40, 40, 100), (80, 45, 90, 100), (130, 50, 140, 100),
                  (180, 100, 190, 150), (210, 100, 220, 150)]
    for rectangle in rectangles:
        page.draw_rect(fitz.Rect(rectangle), color=None, fill=(0.2, 0.2, 0.2))
    if with_legend:
        for x in (30, 80, 130):
            page.draw_rect(fitz.Rect(x, 5, x + 10, 30), color=None, fill=(0.2, 0.2, 0.2))
    document.save(path)
    document.close()
    eng, target, image, panel = _open_chart(path, dpi)
    try:
        assert eng._try_vector_bars(target, panel)
        _assert_tops([p for s in panel.series for p in s.points], rectangles, target)
        assert eng._count_vector_bars(target) == 5
        _assert_tops(_dispatch(eng, target, image, panel), rectangles, target)
    finally:
        eng.document.close()


@pytest.mark.parametrize("dpi", [300, 600])
@pytest.mark.parametrize("stem_width", [1.0, 1.5, 1.95])
def test_error_stems_with_wider_markers_do_not_preempt_marker_values(tmp_path, dpi, stem_width):
    path = tmp_path / "markers-with-error-stems.pdf"
    document = fitz.open()
    page = document.new_page(width=80, height=80)
    for x in (20, 40, 60):
        page.draw_rect(fitz.Rect(x - stem_width / 2, 25, x + stem_width / 2, 55),
                       color=None, fill=(0.1, 0.1, 0.1))
        for y in (25, 55):
            page.draw_rect(fitz.Rect(x - 3, y - 0.2, x + 3, y + 0.2),
                           color=None, fill=(0.1, 0.1, 0.1))
        page.draw_rect(fitz.Rect(x - 1, 39, x + 1, 41),
                       color=(0.1, 0.1, 0.1), fill=(0.1, 0.1, 0.1))
    document.save(path)
    document.close()
    eng, target, image, panel = _open_chart(path, dpi, (0, 0, 80, 80))
    try:
        scale = target.transform.scale
        y_group = AxisGroup(role="y", side="left", model_type="linear", ticks=[
            AxisTick(pixel=20 * scale, value=100, text="100"),
            AxisTick(pixel=60 * scale, value=0, text="0"),
        ])
        eng.recalc.refit_axis_group(y_group)
        panel.axis_groups = [y_group]
        points = _dispatch(eng, target, image, panel)
        assert len(points) == 3
        assert [point.y_value for point in points] == pytest.approx([50, 50, 50])
        for point, x in zip(sorted(points, key=lambda point: point.pixel_x), (20, 40, 60)):
            assert (point.pixel_x, point.pixel_y) == pytest.approx((x * scale, 40 * scale))
        assert all(point.extra.get("marker_shape") == "square" for point in points)
        assert all(point.extra.get("layer") != "bar" for point in points)
    finally:
        eng.document.close()


def _real_paper():
    paper = (Path(__file__).resolve().parents[1] / "数据汇总20250606"
             / "2025-1 Alonso et al.2014" / "2025-1 Alonso et al.2014.pdf")
    if not paper.is_file():
        pytest.skip("本地真实 PDF 测试文献未安装")
    return paper


@pytest.mark.parametrize("dpi", [300, 600])
def test_real_grouped_bars_return_nine_actual_tops(dpi):
    eng, target, image, panel = _open_chart(_real_paper(), dpi, (140, 170, 302, 274), 7)
    # 从原文九根矩形逐一核对的 page-pt 坐标，不使用被测候选生成期待值。
    rectangles = [
        (181.491, 197.103, 190.739, 254.661), (190.636, 199.198, 199.8844, 254.701),
        (199.987, 223.312, 209.7486, 254.661), (224.136, 225.368, 233.3835, 254.661),
        (233.383, 213.034, 243.1461, 254.568), (243.146, 222.799, 252.3939, 254.661),
        (266.266, 242.328, 276.028, 254.661), (276.124, 241.993, 285.372, 254.841),
        (285.276, 242.841, 295.0389, 254.661),
    ]
    try:
        assert eng._count_vector_bars(target) == 9
        _assert_tops(_dispatch(eng, target, image, panel), rectangles, target)
    finally:
        eng.document.close()


@pytest.mark.parametrize("bottom", [465, 515])
def test_real_marker_lines_are_not_preempted_as_bars(bottom):
    eng, target, image, panel = _open_chart(_real_paper(), 300, (263, 265, 557, bottom), 5)
    try:
        assert eng._count_vector_bars(target) == 0
        assert eng._try_vector_bars(target, panel) is False
        points = _dispatch(eng, target, image, panel)
        assert len(points) == 84
        assert all(point.extra.get("layer") != "bar" for point in points)
    finally:
        eng.document.close()
