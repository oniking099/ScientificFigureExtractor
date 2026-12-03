"""Independent checks on printed ticks, marked objects, persisted points and exported cells."""
import hashlib
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from statistics import fmean
from zipfile import ZipFile

from openpyxl import load_workbook


def _finite(value):
    return type(value) in (float, int) and math.isfinite(value)


def near(actual, expected, tolerance):
    return _finite(actual) and _finite(expected) and abs(actual - expected) <= tolerance


def _same(a, b):
    return _finite(a) and _finite(b) and math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12)


def _text(spelling):
    return unicodedata.normalize("NFKC", str(spelling or "")).casefold().replace("−", "-").strip()


def _heading(text):
    # Units and labels, independent of the application's unit parser.
    match = re.fullmatch(r"(asat|gs)(?:[-_ ](sd|se|error))?(?:\s*\(([^()]*)\))?", _text(text))
    if not match:
        return None
    metric, error, unit = match.groups()
    normalized = re.sub(r"[\s.·⋅^]", "", (unit or "").replace("μ", "u"))
    return ("A" if metric == "asat" else "B"), "error" if error else "value", normalized, error


def _line(ticks):
    xp, yp = fmean(x for x, _ in ticks), fmean(y for _, y in ticks)
    slope = sum((x-xp)*(y-yp) for x, y in ticks) / sum((x-xp)**2 for x, _ in ticks)
    return slope, yp - slope*xp


def _worksheet(sheet, panel):
    result = []
    for values in sheet.iter_rows():
        fields = defaultdict(list)
        for cell in values:
            if cell.value is None:
                continue
            title = _text(cell.value)
            if title in ("species", "treatment"):
                fields[title].append(cell)
            heading = _heading(title)
            if heading and heading[0] == panel:
                fields[heading[1]].append(cell)
        if all(len(fields[f]) == 1 for f in ("value", "species", "treatment")) and len(fields["error"]) <= 1:
            result.append({key: arr[0] for key, arr in fields.items() if arr})
    return result[0] if len(result) == 1 else {}


def _point_key(mark):
    return "/".join(mark[key] for key in ("panel", "age", "ozone", "water"))


def _expected_slot(mark):
    ozone = ("cf", "nf", "e-o3").index(_text(mark["ozone"]))
    return (3 if mark["age"] == "OL" else 0) + ozone


def _split_rings(markers, nums, tolerance):
    """Identify antipodal fragments of one printed ring without accepting either as its center."""
    split = {}
    for mark in markers:
        if mark["water"] != "RW":
            continue
        center = mark["center"]
        rim = []
        for _, point in nums:
            p = (point["pixel_x"], point["pixel_y"])
            if not all(_finite(v) for v in p):
                continue
            distance = math.dist(p, center)
            # Most radial outside edges measured on the 300 dpi source lie
            # 10-11 px from the centers. A point in an overlapping symbol's
            # own nearer neighborhood cannot support a split of this ring.
            if abs(distance-10.5) <= tolerance and all(other is mark or math.dist(p, other["center"]) > distance
                                                      for other in markers):
                rim.append((point["point_id"], p))
        pairs = []
        for i, (left_id, (x, y)) in enumerate(rim):
            for right_id, (xx, yy) in rim[i+1:]:
                if math.dist(((x+xx)/2, (y+yy)/2), center) <= tolerance:
                    pairs.append([left_id, right_id])
        if pairs:
            split[_point_key(mark)] = pairs
    return split


