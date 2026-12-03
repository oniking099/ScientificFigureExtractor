from copy import deepcopy

import pytest

from app.workbench.axis_type import change_axis_type, manual_tick_value
from app.workbench.collection import begin_collection, prepare_tick_axis
from app.workbench.models import AxisGroup, AxisTick, DataPoint, ExtractionTarget, Panel, Series
from app.workbench.recalc import RecalcEngine, axis_model_of, validate_axis_group


def enter_ticks(axis, controls, recalc):
    for pixel, text in controls:
        kind, value, _ = manual_tick_value(axis, text)
        axis.ticks.append(AxisTick(pixel=pixel, text=text, value=value, kind=kind, source="manual"))
        recalc.refit_axis_group(axis)


def test_new_y_uses_two_entered_values_for_point_and_error():
    recalc = RecalcEngine()
    old_y = AxisGroup(role="y", label="Asat", model_type="category", manual_model_type="category")
    enter_ticks(old_y, [(111, "20"), (248, "16"), (388.6156, "12"), (524, "8")], recalc)
    old_point = DataPoint(pixel_y=140.87, y_value=0.216878, extra={"manual_y_value": 0.216878})
    origin = Panel(axis_groups=[old_y], series=[Series(axis_group_id=old_y.group_id, points=[old_point])])
    target = ExtractionTarget(panels=[origin])
    before = deepcopy(origin.to_dict())

    panel = begin_collection(target, origin, ("x", "y"), explicit=True)
    axis = panel.group("y")
    # Fig. 2B: manual pixels from the incident, in their original click order.
    enter_ticks(axis, [(470.9105, "0.2"), (348.5743, "0.4")], recalc)
    assert validate_axis_group(axis) == (True, "")
    point = DataPoint(pixel_x=869.9292, pixel_y=273.2125, error_pixel_lower=328.0)
    panel.series[0].points.append(point)
    recalc.recompute_panel(panel, changed_axis=axis)

    # Independent reference from the five printed tick marks at 300 dpi.
    assert point.y_value == pytest.approx(0.523519, abs=0.002)
    assert point.error == pytest.approx(0.089586, abs=0.002)
    assert axis.model_type == "linear"
    assert {t.text: t.value for t in axis.ticks} == {"0.2": 0.2, "0.4": 0.4}
    assert origin.to_dict() == before


def test_explicit_numeric_categories_on_a_reused_y_keep_their_ordinals():
    recalc = RecalcEngine()
    old_x = AxisGroup(role="x", side="bottom", model_type="category", manual_model_type="category")
    enter_ticks(old_x, [(20, "101"), (40, "205")], recalc)
    old_y = AxisGroup(role="y", model_type="category", manual_model_type="category")
    enter_ticks(old_y, [(50, "7"), (30, "21")], recalc)
    origin = Panel(axis_groups=[old_x, old_y])
    target = ExtractionTarget(panels=[origin])
    panel = begin_collection(target, origin, explicit=True)
    axis = panel.group("y")

    # Starting an independent ruler may be cancelled at the entry dialog.
    saved = deepcopy(axis.to_dict())
    proposed = prepare_tick_axis(panel, axis, preview=True)
    assert manual_tick_value(proposed, "0.2")[:2] == ("numeric", 0.2)
    assert axis.to_dict() == saved
    # A choice made in this group applies when its own first tick is accepted.
    change_axis_type(panel, axis, "category", recalc, allow_draft=True)
    panel = Panel.from_dict(panel.to_dict())
    axis = panel.group("y")
    prepare_tick_axis(panel, axis)
    enter_ticks(axis, [(50, "10"), (30, "20")], recalc)

    assert validate_axis_group(axis) == (True, "")
    assert {t.text: t.value for t in axis.ticks} == {"20": 0.0, "10": 1.0}
    assert axis_model_of(axis).pixel_to_value(50) == pytest.approx(1.0)
    assert {t.text: t.value for t in panel.group("x").ticks} == {"101": 0.0, "205": 1.0}
    assert {t.text: t.value for t in old_y.ticks} == {"21": 0.0, "7": 1.0}
