"""Manual cell spellings are presentation data. Geometry uses the typed measurement."""
import math


NUMERIC_FIELDS = ("x_value", "y_value", "error")


def parse_number(text):
    value = float(text.replace("−", "-").replace(",", "."))
    if not math.isfinite(value):
        raise ValueError("需要有限数值")
    return value


def input_spelling(point, field):
    text = point.extra.get("input_text", {}).get(field)
    if text is None or field in point.extra.get("invalid_cells", {}):
        return text
    if field in NUMERIC_FIELDS and text.strip():
        # A later explicit move or recalibration can supersede a formatted
        # automatic value. Never paint the old spelling against a new number.
        if field == "x_value" and point.extra.get("category_binding"):
            return text
        try:
            if parse_number(text) != getattr(point, field):
                return None
        except ValueError:
            pass  # Explicit printed date/category text.
    return text


def forget_input(point, field):
    for key in ("input_text", "invalid_cells"):
        entries = point.extra.get(key)
        if entries is not None:
            entries.pop(field, None)
            if not entries:
                point.extra.pop(key)


def is_empty_observation(point):
    # A legacy measured point may intentionally have no numeric X (e.g. a
    # cultivar and a DAT field). A pixel alone cannot revive a cleared row.
    return (all(getattr(point, f) is None for f in NUMERIC_FIELDS)
            and "manual_x_value" in point.extra and "manual_y_value" in point.extra
            and not any(v not in ("", None) for v in point.extra.get("table_values", {}).values())
            and not any(point.extra.get("input_text", {}).values()))
