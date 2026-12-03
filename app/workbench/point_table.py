"""Stable point-table field identities, independent of visible column positions."""
from __future__ import annotations

import re


def metric_error_header(label):
    prefix = re.split(r"[（(]", label, maxsplit=1)[0].strip()
    return f"{prefix}-error" if prefix else "误差"


def _metric_names(heading):
    # An unnamed axis ("纵轴名称待确认") is no metric: it decides no error-header binding.
    return tuple(name for name in (re.split(r"[（(]", part, maxsplit=1)[0].strip()
                                   for part in (heading or "").split(" / "))
                 if name and name != "纵轴名称待确认")


def description_field(field):
    return field == "series" or field.startswith(("custom:", "factor:"))


def is_locked_sort_column(field, name):
    """Y, error and sample-count columns only ride along with their row; they never sort it."""
    from app.io.paper_sheet import is_leaf_header
    return field in ('y_value', 'error') or (field.startswith('custom:') and is_leaf_header(name))


def treatment_header(name):
    """Migrate only the former default label; retain actual custom headers."""
    return "treatment" if str(name).strip().casefold() in {"系列", "series"} else name


def scoped_point_settings(panel, axis_id=None):
    """Project a source-unit edit only onto its bound Y. None denotes the combined UI heading."""
    from .metric_units import point_export_unit, split_metric_label, unresolved_flux_heading
    settings = panel.point_table
    per_axis = settings.get("axis_y_headers", {})
    prior_axis = settings.get("header_unit_axis")
    axes = [g for g in panel.axis_groups if g.role == 'y']
    old = settings.get("headers", {}).get("y_value", "")
    if not per_axis and not prior_axis and (len(axes) <= 1 or not (point_export_unit(
            {"unit": split_metric_label(old)[1]}) or unresolved_flux_heading(old))):
        return settings
    headers = dict(settings.get("headers", {}))
    if axis_id is None and len(axes) == 1:
        axis_id = axes[0].group_id
    if axis_id != prior_axis or axis_id is None:
        headers.pop("y_value", None)
        headers.pop("error", None)
    if axis_id in per_axis:
        headers["y_value"] = per_axis[axis_id]
        headers.pop("error", None)
    return {**settings, "headers": headers}


def effective_headers(settings, base_metric=None):
    """Use one rule for the editable grid and the workbook's projected columns."""
    headers = dict(settings.get("headers", {}))
    error_name = headers.get("error", "")
    current_metric = headers.get("y_value", base_metric)
    if "y_value" in headers:
        from .metric_units import normalize_flux_heading
        headers["y_value"] = normalize_flux_heading(headers["y_value"])
    if "custom_error_for_metric" in settings:
        bound_metric = settings["custom_error_for_metric"]
        automatic = (current_metric != bound_metric and
                     ("y_value" in headers or _metric_names(current_metric) != _metric_names(bound_metric)))
    else:
        automatic = not error_name or re.fullmatch(r".+-(?:error|se|sem|sd|ci)(?:\s*[（(].*)?", error_name, re.I)
    if automatic:
        if "y_value" in headers:
            headers["error"] = metric_error_header(headers["y_value"])
        else:
            headers.pop("error", None)
    return headers


def axis_point_headers(target, panel, axis, *, display_default=True):
    from .metric_units import point_metric_heading

    metric = point_metric_heading(target, panel, axis, display_default=display_default)
    aliases = effective_headers(scoped_point_settings(panel, axis.group_id if axis else None), metric)
    label = aliases.get("y_value", metric)
    if display_default and "y_value" in aliases and bare_metric_name(label):
        label = f"{label}(umol.m-2.s-1)"
    # 取点界面的统一写法（如 gs→Gs、PN→Pn、全称→符号）；工程里保存的仍是输入原文。
    from app.io.paper_sheet import canonical_heading
    label = canonical_heading(label)
    error = canonical_heading(aliases["error"]) if "error" in aliases else metric_error_header(label)
    if "error" not in aliases and "y_value" not in aliases and not label.startswith("纵轴名称待确认"):
        from .printed_conditions import chart_error_type
        kinds = {chart_error_type(target,p,panel,s) for s in panel.series
                 if axis is None or s.axis_group_id == axis.group_id
                 for p in s.points if p.error is not None}
        if len(kinds)==1 and kinds <= {"SE","SD","SEM"}:
            error = error.removesuffix("-error") + "-" + next(iter(kinds))
    return label, error


def bare_metric_name(text):
    return bool(str(text).strip()) and not re.search(r'[(（\[]', str(text))


def header_y_axes(panel):
    """Y axes that can name a column: ticks, a stated name, or points bound to them."""
    if not panel:
        return []
    with_points = {s.axis_group_id for s in panel.series if s.points}
    return [g for g in panel.axis_groups
            if g.role == 'y' and (g.ticks or g.label or g.unit or g.group_id in with_points)]


def headed_y_axes(panel):
    """Y axes that give the column a heading: named, or carrying points.

    An unnamed axis without data adds no "纵轴名称待确认" once another axis names the column.
    """
    axes = header_y_axes(panel)
    if len(axes) < 2:
        return axes
    settings = panel.point_table
    per_axis = settings.get('axis_y_headers', {})
    shared = settings.get('headers', {}).get('y_value')
    with_points = {s.axis_group_id for s in panel.series if s.points}
    kept = [g for g in axes if g.label or g.unit or g.group_id in per_axis or g.group_id in with_points
            or (shared and settings.get('header_unit_axis') == g.group_id)]
    return kept or axes


