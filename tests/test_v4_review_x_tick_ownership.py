"""A cropped plot edge must not turn a real X tick into a right Y tick."""
import pymupdf
import pytest

from app.workbench.engine import WorkbenchEngine
from app.workbench.v4_pipeline import post_process_target
from test_v4_review_grid_policy import CENTERS, _marker_pdf


@pytest.mark.parametrize("dpi", [150, 300, 600])
@pytest.mark.parametrize("reverse", [False, True])
def test_cropped_right_edge_keeps_every_numeric_x_tick(tmp_path, dpi, reverse):
    path = tmp_path / "tight-scatter.pdf"
    _marker_pdf(path)
    if reverse:
        with pymupdf.open(path) as doc:
            page = doc[0]
            for x in (60, 100, 140, 180):
                page.add_redact_annot((x - 3, 175, x + 4, 186))
            page.apply_redactions()
            for x, value in zip((60, 100, 140, 180), (4, 3, 2, 1)):
                page.insert_text((x - 2, 183), str(value), fontsize=7)
            doc.saveIncr()
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        target = engine.create_manual_target(
            1, (13.770000000000003, 9.835714285714287,
                190.4194285714286, 210.8777142857143))
        target.analysis_dpi = dpi
        engine.analyze_target(target)
        post_process_target(target, engine)
        assert len(target.panels) == 1
        panel = target.panels[0]
        ticks = panel.group("x").ticks
        assert [t.value for t in ticks] == ([4, 3, 2, 1] if reverse else [1, 2, 3, 4])
        assert [t.pixel for t in ticks] == sorted(t.pixel for t in ticks)
        assert not any(g.role == "y" and g.side == "right" for g in panel.axis_groups)
        points = sorted((q for s in panel.series for q in s.points), key=lambda q: q.pixel_x)
        assert len(points) == 5
        for point, (x, y) in zip(points, CENTERS):
            assert target.transform.analysis_to_page(point.pixel_x, point.pixel_y) == pytest.approx((x, y), abs=.03)
            expected_x = 5 - (x - 20) / 40 if reverse else (x - 20) / 40
            assert point.x_value == pytest.approx(expected_x, abs=.003)
            assert point.y_value == pytest.approx((170 - y) / 30, abs=.003)
            assert not point.extra.get("cv_snapped")
            assert not point.extra.get("suggest_delete")
    finally:
        engine.document.close()


@pytest.mark.parametrize("dpi", [150, 300, 600])
def test_public_pipeline_preserves_real_right_y_axis(tmp_path, dpi):
    path = tmp_path / "dual-axis.pdf"
    _marker_pdf(path)
    with pymupdf.open(path) as doc:
        page = doc[0]
        page.draw_line((210, 20), (210, 170), width=.4)
        for y, value in zip((20, 50, 80, 110, 140, 170), (600, 500, 400, 300, 200, 100)):
            page.draw_line((210, y), (213, y), width=.4)
            page.insert_text((215, y + 2), str(value), fontsize=7)
        doc.saveIncr()
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        target = engine.create_manual_target(1, (0, 0, 240, 220))
        target.analysis_dpi = dpi
        engine.analyze_target(target)
        assert len(target.panels) == 1
        panel = target.panels[0]
        assert [t.value for t in panel.group("x").ticks] == [1, 2, 3, 4]
        right = next(g for g in panel.axis_groups if g.role == "y" and g.side == "right")
        assert [t.value for t in right.ticks] == [600, 500, 400, 300, 200, 100]
        points = sorted((q for s in panel.series for q in s.points), key=lambda q: q.pixel_x)
        assert len(points) == 5
        for point, (x, y) in zip(points, CENTERS):
            assert target.transform.analysis_to_page(point.pixel_x, point.pixel_y) == pytest.approx((x, y), abs=.03)
            assert point.x_value == pytest.approx((x - 20) / 40, abs=.003)
            assert point.y_value == pytest.approx((170 - y) / 30, abs=.003)
    finally:
        engine.document.close()


@pytest.mark.parametrize("scale", [2, 4, 8])
@pytest.mark.parametrize("support", ["column", "two_rows", "horizontal", "duplicate"])
def test_x_filter_needs_right_column_evidence(scale, support):
    from app.detection.caption_detector import TextItem
    from app.models.schemas import BBox
    from app.workbench.engine import _exclude_right_axis_ticks_from_x

    def word(text, x, y):
        return TextItem(text=text, bbox=BBox(x * scale, y * scale,
                                           (x + 6) * scale, (y + 10) * scale))

    x_items = [word("1", 60, 175), word("2", 100, 175),
               word("3", 140, 175), word("4", 178, 175), word("WW", 40, 175)]
    if support == "horizontal":
        right = [word("300", 204, 165), word("200", 218, 165), word("100", 232, 165)]
    else:
        ys = {"column": [25, 95, 165], "two_rows": [95, 165],
              "duplicate": [95, 165, 165]}[support]
        right = [word(str(100 * (len(ys) - i)), 204, y) for i, y in enumerate(ys)]
    mixed = x_items + [right[-1]]
    actual = _exclude_right_axis_ticks_from_x(
        mixed, x_items + right, BBox(30 * scale, 20 * scale, 210 * scale, 170 * scale))
    assert actual == (x_items if support == "column" else mixed)