def _endpoints(point, mark, slope, limits):
    center = mark["center"]
    refs = mark["ends"]
    visible = {side: v for side, v in refs.items() if v is not None}
    observed = [(side, point.get("error_pixel_" + side)) for side in ("upper", "lower")
                if point.get("error_pixel_" + side) is not None]
    extra, amplitude = point.get("extra", {}), point.get("error")
    evidence = extra.get("error_endpoint_evidence", {})
    tied = extra.get("tied_error_endpoints", [])
    tolerance = limits["endpoint_tolerance_px"]
    def side_match(side, x, y):
        # The independent annotation supplies Y; X must still belong to this
        # vertical stem (the local centerline), not the next marker or its cap.
        return side in visible and near(y, visible[side], tolerance) and near(x, center[0], tolerance)
    sides = set()
    candidates_ok = True
    for pair in tied:
        if len(pair) != 2 or not all(_finite(v) for v in pair):
            candidates_ok = False
            continue
        side = "upper" if pair[1] < center[1] else "lower"
        if side_match(side, *pair):
            sides.add(side)
        else:
            candidates_ok = False
    checks = {}
    reference_error = None
    reference_at_point = None
    active_side = None
    geometric_hit = False
    if len(observed) == 1:
        active_side, end_y = observed[0]
        end_x = evidence.get("x")
        geometric_hit = (evidence.get("side") == active_side and
                         side_match(active_side, end_x, end_y) and not tied)
        if active_side in visible:
            reference_error = abs(slope * (visible[active_side] - center[1]))
        if _finite(end_y):
            reference_at_point = abs(slope * (end_y - point["pixel_y"]))
        checks["endpoint"] = geometric_hit
        checks["error"] = (near(amplitude, reference_error, abs(slope)*limits["error_tolerance_px"])
                           and near(amplitude, reference_at_point, abs(slope)*limits["value_tolerance_px"]))
        status = "measured" if checks["endpoint"] and checks["error"] else "invalid_measurement"
    else:
        empty = not observed and amplitude is None
        unique_required = len(visible) == 1
        if tied:
            status = "two_ends_pending"
            evidence_ok = len(visible) == 2 and candidates_ok and sides == set(visible)
        elif not visible:
            status, evidence_ok = "not_resolvable_in_original", True
        else:
            status, evidence_ok = "no_measured_end", not unique_required
        checks.update(endpoint=empty and evidence_ok and not unique_required, error=empty)
    checks["one_active_error"] = point.get("error_upper") is None and point.get("error_lower") is None
    kind = _text(extra.get("error_type"))
    checks["error_type_if_stated"] = kind in ("", "unknown", "sd", "standard deviation")
    if geometric_hit:
        sides.add(active_side)
    return dict(status=status, visible=visible, observed=dict(observed), x=evidence.get("x"),
                active_side=active_side, geometrically_verified=geometric_hit,
                verified_sides=sorted(sides), required_unique=len(visible) == 1,
                tied=tied, pending_reason=extra.get("error_review_reason"),
                native=amplitude, expected=reference_error, expected_at_observed_pixels=reference_at_point,
                checks=checks)


def _workbook_cell(sheet, headings, lineage, series, point, mark, end, axis, slope, intercept, limits):
    links = lineage.get(point["point_id"], [])
    result = dict(lineage=links, checks={})
    ck = result["checks"]
    if len(links) != 1 or not headings:
        ck["excel_object"] = False
        return result
    hdr = headings["value"]
    if _heading(links[0].get("heading")) != _heading(hdr.value) or type(links[0].get("row_offset")) is not int:
        ck["excel_object"] = False
        return result
    row = hdr.row + links[0]["row_offset"]
    if row <= hdr.row or row > sheet.max_row:
        ck["excel_object"] = False
        return result
    ycell = sheet.cell(row, hdr.column)
    err = headings.get("error")
    ecell = sheet.cell(row, err.column) if err else None
    category = sheet.cell(row, headings["treatment"].column).value
    name = sheet.cell(row, headings["species"].column).value
    expected_series = point.get("extra", {}).get("table_values", {}).get("series", series["name"])
    ck["excel_object"] = bool(expected_series and _text(expected_series) == _text(name)
                              and _text(category) == _text(mark["ozone"]))
    scale = axis["to_excel"]
    vref = (slope * point["pixel_y"] + intercept) * scale
    ck["excel_y"] = (near(ycell.value, vref, abs(slope)*limits["value_tolerance_px"]*scale)
                     and _finite(point.get("y_value")) and _same(ycell.value, point["y_value"]*scale))
    actual_error = ecell.value if ecell else None
    if end["expected"] is None:
        ck["excel_error"] = actual_error is None and point.get("error") is None
    else:
        ck["excel_error"] = (near(actual_error, end["expected"]*scale, abs(slope)*limits["error_tolerance_px"]*scale)
                             and _finite(point.get("error")) and _same(actual_error, point["error"]*scale))
    result.update(row=row, value_cell=ycell.coordinate, error_cell=ecell.coordinate if ecell else None,
                  series=name, ozone=category, actual=ycell.value, expected=vref, actual_error=actual_error,
                  expected_error=end["expected"]*scale if end["expected"] is not None else None)
    return result


