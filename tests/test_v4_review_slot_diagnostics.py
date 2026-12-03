"""Same-X occupancy is not evidence that two physical objects are duplicates."""
from copy import deepcopy

import pytest

from app.workbench.cardinality import cardinality_warnings
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import AxisGroup, AxisTick, DataPoint, Panel, ReviewState, Series
from app.workbench.v4_pipeline import post_process_target
from test_v4_review_grid_policy import CENTERS, _marker_pdf


@pytest.mark.parametrize("dpi", [150, 300, 600])
def test_real_scatter_objects_are_not_deletion_candidates_from_same_x(tmp_path, dpi):
    path = tmp_path / "nearby-x-objects.pdf"
    _marker_pdf(path)
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        target = engine.create_manual_target(1, (0, 0, 240, 220))
        target.analysis_dpi = dpi
        target.no_split = True
        engine.analyze_target(target)
        summary = post_process_target(target, engine)
        assert len(target.panels) == 1
        panel = target.panels[0]
        points = sorted((p for s in panel.series for p in s.points), key=lambda p: p.pixel_x)
        assert len(points) == len(CENTERS)
        for point, (x, y) in zip(points, CENTERS):
            assert target.transform.analysis_to_page(point.pixel_x, point.pixel_y) == pytest.approx((x, y), abs=.03)
            assert point.x_value == pytest.approx((x - 20) / 40, abs=.003)
            assert point.y_value == pytest.approx((170 - y) / 30, abs=.003)
            assert not point.extra.get("suggest_delete")
        assert not any(w["code"] == "POINT_DUPLICATE_SUSPECT" for w in panel.warnings)
        assert "建议删除" not in summary
    finally:
        engine.document.close()


@pytest.mark.parametrize("kind", ["numeric", "category"])
@pytest.mark.parametrize("positions", [((49, 30), (51, 70)), ((50, 30), (50, 70)), ((50, 40), (50, 40))])
def test_slot_diagnostics_preserve_objects_and_unrelated_review_decisions(kind, positions):
    points = [DataPoint(pixel_x=x, pixel_y=y) for x, y in positions]
    # Neither a manual correction nor a separate source's deletion suggestion
    # belongs to the slot counter; it must not replace or erase their metadata.
    points += [DataPoint(pixel_x=50, pixel_y=50, source="manual", review_state=ReviewState.MANUAL_CORRECTED),
               DataPoint(pixel_x=51, pixel_y=60, extra={"suggest_delete": True, "suggest_reason": "independent object review"})]
    panel = Panel(bbox_analysis=(0, 0, 100, 100), axis_groups=[AxisGroup(role="x", ticks=[
        AxisTick(pixel=x, value=i, kind=kind) for i, x in enumerate((25, 50, 75))])],
        series=[Series(name="S", points=points)])
    before = deepcopy(panel.to_dict())
    warnings = cardinality_warnings(panel)
    assert panel.to_dict() == before
    occupied = [w for w in warnings if w["code"] == "POINT_SLOT_MULTIPLE"]
    assert len(occupied) == 1
    assert occupied[0]["level"] == "INFO"
    assert occupied[0]["count"] == 1
    assert not any(w["code"] == "POINT_DUPLICATE_SUSPECT" for w in warnings)
