"""Native visible axis spans: real PDF geometry, no substituted detector results.

The narrow unit boundary accepts an explicit raster candidate; the real-paper
cases below also run the actual raster detector and both production call sites.
"""
import json
from pathlib import Path

import pymupdf
import pytest

from app.axes.axis_detector import AxisDetectionResult
from app.models.schemas import BBox
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import ExtractionTarget, Panel

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = json.loads((ROOT / "tests/fixtures/v4_review/chaudhary_fig5_lower2.json")
                       .read_text(encoding="utf-8"))


@pytest.mark.parametrize("dpi", [150, 300, 600])
@pytest.mark.parametrize("shape", ["left_clipped", "paired_gap", "lone_gap", "different_offsets", "different_widths", "ambiguous_pairs"])
def test_native_frame_ownership_requires_visible_span_or_consistent_border_pair(tmp_path, dpi, shape):
    """Rejecting an intersecting axis or accepting one disconnected line is wrong."""
    path = tmp_path / "frame-ownership.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=440, height=180)
        page.draw_line((20, 20), (20, 140), width=.4)
        gap = 0 if shape == "left_clipped" else .6
        page.draw_line((20, 140 + gap), (200, 140 + gap), width=.4)
        if shape not in ("left_clipped", "lone_gap"):
            top_gap = -.6 if shape == "different_offsets" else .6
            right = 210 if shape == "different_widths" else 200
            page.draw_line((20, 20 + top_gap), (right, 20 + top_gap), width=.4)
        if shape == "ambiguous_pairs":
            page.draw_line((20, 140.6), (240, 140.6), width=.4)
            page.draw_line((20, 20.6), (240, 20.6), width=.4)
        # An adjacent panel must not provide ownership for the first panel.
        page.draw_line((220, 20), (400, 20), width=.4)
        page.draw_line((220, 140), (400, 140), width=.4)
        document.save(path)
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        target = ExtractionTarget(page_no=1, bbox_pt=(0, 0, 440, 180), analysis_dpi=dpi)
        engine._build_analysis_image(target)
        scale = dpi / 72
        context_left = 20.2 if shape == "left_clipped" else 0
        detection = AxisDetectionResult(plot_bbox=BBox(*(
            v * scale for v in (20 - context_left, 20, 160 - context_left, 140))), confidence=1)
        report = engine._refine_pdf_y_frame(
            target, detection, context_left * scale, 0,
            (context_left * scale, 0, 199.5 * scale, 160 * scale))
        accepted = shape in ("left_clipped", "paired_gap")
        assert detection.plot_bbox.x2 / scale + context_left == pytest.approx(199.5 if accepted else 160)
        assert (report["right_status"] == "accepted") is accepted
        if accepted:
            assert report["native_right_pt"] == pytest.approx(200)
        if shape == "ambiguous_pairs":
            assert report["right_status"] == "ambiguous"
    finally:
        engine.document.close()


@pytest.mark.parametrize("top,bottom", [
    (177.52401459854016, 471.95408759124086),
    (181.8538686131387, 477.72722627737227),
])
@pytest.mark.parametrize("dpi", [150, 300, 600])
def test_fresh_real_selection_preserves_frames_and_every_object_without_saved_panels(top, bottom, dpi):
    """The public analysis path must work without pre-populated panel geometry."""
    from app.workbench.v4_pipeline import post_process_target

    engine = WorkbenchEngine()
    engine.load_document(ROOT / REFERENCE["paper_relative"])
    try:
        target = engine.create_manual_target(9, (
            170.3075912408759, top, 558.5511678832117, bottom))
        target.analysis_dpi = dpi
        engine.analyze_target(target)
        post_process_target(target, engine)
        assert len(target.panels) == 6
        for panel, expected in zip(target.panels, REFERENCE["panels"]):
            reports = [w for w in panel.warnings if w["code"] == "PDF_PLOT_FRAME"]
            assert len(reports) == 1 and reports[0]["right_status"] == "accepted", panel.label
            assert reports[0]["native_right_pt"] == pytest.approx(expected["plot_bbox_pt"][2], abs=.35)
            points = [p for s in panel.series for p in s.points]
            assert len(points) == 12, panel.label
            unmatched = list(points)
            for bar in expected["bars"]:
                matches = [p for p in unmatched if max(abs(a - b) for a, b in zip(
                    target.transform.analysis_to_page(p.pixel_x, p.pixel_y),
                    (bar["x_pt"], bar["y_pt"]))) <= .35]
                assert len(matches) == 1, (panel.label, bar)
                point = matches[0]
                unmatched.remove(point)
                assert point.y_value == pytest.approx(bar["y_reference"], abs=.08)
            assert [t.text for t in panel.group("x").ticks] == expected["categories"]
    finally:
        engine.document.close()


