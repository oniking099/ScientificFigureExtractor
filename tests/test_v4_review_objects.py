"""Real PDF object precision; GUI EXE acceptance remains a separate gate."""
import json
from pathlib import Path

import pymupdf
import pytest

from app.axes.axis_detector import AxisDetectionResult
from app.models.schemas import BBox
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import ExtractionTarget, Panel
from app.workbench.v4_pipeline import post_process_target


ROOT = Path(__file__).resolve().parents[1]
REFERENCE = json.loads((ROOT / "tests/fixtures/v4_review/chaudhary_fig5_lower2.json")
                       .read_text(encoding="utf-8"))


@pytest.mark.parametrize("dpi", [150, 300, 600])
def test_real_outline_bars_match_every_physical_object_once(dpi):
    raw = json.loads((ROOT / "tests/fixtures/v4_review/chaudhary_initial_project.json").read_text(encoding="utf-8"))
    engine = WorkbenchEngine()
    engine.load_document(ROOT / REFERENCE["paper_relative"])
    try:
        target = ExtractionTarget.from_dict(raw["targets"][0])
        target.analysis_dpi = dpi
        image = engine.get_analysis_image(target)
        items = engine._pdf_text_items(target, 0, 0, image.shape[1], image.shape[0])
        panels = [Panel(label=p.label, bbox_analysis=tuple(v * dpi / 300 for v in p.bbox_analysis))
                  for p in target.panels]
        target.panels = panels
        for panel in panels:
            engine._analyze_panel(image, items, BBox(*panel.bbox_analysis), panel, None, target=target)
        target.panels = engine._inherit_and_refill(target, panels, image)
        post_process_target(target, engine)
        assert len(target.panels) == 6
        for panel, expected in zip(target.panels, REFERENCE["panels"]):
            points = [p for s in panel.series for p in s.points]
            assert len(points) == len(expected["bars"]), (panel.label, len(points))
            unmatched = list(points)
            series_for_reference = {}
            for bar in expected["bars"]:
                matching = [p for p in unmatched if max(abs(a - b) for a, b in zip(
                    target.transform.analysis_to_page(p.pixel_x, p.pixel_y),
                    (bar["x_pt"], bar["y_pt"]))) <= .35]
                assert len(matching) == 1, (panel.label, bar["x_pt"], bar["y_pt"], len(matching))
                point = matching[0]
                unmatched.remove(point)
                assert point.extra.get("layer") == "bar"
                assert point.y_value == pytest.approx(bar["y_reference"], abs=.08)
                owner = next(s.series_id for s in panel.series if point in s.points)
                series_for_reference.setdefault(bar["series_index"], set()).add(owner)
                assert not point.extra.get("suggest_delete")
            assert not unmatched
            assert len(series_for_reference) == 2
            assert all(len(owners) == 1 for owners in series_for_reference.values())
            assert len(set.union(*series_for_reference.values())) == 2
    finally:
        engine.document.close()


@pytest.mark.parametrize("dpi", [150, 300, 600])
@pytest.mark.parametrize("cut_offset", [-1, 0])
def test_real_truncated_outline_keeps_evidence_without_texture_points(dpi, cut_offset):
    raw = json.loads((ROOT / "tests/fixtures/v4_review/chaudhary_initial_project.json").read_text(encoding="utf-8"))
    engine = WorkbenchEngine()
    engine.load_document(ROOT / REFERENCE["paper_relative"])
    try:
        target = ExtractionTarget.from_dict(raw["targets"][0])
        target.analysis_dpi = dpi
        image = engine.get_analysis_image(target)
        items = engine._pdf_text_items(target, 0, 0, image.shape[1], image.shape[0])
        expected = REFERENCE["panels"][3]
        last = max(expected["bars"], key=lambda b: b["x_pt"])
        bounds = [v * dpi / 300 for v in target.panels[3].bbox_analysis]
        bounds[2] = target.transform.page_to_analysis(last["x_pt"] + cut_offset, 0)[0]
        panel = Panel(label="d", bbox_analysis=tuple(bounds))
        engine._analyze_panel(image, items, BBox(*bounds), panel, None, target=target)
        points = [p for s in panel.series for p in s.points]
        assert len(points) == 11
        for bar in expected["bars"]:
            matching = [p for p in points if max(abs(a - b) for a, b in zip(
                target.transform.analysis_to_page(p.pixel_x, p.pixel_y),
                (bar["x_pt"], bar["y_pt"]))) <= .35]
            assert len(matching) == (0 if bar is last else 1)
        assert all(p.extra.get("layer") == "bar" for p in points)
        warnings = [w for w in panel.warnings if w["code"] == "VECTOR_BAR_TRUNCATED"]
        assert len(warnings) == 1
        assert warnings[0]["missing_edges"] == ["right"]
        assert len(warnings[0]["pdf_paths"]) > 3
        assert warnings[0] in Panel.from_dict(panel.to_dict()).warnings
    finally:
        engine.document.close()


