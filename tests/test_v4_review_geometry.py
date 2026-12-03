"""Calibration contracts; real GUI acceptance is recorded separately."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import cv2
import numpy as np
from PySide6.QtWidgets import QApplication

from app.detection.caption_detector import TextItem
from app.axes.axis_detector import AxisDetector
from app.axes.axis_calibrator import AxisCalibrator
from app.axes.axis_model import Tick
from app.axes import tick_detector
from app.gui.pages.axis_page import AxisPage
from app.models.schemas import BBox
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import ExtractionTarget, Panel, ReviewState
from app.workbench.models import AxisGroup, AxisTick, DataPoint, Series
from app.workbench.recalc import RecalcEngine
from app.workbench.crop_isolation import compute_isolation_bbox, split_outside_isolation


ROOT = Path(__file__).resolve().parents[1]
PAPER = ROOT / "数据汇总20250606/2025-7 Chaudhary et al.2013"


@pytest.mark.parametrize("labels,values", [
    (["Control", "Low", "High"], [0, 1, 2]),
    (["30", "20", "10"], [30, 20, 10]),
])
def test_detected_x_ticks_follow_pixels_without_reversing_values(labels, values):
    items = [TextItem(text=labels[i], bbox=BBox(x - 6, 100, x + 6, 112),
                      confidence=0.95, source="pdf")
             for i, x in [(2, 300), (0, 100), (1, 200)]]
    group = WorkbenchEngine()._build_axis_group("x", "bottom", items, None)
    assert group is not None
    assert [(t.pixel, t.text, t.value) for t in group.ticks] == [
        (100, labels[0], values[0]), (200, labels[1], values[1]),
        (300, labels[2], values[2])]


@pytest.fixture
def calibration_page():
    """Load the user's actual saved calibration and actual PDF rendering."""
    app = QApplication.instance() or QApplication([])
    data = json.loads((ROOT / "tests/fixtures/v4_review/chaudhary_initial_project.json")
                      .read_text(encoding="utf-8"))
    target = ExtractionTarget.from_dict(data["targets"][0])
    engine = WorkbenchEngine()
    engine.load_document(PAPER / "2025-7 Chaudhary et al.2013.pdf")
    page = AxisPage(engine)
    yield page, target
    page.close()
    page.deleteLater()
    app.processEvents()
    engine.document.close()


def test_old_project_x_table_orders_pixels_preserving_tick_identity(calibration_page):
    page, target = calibration_page
    panel = target.panels[0]
    group = panel.group("x")
    original = {t.tick_id: t.to_dict() for t in group.ticks}
    page.load_panel(target, panel)
    table = page._group_widgets[group.group_id]["table"]
    expected = sorted(original.values(), key=lambda t: t["pixel"])
    assert [float(table.item(i, 1).text()) for i in range(table.rowCount())] == [
        float(f"{t['pixel']:.1f}") for t in expected]
    assert [t.tick_id for t in group.ticks] == [t["tick_id"] for t in expected]
    assert {t.tick_id: t.to_dict() for t in group.ticks} == original


def test_x_pixel_edit_across_rows_keeps_edit_on_same_tick(calibration_page):
    page, target = calibration_page
    panel = target.panels[0]
    group = panel.group("x")
    page.load_panel(target, panel)
    moved = min(group.ticks, key=lambda t: t.pixel)
    old_value, old_label = moved.value, moved.text
    destination = max(t.pixel for t in group.ticks) + 10
    page._select_tick(group, moved)
    table = page._group_widgets[group.group_id]["table"]
    row = group.ticks.index(moved)
    table.item(row, 1).setText(str(destination))
    assert [t.pixel for t in group.ticks] == sorted(t.pixel for t in group.ticks)
    assert group.ticks[-1] is moved
    assert (moved.value, moved.text, moved.source) == (old_value, old_label, "manual")
    assert table.currentRow() == len(group.ticks) - 1
    assert moved.pixel == destination
    assert float(table.item(table.currentRow(), 1).text()) == float(f"{destination:.1f}")
    # A second edit in the selected row must still target the same object.
    table.item(table.currentRow(), 2).setText("Edited cultivar")
    assert moved.text == "Edited cultivar"