def test_explicit_single_panel_selection_overrides_native_grid():
    engine = WorkbenchEngine()
    engine.load_document(ROOT / REFERENCE["paper_relative"])
    try:
        target = engine.create_manual_target(9, (
            170.3075912408759, 181.8538686131387, 558.5511678832117, 477.72722627737227))
        target.analysis_dpi = 600
        target.no_split = True
        engine.analyze_target(target)
        assert len(target.panels) == 1
    finally:
        engine.document.close()


@pytest.mark.parametrize("dpi", [150, 300, 600])
@pytest.mark.parametrize("shape", ["closed", "paired_gap", "unequal_gaps", "bottom_only", "top_only", "different_widths",
                                   "adjacent_borders", "deep_crop", "uncropped", "ambiguous_top"])
def test_top_clipped_frame_needs_both_own_borders_near_selection_edge(tmp_path, dpi, shape):
    """A data-internal raster top is corrected only by an owned native frame."""
    path = tmp_path / "top-clipped.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=440, height=180)
        page.draw_line((20, 20), (20, 140), width=.4)
        if shape == "ambiguous_top":
            page.draw_line((20, 19), (20, 140), width=.4)
            page.draw_line((20, 19), (200, 19), width=.4)
        left = 220 if shape == "adjacent_borders" else 20
        top_gap = -.6 if shape == "unequal_gaps" else .6 if shape == "paired_gap" else 0
        bottom_gap = .6 if shape in ("paired_gap", "unequal_gaps") else 0
        if shape != "bottom_only":
            right = 210 if shape == "different_widths" else 200
            page.draw_line((left, 20 + top_gap), (right + left - 20, 20 + top_gap), width=.4)
        if shape != "top_only":
            page.draw_line((left, 140 + bottom_gap), (left + 180, 140 + bottom_gap), width=.4)
        document.save(path)
    clip_top = 0 if shape == "uncropped" else 30 if shape == "deep_crop" else 20.4
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        target = ExtractionTarget(page_no=1, bbox_pt=(0, clip_top, 440, 180), analysis_dpi=dpi)
        engine._build_analysis_image(target)
        scale = dpi / 72
        original = BBox(20 * scale, (50 - clip_top) * scale, 160 * scale, (140 - clip_top) * scale)
        detection = AxisDetectionResult(plot_bbox=original, confidence=1)
        context = (0, 0, 210 * scale, (160 - clip_top) * scale)
        report = engine._refine_pdf_y_frame(target, detection, 0, 0, context)
        if shape in ("closed", "paired_gap"):
            assert detection.plot_bbox.y1 == pytest.approx((20 - clip_top) * scale)
            assert detection.plot_bbox.y2 == pytest.approx((140 - clip_top) * scale)
            assert detection.plot_bbox.x2 == pytest.approx(200 * scale)
            assert report["top_clipped"] is True
            assert report["native_top_pt"] == pytest.approx(20)
            assert report["clipped_top_border_paths"]
            frame = detection.plot_bbox
            panel = Panel(bbox_analysis=context, plot_bbox_analysis=(frame.x1, frame.y1, frame.x2, frame.y2))
            from app.workbench.crop_isolation import compute_isolation_bbox
            assert compute_isolation_bbox(panel)[1] == 0  # actual ROI never expands above selection
        else:
            assert detection.plot_bbox == original
            assert report is None
    finally:
        engine.document.close()


@pytest.mark.parametrize("dpi", [150, 300, 600])
def test_physical_frame_does_not_extract_native_objects_above_visible_selection(tmp_path, dpi):
    path = tmp_path / "physical-versus-visible.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=240, height=180)
        page.draw_line((20, 20), (20, 140), width=.4)
        for y in (20, 140):
            page.draw_line((20, y), (200, y), width=.4)
        for x, top in ((60, 21), (110, 80), (160, 60)):
            page.draw_polyline([(x - 5, 140), (x - 5, top), (x + 5, top), (x + 5, 140)], width=.4)
        page.draw_circle((30, 21.3), .65, color=(0, 0, 0), fill=(0, 0, 0))
        page.draw_circle((30, 60), 1, color=(0, 0, 0), fill=(0, 0, 0))
        document.save(path)
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        target = ExtractionTarget(page_no=1, bbox_pt=(0, 22.4, 240, 180), analysis_dpi=dpi)
        image = engine._build_analysis_image(target)
        scale = target.transform.scale
        panel = Panel(bbox_analysis=(0, 0, image.shape[1], image.shape[0]))
        detection = AxisDetectionResult(
            plot_bbox=BBox(20 * scale, (50 - 22.4) * scale, 160 * scale, (140 - 22.4) * scale),
            x_axis_y=(140 - 22.4) * scale, y_axis_x=20 * scale, confidence=1)
        assert engine._parse_panel_points(image, panel, target, [], detection)
        points = [p for s in panel.series for p in s.points]
        assert all(p.pixel_y >= 0 for p in points)
        assert sorted(target.transform.analysis_to_page(p.pixel_x, p.pixel_y) for p in points) == pytest.approx(
            [(30, 60), (110, 80), (160, 60)], abs=.03)
        warnings = [w for w in panel.warnings if w["code"] == "VECTOR_BAR_TRUNCATED"]
        assert len(warnings) == 1 and warnings[0]["missing_edges"] == ["top"]
    finally:
        engine.document.close()


