"""One active vertical measurement per point. Screen direction is independent of axis direction."""
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class Endpoint:
    x: float
    y: float
    source: str
    confidence: float
    evidence: str


def choose_endpoint(candidates):
    """Compare evidence strengths only. Duplicate geometry is one observation."""
    observed = {}
    for candidate in candidates:
        if not all(isfinite(v) for v in (candidate.x, candidate.y, candidate.confidence)):
            continue
        if candidate.confidence <= 0:
            continue
        key = (candidate.x, candidate.y)
        old = observed.get(key)
        if old is None or candidate.confidence > old.confidence:
            observed[key] = candidate
    if not observed:
        return None
    best = max(c.confidence for c in observed.values())
    tied = [c for c in observed.values() if c.confidence == best]
    return tied[0] if len(tied) == 1 else None


def clear_active(point):
    point.error = point.error_lower = point.error_upper = None
    point.error_pixel_lower = point.error_pixel_upper = None
    for key in ("error_endpoint_evidence", "errorbar_source", "error_review_reason",
                "tied_error_endpoints"):
        point.extra.pop(key, None)


def detach_endpoint(point, reason):
    if "manual_error_value" in point.extra:
        return
    if (point.error_pixel_lower is None and point.error_pixel_upper is None
            and "manual_error_endpoint" not in point.extra):
        return
    clear_active(point)
    point.extra.pop("manual_error_endpoint", None)
    point.extra["error_review_reason"] = reason


def _store_endpoint(point, endpoint):
    side = "upper" if endpoint.y <= point.pixel_y else "lower"
    setattr(point, "error_pixel_" + side, endpoint.y)
    point.extra["error_endpoint_evidence"] = dict(
        side=side, x=endpoint.x, source=endpoint.source,
        confidence=endpoint.confidence, evidence=endpoint.evidence)
    point.extra["errorbar_source"] = endpoint.source


def adopt_candidates(point, candidates):
    if "manual_error_value" in point.extra or point.extra.get("manual_error_endpoint"):
        return
    if point.review_state == "CONFIRMED":
        return
    if not candidates:
        return
    # Zero-length automatic stems are body edges or detector placeholders.
    viable = [c for c in candidates if c.y != point.pixel_y and c.confidence > 0 and
              all(isfinite(v) for v in (c.x, c.y, c.confidence))]
    chosen = choose_endpoint(viable)
    clear_active(point)
    if chosen is None:
        point.extra["error_review_reason"] = "两端证据相同或缺少独立端帽证据，请在原图选端。"
        if viable:
            score = max(c.confidence for c in viable)
            point.extra["tied_error_endpoints"] = [
                list(xy) for xy in sorted({(c.x, c.y) for c in viable if c.confidence == score},
                                          key=lambda xy: (xy[1], xy[0]))]
    else:
        _store_endpoint(point, chosen)


def set_manual_endpoint(point, x, y):
    clear_active(point)
    point.extra.pop("manual_error_value", None)
    point.extra.pop("error_projection_direction", None)
    point.extra["manual_error_endpoint"] = {"x": float(x), "y": float(y)}
    _store_endpoint(point, Endpoint(float(x), float(y), "manual", 1., "人工选端"))


def error_location(point):
    if "manual_error_value" in point.extra or point.extra.get("error_review_reason"):
        return None
    manual = point.extra.get("manual_error_endpoint")
    if manual:
        return manual["x"], manual["y"]
    pixels = [v for v in (point.error_pixel_upper, point.error_pixel_lower)
              if v is not None and isfinite(v)]
    if len(pixels) == 1:
        return point.extra.get("error_endpoint_evidence", {}).get("x", point.pixel_x), pixels[0]
    return None


def value_direction(point, model):
    """Return the direction in *axis values*, independent of screen orientation."""
    observed = error_location(point)
    if observed and model is not None and point.y_value is not None:
        try:
            delta = model.pixel_to_value(observed[1]) - point.y_value
            if isfinite(delta) and delta:
                return 1 if delta > 0 else -1
        except (ValueError, ArithmeticError):
            pass
    return point.extra.get("error_projection_direction")