def _score_panel(markers, panel, sheet, lineage, axis, limits):
    name = markers[0]["panel"]
    heads = _worksheet(sheet, name)
    head = _heading(heads["value"].value) if heads else None
    error_head = _heading(heads["error"].value) if heads.get("error") else None
    allowed_units = {"umolm-2s-1", "umol/m2/s"}
    if name == "A":
        allowed_units.add("")  # The actual historic user-specified A column is simply "Asat".
    headers_ok = bool(head and head[2] in allowed_units and
                      (error_head is None or (error_head[3] != "se" and
                                               (not error_head[2] or error_head[2] in allowed_units))))
    nums = [(s, p) for s in panel["series"] for p in s["points"]]
    axes = {a["role"]: a for a in panel["axis_groups"]}
    yg, xg = axes["y"], axes["x"]
    slope, intercept = _line(axis["ticks"])
    params = yg.get("model_params", {})
    transform = (yg["model_type"] == "linear" and _finite(params.get("a")) and _finite(params.get("b"))
                 and all(near(params["a"]*px+params["b"], v, abs(slope)*limits["value_tolerance_px"])
                         for px, v in axis["ticks"]))
    x_ticks = sorted(xg["ticks"], key=lambda v: v["pixel"])
    matches = {}
    owners = defaultdict(set)
    for mark in markers:
        key = _point_key(mark)
        matches[key] = [(s, p) for s, p in nums if _finite(p["pixel_x"]) and _finite(p["pixel_y"]) and
                        math.dist((p["pixel_x"], p["pixel_y"]), mark["center"]) <= limits["center_tolerance_px"]]
        if len(matches[key]) == 1:
            owners[mark["water"]].add(matches[key][0][0]["series_id"])
    hits = Counter(p["point_id"] for found in matches.values() for _, p in found)
    id_counts = Counter(p["point_id"] for _, p in nums)
    rows_used, objects = Counter(), {}
    for mark in markers:
        key = _point_key(mark)
        found = matches[key]
        record = dict(reference=mark, matched_ids=[p["point_id"] for _, p in found], checks={})
        objects[key] = record
        checks = record["checks"]
        checks["center"] = len(found) == 1 and hits[found[0][1]["point_id"]] == id_counts[found[0][1]["point_id"]] == 1
        if not checks["center"]:
            continue
        series, point = found[0]
        slot = _expected_slot(mark)
        fill = point.get("extra", {}).get("marker_filled")
        water, symbol = mark["water"], _text(series["name"])
        checks["series"] = (len(owners[water]) == 1 and owners["WW"].isdisjoint(owners["RW"])
                            and (symbol not in {"ww", "rw"} or symbol == water.casefold()))
        shown_series = point.get("extra", {}).get("table_values", {}).get("series", series["name"])
        checks["printed_water_label"] = _text(shown_series) == water.casefold()
        checks["marker_fill"] = (fill is (water == "WW") if fill is not None else checks["printed_water_label"])
        checks["axis_ownership"] = series["axis_group_id"] == yg["group_id"]
        checks["x_slot"] = (xg["model_type"] == "category" and len(x_ticks) == 6
                            and _text(x_ticks[slot]["text"]) == _text(mark["ozone"])
                            and near(point.get("x_value"), slot, 0.12))
        expected_y = slope*point["pixel_y"] + intercept
        checks["y"] = near(point["y_value"], expected_y, abs(slope)*limits["value_tolerance_px"])
        checks["calibrated_formula"] = (_finite(params.get("a")) and _finite(params.get("b"))
                                        and _same(point.get("y_value"), params["a"]*point["pixel_y"]+params["b"]))
        end = _endpoints(point, mark, slope, limits)
        checks.update(end["checks"])
        if end["active_side"]:
            end_pixel = end["observed"][end["active_side"]]
            checks["error_formula"] = (_finite(end_pixel) and _finite(params.get("a"))
                                       and _same(point.get("error"), abs(params["a"]*(end_pixel-point["pixel_y"]))))
        export = _workbook_cell(sheet, heads, lineage, series, point, mark, end, axis, slope, intercept, limits)
        checks.update(export["checks"])
        if export.get("value_cell"):
            rows_used[export["value_cell"]] += 1
        record.update(point_id=point["point_id"], series=series["name"], series_id=series["series_id"],
                      pixel=[point["pixel_x"], point["pixel_y"]], native_y=point["y_value"],
                      expected_at_center=slope*mark["center"][1]+intercept, expected_at_observed_pixel=expected_y,
                      actual_x=point.get("x_value"), marker_filled=fill, end=end, excel=export)
    nonempty = set()
    if heads:
        for row in range(heads["value"].row+1, sheet.max_row+1):
            cell = sheet.cell(row, heads["value"].column)
            if cell.value is not None or (heads.get("error") and sheet.cell(row, heads["error"].column).value is not None):
                nonempty.add(cell.coordinate)
    unmatched = [p["point_id"] for _, p in nums if not hits[p["point_id"]]]
    duplicates = {pid: n for pid, n in id_counts.items() if n != 1}
    repeated = [key for key, found in matches.items() if len(found) > 1]
    split = _split_rings(markers, nums, limits["center_tolerance_px"])
    summary = dict(printed_axis=transform, header_units=headers_ok, no_false_points=not unmatched,
                   no_duplicates=not duplicates and not repeated and not split,
                   excel_no_missing_or_extra=set(rows_used) == nonempty and all(n == 1 for n in rows_used.values()))
    return dict(summary=summary, objects=objects, unmatched_ids=unmatched, duplicate_ids=duplicates,
                multiply_matched=repeated, split_rings=split, unbound_excel_cells=sorted(nonempty-set(rows_used)),
                value_heading=heads["value"].value if heads else None, excel_template_unit=axis["excel_unit"],
                native_unit=axis["source_unit"], printed_ticks=axis["ticks"], printed_formula=[slope, intercept],
                saved_axis=yg["model_type"], saved_formula=params, output_count=len(nums),
                centers_matched=sum(v["checks"]["center"] for v in objects.values()))


