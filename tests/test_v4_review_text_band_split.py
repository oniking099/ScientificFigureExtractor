"""Automatic splitting must keep axis text with its actual plot objects."""
import pymupdf
import pytest

from app.charts.multipanel_parser import split_panels_by_whitespace
from app.models.schemas import BBox
from app.workbench.engine import WorkbenchEngine
from app.workbench.v4_pipeline import post_process_target
from test_v4_review_grid_policy import CENTERS, _marker_pdf


@pytest.mark.parametrize("dpi", [150, 300, 600])
@pytest.mark.parametrize("roi", [
    (13.770000000000003, 9.835714285714287, 190.4194285714286, 210.8777142857143),
    (0, 0, 240, 220),
])
def test_fresh_automatic_selection_keeps_axis_title_out_of_fake_panels(tmp_path, dpi, roi):
    # First ROI is from ZCode's saved GUI project, including all five markers
    # and the complete tick labels/title, but clipping the far axis endpoint.
    path = tmp_path / "automatic-scatter.pdf"
    _marker_pdf(path)
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        target = engine.create_manual_target(1, roi)
        target.analysis_dpi = dpi
        assert not target.no_split
        engine.analyze_target(target)
        post_process_target(target, engine)
        assert len(target.panels) == 1, [(p.label, p.bbox_analysis) for p in target.panels]
        points = sorted((p for s in target.panels[0].series for p in s.points), key=lambda p: p.pixel_x)
        assert len(points) == 5
        for point, (x, y) in zip(points, CENTERS):
            assert target.transform.analysis_to_page(point.pixel_x, point.pixel_y) == pytest.approx((x, y), abs=.03)
            assert point.x_value == pytest.approx((x - 20) / 40, abs=.003)
            assert point.y_value == pytest.approx((170 - y) / 30, abs=.003)
            assert not point.extra.get("suggest_delete")
            assert not point.extra.get("cv_snapped")
    finally:
        engine.document.close()


@pytest.mark.parametrize("storage", ["vector", "bitmap"])
@pytest.mark.parametrize("dpi", [150, 300, 600])
def test_native_graphic_guard_preserves_four_separate_plots(tmp_path, storage, dpi):
    source = tmp_path / "one-plot.pdf"
    _marker_pdf(source)
    path = tmp_path / "four-plots.pdf"
    with pymupdf.open(source) as plot, pymupdf.open() as document:
        page = document.new_page(width=520, height=480)
        for y in (0, 240):
            for x in (0, 260):
                rect = pymupdf.Rect(x, y, x + 240, y + 220)
                if storage == "vector":
                    page.show_pdf_page(rect, plot, 0)
                else:
                    page.insert_image(rect, pixmap=plot[0].get_pixmap(dpi=150))
        document.save(path)
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        target = engine.create_manual_target(1, (0, 0, 520, 480))
        target.analysis_dpi = dpi
        image = engine._build_analysis_image(target)
        graphics = engine._pdf_graphic_regions(target)
        assert graphics
        regions = split_panels_by_whitespace(image, BBox(0, 0, image.shape[1], image.shape[0]),
                                             graphic_regions=graphics)
        assert len(regions) == 4
        # Every independently drawn plot owns its data centers in one unique
        # region, including embedded bitmaps; this is not a panel-count-only gate.
        owners = []
        for dx, dy in ((0, 0), (260, 0), (0, 240), (260, 240)):
            plot_owners = set()
            for x, y in CENTERS:
                px, py = target.transform.page_to_analysis(x + dx, y + dy)
                matches = [i for i, region in enumerate(regions)
                           if region.x1 <= px <= region.x2 and region.y1 <= py <= region.y2]
                assert len(matches) == 1
                plot_owners.add(matches[0])
            assert len(plot_owners) == 1
            owners.extend(plot_owners)
        assert len(set(owners)) == 4
    finally:
        engine.document.close()
