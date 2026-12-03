"""A reference tick is not evidence to move a physical data object."""
import pymupdf
import pytest

from app.workbench.engine import WorkbenchEngine
from app.workbench.v4_pipeline import post_process_target


CENTERS = [(61, 55), (62, 95), (101, 72), (143, 125), (182, 80)]


def _marker_pdf(path):
    with pymupdf.open() as doc:
        page = doc.new_page(width=240, height=220)
        page.draw_line((30, 20), (30, 170), width=.4)
        page.draw_line((30, 170), (210, 170), width=.4)
        for x, value in zip((60, 100, 140, 180), (1, 2, 3, 4)):
            page.draw_line((x, 170), (x, 173), width=.4)
            page.insert_text((x - 2, 183), str(value), fontsize=7)
        for y, value in zip((20, 50, 80, 110, 140, 170), (5, 4, 3, 2, 1, 0)):
            page.draw_line((27, y), (30, y), width=.4)
            page.insert_text((19, y + 2), str(value), fontsize=7)
        for x, y in CENTERS:
            page.draw_circle((x, y), 2, color=(0, 0, 0), fill=(0, 0, 0), width=.4)
        page.insert_text((95, 201), 'Exposure', fontsize=8)
        doc.save(path)


@pytest.mark.parametrize("dpi", [150, 300, 600])
def test_public_pipeline_preserves_true_centers_and_continuous_x_values(tmp_path, dpi):
    path = tmp_path / "continuous-markers.pdf"
    _marker_pdf(path)
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        target = engine.create_manual_target(1, (0, 0, 240, 220))
        target.analysis_dpi = dpi
        target.no_split = True
        engine.analyze_target(target)
        post_process_target(target, engine)
        assert len(target.panels) == 1
        points = sorted((p for s in target.panels[0].series for p in s.points), key=lambda p: p.pixel_x)
        assert len(points) == len(CENTERS)
        for point, (x, y) in zip(points, CENTERS):
            assert target.transform.analysis_to_page(point.pixel_x, point.pixel_y) == pytest.approx((x, y), abs=.03)
            assert point.x_value == pytest.approx((x - 20) / 40, abs=.003)
            assert point.y_value == pytest.approx((170 - y) / 30, abs=.003)
            assert not point.extra.get("cv_snapped")
        before = [(p.pixel_x, p.pixel_y, p.x_value, p.y_value) for p in points]
        post_process_target(target, engine)
        assert [(p.pixel_x, p.pixel_y, p.x_value, p.y_value) for p in points] == before
    finally:
        engine.document.close()
