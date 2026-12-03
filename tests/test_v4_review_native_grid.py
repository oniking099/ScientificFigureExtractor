"""Native row junctions must distinguish shared axes from tall data objects."""
import numpy as np
import pymupdf
import pytest

from app.workbench.engine import WorkbenchEngine
from app.workbench.models import ExtractionTarget


@pytest.mark.parametrize("dpi", [150, 300, 600])
@pytest.mark.parametrize("shape", ["cells", "clipped_top", "overlapping_axes", "redrawn_grid", "continuous_grid", "single_column",
                                  "tall_bars", "disconnected", "one_junction"])
def test_native_grid_requires_multiple_owned_row_junctions(tmp_path, dpi, shape):
    path = tmp_path / "shared-native-axes.pdf"
    cols = 1 if shape == "single_column" else 3
    with pymupdf.open() as doc:
        page = doc.new_page(width=360, height=300)
        xs = np.linspace(30, 330, cols + 1)
        for y in (20, 130, 240):
            for left, right in zip(xs[:-1], xs[1:]):
                page.draw_line((left, y), (right, y), width=.35)
        for index, x in enumerate(xs):
            if shape == "continuous_grid":
                page.draw_line((x, 20), (x, 240), width=.35)
            else:
                gap = 8 if shape == "disconnected" or (shape == "one_junction" and index) else 0
                overlap = 1.1 if shape == "overlapping_axes" else 0
                for top, bottom in ((20, 130 - gap), (130 + gap - overlap, 240)):
                    if shape != "tall_bars":
                        page.draw_line((x, top), (x, bottom), width=.35)
                if shape == "redrawn_grid":
                    page.draw_line((x, 20), (x, 240), width=.35)
        # Very tall columns in each row can be mistaken for a long spine when
        # unrelated edges are clustered. They never touch the row junction.
        for left, right in zip(xs[:-1], xs[1:]):
            for x in np.linspace(left + 12, right - 12, 5):
                for top, bottom in ((32, 130), (142, 240)):
                    page.draw_polyline([(x - 3, bottom), (x - 3, top),
                                        (x + 3, top), (x + 3, bottom)], width=.35)
        doc.save(path)
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        top = 20.4 if shape == "clipped_top" else 0
        target = ExtractionTarget(page_no=1, bbox_pt=(0, top, 360, 300), analysis_dpi=dpi)
        image = engine._build_analysis_image(target)
        splitter = getattr(engine, "_split_pdf_grid_by_spines", None)
        assert callable(splitter), "No native row-junction evidence is connected"
        panels = splitter(target, image)
        if shape in ("cells", "clipped_top", "overlapping_axes"):
            assert panels is not None and len(panels) == 6
            for row in range(2):
                for col in range(3):
                    p = panels[row * 3 + col]
                    assert target.transform.analysis_to_page(p.x1, 0)[0] == pytest.approx(
                        0 if col == 0 else xs[col], abs=.1)
                    assert target.transform.analysis_to_page(p.x2, 0)[0] == pytest.approx(
                        360 if col == 2 else xs[col + 1], abs=.5)
                    if row == 0:
                        assert target.transform.analysis_to_page(0, p.y2)[1] == pytest.approx(130, abs=1)
                    else:
                        assert p.y2 == image.shape[0]
        else:
            assert panels is None
    finally:
        engine.document.close()
