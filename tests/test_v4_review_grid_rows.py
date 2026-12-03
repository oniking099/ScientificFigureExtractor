"""Row ownership from actual rasterized PDF grids, never replaced Hough output."""
import json
from pathlib import Path

import numpy as np
import pymupdf
import pytest

from app.models.schemas import BBox
from app.workbench.engine import WorkbenchEngine, _split_grid_by_spines

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = json.loads((ROOT / "tests/fixtures/v4_review/chaudhary_fig5_lower2.json")
                       .read_text(encoding="utf-8"))


def _grid_image(dpi, columns, rows, clip_top, shape="grid"):
    with pymupdf.open() as document:
        page = document.new_page(width=320, height=300)
        for y in np.linspace(20, 220, rows + 1):
            page.draw_line((20, y), (300, y), width=.5)
        for index, x in enumerate(np.linspace(20, 300, columns + 1)):
            bottom = 220
            if shape == "one_crossing" and index:
                bottom = 115
            if shape == "noncrossing":
                bottom = 115
            page.draw_line((x, 20), (x, bottom), width=.5)
        # Rotated category words belong to the bottom data row. Their band is
        # deliberately taller than the old "short remainder" merge threshold.
        for x in np.linspace(40, 280, columns * 3):
            page.insert_text((x, 288), "Cultivar", fontsize=8, rotate=90)
        if shape == "legend_rule":
            page.draw_line((20, 295), (300, 295), width=.5)
        pix = page.get_pixmap(dpi=dpi, clip=pymupdf.Rect(0, clip_top, 320, 300))
        return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)


@pytest.mark.parametrize("dpi", [150, 300, 600])
@pytest.mark.parametrize("columns,rows,clip_top,shape", [
    (2, 2, 0, "grid"), (3, 2, 20.4, "grid"),
    (3, 3, 0, "grid"), (2, 3, 20.4, "legend_rule"),
])
def test_outer_bottom_axis_keeps_category_band_in_last_data_row(dpi, columns, rows, clip_top, shape):
    image = _grid_image(dpi, columns, rows, clip_top, shape)
    height, width = image.shape[:2]
    panels = _split_grid_by_spines(image, BBox(0, 0, width, height))
    assert panels is not None
    assert len(panels) == columns * rows
    for row in range(rows):
        expected_top = 0 if row == 0 else (20 + row * 200 / rows - clip_top) * dpi / 72 - 4
        expected_bottom = height if row == rows - 1 else (20 + (row + 1) * 200 / rows - clip_top) * dpi / 72 + 4
        for panel in panels[row * columns:(row + 1) * columns]:
            assert panel.y1 == pytest.approx(expected_top, abs=2)
            assert panel.y2 == pytest.approx(expected_bottom, abs=2)


@pytest.mark.parametrize("shape,columns", [("grid", 1), ("one_crossing", 3), ("noncrossing", 3)])
@pytest.mark.parametrize("dpi", [150, 300, 600])
def test_horizontal_rules_without_multiple_crossing_column_spines_do_not_make_grid(dpi, shape, columns):
    image = _grid_image(dpi, columns, 2, 0, shape)
    height, width = image.shape[:2]
    assert _split_grid_by_spines(image, BBox(0, 0, width, height)) is None


@pytest.mark.parametrize("top,bottom", [
    (177.52401459854016, 471.95408759124086),
    (181.8538686131387, 477.72722627737227),
])
def test_fresh_observed_selections_keep_all_category_labels_in_data_panels(top, bottom):
    engine = WorkbenchEngine()
    engine.load_document(ROOT / REFERENCE["paper_relative"])
    try:
        target = engine.create_manual_target(9, (170.3075912408759, top, 558.5511678832117, bottom))
        engine.analyze_target(target)
        assert len(target.panels) == len(REFERENCE["panels"])
        for panel, expected in zip(target.panels, REFERENCE["panels"]):
            group = panel.group("x")
            assert group is not None, panel.label
            assert [tick.text for tick in group.ticks] == expected["categories"], panel.label
            assert [tick.pixel for tick in group.ticks] == sorted(tick.pixel for tick in group.ticks)
            for tick, bar_pair in zip(group.ticks, zip(expected["bars"][::2], expected["bars"][1::2])):
                center = sum(bar["x_pt"] for bar in bar_pair) / 2
                assert target.transform.analysis_to_page(tick.pixel, 0)[0] == pytest.approx(center, abs=1.5)
    finally:
        engine.document.close()
