"""Physical tick positions, independently measured in original PDF geometry."""
import json
from pathlib import Path

import pymupdf
import pytest

from app.models.schemas import BBox
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import ExtractionTarget, Panel


ROOT = Path(__file__).resolve().parents[1]
PAPER = ROOT / "数据汇总20250606/2025-7 Chaudhary et al.2013"
REFERENCE = ROOT / "tests/fixtures/v4_review/chaudhary_fig5_lower2.json"
TICK_PATHS = [[(v, 732 + i) for i, v in enumerate([0, 2, 4, 6, 8, 10, 12])],
              [(v, 459 + i) for i, v in enumerate([0, 5, 10, 15, 20])]]


@pytest.fixture
def real_axes():
    raw = json.loads((ROOT / "tests/fixtures/v4_review/chaudhary_initial_project.json")
                     .read_text(encoding="utf-8"))["targets"][0]
    engine = WorkbenchEngine()
    engine.load_document(PAPER / "2025-7 Chaudhary et al.2013.pdf")
    with pymupdf.open(PAPER / "2025-7 Chaudhary et al.2013.pdf") as document:
        drawings = document[8].get_drawings()
    anchors = [{value: drawings[path]["items"][0][1].y for value, path in paths}
               for paths in TICK_PATHS]
    yield engine, raw, anchors
    engine.document.close()


def _analyze(engine, raw, dpi, indices):
    target = ExtractionTarget.from_dict(raw)
    target.analysis_dpi = dpi
    image = engine.get_analysis_image(target)
    items = engine._pdf_text_items(target, 0, 0, image.shape[1], image.shape[0])
    panels = [Panel(label=p.label, bbox_analysis=tuple(v * dpi / 300 for v in p.bbox_analysis))
              for p in target.panels]
    target.panels = panels
    for index in indices:
        panel = panels[index]
        engine._analyze_panel(image, items, BBox(*panel.bbox_analysis), panel, None, target=target)
    return target, panels


@pytest.mark.parametrize("panel_index", [0, 3])
@pytest.mark.parametrize("dpi", [150, 300, 600])
def test_native_y_ticks_use_physical_lines_instead_of_text_centers(real_axes, panel_index, dpi):
    engine, raw, anchors = real_axes
    target, panels = _analyze(engine, raw, dpi, [panel_index])
    group = panels[panel_index].group("y", "left")
    expected = anchors[panel_index // 3]
    assert sorted(t.value for t in group.ticks) == sorted(expected)
    for tick in group.ticks:
        actual = target.transform.analysis_to_page(0, tick.pixel)[1]
        assert actual == pytest.approx(expected[tick.value], abs=.35)


@pytest.mark.parametrize("dpi", [150, 300, 600])
def test_shared_y_calibration_uses_each_panels_observed_frame(real_axes, dpi):
    engine, raw, anchors = real_axes
    target, panels = _analyze(engine, raw, dpi, range(6))
    engine._inherit_shared_axis(target, panels, "y")
    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))
    for index, panel in enumerate(panels):
        expected = reference["panels"][index]
        source = reference["panels"][expected["row"] * 3]["plot_bbox_pt"]
        destination = expected["plot_bbox_pt"]
        group = panel.group("y", "left")
        assert sorted(t.value for t in group.ticks) == sorted(anchors[expected["row"]])
        for tick in group.ticks:
            relative = (anchors[expected["row"]][tick.value] - source[1]) / (source[3] - source[1])
            wanted = destination[1] + relative * (destination[3] - destination[1])
            actual = target.transform.analysis_to_page(0, tick.pixel)[1]
            assert actual == pytest.approx(wanted, abs=.35), (panel.label, tick.value)


@pytest.mark.parametrize("values", [[-10, -5, 0, 5, 10], [20, 15, 10, 5, 0],
                                  [1, 10, 100, 1000, 10000]])
@pytest.mark.parametrize("has_ticks", [True, False, "ambiguous"])
def test_generic_vector_ticks_and_label_only_fallback(tmp_path, values, has_ticks):
    path = tmp_path / "physical_axes.pdf"
    levels = [300, 240, 180, 120, 60]
    with pymupdf.open() as document:
        page = document.new_page(width=600, height=400)
        page.draw_line((100, 60), (100, 300), width=.5)
        page.draw_line((100, 300), (500, 300), width=.5)
        for y, value in zip(levels, values):
            if has_ticks:
                page.draw_line((95, y), (100, y), width=.5)
            if has_ticks == "ambiguous":
                page.draw_line((95, y + 3), (100, y + 3), width=.5)
            text = str(value)
            page.insert_text((92 - pymupdf.get_text_length(text, fontsize=10), y + 5), text, fontsize=10)
        document.save(path)
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        target = ExtractionTarget(page_no=1, bbox_pt=(0, 0, 600, 400), analysis_dpi=300)
        image = engine._build_analysis_image(target)
        items = engine._pdf_text_items(target, 0, 0, image.shape[1], image.shape[0])
        panel = Panel(bbox_analysis=(0, 0, image.shape[1], image.shape[0]))
        engine._analyze_panel(image, items, BBox(*panel.bbox_analysis), panel, None, target=target)
        group = panel.group("y", "left")
        assert len(group.ticks) == len(values)
        with pymupdf.open(path) as document:
            words = {float(w[4]): w for w in document[0].get_text("words")}
        for tick in group.ticks:
            actual = target.transform.analysis_to_page(0, tick.pixel)[1]
            word = words[tick.value]
            expected = levels[values.index(tick.value)] if has_ticks is True else (word[1] + word[3]) / 2
            assert actual == pytest.approx(expected, abs=.35 if has_ticks is True else 1e-5)
    finally:
        engine.document.close()