@pytest.mark.parametrize("panel_index", [1, 4])
@pytest.mark.parametrize("dpi", [150, 300, 600])
def test_real_middle_plot_right_edge_does_not_stop_at_a_bar(calibration_page, panel_index, dpi):
    page, target = calibration_page
    engine = page._engine
    panel = target.panels[panel_index]
    target.analysis_dpi = dpi
    image = engine.get_analysis_image(target)
    x1, y1, x2, y2 = (int(p * dpi / 300) for p in panel.bbox_analysis)
    crop = image[y1:y2, x1:x2]
    items = engine._pdf_text_items(target, x1, y1, x2, y2)
    detection = engine._axis_detector.detect(crop, items)
    reference = json.loads((ROOT / "tests/fixtures/v4_review/chaudhary_fig5_lower2.json")
                           .read_text(encoding="utf-8"))
    expected_pt = reference["panels"][panel_index]["plot_bbox_pt"][2]
    expected_px = min(crop.shape[1] - 1,
                      target.transform.page_to_analysis(expected_pt, 0)[0] - x1)
    assert detection.plot_bbox is not None
    assert detection.plot_bbox.x2 == pytest.approx(expected_px, abs=2)


def test_real_middle_bottom_categories_include_full_observed_row(calibration_page):
    page, target = calibration_page
    engine = page._engine
    image = engine.get_analysis_image(target)
    items = engine._pdf_text_items(target, 0, 0, image.shape[1], image.shape[0])
    panel = Panel(label="e", bbox_analysis=target.panels[4].bbox_analysis)
    engine._analyze_panel(image, items, BBox(*panel.bbox_analysis), panel, None, target=target)
    group = panel.group("x")
    assert group is not None
    assert [t.text for t in group.ticks] == [
        "Bundel", "Wardan", "JHB-146", "Fahli", "Saidi", "Mescavi"]


@pytest.mark.parametrize("scale", [1, 2])
def test_bottom_axis_span_outranks_tall_bar_edges(scale):
    image = np.full((400 * scale, 600 * scale, 3), 255, dtype=np.uint8)
    def line(start, end):
        cv2.line(image, tuple(int(x * scale) for x in start),
                 tuple(int(x * scale) for x in end), (0, 0, 0), 2 * scale)
    line((40, 30), (40, 320))
    line((40, 320), (520, 320))
    for left, top in [(90, 80), (200, 100), (350, 40)]:
        line((left, 320), (left, top))
        line((left, top), (left + 25, top))
        line((left + 25, top), (left + 25, 320))
    detected = AxisDetector().detect(image, [])
    assert detected.plot_bbox is not None
    assert detected.plot_bbox.x2 / scale == pytest.approx(520, abs=2)


@pytest.mark.parametrize("panel_index", [0, 3])
def test_neighbor_zero_is_not_a_reliable_broken_axis(calibration_page, panel_index):
    page, target = calibration_page
    group = target.panels[panel_index].group("y")
    # Retain the actual conflicting inputs, including identities and manual
    # provenance. Rejecting a model must not silently repair a user's ticks.
    group.ticks[-1].source = "manual"
    before = [t.to_dict() for t in group.ticks]
    page._engine.recalc.refit_axis_group(group)
    assert not group.model_params.get("broken", False)
    assert group.fit_error["monotonic"] is False
    assert group.confidence < 0.6
    assert group.review_state == ReviewState.FORCED_REVIEW
    assert [t.to_dict() for t in group.ticks] == before


@pytest.mark.parametrize("direction", [1, -1])
def test_broken_axis_preserves_both_valid_directions(direction):
    pixels = [100, 150, 200, 250, 400, 450, 500, 550]
    values = [direction * v for v in [0, 1, 2, 3, 70, 80, 90, 100]]
    ticks = [Tick(str(v), str(v), p, v, "numeric")
             for p, v in zip(pixels, values)]
    model = AxisCalibrator().fit("y", ticks)
    assert model.broken
    assert model.fit_error.monotonic
    for tick in ticks:
        assert model.pixel_to_value(tick.pixel) == pytest.approx(tick.value, abs=1e-8)


