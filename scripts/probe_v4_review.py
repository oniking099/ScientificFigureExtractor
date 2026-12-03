"""Independent validation of saved artifacts; never generates application results."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "tests/fixtures/v4_review/chaudhary_fig5_lower2.json"
SOURCE_PROJECT = ROOT / "数据汇总20250606/2025-7 Chaudhary et al.2013/export_20261020_191825/workbench.sfeproj.json"


def read_project(path: Path) -> dict:
    import zipfile

    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            return json.loads(archive.read("manifest.json"))
    return json.loads(path.read_text(encoding="utf-8"))


def x_order_report(project_path: Path) -> dict:
    """Check a GUI-saved result without regenerating or repairing its data."""
    original = read_project(SOURCE_PROJECT)
    saved = read_project(project_path)
    if len(saved["targets"]) != len(original["targets"]):
        raise ValueError("Saved target count changed")
    panels = []
    for before_target, after_target in zip(original["targets"], saved["targets"]):
        if before_target["target_id"] != after_target["target_id"]:
            raise ValueError("Target identity changed")
        if len(before_target["panels"]) != len(after_target["panels"]):
            raise ValueError("Panel count changed")
        for before, after in zip(before_target["panels"], after_target["panels"]):
            if before["panel_id"] != after["panel_id"]:
                raise ValueError("Panel identity changed")
            old_x = next(g for g in before["axis_groups"] if g["role"] == "x")
            new_x = next(g for g in after["axis_groups"] if g["role"] == "x")
            ticks = new_x["ticks"]
            identity_preserved = ({t["tick_id"]: t for t in ticks} ==
                                  {t["tick_id"]: t for t in old_x["ticks"]})
            ordered = [t["pixel"] for t in ticks] == sorted(t["pixel"] for t in ticks)
            panels.append({"label": after["label"], "pixels_ascending": ordered,
                           "tick_identity_and_values_unchanged": identity_preserved,
                           "series_and_points_unchanged": before["series"] == after["series"],
                           "pixels": [t["pixel"] for t in ticks],
                           "labels": [t["text"] for t in ticks]})
    passed = bool(panels) and all(p["pixels_ascending"] and
                                  p["tick_identity_and_values_unchanged"] and
                                  p["series_and_points_unchanged"] for p in panels)
    return {"stage": "x-order", "project": str(project_path), "passed": passed,
            "panels": panels,
            "limitation": "Sorting and preservation only; existing extraction errors remain unaccepted"}


def baseline_report() -> dict:
    import hashlib

    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))
    pdf = ROOT / reference["paper_relative"]
    if hashlib.sha256(pdf.read_bytes()).hexdigest() != reference["pdf_sha256"]:
        raise ValueError("Reference PDF changed")
    expected_bars = sum(len(panel["bars"]) for panel in reference["panels"])
    if expected_bars != 72 or len(reference["panels"]) != 6:
        raise ValueError("Independent reference annotation incomplete")
    project = json.loads(SOURCE_PROJECT.read_text(encoding="utf-8"))
    target = project["targets"][0]
    panels = []
    for panel in target["panels"]:
        x_axis = next((g for g in panel["axis_groups"] if g["role"] == "x"), None)
        y_axis = next((g for g in panel["axis_groups"] if g["role"] == "y"), None)
        panels.append({"label": panel["label"],
                       "points": sum(len(s["points"]) for s in panel["series"]),
                       "x_labels": [t["text"] for t in x_axis["ticks"]] if x_axis else [],
                       "y_label": y_axis["label"] if y_axis else ""})
    return {"stage": "baseline", "passed": True,
            "meaning": "Inputs and independent reference verified; extraction quality is not accepted",
            "source_project": str(SOURCE_PROJECT), "reference": str(REFERENCE),
            "expected_bars": expected_bars, "expected_error_type": reference["error_type"],
            "saved_panels": panels, "saved_points": sum(p["points"] for p in panels)}


def x_coverage_report(project_path: Path) -> dict:
    """Compare GUI-saved category ticks with the independent PDF text geometry."""
    import hashlib
    import pymupdf

    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))
    pdf = ROOT / reference["paper_relative"]
    if hashlib.sha256(pdf.read_bytes()).hexdigest() != reference["pdf_sha256"]:
        raise ValueError("Reference PDF changed")
    saved = read_project(project_path)
    if len(saved["targets"]) != 1:
        raise ValueError("Expected the single selected target")
    target = saved["targets"][0]
    if target["page_no"] != reference["page_no"]:
        raise ValueError("Wrong reference page")
    transform = target["transform"]
    if transform.get("sub_origin") != [0.0, 0.0] or transform.get("sub_scale") != 1.0:
        raise ValueError("This check requires the original target coordinate frame")
    with pymupdf.open(pdf) as document:
        words = document[reference["page_no"] - 1].get_text("words")
    results = []
    for panel, expected in zip(target["panels"], reference["panels"]):
        # The physical labels are printed only on the bottom row of this shared
        # grid. Their positions come from PDF text, never from predicted axes.
        label_panel = next(p for p in reference["panels"]
                           if p["column"] == expected["column"] and p["row"] == 1)
        left, _, right, bottom = label_panel["plot_bbox_pt"]
        ticks = next((g["ticks"] for g in panel["axis_groups"] if g["role"] == "x"), [])
        matches = []
        for tick, name in zip(ticks, expected["categories"]):
            label_words = [w for w in words if w[4] == name and
                           left <= (w[0] + w[2]) / 2 <= right and
                           bottom <= w[1] <= reference["bbox_pt"][3]]
            if len(label_words) != 1:
                raise ValueError(f"Independent PDF category is ambiguous: {name}")
            x_pt = tick["pixel"] * 72 / transform["dpi"] + transform["clip_pt"][0]
            expected_x = (label_words[0][0] + label_words[0][2]) / 2
            matches.append(tick["text"] == name and abs(x_pt - expected_x) <= 0.25)
        pixels = [t["pixel"] for t in ticks]
        results.append({"label": panel["label"], "labels": [t["text"] for t in ticks],
                        "pixels_ascending": pixels == sorted(pixels),
                        "pdf_label_positions_match": len(ticks) == len(expected["categories"])
                            and len(matches) == len(expected["categories"]) and all(matches)})
    passed = len(results) == len(reference["panels"]) == len(target["panels"]) and all(
        p["pixels_ascending"] and p["pdf_label_positions_match"] for p in results)
    return {"stage": "x-coverage", "project": str(project_path), "passed": passed,
            "panels": results,
            "limitation": "Category coverage/positions only; Y calibration, plot ROI and object accuracy are separate gates"}


def model_conflicts_report(project_path: Path) -> dict:
    """A saved axis must not certify a direction reversal as a reliable break."""
    saved = read_project(project_path)
    results = []
    for target in saved["targets"]:
        for panel in target["panels"]:
            for group in panel["axis_groups"]:
                if group["role"] != "y" or len(group["ticks"]) < 3:
                    continue
                ordered = sorted(group["ticks"], key=lambda t: t["pixel"])
                differences = [b["value"] - a["value"]
                               for a, b in zip(ordered, ordered[1:])]
                if all(v > 0 for v in differences) or all(v < 0 for v in differences):
                    continue
                parameters, error = group["model_params"], group["fit_error"]
                passed = (not parameters.get("broken", False)
                          and error.get("monotonic") is False
                          and group["confidence"] < 0.6
                          and group["review_state"] == "FORCED_REVIEW")
                results.append({"label": panel["label"], "passed": passed,
                                "ticks": [{k: t[k] for k in ("pixel", "text", "value")}
                                          for t in ordered],
                                "model_params": parameters, "fit_error": error,
                                "confidence": group["confidence"],
                                "review_state": group["review_state"]})
    return {"stage": "model-conflicts", "project": str(project_path),
            "passed": bool(results) and all(r["passed"] for r in results),
            "conflicting_axes": results,
            "limitation": "Conflict rejection only; these axes and their numerical outputs are not accepted as accurate"}


def y_ownership_report(project_path: Path) -> dict:
    """Check retained Y labels against independently annotated original PDF ticks."""
    import hashlib
    import pymupdf

    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))
    pdf_path = ROOT / reference["paper_relative"]
    if hashlib.sha256(pdf_path.read_bytes()).hexdigest() != reference["pdf_sha256"]:
        raise ValueError("Reference PDF changed")
    # These are independently inspected short tick paths in the source PDF,
    # not application detections. Neighboring row endpoints are not included.
    path_rows = [list(range(732, 739)), list(range(459, 464))]
    expected_rows = []
    with pymupdf.open(pdf_path) as document:
        page = document[reference["page_no"] - 1]
        drawings, words = page.get_drawings(), page.get_text("words")
        for path_ids in path_rows:
            observed = []
            for path_id in path_ids:
                segments = drawings[path_id]["items"]
                if len(segments) != 1 or segments[0][0] != "l":
                    raise ValueError("Independent tick path no longer matches annotation")
                _, a, b = segments[0]
                if abs(a.y - b.y) > 0.01 or not 0.5 < abs(a.x - b.x) < 2:
                    raise ValueError("Independent tick is not the annotated short line")
                candidates = []
                for word in words:
                    try:
                        value = float(word[4].replace("−", "-"))
                    except ValueError:
                        continue
                    if 0 < max(a.x, b.x) - word[2] < 20 and abs((word[1] + word[3]) / 2 - a.y) < 1.5:
                        candidates.append((word[4], value))
                if len(candidates) != 1:
                    raise ValueError(f"Independent printed tick label ambiguous: path {path_id}")
                observed.append({"pdf_path": path_id, "y_pt": a.y,
                                 "text": candidates[0][0], "value": candidates[0][1]})
            expected_rows.append(observed)
    saved = read_project(project_path)
    if len(saved["targets"]) != 1:
        raise ValueError("Expected one selected target")
    target = saved["targets"][0]
    results = []
    for panel, expected in zip(target["panels"], reference["panels"]):
        group = next(g for g in panel["axis_groups"] if g["role"] == "y" and g["side"] == "left")
        expected_values = sorted(t["value"] for t in expected_rows[expected["row"]])
        actual_values = sorted(t["value"] for t in group["ticks"])
        excluded = [w for w in panel["warnings"] if w["code"] == "AXIS_BOUNDARY_TICK_CONFLICT"]
        audit_retained = expected["column"] != 0 or (
            len(excluded) == 1 and bool(excluded[0].get("excluded_tick", {}).get("bbox_analysis")))
        passed = (actual_values == expected_values and not group["model_params"].get("broken", False)
                  and group["fit_error"].get("monotonic") is True and audit_retained
                  and group["review_state"] == "FORCED_REVIEW" and group["confidence"] < 0.6)
        results.append({"label": panel["label"], "passed": passed,
                        "values": actual_values, "expected_values": expected_values,
                        "excluded_observation_retained": audit_retained,
                        "confidence": group["confidence"], "review_state": group["review_state"]})
    return {"stage": "y-ownership", "project": str(project_path),
            "passed": len(results) == len(target["panels"]) == 6 and all(r["passed"] for r in results),
            "independent_pdf_tick_rows": expected_rows, "panels": results,
            "limitation": "Retained label set and audit trail only; tick-line positions, numeric precision and object accuracy remain separate gates"}


def plot_roi_report(project_path: Path) -> dict:
    """Validate saved plot bounds against all independently located real bars."""
    import hashlib
    import math

    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))
    if hashlib.sha256((ROOT / reference["paper_relative"]).read_bytes()).hexdigest() != reference["pdf_sha256"]:
        raise ValueError("Reference PDF changed")
    saved = read_project(project_path)
    if len(saved["targets"]) != 1:
        raise ValueError("Expected one selected target")
    target = saved["targets"][0]
    xf = target["transform"]
    if target["page_no"] != reference["page_no"] or xf.get("sub_origin") != [0.0, 0.0] or xf.get("sub_scale") != 1.0:
        raise ValueError("Wrong reference page or coordinate frame")
    results = []
    for panel, expected in zip(target["panels"], reference["panels"]):
        box, isolation = panel.get("plot_bbox_analysis"), panel.get("isolation_bbox")
        valid = (box is not None and len(box) == 4 and all(math.isfinite(v) for v in box)
                 and box[0] < box[2] and box[1] < box[3])
        true_outside, auto_outside = [], []
        matches_isolation = False
        if valid:
            x1, y1, x2, y2 = box
            outer = panel["bbox_analysis"]
            clipped = [max(x1, outer[0]), max(y1, outer[1]),
                       min(x2, outer[2]), min(y2, outer[3])]
            matches_isolation = isolation is not None and all(abs(a - b) < 1e-6 for a, b in zip(isolation, clipped))
            # Tolerance comes from physical source geometry, not predicted axes.
            plot = expected["plot_bbox_pt"]
            epsilon = max(.35, .002 * min(plot[2] - plot[0], plot[3] - plot[1])) * xf["dpi"] / 72
            for index, bar in enumerate(expected["bars"]):
                x = (bar["x_pt"] - xf["clip_pt"][0]) * xf["dpi"] / 72
                y = (bar["y_pt"] - xf["clip_pt"][1]) * xf["dpi"] / 72
                if not x1 - epsilon <= x <= x2 + epsilon or not y1 - epsilon <= y <= y2 + epsilon:
                    true_outside.append(index)
            for series in panel["series"]:
                for point in series["points"]:
                    if point["source"] == "manual" or point["review_state"] in ("MANUAL_CORRECTED", "CONFIRMED"):
                        continue
                    if not x1 - 3 <= point["pixel_x"] <= x2 + 3 or not y1 - 3 <= point["pixel_y"] <= y2 + 3:
                        auto_outside.append(point["point_id"])
        results.append({"label": panel["label"], "passed": valid and matches_isolation and not true_outside and not auto_outside,
                        "plot_bbox": box, "isolation_bbox": isolation,
                        "isolation_uses_plot_frame": matches_isolation,
                        "independent_true_bars": len(expected["bars"]),
                        "true_bar_positions_outside": true_outside,
                        "automatic_points_outside": auto_outside})
    return {"stage": "plot-roi", "project": str(project_path),
            "passed": len(results) == len(target["panels"]) == 6 and all(r["passed"] for r in results),
            "panels": results,
            "limitation": "Physical range only: retaining all 72 independent positions does not prove they were extracted; object matching and numeric precision remain mandatory"}


def y_anchors_report(project_path: Path) -> dict:
    """Check saved positions against original tick strokes and local frames."""
    import math

    ownership = y_ownership_report(project_path)
    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))
    target = read_project(project_path)["targets"][0]
    xf = target["transform"]
    origin = (xf.get("clip_pt") or xf["bbox_pt"])[1]
    results = []
    for panel, expected in zip(target["panels"], reference["panels"]):
        donor_frame = reference["panels"][expected["row"] * 3]["plot_bbox_pt"]
        own_frame = expected["plot_bbox_pt"]
        observed = ownership["independent_pdf_tick_rows"][expected["row"]]
        ticks = next(g for g in panel["axis_groups"]
                     if g["role"] == "y" and g["side"] == "left")["ticks"]
        comparisons = []
        for tick in ticks:
            matches = [o for o in observed if o["value"] == tick["value"]]
            if len(matches) != 1:
                comparisons.append({"value": tick["value"], "passed": False})
                continue
            relative = (matches[0]["y_pt"] - donor_frame[1]) / (donor_frame[3] - donor_frame[1])
            wanted = own_frame[1] + relative * (own_frame[3] - own_frame[1])
            actual = origin + tick["pixel"] * 72 / xf["dpi"]
            error = abs(actual - wanted)
            comparisons.append({"value": tick["value"], "actual_y_pt": actual,
                                "expected_y_pt": wanted, "absolute_error_pt": error,
                                "passed": math.isfinite(error) and error <= .35})
        results.append({"label": panel["label"],
                        "passed": len(comparisons) == len(observed) and all(c["passed"] for c in comparisons),
                        "ticks": comparisons})
    return {"stage": "y-anchors", "project": str(project_path),
            "passed": ownership["passed"] and len(results) == len(target["panels"]) == 6
                      and all(r["passed"] for r in results),
            "label_ownership_passed": ownership["passed"], "tolerance_pt": .35,
            "panels": results,
            "limitation": "Physical calibration anchors only; extracted objects, values and error endpoints remain separate gates"}


def geometry_report(project_path: Path) -> dict:
    """Joint stage gate on a GUI save, without rerunning the application engine."""
    checks = {"x_coverage": x_coverage_report(project_path),
              "y_anchors": y_anchors_report(project_path),
              "plot_roi": plot_roi_report(project_path)}
    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))
    target = read_project(project_path)["targets"][0]
    xf = target["transform"]
    scale, origin = xf["dpi"] / 72, xf["clip_pt"][0]
    frames = []
    for panel, expected in zip(target["panels"], reference["panels"]):
        reports = [w for w in panel.get("warnings", []) if w.get("code") == "PDF_PLOT_FRAME"]
        observed = panel.get("plot_bbox_analysis")
        native_right = expected["plot_bbox_pt"][2]
        context_right = origin + panel["bbox_analysis"][2] / scale
        actual = origin + observed[2] / scale if observed else None
        evidence_ok = (len(reports) == 1 and reports[0].get("right_status") == "accepted"
                       and reports[0].get("native_right_pt") is not None
                       and abs(reports[0]["native_right_pt"] - native_right) <= .35)
        right_ok = actual is not None and abs(actual - min(native_right, context_right)) <= .35
        frames.append({"label": panel["label"], "passed": evidence_ok and right_ok,
                       "native_evidence_present": evidence_ok, "actual_right_pt": actual,
                       "expected_visible_right_pt": min(native_right, context_right)})
    return {"stage": "geometry", "project": str(project_path), "checks": checks,
            "frames": frames, "passed": len(frames) == len(target["panels"]) == 6
            and all(f["passed"] for f in frames) and all(c["passed"] for c in checks.values()),
            "limitation": "Saved geometry only; objects, error endpoints and real UI actions require their own evidence"}


def crop_reextract_report(baseline_path: Path, shrunk_path: Path, expanded_path: Path) -> dict:
    """Read three GUI saves; prove re-scanning rather than repeated filtering."""
    states = [read_project(p)["targets"][0] for p in (baseline_path, shrunk_path, expanded_path)]
    reference = states[0]
    if any(s["target_id"] != reference["target_id"] or s["transform"] != reference["transform"]
           or len(s["panels"]) != 6 for s in states):
        raise ValueError("GUI comparison targets/coordinate frames do not match")
    results = []
    for index, original in enumerate(reference["panels"]):
        variants = [s["panels"][index] for s in states]
        if any(p["panel_id"] != original["panel_id"] for p in variants):
            raise ValueError("Panel identity changed")
        axes_unchanged = all(p["axis_groups"] == original["axis_groups"] for p in variants)
        if index:
            results.append({"label": original["label"], "passed": all(p == original for p in variants),
                            "unaffected_panel_unchanged": all(p == original for p in variants)})
            continue
        boxes = [p["isolation_bbox"] for p in variants]
        range_changed = (all(boxes) and boxes[1][2] < boxes[0][2]
                         and all(abs(boxes[1][j] - boxes[0][j]) < .1 for j in (0, 1, 3))
                         and all(abs(a - b) < .1 for a, b in zip(boxes[0], boxes[2])))
        points = [[point for series in p["series"] for point in series["points"]] for p in variants]
        identities = [{point["point_id"] for point in ps} for ps in points]
        new_identities = all(identities[a].isdisjoint(identities[b])
                             for a, b in ((0, 1), (1, 2), (0, 2)))
        def measurements(ps):
            return sorted((round(point["pixel_x"], 6), round(point["pixel_y"], 6),
                           round(point["x_value"], 6), round(point["y_value"], 6)) for point in ps)
        restored = measurements(points[0]) == measurements(points[2])
        range_ok = all(all(box[0] - 3 <= point["pixel_x"] <= box[2] + 3
                           and box[1] - 3 <= point["pixel_y"] <= box[3] + 3 for point in ps)
                       for box, ps in zip(boxes, points))
        counts = [len(ps) for ps in points]
        passed = (axes_unchanged and range_changed and new_identities and restored and range_ok
                  and 0 < counts[1] < counts[0] == counts[2])
        results.append({"label": original["label"], "passed": passed, "boxes": boxes,
                        "point_counts": counts, "axes_unchanged": axes_unchanged,
                        "range_changed_and_restored": range_changed,
                        "new_point_ids_each_scan": new_identities, "measurements_restored": restored,
                        "points_within_range": range_ok})
    return {"stage": "crop-reextract", "baseline": str(baseline_path), "shrunk": str(shrunk_path),
            "expanded": str(expanded_path), "passed": all(r["passed"] for r in results),
            "panels": results,
            "limitation": "Re-scanning and calibration preservation only; existing hatch false points remain an object-stage failure"}


def objects_report(project_path: Path) -> dict:
    """One-to-one physical/value matching; never fits or repairs saved axes."""
    import hashlib
    import math

    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))
    pdf = ROOT / reference["paper_relative"]
    if hashlib.sha256(pdf.read_bytes()).hexdigest() != reference["pdf_sha256"]:
        raise ValueError("Reference PDF changed")
    saved = read_project(project_path)
    if len(saved["targets"]) != 1:
        raise ValueError("Expected one target")
    target = saved["targets"][0]
    if target["page_no"] != reference["page_no"] or len(target["panels"]) != len(reference["panels"]):
        raise ValueError("Wrong page or panel count")
    transform = target["transform"]
    if transform.get("sub_origin", [0, 0]) != [0, 0] or transform.get("sub_scale", 1) != 1:
        raise ValueError("Unsupported saved coordinate frame")
    scale, clip = transform["dpi"] / 72, transform["clip_pt"] or transform["bbox_pt"]
    results = []
    for panel, expected in zip(target["panels"], reference["panels"]):
        points = [(series["series_id"], point) for series in panel["series"] for point in series["points"]]
        groups = panel.get("axis_groups", [])
        y_groups = [g for g in groups if g.get("role") == "y"]
        x_groups = [g for g in groups if g.get("role") == "x"]
        x_group = x_groups[0] if len(x_groups) == 1 else {}
        ticks = x_group.get("ticks", [])
        categories_ok = (x_group.get("model_type") == "category"
                         and [t.get("text") for t in ticks] == expected["categories"]
                         and [t.get("value") for t in ticks] == list(range(len(expected["categories"]))))
        bindings = {series["series_id"]: len(y_groups) == 1
                    and series.get("axis_group_id") == y_groups[0].get("group_id")
                    for series in panel["series"]}
        matches, used, owners = [], set(), {}
        for bar in expected["bars"]:
            candidates = [i for i, (_, point) in enumerate(points) if max(
                abs(point["pixel_x"] / scale + clip[0] - bar["x_pt"]),
                abs(point["pixel_y"] / scale + clip[1] - bar["y_pt"])) <= .35]
            unique = len(candidates) == 1 and candidates[0] not in used
            valid = False
            value_error = None
            category_ok = binding_ok = False
            if unique:
                index = candidates[0]
                used.add(index)
                series_id, point = points[index]
                owners.setdefault(bar["series_index"], set()).add(series_id)
                value = point.get("y_value")
                if value is not None and math.isfinite(value):
                    value_error = abs(value - bar["y_reference"])
                x_value = point.get("x_value")
                category_ok = (categories_ok and isinstance(x_value, (int, float))
                               and math.isfinite(x_value)
                               and round(x_value) == expected["categories"].index(bar["category"]))
                binding_ok = bindings.get(series_id, False)
                valid = (value_error is not None and value_error <= .08
                         and category_ok and binding_ok
                         and point.get("extra", {}).get("layer") == "bar"
                         and not point.get("extra", {}).get("suggest_delete"))
            matches.append({"category": bar["category"], "series_index": bar["series_index"],
                            "unique_position_match": unique, "value_error": value_error,
                            "category_match": category_ok, "axis_binding_valid": binding_ok,
                            "passed": unique and valid})
        partition = (len(owners) == 2 and all(len(s) == 1 for s in owners.values())
                     and len(set.union(*owners.values())) == 2)
        results.append({"label": panel["label"], "saved_points": len(points),
                        "matched_once": len(used), "extra_points": len(points) - len(used),
                        "series_partition_correct": partition, "matches": matches,
                        "passed": len(points) == len(expected["bars"]) and partition
                            and all(match["passed"] for match in matches)})
    return {"stage": "objects", "project": str(project_path),
            "position_tolerance_pt": .35, "value_tolerance": .08,
            "passed": bool(results) and all(r["passed"] for r in results), "panels": results,
            "limitation": "Positions/Y values, X category, local Y binding and series partition only; names, errors, other chart types and runtime remain separate gates"}


def packaged_icu_report(executable: Path) -> dict:
    """Check the real Qt import table against the DLL a frozen app will resolve."""
    import pefile
    from types import CodeType
    from PyInstaller.archive.readers import CArchiveReader

    def canonical(code):
        if isinstance(code, CodeType):
            return (code.co_argcount, code.co_posonlyargcount, code.co_kwonlyargcount,
                    code.co_nlocals, code.co_stacksize, code.co_flags, code.co_code,
                    tuple(canonical(c) for c in code.co_consts), code.co_names,
                    code.co_varnames, code.co_freevars, code.co_cellvars,
                    code.co_exceptiontable)
        if isinstance(code, tuple):
            return tuple(canonical(c) for c in code)
        return code

    internal = executable.parent / "_internal"
    qt_core = internal / "PySide6" / "Qt6Core.dll"
    if not executable.is_file() or not qt_core.is_file():
        raise ValueError(f"Missing executable or Qt6Core: {executable}")
    qt_pe = pefile.PE(str(qt_core), max_symbol_exports=100000)
    required = {
        item.name
        for entry in qt_pe.DIRECTORY_ENTRY_IMPORT
        if entry.dll.lower() == b"icuuc.dll"
        for item in entry.imports
        if item.name
    }
    if not required:
        raise ValueError("Qt6Core does not have the expected ICU dependency")
    candidates = [internal / "icuuc.dll", internal / "PySide6" / "icuuc.dll",
                  Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32" / "icuuc.dll"]
    resolved = next((path for path in candidates if path.is_file()), None)
    if resolved is None:
        raise ValueError("Cannot resolve Qt's ICU DLL")
    icu_pe = pefile.PE(str(resolved), max_symbol_exports=100000)
    exported = {item.name for item in icu_pe.DIRECTORY_ENTRY_EXPORT.symbols if item.name}
    missing = sorted(name.decode() for name in required - exported)
    archive = CArchiveReader(str(executable)).open_embedded_archive("PYZ.pyz")
    modules = ("app.axes.axis_calibrator", "app.axes.axis_detector", "app.axes.tick_detector",
               "app.charts.bar_chart_parser", "app.charts.bar_structure",
               "app.gui.workbench_window", "app.gui.pages.axis_page",
               "app.gui.widgets.chart_image_view",
               "app.markers.vector_bars", "app.markers.vector_markers",
               "app.v3.calibration", "app.workbench.engine", "app.workbench.models",
               "app.workbench.crop_isolation", "app.workbench.v4_pipeline",
               "app.workbench.cardinality")
    source_matches = {}
    for module in modules:
        source = ROOT / (module.replace(".", "/") + ".py")
        source_matches[module] = canonical(archive.extract(module)) == canonical(
            compile(source.read_bytes(), str(source), "exec"))
    static_config_only = sorted(p.name for p in (internal / "config").iterdir()) == [
        "default.yaml", "metrics_vocab.txt"]
    return {"stage": "packaging", "executable": str(executable),
            "resolved_icu": str(resolved), "required_exports": len(required),
            "missing_exports": missing, "packaged_source_matches": source_matches,
            "static_config_only": static_config_only,
            "passed": not missing and all(source_matches.values()) and static_config_only,
            "limitation": "ABI check only; real GUI startup and saved projects are separate mandatory gates"}


def packaged_ocr_report(executable: Path) -> dict:
    """Validate dependencies required by PaddleOCR's real sys.path imports."""
    from importlib import metadata
    from importlib.util import find_spec
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(executable)).open_embedded_archive("PYZ.pyz")
    base = executable.parent / "_internal/paddleocr"
    required_sources = ("tools/__init__.py", "tools/infer/predict_system.py",
                        "ppocr/utils/utility.py", "ppstructure/__init__.py")
    files = {name: (base / name).is_file() for name in required_sources}
    modules = {name: name in archive.toc for name in
               ("tools", "tools.infer.predict_system", "ppocr", "ppstructure",
                "extract_textpoint_slow", "extract_textpoint_fast")}
    distributions = {d.metadata["Name"].lower().replace("_", "-"): d.version
                     for d in metadata.distributions(path=[str(executable.parent / "_internal")])}
    versions = {name: distributions.get(name) for name in ("imageio", "scikit-image")}
    # --paths paddleocr/ can shadow the package with paddleocr/paddleocr.py.
    # In that case __file__ points at _internal/paddleocr.py and its relative
    # file loads/dictionaries resolve outside the collected package directory.
    package_entry = archive.toc.get("paddleocr")
    package_identity = bool(package_entry and package_entry[0] == 1
                            and "paddleocr.paddleocr" in archive.toc)
    paddle_spec = find_spec("paddle")
    if paddle_spec is None or paddle_spec.origin is None:
        raise ValueError("Build environment is missing paddle")
    paddle_libs = Path(paddle_spec.origin).parent / "libs"
    # Paddle loads these by filename only when creating real predictors; a
    # successful 'import paddle' does not exercise this native dependency set.
    runtime_libraries = {p.name: (executable.parent / "_internal/paddle/libs" / p.name).is_file()
                         for p in paddle_libs.glob("*.dll")}
    return {"stage": "packaging-ocr", "executable": str(executable),
            "required_sources": files, "top_level_imports": modules,
            "image_dependency_versions": versions,
            "paddleocr_is_package": package_identity,
            "paddle_runtime_libraries": runtime_libraries,
            "passed": (all(files.values()) and all(modules.values())
                       and all(versions.values()) and package_identity
                       and bool(runtime_libraries) and all(runtime_libraries.values())),
            "limitation": "Collection check only; real GUI OCR initialization and recognition remain mandatory"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", required=True,
                        choices=["packaging", "packaging-ocr", "baseline", "x-order", "x-coverage", "model-conflicts", "y-ownership", "plot-roi", "y-anchors", "crop-reextract", "geometry", "objects"])
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--project", type=Path)
    parser.add_argument("--baseline-project", type=Path)
    parser.add_argument("--intermediate-project", type=Path)
    args = parser.parse_args()
    try:
        if args.stage == "baseline":
            report = baseline_report()
        elif args.stage == "x-order":
            if args.project is None:
                raise ValueError("--project is required for x-order validation")
            report = x_order_report(args.project.resolve())
        elif args.stage == "x-coverage":
            if args.project is None:
                raise ValueError("--project is required for x-coverage validation")
            report = x_coverage_report(args.project.resolve())
        elif args.stage == "model-conflicts":
            if args.project is None:
                raise ValueError("--project is required for model-conflicts validation")
            report = model_conflicts_report(args.project.resolve())
        elif args.stage == "y-ownership":
            if args.project is None:
                raise ValueError("--project is required for y-ownership validation")
            report = y_ownership_report(args.project.resolve())
        elif args.stage == "plot-roi":
            if args.project is None:
                raise ValueError("--project is required for plot-roi validation")
            report = plot_roi_report(args.project.resolve())
        elif args.stage == "y-anchors":
            if args.project is None:
                raise ValueError("--project is required for y-anchors validation")
            report = y_anchors_report(args.project.resolve())
        elif args.stage == "objects":
            if args.project is None:
                raise ValueError("--project is required for objects validation")
            report = objects_report(args.project.resolve())
        elif args.stage == "geometry":
            if args.project is None:
                raise ValueError("--project is required for geometry validation")
            report = geometry_report(args.project.resolve())
        elif args.stage == "crop-reextract":
            if args.project is None or args.baseline_project is None or args.intermediate_project is None:
                raise ValueError("--project, --baseline-project and --intermediate-project are required")
            report = crop_reextract_report(args.baseline_project.resolve(),
                                          args.intermediate_project.resolve(), args.project.resolve())
        elif args.stage == "packaging-ocr" and args.exe is not None:
            report = packaged_ocr_report(args.exe.resolve())
        elif args.exe is not None:
            report = packaged_icu_report(args.exe.resolve())
        else:
            raise ValueError("--exe is required for packaging validation")
    except Exception as exc:
        print(json.dumps({"stage": args.stage, "passed": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