@pytest.mark.parametrize("dpi", [150, 300, 600])
@pytest.mark.parametrize("context_right", [198, 199.5, 201.5])
def test_native_spine_keeps_visible_segment_without_reaching_neighbor(tmp_path, dpi, context_right):
    path = tmp_path / "two-plots.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=440, height=180)
        for left, right in [(20, 200), (220, 400)]:
            page.draw_line((left, 20), (left, 140), width=.4)
            page.draw_line((left, 140.3), (right, 140.3), width=.4)
        document.save(path)
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        target = ExtractionTarget(page_no=1, bbox_pt=(0, 0, 440, 180), analysis_dpi=dpi)
        engine._build_analysis_image(target)
        scale = dpi / 72
        detection = AxisDetectionResult(plot_bbox=BBox(*(v * scale for v in (20, 20, 160, 140))),
                                        confidence=1)
        context = (0, 0, context_right * scale, 160 * scale)
        report = engine._refine_pdf_y_frame(target, detection, 0, 0, context)
        assert detection.plot_bbox.x2 / scale == pytest.approx(min(200, context_right), abs=1e-5)
        assert detection.plot_bbox.y2 / scale == pytest.approx(140, abs=1e-5)
        assert report["native_right_pt"] == pytest.approx(200)
        assert report["right_clipped"] is (context_right < 200)
        assert report["right_status"] == "accepted"
    finally:
        engine.document.close()


@pytest.mark.parametrize("kind", ["disconnected", "ambiguous"])
def test_unowned_or_ambiguous_native_spine_cannot_expand_the_plot(tmp_path, kind):
    path = tmp_path / "unowned-spine.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=440, height=180)
        page.draw_line((20, 20), (20, 140), width=.4)
        page.draw_line((220, 140), (400, 140), width=.4)
        if kind == "ambiguous":
            page.draw_line((20, 140), (200, 140), width=.4)
            page.draw_line((20, 140), (400, 140), width=.4)
        document.save(path)
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        target = ExtractionTarget(page_no=1, bbox_pt=(0, 0, 440, 180), analysis_dpi=72)
        engine._build_analysis_image(target)
        detection = AxisDetectionResult(plot_bbox=BBox(20, 20, 160, 140), confidence=1)
        report = engine._refine_pdf_y_frame(target, detection, 0, 0, (0, 0, 199.5, 160))
        assert detection.plot_bbox.x2 == 160
        assert report["right_status"] == ("ambiguous" if kind == "ambiguous" else "unavailable")
    finally:
        engine.document.close()


@pytest.mark.parametrize("dpi", [150, 300, 600])
@pytest.mark.parametrize("right_change", [-.01, 0, .01])
def test_real_frame_and_last_bar_survive_context_edge_perturbation(dpi, right_change):
    raw = json.loads((ROOT / "tests/fixtures/v4_review/chaudhary_initial_project.json").read_text(encoding="utf-8"))
    engine = WorkbenchEngine()
    engine.load_document(ROOT / REFERENCE["paper_relative"])
    try:
        target = ExtractionTarget.from_dict(raw["targets"][0])
        target.analysis_dpi = dpi
        image = engine.get_analysis_image(target)
        items = engine._pdf_text_items(target, 0, 0, image.shape[1], image.shape[0])
        box = list(target.panels[3].bbox_analysis)
        box[2] += right_change * (box[2] - box[0])
        panel = Panel(label="d", bbox_analysis=tuple(v * dpi / 300 for v in box))
        engine._analyze_panel(image, items, BBox(*panel.bbox_analysis), panel, None, target=target)
        context_right = target.transform.analysis_to_page(panel.bbox_analysis[2], 0)[0]
        right = target.transform.analysis_to_page(panel.plot_bbox_analysis[2], 0)[0]
        assert right == pytest.approx(min(324.51202392578125, context_right), abs=1e-5)
        evidence = [w for w in panel.warnings if w["code"] == "PDF_PLOT_FRAME"]
        assert len(evidence) == 1
        assert evidence[0]["right_status"] == "accepted"
        assert Panel.from_dict(panel.to_dict()).warnings == panel.warnings
        points = [p for s in panel.series for p in s.points]
        assert len(points) == 12
        unmatched = list(points)
        for bar in REFERENCE["panels"][3]["bars"]:
            matches = [p for p in unmatched if max(abs(a - b) for a, b in zip(
                target.transform.analysis_to_page(p.pixel_x, p.pixel_y),
                (bar["x_pt"], bar["y_pt"]))) <= .35]
            assert len(matches) == 1
            point = matches[0]
            unmatched.remove(point)
            assert point.extra.get("layer") == "bar"
            assert point.y_value == pytest.approx(bar["y_reference"], abs=.08)
        assert not unmatched
    finally:
        engine.document.close()