def test_regular_numeric_axis_keeps_real_bar_value_with_edge_tick_jitter():
    # Fig.6 perturbed 300 DPI: OCR located both end labels a few pixels away
    # from their true tick marks. The bar top is measured independently in PDF pt.
    pixels = [115.0, 215.5, 314.0, 412.5, 508.5]
    values = [12.0, 9.0, 6.0, 3.0, 0.0]
    ticks = [Tick(str(v), str(v), p, v, "numeric")
             for p, v in zip(pixels, values)]
    model = AxisCalibrator().fit("y", ticks, robust_geometry=True)
    bar_top_px = (643.096 - 583.0) * 300.0 / 72.0
    assert len(model.ticks) == 5
    assert model.axis_type == "linear"
    assert model.pixel_to_value(bar_top_px) == pytest.approx(7.9949, abs=0.08)


def test_auto_axis_refit_keeps_model_until_a_user_edits_a_tick():
    group = AxisGroup(role="y", side="left")
    group.ticks = [AxisTick(pixel=p, value=v, text=str(v), source="auto")
                   for p, v in zip([115.0, 215.5, 314.0, 412.5, 508.5],
                                   [12.0, 9.0, 6.0, 3.0, 0.0])]
    recalc = RecalcEngine()
    recalc.refit_axis_group(group, robust_geometry=True)
    auto_params = dict(group.model_params)
    recalc.refit_axis_group(group)
    assert group.model_params["a"] == pytest.approx(auto_params["a"], abs=1e-12)
    assert group.model_params["b"] == pytest.approx(auto_params["b"], abs=1e-12)
    group.ticks[0].source = "manual"
    recalc.refit_axis_group(group)
    assert abs(group.model_params["b"] - auto_params["b"]) > 0.01


def test_opposed_jump_between_monotone_segments_is_not_a_broken_axis():
    pixels = [100, 150, 200, 250, 400, 450, 500, 550]
    values = [0, 1, 2, 3, -70, -60, -50, -40]
    ticks = [Tick(str(v), str(v), p, v, "numeric")
             for p, v in zip(pixels, values)]
    model = AxisCalibrator().fit("x", ticks)
    assert not model.broken
    assert not model.fit_error.monotonic
    assert model.confidence < 0.6


@pytest.mark.parametrize("panel_index,expected", [(0, [0, 2, 4, 6, 8, 10, 12]),
                                                  (3, [0, 5, 10, 15, 20])])
@pytest.mark.parametrize("dpi", [150, 300, 600])
def test_real_boundary_reset_is_excluded_with_auditable_warning(
        calibration_page, panel_index, expected, dpi):
    page, target = calibration_page
    engine = page._engine
    target.analysis_dpi = dpi
    image = engine.get_analysis_image(target)
    items = engine._pdf_text_items(target, 0, 0, image.shape[1], image.shape[0])
    original = target.panels[panel_index]
    bounds = tuple(v * dpi / 300 for v in original.bbox_analysis)
    panel = Panel(label=original.label, bbox_analysis=bounds)
    engine._analyze_panel(image, items, BBox(*bounds), panel, None, target=target)
    group = panel.group("y")
    assert [t.value for t in group.ticks] == expected
    assert group.model_params.get("broken") is False
    assert group.fit_error["monotonic"] is True
    # The excluded observation remains in the saved warning payload, and its
    # uncertain ownership must not silently become an automatic acceptance.
    warnings = [w for w in panel.warnings if w["code"] == "AXIS_BOUNDARY_TICK_CONFLICT"]
    assert len(warnings) == 1
    assert float(warnings[0]["excluded_tick"]["text"]) == 0
    assert len(warnings[0]["excluded_tick"]["bbox_analysis"]) == 4
    assert group.review_state == ReviewState.FORCED_REVIEW
    assert group.confidence < 0.6


def _numeric_items(pixels, values, *, scale=1, source="pdf"):
    return [TextItem(str(v), BBox(0, (p - 5) * scale, 10 * scale, (p + 5) * scale),
                     source=source) for p, v in zip(pixels, values)]


