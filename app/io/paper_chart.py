"""Read chart observations in saved grid order without changing the editable project."""
import re

from app.core.task_feedback import check_stop
from app.io.paper_sheet import (Observation, column_family, is_leaf_header, metric_family, metric_heading,
                                metric_symbol, sample_count)
from app.workbench.decimal_display import formatted_point_decimal, point_decimal_text
from app.workbench.figure_schema import point_table_factors, scoped_metadata_value
from app.workbench.metric_units import point_export_unit, series_metric
from app.workbench.point_table import axis_point_headers, scoped_point_settings, visible_point_columns, visible_point_rows
from app.workbench.visible_cells import point_row_values, point_workbook_value


_LEAVES = r"(?:leaves|leaf\s+(?:samples?|replicates?)|片叶片|片叶|叶片)"
_COUNT = r"(\d+(?:\s*[-–]\s*\d+)?)"
_ERROR_SUFFIX = re.compile(r"[-_\s]+(?:error|sd|se|sem|ci)$", re.I)


def leaf_count(target):
    schema = getattr(target, "figure_schema", None)
    if schema and schema.replication and schema.sources.get("replication") == "manual":
        return schema.replication
    caption = target.caption or ""
    matches = []
    for pattern in (rf"\bn\s*[=＝]\s*{_COUNT}\s*(?:individual\s+|independent\s+)?{_LEAVES}",
                    rf"{_LEAVES}\s*[(（,:：]?\s*n\s*[=＝]\s*{_COUNT}(?=\s*(?:[)）,.;:，。；]|$))",
                    rf"\bn\s*[(（]{_LEAVES}[)）]\s*[=＝]\s*{_COUNT}",
                    rf"\b(?:means? of|sample size of)\s+{_COUNT}\s+(?:individual\s+)?{_LEAVES}"):
        matches.extend(re.findall(pattern, caption, re.I))
    counts = set(matches)
    return matches[0] if len(counts) == 1 else None


def _primary_metric(target, panel, series):
    source = series_metric(target, panel, series)
    settings = scoped_point_settings(panel, series.axis_group_id)
    heading = settings.get("headers", {}).get("y_value")
    name, unit = source["name"], source["unit"]
    manual = "y_value" in settings.get("manual_headers", ())
    if heading:
        edited_name, edited_unit = metric_heading(heading)
        if metric_family(edited_name) or manual:
            name = edited_name
            # series_metric carries gas/area qualifiers from the bound axis
            # through a manually shortened flux heading.
            if edited_unit and (not unit or not point_export_unit({"unit": edited_unit})):
                unit = edited_unit
    known = metric_family(name) if manual else metric_family(name) or metric_family(source["name"])
    if not known:
        axis = next((g for g in panel.axis_groups if g.group_id == series.axis_group_id), None)
        if axis is None and not series.axis_group_id:
            axes = [g for g in panel.axis_groups if g.role == "y"]
            axis = axes[0] if len(axes) == 1 else None
        shown, _ = axis_point_headers(target, panel, axis)
        # Only the true source unit can drive a conversion. Keep the displayed
        # heading verbatim when the source unit is unknown.
        name = metric_heading(shown)[0] if unit else shown
        owner = axis.group_id if axis else series.axis_group_id or series.series_id
        # A named parameter joins one column across every subplot; an unnamed axis keeps its own.
        return name, unit, column_family(name, chart=True,
                                         owner=f"{target.target_id}:{panel.panel_id}:{owner}")
    # A known parameter shares one column with the same parameter in other subplots and tables.
    return (name if manual else metric_symbol(name)), unit, column_family(name)


def _custom_metric(title):
    label, unit = metric_heading(title)
    name = _ERROR_SUFFIX.sub("", label)
    if not metric_family(name):
        return None
    return column_family(name), metric_symbol(name), unit, name != label