def projected_location(point, model):
    """An unlocated amplitude has one display endpoint, never an observed pixel."""
    if (model is None or point.error is None or point.y_value is None
            or point.extra.get("error_review_reason")):
        return None
    direction = point.extra.get("error_projection_direction", 1)
    try:
        y = model.value_to_pixel(point.y_value + direction * point.error)
        if not isfinite(y) or (model.broken and not any(
                lo <= y <= hi for lo, hi, *_ in model.segments)):
            return None
        return point.pixel_x, float(y)
    except (ValueError, ArithmeticError):
        return None


def recompute(point, model):
    extra = point.extra
    if "manual_error_value" in extra:
        clear_active(point)
        extra.pop("manual_error_endpoint", None)
        point.error = extra["manual_error_value"]
        return
    manual = extra.get("manual_error_endpoint")
    if manual:
        set_manual_endpoint(point, manual["x"], manual["y"])
    elif (point.error_pixel_upper is not None and point.error_pixel_lower is not None
          or (point.error_pixel_upper is not None or point.error_pixel_lower is not None)
          and error_location(point) is None):
        clear_active(point)
        extra["error_review_reason"] = "旧记录缺少可比较的逐端证据，请在原图选端。"
        return
    point.error_lower = point.error_upper = None
    location = error_location(point)
    if location is None:
        if extra.get("error_review_reason"):
            point.error = None
        return
    x, y = location
    if not manual and not extra.get("error_endpoint_evidence"):
        if y == point.pixel_y:
            detach_endpoint(point, "旧端与点中心重合，请在原图选端。")
            return
        source = extra.get("errorbar_source", "legacy")
        point.error_pixel_upper = point.error_pixel_lower = None
        # A saved single location has a direction but no measured confidence.
        side = "upper" if y < point.pixel_y else "lower"
        setattr(point, "error_pixel_" + side, y)
        extra["error_endpoint_evidence"] = dict(
            side=side, x=x, source=source, confidence=None, evidence="旧工程单端位置")
    elif not manual:
        side = "upper" if y <= point.pixel_y else "lower"
        if side != extra["error_endpoint_evidence"]["side"]:
            point.error_pixel_upper = point.error_pixel_lower = None
            setattr(point, "error_pixel_" + side, y)
            extra["error_endpoint_evidence"]["side"] = side
    if model is None or point.y_value is None or "Y" in extra.get("manual_value_outside_plot", []):
        point.error = None
        return
    if model.broken and model.segments and any(
            not any(seg[0] <= pixel <= seg[1] for seg in model.segments)
            for pixel in (point.pixel_y, y)):
        point.error = None
        return
    try:
        value = abs(float(model.pixel_to_value(y)) - point.y_value)
        point.error = value if isfinite(value) else None
    except (ValueError, ArithmeticError):
        point.error = None


def normalize_project_errors(project):
    """Called after verifying the old journal. Only legacy active errors need a new event."""
    from .recalc import axis_model_of, series_y_group, validate_axis_group

    legacy = {}
    for target in project.targets:
        for panel in target.panels:
            for series in panel.series:
                group = series_y_group(panel, series)
                model = axis_model_of(group) if group and validate_axis_group(group)[0] else None
                for point in series.points:
                    scalar = "manual_error_value" in point.extra
                    stale_scalar = scalar and (point.error != point.extra["manual_error_value"]
                        or point.error_pixel_upper is not None or point.error_pixel_lower is not None
                        or any(k in point.extra for k in ("manual_error_endpoint", "error_endpoint_evidence",
                                                           "errorbar_source", "error_review_reason")))
                    if not (stale_scalar or point.error_upper is not None or point.error_lower is not None
                            or (point.error_pixel_upper is not None or point.error_pixel_lower is not None)
                            and "error_endpoint_evidence" not in point.extra):
                        continue
                    old = dict(upper=point.error_pixel_upper, lower=point.error_pixel_lower,
                               value=point.error)
                    if (old["upper"] is None and old["lower"] is None
                            and "manual_error_value" not in point.extra
                            and "manual_error_endpoint" not in point.extra):
                        clear_active(point)
                        point.extra["error_review_reason"] = "旧上下误差只有幅度，缺少端点及选择依据。"
                    else:
                        recompute(point, model)
                    if old["upper"] is not None and old["lower"] is not None:
                        legacy[point.point_id] = old
                    else:
                        legacy[point.point_id] = None
    return legacy