@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize("scale", [1, 3])
def test_boundary_reset_requires_unique_consensus_and_retains_real_extrema(direction, scale):
    exclude = tick_detector.exclude_boundary_reset_ticks
    pixels = [0, 20, 40, 60, 80, 100]
    values = [direction * v for v in [0, 20, 15, 10, 5, 0]]
    items = _numeric_items(pixels, values, scale=scale)
    selected, rejected = exclude(items, 0, 100 * scale)
    assert selected == items[1:]
    assert rejected == items[:1]
    # A genuine boundary extremum is retained, including negative/inverted axes.
    good = _numeric_items(pixels, [direction * v for v in [25, 20, 15, 10, 5, 0]], scale=scale)
    assert exclude(good, 0, 100 * scale) == (good, [])


@pytest.mark.parametrize("pixels,values,source", [
    ([0, 20, 40, 60, 80, 100], [20, 15, 0, 10, 5, 0], "pdf"),  # interior conflict
    ([0, 20, 40, 60, 80, 100], [9, 20, 15, 10, 5, 0], "pdf"),  # no repeated endpoint
    ([0, 20, 40, 60, 80, 100], [0, 20, 15, 10, 5, 0], "manual"),
    ([0, 20, 40, 60, 80, 100], [0, 20, 15, 10, 5, 0], "confirmed"),
    ([0, 20, 40, 60, 80, 100], [0, 17, 16, 10, 5, 0], "pdf"),  # weak model
    ([0, 5, 40, 60, 80, 100], [0, 0, 10, 20, 30, 40], "pdf"),  # ambiguous duplicate
])
def test_boundary_reset_does_not_repair_unsupported_or_manual_inputs(pixels, values, source):
    items = _numeric_items(pixels, values, source=source)
    assert tick_detector.exclude_boundary_reset_ticks(items, 0, 100) == (items, [])


def test_shared_axis_cannot_promote_excluded_boundary_conflict(calibration_page):
    page, target = calibration_page
    engine = page._engine
    image = engine.get_analysis_image(target)
    items = engine._pdf_text_items(target, 0, 0, image.shape[1], image.shape[0])
    panels = [Panel(label=p.label, bbox_analysis=p.bbox_analysis) for p in target.panels]
    for index in (0, 3):
        engine._analyze_panel(image, items, BBox(*panels[index].bbox_analysis),
                              panels[index], None, target=target)
    assert engine._inherit_shared_axis(target, panels, "y") == 4
    for index, panel in enumerate(panels):
        group = panel.group("y")
        assert len(group.ticks) == (7 if index < 3 else 5)
        assert group.review_state == ReviewState.FORCED_REVIEW
        assert group.confidence < 0.6


@pytest.mark.parametrize("scale", [1, 4])
def test_y_tick_column_separates_rotated_title_without_losing_large_labels(scale):
    labels = [TextItem(str(v), BBox(70 * scale, (y - 7) * scale,
                                    90 * scale, (y + 7) * scale), source="pdf")
              for y, v in [(30, 20), (70, 15), (110, 10), (150, 5), (190, 0)]]
    title = TextItem("CO2", BBox(35 * scale, 105 * scale, 43 * scale, 135 * scale))
    selected = tick_detector.select_y_tick_items(labels + [title], 100 * scale, 0, 210 * scale)
    assert selected == labels


def test_numeric_and_text_category_labels_in_one_y_column_are_preserved():
    items = [TextItem(text, BBox(40, y - 6, 90, y + 6))
             for text, y in [("Control", 20), ("30", 60), ("60", 100), ("90", 140)]]
    assert tick_detector.select_y_tick_items(items, 100, 0, 160, band_width=100) == items