@pytest.mark.parametrize("dpi", [150, 600])
@pytest.mark.parametrize("only_truncated", [False, True])
@pytest.mark.parametrize("with_marker", [False, True])
def test_partial_bar_paths_are_owned_even_without_accepted_points(tmp_path, dpi, only_truncated, with_marker):
    path = tmp_path / "cropped-outline.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=240, height=220)
        for x, top in [(50, 40), (110, 80), (170, 60)]:
            page.draw_polyline([(x - 5, 170), (x - 5, top), (x + 5, top), (x + 5, 170)], width=.4)
            for y in range(top + 3, 166, 3):
                page.draw_line((x - 4, y + 2), (x - 2, y), width=.3)
        if with_marker:
            page.draw_circle((167, 90), 1, color=(0, 0, 0), fill=(0, 0, 0))
        document.save(path)
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        target = ExtractionTarget(page_no=1, bbox_pt=(0, 0, 240, 220), analysis_dpi=dpi)
        image = engine._build_analysis_image(target)
        panel = Panel(bbox_analysis=(0, 0, image.shape[1], image.shape[0]))
        scale = target.transform.scale
        panel.isolation_bbox = tuple(v * scale for v in (164 if only_truncated else 0, 0, 170, 200))
        detection = AxisDetectionResult(plot_bbox=BBox(*panel.bbox_analysis), x_axis_y=170 * scale, y_axis_x=0)
        result = engine._parse_panel_points(image, panel, target, [], detection)
        points = [p for s in panel.series for p in s.points]
        bars = [p for p in points if p.extra.get("layer") == "bar"]
        markers = [p for p in points if p.extra.get("layer") != "bar"]
        assert len(bars) == (0 if only_truncated else 2)
        assert len(markers) == int(with_marker)
        if with_marker:
            assert target.transform.analysis_to_page(markers[0].pixel_x, markers[0].pixel_y) == pytest.approx((167, 90), abs=.03)
        assert result is bool(points)
        warnings = [w for w in panel.warnings if w["code"] == "VECTOR_BAR_TRUNCATED"]
        assert len(warnings) == 1
        assert warnings[0]["missing_edges"] == ["right"]
    finally:
        engine.document.close()


@pytest.mark.parametrize("dpi", [150, 600])
@pytest.mark.parametrize("negative", [False, True])
@pytest.mark.parametrize("marker_count", [1, 3])
def test_open_bars_use_connected_value_cap_and_preserve_mixed_markers(tmp_path, dpi, negative, marker_count):
    path = tmp_path / "open-bars-and-markers.pdf"
    baseline = 80 if negative else 170
    ends = [140, 120, 84] if negative else [55, 100, 166]
    centers = [50, 110, 170]
    marker_positions = [(50, 65), (125, 40), (190, 50)][:marker_count]
    with pymupdf.open() as document:
        page = document.new_page(width=240, height=220)
        for x, end in zip(centers, ends):
            page.draw_polyline([(x - 5, baseline), (x - 5, end),
                                (x + 5, end), (x + 5, baseline)], color=(.2, .2, .2), width=.4)
            # Parallel body texture must not become individual dash markers.
            for y in range(int(min(end, baseline)) + 1, int(max(end, baseline)) - 3, 3):
                page.draw_line((x - 4, y + 2), (x - 2, y), width=.3)
        for x, y in marker_positions:
            page.draw_circle((x, y), 2, color=(0, 0, 0), fill=(0, 0, 0))
        document.save(path)
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        target = ExtractionTarget(page_no=1, bbox_pt=(0, 0, 240, 220), analysis_dpi=dpi)
        image = engine._build_analysis_image(target)
        panel = Panel(bbox_analysis=(0, 0, image.shape[1], image.shape[0]))
        detection = AxisDetectionResult(plot_bbox=BBox(*panel.bbox_analysis),
                                        x_axis_y=baseline * target.transform.scale, y_axis_x=0)
        assert engine._parse_panel_points(image, panel, target, [], detection)
        points = [p for s in panel.series for p in s.points]
        bars = [p for p in points if p.extra.get("layer") == "bar"]
        markers = [p for p in points if p.extra.get("layer") != "bar"]
        assert len(bars) == 3
        assert len(markers) == marker_count
        for got, wanted in zip(sorted(bars, key=lambda p: p.pixel_x), zip(centers, ends)):
            assert target.transform.analysis_to_page(got.pixel_x, got.pixel_y) == pytest.approx(wanted, abs=.03)
        for got, wanted in zip(sorted(markers, key=lambda p: p.pixel_x), marker_positions):
            assert target.transform.analysis_to_page(got.pixel_x, got.pixel_y) == pytest.approx(wanted, abs=.03)
    finally:
        engine.document.close()
