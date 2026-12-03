"""Offline regressions for joined power labels and rescued log axes."""

from dataclasses import dataclass
import math

import numpy as np
import pytest

from app.axes.axis_calibrator import AxisCalibrator
from app.axes.axis_model import Tick
from app.axes.tick_detector import _normalize_pow10_run, items_to_ticks
from app.models.schemas import BBox
from app.ocr.ocr_result import OCRItem
from app.v3.calibration import fit_axis
from app.v3.candidates import ControlPoint
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import Panel
from app.workbench.recalc import axis_model_of


def _label_items(labels, role):
    items = []
    for index, label in enumerate(labels):
        pixel = 20.0 + index * 100.0
        bbox = (BBox(pixel - 8, 140, pixel + 8, 150) if role == "x"
                else BBox(0, pixel - 5, 16, pixel + 5))
        items.append(OCRItem(text=label, raw_text=label, confidence=0.95,
                             bbox=bbox, page=1, source="pdf-text"))
    return items


@pytest.mark.parametrize("labels,values,texts", [
    (["100", "101", "102"], [1.0, 10.0, 100.0], ["10^0", "10^1", "10^2"]),
    (["102", "101", "100"], [100.0, 10.0, 1.0], ["10^2", "10^1", "10^0"]),
])
def test_joined_power_labels_rebuild_real_frozen_ticks(labels, values, texts):
    items = _label_items(labels, "y")

    ticks = items_to_ticks(items, axis="y")

    assert [tick.value for tick in ticks] == values
    assert [tick.kind for tick in ticks] == ["pow10"] * 3
    assert [tick.text for tick in ticks] == texts
    assert [tick.bbox for tick in ticks] == [item.bbox for item in items]
    assert [tick.confidence for tick in ticks] == [0.85] * 3
    assert [item.text for item in items] == labels


def test_joined_power_labels_preserve_tick_source_extension():
    @dataclass(frozen=True)
    class SourceTick(Tick):
        source: str = "pdf-text"

    box = BBox(0, 15, 16, 25)
    ticks = [SourceTick(label, label, pixel, float(label), "numeric", bbox=box)
             for label, pixel in [("100", 20.0), ("101", 120.0)]]

    normalized = _normalize_pow10_run(ticks)

    assert [tick.value for tick in normalized] == [1.0, 10.0]
    assert all(isinstance(tick, SourceTick) for tick in normalized)
    assert [tick.source for tick in normalized] == ["pdf-text", "pdf-text"]
    assert [tick.bbox for tick in normalized] == [box, box]
    assert [tick.value for tick in ticks] == [100.0, 101.0]


@pytest.mark.parametrize("labels,values", [
    (["0", "5", "10"], [0.0, 5.0, 10.0]),
    (["101", "105", "110"], [101.0, 105.0, 110.0]),
])
def test_ordinary_numeric_labels_keep_original_values(labels, values):
    ticks = items_to_ticks(_label_items(labels, "x"), axis="x")

    assert [tick.value for tick in ticks] == values
    assert [tick.kind for tick in ticks] == ["numeric"] * 3


def test_two_point_log_hint_remains_in_calibrated_ticks():
    points = [ControlPoint(pixel=20, value=1, label="10^0", model_hint="log10"),
              ControlPoint(pixel=120, value=10, label="10^1", model_hint="log10")]

    model, _ = fit_axis(points, role="y")

    assert model.axis_type == "log10"
    assert [tick.kind for tick in model.ticks] == ["pow10", "pow10"]
    assert model.pixel_to_value(70) == pytest.approx(math.sqrt(10))


def test_two_point_numeric_calibration_keeps_numeric_semantics():
    points = [ControlPoint(pixel=20, value=1, label="1"),
              ControlPoint(pixel=120, value=10, label="10")]

    model, _ = fit_axis(points, role="x")

    assert [tick.kind for tick in model.ticks] == ["numeric", "numeric"]
    assert [tick.value for tick in model.ticks] == [1.0, 10.0]


@pytest.mark.parametrize("labels,midpoint", [
    (["100", "101"], math.sqrt(10)),
    (["101", "100"], math.sqrt(10)),
    (["100", "101", "102"], math.sqrt(10)),
    (["102", "101", "100"], math.sqrt(1000)),
])
def test_axis_calibrator_preserves_two_and_three_pow10_ticks(labels, midpoint):
    ticks = items_to_ticks(_label_items(labels, "y"), axis="y")

    model = AxisCalibrator().fit("y", ticks)

    assert model.axis_type == "log10"
    assert model.pixel_to_value(70) == pytest.approx(midpoint)
    assert [tick.value for tick in model.ticks] == [tick.value for tick in ticks]
    if len(ticks) == 2:
        assert model.confidence <= 0.7


def test_unforced_refit_preserves_rescued_two_tick_log_axis():
    engine = WorkbenchEngine()
    panel = Panel(label="log")
    assert engine._v3_rescue_axis_from_labels(
        panel, _label_items(["100", "101"], "y"), None, roles=("y",))
    group = panel.group("y")

    engine.recalc.refit_axis_group(group)

    assert group.model_type == "log10"
    assert axis_model_of(group).pixel_to_value(70) == pytest.approx(math.sqrt(10))
    assert [tick.source for tick in group.ticks] == ["v3-labels", "v3-labels"]


def test_forced_linear_overrides_rescued_pow10_semantics():
    engine = WorkbenchEngine()
    panel = Panel(label="log")
    assert engine._v3_rescue_axis_from_labels(
        panel, _label_items(["100", "101"], "y"), None, roles=("y",))
    group = panel.group("y")

    engine.recalc.refit_axis_group(group, force_type="linear")

    assert group.model_type == "linear"
    assert axis_model_of(group).pixel_to_value(70) == pytest.approx(5.5)


@pytest.mark.parametrize("role,offset", [("x", 300), ("y", 500)])
@pytest.mark.parametrize("labels", [["100", "101"], ["101", "100"]])
def test_two_tick_label_rescue_preserves_log_midpoint_after_global_shift(role, offset, labels):
    engine = WorkbenchEngine()
    panel = Panel(label="log")
    items = _label_items(labels, role)
    sub = np.zeros((160, 160, 3), dtype=np.uint8)

    assert engine._v3_rescue_axis_from_labels(panel, items, sub, roles=(role,))
    group = panel.group(role)
    assert group.model_type == "log10"
    assert axis_model_of(group).pixel_to_value(70) == pytest.approx(math.sqrt(10))

    engine._shift_axis_groups_to_global(panel, 300, 500)

    assert [tick.pixel for tick in group.ticks] == [20 + offset, 120 + offset]
    assert group.model_type == "log10"
    assert axis_model_of(group).pixel_to_value(70 + offset) == pytest.approx(math.sqrt(10))
    assert [tick.source for tick in group.ticks] == ["v3-labels", "v3-labels"]