def test_corrected_y_labels_do_not_crop_out_a_true_high_bar(calibration_page):
    page, target = calibration_page
    engine = page._engine
    image = engine.get_analysis_image(target)
    items = engine._pdf_text_items(target, 0, 0, image.shape[1], image.shape[0])
    original = target.panels[3]
    panel = Panel(label=original.label, bbox_analysis=original.bbox_analysis)
    engine._analyze_panel(image, items, BBox(*panel.bbox_analysis), panel, None, target=target)
    reference = json.loads((ROOT / "tests/fixtures/v4_review/chaudhary_fig5_lower2.json")
                           .read_text(encoding="utf-8"))
    # Feed independent physical bar positions to the actual isolation decision;
    # this validates bounds, not the still-unfixed object extraction.
    panel.series = [Series(points=[DataPoint(
        pixel_x=target.transform.page_to_analysis(b["x_pt"], b["y_pt"])[0],
        pixel_y=target.transform.page_to_analysis(b["x_pt"], b["y_pt"])[1], source="auto")
        for b in reference["panels"][3]["bars"]])]
    inside, outside = split_outside_isolation(panel)
    assert not outside
    assert len(inside) == 12


def test_observed_plot_bounds_preserve_unlabelled_extrema_and_category_edges():
    panel = Panel(bbox_analysis=(50, 20, 550, 400))
    panel.plot_bbox_analysis = (100, 50, 500, 350)
    panel.axis_groups = [
        AxisGroup(role="x", ticks=[AxisTick(pixel=x, value=i, text=str(i))
                                   for i, x in enumerate([200, 300, 400])]),
        AxisGroup(role="y", ticks=[AxisTick(pixel=y, value=v, text=str(v))
                                   for y, v in [(300, 0), (200, 10), (100, 20)]])]
    valid = DataPoint(pixel_x=110, pixel_y=60, source="auto")
    invalid = DataPoint(pixel_x=530, pixel_y=60, source="auto")
    panel.series = [Series(points=[valid, invalid])]
    assert compute_isolation_bbox(panel) == panel.plot_bbox_analysis
    assert split_outside_isolation(panel) == ([valid], [invalid])
    restored = Panel.from_dict(panel.to_dict())
    assert restored.plot_bbox_analysis == panel.plot_bbox_analysis


# ------------------------------------------------- A04 本批：灰度位图双面板（Engela 2021 Fig.6 型）
# 独立真值：测试产物/人工验收/20261024_05_A04本批几何定标核验/开发侧证据/
# fig6_truth.json（原生位图测量，正文百分比 41/31/41/34 四项互证）。
# 夹具 = 真实失败现场烘焙：Fig.6 位图（p8 xref161）标准框渲染的面板 b 裁剪
# ——x 轴因 JPEG 8×8 块边界振铃致 Canny 边缘碎裂（Hough 0 检出，暗核 699px
# 连续）；切分残条（邻面板右边框 x≈1-4）与真左轴（x≈175）并存。

FIG6_PANEL_B = ROOT / "tests/fixtures/v4_review/engela_fig6_panel_b.png"