def same_y_scale(a, b):
    """One axis for naming: same ticks, model, stated name and unit."""
    def signature(group):
        ticks = [t for t in group.ticks if t.value is not None]
        key = (lambda t: (t.value, t.text or '')) if group.model_type == 'category' else (lambda t: (t.value,))
        return group.model_type, group.label, group.unit, sorted(key(t) for t in ticks)
    return bool(a.ticks) and signature(a) == signature(b)


def share_twin_axis_headers(project):
    """An unnamed same-scale twin takes its twin's manual column name; no tick or binding changes.

    Returns the axes that received a name as (panel_id, group_id) pairs.
    """
    named_axes = []
    for target in project.targets:
        for panel in target.panels:
            axes = header_y_axes(panel)
            if len(axes) < 2:
                continue
            settings = panel.point_table
            per_axis = settings.get("axis_y_headers", {})
            named = dict(per_axis)
            shared = settings.get("headers", {}).get("y_value")
            if shared and settings.get("header_unit_axis"):
                named.setdefault(settings["header_unit_axis"], shared)
            for owner, name in list(named.items()):
                source = next((g for g in axes if g.group_id == owner), None)
                if source is None:
                    continue
                for twin in axes:
                    if twin.group_id == owner or twin.group_id in per_axis or not same_y_scale(source, twin):
                        continue
                    settings.setdefault("axis_y_headers", {})[twin.group_id] = name
                    units = settings.get("header_source_units", {})
                    if owner in units:
                        settings.setdefault("header_source_units", {})[twin.group_id] = units[owner]
                    named[twin.group_id] = name
                    named_axes.append((panel.panel_id, twin.group_id))
    return named_axes


def point_base_columns(target, panel, *, focus):
    from .figure_schema import point_table_factors
    from .metric_units import x_axis_heading

    factors = [] if focus else point_table_factors(getattr(target, "figure_schema", None), panel)
    axes = headed_y_axes(panel)
    headings = [axis_point_headers(target, panel, a) for a in axes or [None]] if panel else [('Y', '误差')]
    metric, error = (' / '.join(dict.fromkeys(values)) for values in zip(*headings))
    columns = [('series', 'treatment')]
    columns.extend((f"factor:{f.get('name','treatment')}", f.get('name', 'treatment')) for f in factors)
    columns.extend([('x_value', x_axis_heading(target, panel)), ('y_value', metric), ('error', error)])
    if not focus:
        columns.extend([('error_type', '误差类型'), ('confidence', '置信度'), ('state', '状态')])
    return columns


def _populated_fields(panel, series, point, factors):
    from .category_axis import displayed_x
    from .point_rows import has_cell_value
    from .visible_cells import point_row_values
    values = point_row_values(panel, series, point, factors)
    if (not point.extra.get('table_draft') and displayed_x(panel.group('x'), point) is None
            and 'x_value' not in point.extra.get('table_values', {})
            and 'x_value' not in point.extra.get('input_text', {})):
        values.pop('x_value', None)
    return {field for field, value in values.items() if has_cell_value(value)}


def has_retained_point_cells(panel, series, point, factors):
    return bool(_populated_fields(panel, series, point, factors) - set(panel.point_table.get('deleted', ())))


def point_display_columns(base, panel, target=None, *, keep_fields=()):
    settings = scoped_point_settings(panel) if panel else {}
    columns = table_layout(base, settings)
    # table_layout also serves the workbook's raw aliases. Its raw Y alias must
    # not overwrite the axis-scoped, display-only unit chosen for this view.
    from app.io.paper_sheet import canonical_heading
    displayed_y = dict(base).get('y_value')
    from app.workbench.point_rows import table_rows
    from app.workbench.figure_schema import point_table_factors
    factors = point_table_factors(getattr(target, "figure_schema", None), panel)
    populated = set(keep_fields)
    for series, point in table_rows(panel) if panel else ():
        populated.update(_populated_fields(panel, series, point, factors))
    # 统一写法：取点表与工作簿共用；已保存的误差列名同样只替换参数部分。
    return [(key, displayed_y if key == 'y_value' and displayed_y is not None
             else canonical_heading(name) if key == 'error' else name)
            for key, name in columns if key in populated]


def visible_point_columns(target, panel, *, focus=True):
    """Stable field identities and the grid's visible headings in screen order."""
    columns = point_display_columns(point_base_columns(target, panel, focus=focus), panel, target)
    return [(key, name) for key, name in columns if key not in ('error_type','confidence','state')]


def visible_point_rows(target, panel, *, focus=True, fields=None, keep_ids=()):
    from .figure_schema import point_table_factors
    from .point_rows import table_rows
    if fields is None:
        fields = {key for key, _ in visible_point_columns(target, panel, focus=focus)}
    else:
        fields = set(fields)
    factors = point_table_factors(getattr(target, 'figure_schema', None), panel)
    return [(s, p) for s, p in table_rows(panel)
            if p.point_id in keep_ids or fields & _populated_fields(panel, s, p, factors)]


def table_layout(base_columns, settings):
    columns = list(base_columns)
    for custom in settings.get("custom_columns", []):
        key = custom["id"]
        if any(field == key for field, _ in columns):
            continue
        anchor = next((i for i, (field, _) in enumerate(columns)
                       if field == custom.get("anchor")), len(columns))
        position = anchor + (custom.get("side") == "right" and anchor < len(columns))
        columns.insert(position, (key, custom["name"]))
    headers = effective_headers(settings, dict(base_columns).get("y_value"))
    deleted = set(settings.get("deleted", []))
    columns = [(field, treatment_header(headers.get(field, name)) if field == "series" and field not in settings.get("manual_headers", ())
                else headers.get(field, name)) for field, name in columns if field not in deleted]
    order = list(dict.fromkeys(settings.get("order", [])))
    rank = {field: i for i, field in enumerate(order)}
    return sorted(columns, key=lambda column: rank.get(column[0], len(rank)))