def evaluate(directory, truth):
    """Score native SFE/Excel files, reading project bytes independently of the app."""
    directory = Path(directory)
    replay = json.loads((directory / "replay.json").read_text("utf-8"))
    identity = json.loads((directory / "identity.json").read_text("utf-8"))
    if not replay["frozen"] or Path(replay["executed_exe"]).resolve() != Path(identity["exe_path"]).resolve():
        raise ValueError("回放程序身份与实际被测 EXE 不符")
    if replay["render"] != {"sha256": truth["render_sha256"], "shape": truth["rendered_shape"]}:
        raise ValueError("渲染图身份与预登记的原图坐标系不符")
    checks = {"parent_preserved": replay["parent_unchanged"], "offline": not replay["network_attempts"],
              "packaged_ocr": replay["ocr"] == "paddleocr"}
    result = dict(**identity, stages={}, checks=checks)
    for stage in ("extract_range", "extract"):
        data = replay["stages"][stage]
        project, workbook = directory / (stage + ".sfeproj"), directory / (stage + ".xlsx")
        with ZipFile(project) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            if hashlib.sha256(archive.read("source.pdf")).hexdigest() != truth["source_pdf_sha256"]:
                raise ValueError("工程包内原文与独立真值不同")
        if len(manifest["targets"]) != 1:
            raise ValueError("实际输出工程中的重放目标不唯一")
        target = manifest["targets"][0]
        panels = {p["panel_id"]:p for p in target["panels"]}
        if len(panels) != 2 or len(target["panels"]) != 2:
            raise ValueError("实际工程的新组身份不完整")
        book = load_workbook(workbook, read_only=False, data_only=True)
        try:
            scored = {}
            for name in ("A", "B"):
                reopened = data["groups"][name]
                panel = panels[reopened["panel_id"]]
                checks[f"{stage}/{name}/same_saved_points"] = (
                    data["measurements_roundtrip"] and panel["series"] == reopened["series"])
                checks[f"{stage}/{name}/operation_adopted"] = data["operations"][name]["adopted"]
                checks[f"{stage}/{name}/axes_valid"] = all(replay["calibration"][name][k]["valid"] for k in ("x", "y"))
                checks[f"{stage}/{name}/initially_empty"] = replay["calibration"][name]["empty_collection"]
                scored[name] = _score_panel([m for m in truth["objects"] if m["panel"] == name], panel, book.active,
                                             data["lineage"], truth["axes"][name], truth)
        finally:
            book.close()
        result["stages"][stage] = scored
    result["passed"] = all(checks.values()) and all(
        all(p["summary"].values()) and all(all(o["checks"].values()) for o in p["objects"].values())
        for stage in result["stages"].values() for p in stage.values())
    return result


def regressions(previous, current):
    regressed = []
    for stage, panels in previous["stages"].items():
        for name, panel in panels.items():
            new = current["stages"][stage][name]
            for key, before in panel["objects"].items():
                after = new["objects"][key]
                # Compare physically correct outcomes. A category-derived
                # number may obey its own (wrong) formula; that arithmetic
                # coincidence is not an independent baseline capability.
                preserved = ("center", "series", "printed_water_label", "marker_fill", "axis_ownership", "x_slot", "y",
                             "excel_object", "excel_y")
                lost = [k for k in preserved if before["checks"].get(k) and not after["checks"].get(k)]
                # Preserve real measured geometry even when the previous release
                # attached the wrong amplitude to it through a category scale.
                end, revised = before.get("end", {}), after.get("end", {})
                if end.get("geometrically_verified"):
                    if end["active_side"] not in revised.get("verified_sides", []):
                        lost.append("previously_verified_" + end["active_side"] + "_cap")
                    if end["checks"]["error"] and not (revised.get("geometrically_verified") and revised["checks"]["error"]):
                        lost.append("previously_correct_measured_error")
                    if end["checks"]["error"] and before["checks"].get("excel_error") and not after["checks"].get("excel_error"):
                        lost.append("previously_correct_excel_error")
                if lost:
                    regressed.append(dict(stage=stage, object=key, lost=lost))
            for key, passed in panel["summary"].items():
                if passed and not new["summary"].get(key):
                    regressed.append(dict(stage=stage, panel=name, lost=[key]))
    return regressed