def chart_observations(target, point_notes, *, focus=True, summary_origins=False):
    from app.workbench.printed_conditions import chart_error_type
    default_n = leaf_count(target)
    for panel in target.panels:
        columns = visible_point_columns(target, panel, focus=focus)
        fields = dict(columns)
        factors = () if focus else point_table_factors(target.figure_schema, panel)
        extra_metrics = {key: spec for key, title in columns if key.startswith("custom:")
                         and (spec := _custom_metric(title))}
        sample_fields = [key for key, title in columns if is_leaf_header(title)]
        dimension_fields = [(key, title) for key, title in columns
                            if key not in ("y_value", "error") and key not in sample_fields and key not in extra_metrics]
        condition_keys = {key for key, _ in dimension_fields} | set(sample_fields)
        for series, point in visible_point_rows(target, panel, focus=focus, fields=fields):
            check_stop()
            if series.series_id in target.confirmed_excluded_series_ids:
                continue
            shown = point_row_values(panel, series, point, factors)
            values = {key: point_workbook_value(panel, point, key, shown.get(key, "")) for key in fields}
            conditions = [(title, values[key]) for key, title in dimension_fields]
            marked = {key for key, title in columns
                      if formatted_point_decimal(panel, point, key, shown.get(key, ""), title) is not None}
            eligible = (tuple(point_decimal_text(panel, point, key, shown.get(key, ""), title) is not None
                              for key, title in dimension_fields) if summary_origins else ())
            draft = bool(point.extra.get("table_draft"))
            n = None if draft else scoped_metadata_value(
                target, panel.panel_id, series.series_id, "replication", default_n)
            if sample_fields:
                n = sample_count(values[key] for key in sample_fields)
            note = (f"系列={shown.get('series', '')}\nX={shown.get('x_value', '')}\n"
                    f"{target.figure_no} · 第 {target.page_no} 页 · 子图 {panel.label}\n"
                    f"target_id={target.target_id}\npanel_id={panel.panel_id}\n"
                    f"series_id={series.series_id}\naxis_group_id={series.axis_group_id}\npoint_id={point.point_id}")
            if point.point_id in point_notes:
                note += "\n" + point_notes[point.point_id]
            base = dict(source=target.figure_no or "图号待确认", conditions=conditions, n=n, note=note,
                        row_id=(target.target_id, panel.panel_id, point.point_id),
                        condition_decimals=tuple(key in marked for key, _ in dimension_fields),
                        n_decimal=any(key in marked for key in sample_fields), condition_decimal_eligible=eligible)
            name, unit, family = _primary_metric(target, panel, series)
            metrics = [(k, f, m, u) for k, (f, m, u, err) in extra_metrics.items() if not err]
            if family and ("y_value" in fields or "error" in fields):
                metrics.insert(0, ("y_value", family, name, unit))
            invalid = point.extra.get("invalid_cells", {})
            has_measurement = False
            for key, family, name, unit in metrics:
                err_key, err_unit = ("error", unit) if key == "y_value" else (None, None)
                if values.get(err_key) in (None, ""):
                    candidates = [(k, m, u) for k, (f, m, u, err) in extra_metrics.items() if err and f == family]
                    exact = [(k, u) for k, m, u in candidates if m == name]
                    if len(exact) == 1 and sum(f == family and m == name for _, f, m, _ in metrics) == 1:
                        err_key, err_unit = exact[0]
                    elif len(candidates) == 1 and sum(f == family for _, f, _, _ in metrics) == 1:
                        err_key, _, err_unit = candidates[0]
                if values.get(key) in (None, "") and values.get(err_key) in (None, ""):
                    continue
                has_measurement = True
                kind = chart_error_type(target,point,panel,series) if key=="y_value" and err_key=="error" else ""
                yield Observation(**base, independent=draft, metric=name, unit=unit, value=values.get(key), error=values.get(err_key),
                                  statistic_type=kind, chart_error_header=fields.get("error","") if kind else "",
                                  error_unit=err_unit, family=family, value_pending=key in invalid,
                                  error_pending=err_key in invalid, value_decimal=key in marked,
                                  error_decimal=err_key in marked)
            if draft and not has_measurement:
                edits = set(point.extra.get("manual_fields", ()))
                edits.update(point.extra.get("table_values", {}))
                edits.update(point.extra.get("input_text", {}))
                if any(values.get(key) not in (None, "") for key in edits & condition_keys):
                    yield Observation(**base, keep_row=True, metric="", unit="", value=None)