def _fig6_panel_b_crop():
    return cv2.imdecode(np.fromfile(FIG6_PANEL_B, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)


def test_fuzzy_axis_line_is_found_by_dark_runs():
    det = AxisDetector().detect(_fig6_panel_b_crop(), [], None)
    assert det.x_axis_y is not None and abs(det.x_axis_y - 499) <= 3


def test_sibling_border_sliver_is_not_the_left_axis():
    det = AxisDetector().detect(_fig6_panel_b_crop(), [], None)
    assert det.y_axis_x is not None and abs(det.y_axis_x - 176) <= 3


def test_lone_edge_line_is_still_usable():
    # 贴缘细条是唯一候选时不得跳掉（用户贴轴紧框场景）
    crop = _fig6_panel_b_crop().copy()
    crop[:, 173:180] = 255            # 移除真左轴，仅剩贴缘残条
    det = AxisDetector().detect(crop, [], None)
    assert det.y_axis_x is not None and det.y_axis_x <= 5


def test_wide_category_word_joins_the_axis_tick_row():
    from app.workbench.engine import _extend_x_row_with_same_line_words
    plot = BBox(100, 100, 700, 497)
    july = TextItem(text="July", bbox=BBox(259, 502, 328, 546), confidence=0.99, source="ocr")
    sept = TextItem(text="September", bbox=BBox(559, 507, 720, 541), confidence=0.99, source="ocr")
    sentence = TextItem(text="measurements were done", bbox=BBox(150, 512, 620, 540),
                        confidence=0.9, source="ocr")
    legend = TextItem(text="Ambient air", bbox=BBox(256, 30, 419, 58), confidence=0.9, source="ocr")
    out = _extend_x_row_with_same_line_words([july], [july, sept, sentence, legend], plot)
    assert {i.text for i in out} == {"July", "September"}


def test_panel_with_local_calibration_survives_empty_reextract():
    engine = WorkbenchEngine()
    target = ExtractionTarget(page_no=1, bbox_pt=(0, 0, 100, 100))
    real = Panel(label="a")
    group = AxisGroup(role="y", side="left", model_type="linear")
    group.ticks = [AxisTick(pixel=p, value=v) for p, v in
                   ((100, 12.0), (200, 9.0), (300, 6.0), (400, 3.0), (500, 0.0))]
    real.axis_groups = [group]
    other = Panel(label="main")
    series = Series(name="s")
    series.points = [DataPoint(pixel_x=1, pixel_y=1, x_value=1, y_value=1)]
    other.series = [series]
    kept = engine._inherit_and_refill(target, [real, other], None)
    assert [p.label for p in kept] == ["a", "main"]


def test_boxed_two_column_spines_preserve_left_tick_strip_and_split_gutter():
    from app.workbench.engine import _split_columns_by_spines

    image = np.full((520, 1700, 3), 255, dtype=np.uint8)
    for x1, x2 in ((120, 812), (985, 1675)):
        cv2.rectangle(image, (x1, 20), (x2, 440), (0, 0, 0), 2)
    cols = _split_columns_by_spines(image, BBox(0, 0, 1700, 520))
    assert len(cols) == 2
    assert cols[0].x1 == 0
    assert 812 < cols[1].x1 < 985


def test_connected_edge_spine_is_not_skipped_for_internal_vertical_line():
    image = np.full((400, 600, 3), 255, dtype=np.uint8)
    cv2.line(image, (2, 30), (2, 340), (0, 0, 0), 2)
    cv2.line(image, (2, 340), (540, 340), (0, 0, 0), 2)
    cv2.line(image, (95, 80), (95, 340), (0, 0, 0), 2)
    det = AxisDetector().detect(image, [], None)
    assert det.y_axis_x is not None and det.y_axis_x <= 5


def test_extend_x_row_does_not_pollute_numeric_ticks_or_append_numbers():
    from app.workbench.engine import _extend_x_row_with_same_line_words

    plot = BBox(100, 50, 900, 400)
    numeric_row = [
        TextItem(text=str(k), bbox=BBox(100 + k * 70, 410, 118 + k * 70, 430),
                 confidence=0.99, source="pdf-text")
        for k in range(1, 9)
    ]
    merged_num = TextItem(text="910", bbox=BBox(740, 410, 920, 430),
                          confidence=0.99, source="pdf-text")
    assert _extend_x_row_with_same_line_words(
        numeric_row, numeric_row + [merged_num], plot) == numeric_row

    july = TextItem(text="July", bbox=BBox(259, 410, 328, 435), confidence=0.99, source="ocr")
    stray_num = TextItem(text="910", bbox=BBox(559, 410, 720, 435), confidence=0.99, source="ocr")
    assert _extend_x_row_with_same_line_words([july], [july, stray_num], plot) == [july]


def test_y_tick_selection_keeps_two_tick_log_column_over_rotated_title():
    log_labels = [
        TextItem("101", BBox(72, 60, 92, 76), source="pdf-text"),
        TextItem("100", BBox(72, 180, 92, 196), source="pdf-text"),
    ]
    rotated_title = [
        TextItem("Y", BBox(54, 80, 62, 96), source="pdf-text"),
        TextItem("var", BBox(54, 110, 62, 132), source="pdf-text"),
        TextItem("(unit)", BBox(54, 145, 62, 175), source="pdf-text"),
    ]
    selected = tick_detector.select_y_tick_items(
        log_labels + rotated_title, 100, 20, 220)
    assert selected == log_labels


def test_y_items_to_ticks_normalizes_spine_cross_zero():
    y_items = [
        TextItem("12", BBox(133, 70, 167, 110), source="ocr"),
        TextItem("9", BBox(145, 232, 167, 272), source="ocr"),
        TextItem("6", BBox(145, 394, 167, 434), source="ocr"),
        TextItem("3", BBox(145, 556, 167, 596), source="ocr"),
        TextItem("t0", BBox(133, 718, 183, 760), source="ocr"),
    ]
    y_ticks = tick_detector.items_to_ticks(y_items, axis="y")
    assert [t.value for t in y_ticks] == [12.0, 9.0, 6.0, 3.0, 0.0]
    assert all(t.kind == "numeric" for t in y_ticks)

    x_items = [
        TextItem("T0", BBox(100, 500, 130, 520), source="ocr"),
        TextItem("T1", BBox(200, 500, 230, 520), source="ocr"),
    ]
    x_ticks = tick_detector.items_to_ticks(x_items, axis="x")
    assert all(t.kind == "category" for t in x_ticks)


def test_empty_panels_are_not_partially_dropped_when_all_zero_or_rescue_only():
    engine = WorkbenchEngine()
    target = ExtractionTarget(page_no=1, bbox_pt=(0, 0, 100, 100))

    p_a = Panel(label="a")
    g_a = AxisGroup(role="y", side="left", model_type="linear")
    g_a.ticks = [AxisTick(pixel=p, value=v, source="auto")
                 for p, v in ((100, 10.0), (200, 5.0), (300, 0.0))]
    p_a.axis_groups = [g_a]

    p_b = Panel(label="b")
    g_b = AxisGroup(role="y", side="left", model_type="linear")
    g_b.ticks = [AxisTick(pixel=p, value=v, source="auto")
                 for p, v in ((100, 10.0), (300, 0.0))]
    p_b.axis_groups = [g_b]

    kept_all_zero = engine._inherit_and_refill(target, [p_a, p_b], None)
    assert [p.label for p in kept_all_zero] == ["a", "b"]

    p_rescue = Panel(label="c")
    g_r = AxisGroup(role="y", side="left", model_type="linear")
    g_r.ticks = [AxisTick(pixel=p, value=v, source="v3-labels")
                 for p, v in ((100, 10.0), (200, 5.0), (300, 0.0))]
    p_rescue.axis_groups = [g_r]

    p_main = Panel(label="main")
    s_main = Series(name="s", points=[DataPoint(pixel_x=1, pixel_y=1, x_value=1, y_value=1)])
    p_main.series = [s_main]

    kept_with_points = engine._inherit_and_refill(target, [p_a, p_rescue, p_main], None)
    assert [p.label for p in kept_with_points] == ["a", "main"]


def test_external_pdf_caption_fragments_do_not_overwrite_bitmap_panel_ocr():
    from app.workbench.models import CropTransform

    class _FakePage:
        def get_text(self, mode):
            if mode == "dict":
                return {"blocks": []}
            # 4 caption fragments in the 20pt bottom extension (y_pt = 726..736 > 721),
            # 0 words inside the bitmap panel (y_pt = 587..721).
            return [
                (110.0, 728.0, 120.0, 736.0, "of", 0, 0, 0),
                (140.0, 728.0, 150.0, 736.0, "in", 0, 0, 1),
                (170.0, 728.0, 176.0, 736.0, "3", 0, 0, 2),
                (200.0, 728.0, 212.0, 736.0, "ns", 0, 0, 3),
            ]

    class _FakeDoc:
        _doc = [_FakePage()]

    engine = WorkbenchEngine()
    engine.document = _FakeDoc()
    target = ExtractionTarget(page_no=1, bbox_pt=(90.0, 583.0, 505.0, 725.0))
    target.transform = CropTransform(
        page_no=1, bbox_pt=target.bbox_pt, dpi=300.0, clip_pt=target.bbox_pt)
    assert engine._pdf_text_items(target, 0, 0, 800, 590) == []

