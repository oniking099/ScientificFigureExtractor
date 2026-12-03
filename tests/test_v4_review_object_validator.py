"""Adversarial inputs for the independent validator, not app acceptance."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from scripts.probe_v4_review import objects_report


@pytest.mark.parametrize("corruption", [None, "extra", "miss", "duplicate", "position", "value", "series",
                                       "x_value", "x_label", "axis_missing", "axis_cross_panel", "axis_x"])
def test_validator_rejects_wrong_objects_even_with_equal_counts(tmp_path, corruption):
    reference = json.loads((Path(__file__).resolve().parents[1]
                            / "tests/fixtures/v4_review/chaudhary_fig5_lower2.json").read_text(encoding="utf-8"))
    panels = []
    for index, panel in enumerate(reference["panels"]):
        series = [{"series_id": f"{index}-{i}", "axis_group_id": f"y-{index}", "points": []} for i in (1, 2)]
        for bar in panel["bars"]:
            series[bar["series_index"] - 1]["points"].append({
                "pixel_x": bar["x_pt"], "pixel_y": bar["y_pt"],
                "x_value": panel["categories"].index(bar["category"]),
                "y_value": bar["y_reference"], "extra": {"layer": "bar"}})
        panels.append({"label": str(index), "series": series, "axis_groups": [
            {"group_id": f"y-{index}", "role": "y", "side": "left"},
            {"group_id": f"x-{index}", "role": "x", "model_type": "category",
             "ticks": [{"text": name, "value": i} for i, name in enumerate(panel["categories"])]}]})
    points = panels[0]["series"][0]["points"]
    if corruption == "extra":
        points.append(deepcopy(points[0]))
    elif corruption == "miss":
        points.pop()
    elif corruption == "duplicate":
        points[-1] = deepcopy(points[0])
    elif corruption == "position":
        points[0]["pixel_x"] += 1
    elif corruption == "value":
        points[0]["y_value"] += 1
    elif corruption == "series":
        points.append(panels[0]["series"][1]["points"].pop())
    elif corruption == "x_value":
        points[0]["x_value"] = -9999
    elif corruption == "x_label":
        panels[0]["axis_groups"][1]["ticks"][0]["text"] = "Wrong category"
    elif corruption == "axis_missing":
        panels[0]["series"][0]["axis_group_id"] = "nonexistent-axis"
    elif corruption == "axis_cross_panel":
        panels[0]["series"][0]["axis_group_id"] = "y-1"
    elif corruption == "axis_x":
        panels[0]["series"][0]["axis_group_id"] = "x-0"
    project = {"targets": [{"page_no": 9, "panels": panels, "transform": {
        "dpi": 72, "clip_pt": [0, 0, 600, 800], "bbox_pt": [0, 0, 600, 800]}}]}
    path = tmp_path / "validator-control.json"
    path.write_text(json.dumps(project), encoding="utf-8")
    assert objects_report(path)["passed"] is (corruption is None)
