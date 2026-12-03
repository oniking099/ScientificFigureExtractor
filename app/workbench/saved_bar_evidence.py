"""Apply new physical bar evidence to saved automatic measurements in place."""
from __future__ import annotations

from copy import copy
import re

import numpy as np

from ..charts.bar_structure import bar_face_style, outlined_bar_roof
from .manual_stages import is_manual
from .models import ReviewState, Series
from .recalc import axis_model_of, series_y_group, validate_axis_group


def _historical_choices(project, target, panel):
    """Read only edits recorded for this physical target and subplot."""
    held_errors = set()
    removed = False
    renamed = False
    history = getattr(project, "operation_history", {}) or {}
    for event in history.get("events", ()):
        details = event.get("details") or {}
        if (event.get("actor") != "human" or details.get("target_id") != target.target_id
                or details.get("panel_id") != panel.panel_id):
            continue
        action = event.get("action", "")
        if not action.startswith(("point.", "points.", "series.")):
            continue
        changes = event.get("changes", ())
        if action == "point.delete" and changes:
            removed = True
        before_state = None
        for change in changes:
            path = change.get("path", ())
            if not path:
                continue
            old, new = change.get("before"), change.get("after")
            if path[-1] == "points" and isinstance(old,list) and isinstance(new,list):
                removed |= bool({p.get("point_id") for p in old} - {p.get("point_id") for p in new})
            if path[-1] == "series" and isinstance(old,list) and isinstance(new,list):
                removed |= bool({s.get("series_id") for s in old} - {s.get("series_id") for s in new})
            if path[-1] == "name" and "series" in path:
                renamed = True
            if (path[-1] not in ("error", "error_pixel_lower", "error_pixel_upper", "manual_error_endpoint")
                    or "points" not in path or old is None or new is not None):
                continue
            # Array indexes may change between saves. Read the immutable
            # point ID in the actual before-state of this particular edit.
            if before_state is None:
                from .history import replay_history
                before_state = replay_history(history, event["seq"]-1)
            obj = before_state
            pos = path.index("points")
            for key in path[:pos+2]:
                obj = obj[key]
            held_errors.add(obj["point_id"])
    return removed, held_errors, renamed


def _missing_outline_series(engine, target, panel, project):
    # Recover an entire previously invisible treatment only if every category
    # has an existing measured fill and a separate, equally wide joined U.
    if (panel.collection.get("joined_outlines_recovered") or len(panel.series) != 1
            or panel.point_table.get("draft_rows")):
        return 0
    saved = panel.series[0]
    if (saved.review_state in (ReviewState.CONFIRMED, ReviewState.MANUAL_CORRECTED)
            or len(saved.points) < 3 or not all(p.extra.get("vector")
            and p.extra.get("bar_body_bbox_pt") and p.source == "auto" for p in saved.points)):
        return 0
    removed, held_errors, renamed = _historical_choices(project, target, panel)
    if removed:
        return 0
    candidate = copy(panel)
    candidate.warnings = list(panel.warnings)
    candidate.series = []
    if not engine._try_vector_bars(target, candidate, structured_only=True):
        return 0
    if len(candidate.series) != 2:
        return 0
    old = sorted(saved.points, key=lambda p:p.pixel_x)
    for measured in candidate.series:
        if len(measured.points) != len(old) or not all(
                p.extra.get("bar_joined_outline") for p in measured.points):
            continue
        fills = next(s for s in candidate.series if s is not measured)
        if len(fills.points) != len(old):
            continue
        for stored, fill, hollow in zip(old, sorted(fills.points,key=lambda p:p.pixel_x),
                                        sorted(measured.points,key=lambda p:p.pixel_x)):
            rect = fill.extra["bar_body_bbox_pt"]
            width = rect[2]-rect[0]
            if (not np.allclose(stored.extra["bar_body_bbox_pt"], rect, rtol=0, atol=.02*width)
                    or abs(stored.pixel_x-fill.pixel_x) > .02*width*target.transform.scale
                    or abs(stored.pixel_y-fill.pixel_y) > .02*width*target.transform.scale
                    or not .8*width <= abs(hollow.pixel_x-fill.pixel_x)/target.transform.scale <= 1.5*width):
                break
        else:
            measured.axis_group_id = saved.axis_group_id
            if (not renamed and re.fullmatch(r"(Bar|系列)\s*\d+", saved.name)
                    and not re.fullmatch(r"(Bar|系列)\s*\d+", fills.name)):
                saved.name = fills.name
            recovered = 0
            for stored, fill in zip(old, sorted(fills.points, key=lambda p:p.pixel_x)):
                observed = fill.extra.get("error_endpoint_evidence", {})
                if (stored.point_id not in held_errors and "error" not in panel.point_table.get("deleted", ())
                        and stored.error is None and stored.error_pixel_upper is None and stored.error_pixel_lower is None
                        and _automatic_field(stored, "error") and "manual_error_value" not in stored.extra
                        and not stored.extra.get("manual_error_endpoint")
                        and observed.get("source") == "vector"):
                    from .vertical_error import Endpoint, adopt_candidates
                    y = fill.error_pixel_upper if fill.error_pixel_upper is not None else fill.error_pixel_lower
                    adopt_candidates(stored, [Endpoint(observed["x"], y, observed["source"],
                                                      observed["confidence"], observed["evidence"])])
                    engine.recalc.recompute_point(stored, panel.group("x"), series_y_group(panel, saved), roles=("Y",))
                    recovered += 1
            for point in measured.points:
                if "error" in panel.point_table.get("deleted", ()):
                    from .vertical_error import clear_active
                    clear_active(point)
                engine.recalc.recompute_point(point, panel.group("x"), series_y_group(panel, saved))
            panel.series.append(measured)
            panel.collection["joined_outlines_recovered"] = True
            return len(measured.points) + recovered
    return 0


