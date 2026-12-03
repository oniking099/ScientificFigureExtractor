"""Current point-grid values, independent of Qt and of review state."""
import re
from .category_axis import displayed_x, is_category_axis, year_label, year_number
from .figure_schema import bound_factor_value
from .point_cells import NUMERIC_FIELDS, input_spelling


def format_measurement(value):
    if value is None:
        return ""
    return f"{value:.4g}" if isinstance(value, float) else str(value)


def manual_cell_text(point, field):
    spelling = input_spelling(point, field)
    if spelling is not None:
        return spelling
    value = getattr(point, field)
    if f"manual_{field}" in point.extra and value is not None:
        return str(value)
    return format_measurement(value)


def point_x_text(panel, point):
    axis = panel.group("x") if panel else None
    spelling = input_spelling(point, "x_value")
    if spelling is not None:
        binding = point.extra.get("category_binding")
        label = displayed_x(axis, point) if binding and axis else None
        return str(label) if label is not None and label != binding["text"] else spelling
    if "manual_x_value" in point.extra:
        label = year_label(axis, point.extra["manual_x_value"])
        return label if label is not None else manual_cell_text(point, "x_value")
    value = displayed_x(axis, point)
    if value is None:
        return "类别待核" if is_category_axis(axis) else "（先到定标页补 X 刻度）"
    return format_measurement(value)


def _legend_reading(factor,series,point):
    name = str(point.extra.get('table_values',{}).get('series',series.name) or '')
    levels = [str(v) for v in factor.get('levels',())]
    matches = [v for v in levels if re.search(r'(?<!\w)'+re.escape(v).replace(r'\ ',r'\s*')+r'(?!\w)',name,re.I)]
    if len(matches)==1:
        return matches[0]
    # Keep the unit actually entered by the operator, including a disproved
    # concentration. An independent warning points back to the printed unit.
    forms = [re.fullmatch(r'(\d+(?:\.\d+)?)\s*(ppm|ppb|min|s|h)',v,re.I) for v in levels]
    units = {m[2].lower() for m in forms if m}
    if units and units <= {'ppm','ppb'}:
        units = {'ppm','ppb'}
    tokens = [m[0] for m in re.finditer(r'(?<!\w)(\d+(?:\.\d+)?)\s*(ppm|ppb|min|s|h)\b',name,re.I)
              if m[2].lower() in units]
    return tokens[0] if len(tokens)==1 else ''


def point_row_values(panel, series, point, factors=()):
    extra = point.extra
    draft = extra.get("table_draft")
    if draft:
        values = {field: manual_cell_text(point, field) for field in NUMERIC_FIELDS
                  if getattr(point, field) is not None}
    else:
        values = {"x_value": point_x_text(panel, point), "y_value": manual_cell_text(point, "y_value"),
                  "error": manual_cell_text(point, "error")}
    inherited = not draft or extra.get("draft_from_observation")
    if inherited:
        values['series'] = series.name
    for factor in factors if inherited else ():
        bound, value = bound_factor_value(factor, panel.panel_id, series.series_id)
        if not bound:
            if factor.get("value_source") == "panel_title":
                value = panel.title if panel.title in factor.get("levels", ()) else ""
            elif factor.get('source')=='x-axis':
                value = values.get('x_value','')
            elif factor.get('source') in ('legend','caption') or factor.get('value_source') in ('legend','series'):
                value = _legend_reading(factor,series,point)
            else:
                value = series.name if series.name in factor.get('levels',()) else ""
        values["factor:" + factor.get("name", "treatment")] = value
    values.update(extra.get("table_values", {}))
    if draft:
        values.update(extra.get("input_text", {}))
    return values


def point_workbook_value(panel, point, field, shown):
    """Retain full numerical precision and the actual spelling of categorical/text fields."""
    if shown is None or shown == "":
        return None
    if (field not in NUMERIC_FIELDS or field in point.extra.get("invalid_cells", {})
            or field in point.extra.get("table_values", {})):
        return shown
    if field == "x_value" and isinstance(displayed_x(panel.group("x"), point), str):
        year = year_number(panel.group("x"), point)
        return shown if year is None else year
    value = getattr(point, field)
    return value if value is not None else shown