def _automatic_field(point, *fields):
    flags = point.extra
    if point.source != "auto" or point.review_state == ReviewState.CONFIRMED:
        return False
    manual = flags.get("manual_fields", ())
    if point.review_state == ReviewState.MANUAL_CORRECTED and not manual:
        return False
    return not (flags.get("manual_added") or flags.get("manual_moved")
                or any(f in manual or "manual_"+f in flags for f in fields))


def _separate_stipple(panel, series, image):
    if (series.review_state in (ReviewState.CONFIRMED, ReviewState.MANUAL_CORRECTED)
            or not re.fullmatch(r"(系列|Bar)\s*\d+", series.name)
            or not all(p.extra.get("bar_pattern") == "cross" and p.extra.get("bar_bbox")
                       and _automatic_field(p, "series") for p in series.points)):
        return 0
    dotted = []
    cross = []
    for p in series.points:
        l,t,r,b = p.extra["bar_bbox"]
        inset = max(2, round(.1*(r-l)))
        face = image[max(0, int(np.ceil(t))+inset):int(b)-inset,
                     max(0, int(np.ceil(l))+inset):int(r)-inset]
        pattern, _ = bar_face_style(face, series.color_bgr)
        if pattern == "dotted":
            dotted.append(p)
        elif pattern == "cross":
            cross.append(p)
        else:
            return 0
    if not dotted or not cross:
        return 0
    names = {s.name for s in panel.series}
    prefix = re.sub(r"\d+$", "", series.name)
    number = 1
    while f"{prefix}{number}" in names:
        number += 1
    separate = Series(name=f"{prefix}{number}", color_bgr=series.color_bgr,
                      marker_shape="bar", axis_group_id=series.axis_group_id, points=dotted)
    for p in dotted:
        p.extra["bar_pattern"] = "dotted"
    series.points = cross
    panel.series.append(separate)
    return len(dotted)


def repair_saved_bars(engine, target, *, project=None):
    """Return the number of updated observations. Read the original figure only."""
    from .panel_reframe import defer_open_repair
    if target.kind != "chart" or not target.transform:
        return 0
    count = 0
    image = None
    legends = {}
    for panel in target.panels:
        if defer_open_repair(project, target, panel):
            continue
        from .saved_series_ownership import reconcile_saved_series
        count += reconcile_saved_series(engine, target, panel, project, legends)
        if target.chart_type != "bar":
            continue
        if (is_manual(target, panel, "points") or panel.collection.get("points_user_emptied")
                or panel.collection.get("range_reextract_pending")):
            continue
        count += _missing_outline_series(engine, target, panel, project)
        for series in list(panel.series):
            raster = [p for p in series.points if p.extra.get("bar_bbox")]
            if not raster:
                continue
            if image is None:
                image = engine.get_analysis_image(target)
            if image is None:
                continue
            count += _separate_stipple(panel, series, image)
            y_group = series_y_group(panel, series)
            if not y_group or not validate_axis_group(y_group)[0]:
                continue
            for p in raster:
                if p.extra.get("bar_pattern") != "plain" or not _automatic_field(p, "y_value", "pixel_y"):
                    continue
                box = p.extra["bar_bbox"]
                if len(box) != 4 or abs(box[1]-p.pixel_y) > .01 or abs((box[0]+box[2])/2-p.pixel_x) > 1:
                    continue
                top = outlined_bar_roof(image, box)
                if abs(top-p.pixel_y) < .01:
                    continue
                p.extra["bar_bbox"] = [box[0], top, box[2], box[3]]
                p.pixel_y = top
                engine.recalc.recompute_point(p, panel.group("x"), y_group, roles=("Y",))
                model = axis_model_of(y_group)
                p.extra["height_value"] = float(model.pixel_to_value(top) - model.pixel_to_value(box[3]))
                count += 1
    return count
