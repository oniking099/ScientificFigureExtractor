"""Adapt saved batch/review records and original table grids to the paper workbook."""

import re

from app.core.task_feedback import check_stop
from app.workbench.caption_registry import number_identity
from app.workbench.metric_units import split_metric_label
from app.workbench.models import ExtractionTarget, WorkbenchProject

from .paper_sheet import Observation, is_leaf_header, metric_family, metric_heading


_CAPTION_NUMBER = re.compile(r"^(Fig(?:ure)?|Tab(?:le)?|图|表)\.?\s*(S?\d+[A-Za-z]?)(?=$|[.：:、)\s])", re.I)
_DEFAULT_HEADINGS = {
    "y_value": {"y", "y value", "y_value", "y 值", "y值", "value", "值"},
    "mean": {"mean", "平均值", "均值"},
    "normalized_value": {"normalized_value", "normalized value"},
    "series": {"series", "系列"},
    "category": {"category", "类别"},
    "x_value": {"x", "x value", "x_value", "x 值", "x值"},
}


def _present(value):
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def _source(fields, kind):
    """Only a stated number, a caption, or the detector's caption-derived ID proves a source."""
    table = kind == "table"
    number_keys = ("table_no", "table_number", "figure_no") if table else ("figure_no", "figure_number")
    id_key = "table_id" if table else "figure_id"
    for key in (*number_keys, "caption", id_key):
        value = str(fields.get(key) or "").strip()
        if key in number_keys and (identity := number_identity(kind, value)):
            return identity
        if key == id_key:
            # The caption detector prefixes its linked figure/table identity. Other
            # region IDs such as figure_p3 refer only to a page or a bounding box.
            value = re.sub(r"^tab_(?=table)" if table else r"^fig_(?=figure)", "", value, flags=re.I)
        match = _CAPTION_NUMBER.match(value)
        if match and (match[1].casefold() in {"table", "tab", "表"}) == table:
            return number_identity(kind, match[2])
    return "表号待确认" if table else "图号待确认"


def _custom_heading(columns, key):
    name = str((columns or {}).get(key) or "").strip()
    return "" if name.casefold() in _DEFAULT_HEADINGS[key] else name


def _record_metric(meta, columns, value_key, series):
    title = _custom_heading(columns, value_key) if value_key else ""
    metric = (meta.get("metric") or meta.get("metric_name") or meta.get("y_label")
              or meta.get("y_name") or meta.get("y_axis_label") or meta.get("y_title"))
    if isinstance(metric, dict):
        metric_unit = metric.get("unit")
        metric = metric.get("name") or metric.get("label")
    else:
        metric_unit = None
    if str(metric or "").strip().casefold() in _DEFAULT_HEADINGS["y_value"]:
        metric = None
    source_name, source_unit = metric_heading(str(metric or series or ""))
    name, inline_unit = metric_heading(title) if title else (source_name, source_unit)
    family = metric_family(name) or metric_family(source_name)
    return name, family, meta.get("y_unit") or metric_unit or source_unit or inline_unit or ""


def _record_conditions(data, meta, columns, series):
    conditions = {}
    x_index = None
    for field in ("conditions", "factors"):
        factors = meta.get(field)
        if isinstance(factors, dict):
            conditions.update((str(k), v) for k, v in factors.items()
                              if v is None or isinstance(v, (str, int, float)))
    for field in ("treatment", "cultivar", "variety", "month", "week", "day", "year", "time"):
        if field in meta:
            conditions.setdefault(field, meta[field])
    ordered = [((columns or {}).get(field) or field, value) for field, value in conditions.items()]
    # A metric used as a series name identifies the measurement, not a treatment.
    if _present(series) and not metric_family(str(series)):
        pair = (_custom_heading(columns, "series") or "treatment", series)
        if pair not in ordered:
            ordered.append(pair)
    category = data.get("category") if columns is None or "category" in columns else None
    x_title = (meta.get("x_label") or meta.get("x_name") or meta.get("x_axis_label") or meta.get("x_title"))
    if _present(category):
        category_name = (_custom_heading(columns, "category") or meta.get("category_label")
                         or (x_title if data.get("x_value") is None else "") or "category")
        ordered.append((category_name, category))
    if columns is None or "x_value" in columns:
        x = data.get("x_value")
        # The old raw X field can contain a pixel location. Only the calibrated
        # value or a literal category/date string can represent an experimental condition.
        if x is None and isinstance(data.get("x"), str) and not _present(category):
            x = data["x"]
        if _present(x):
            x_title = _custom_heading(columns, "x_value") or x_title or "x"
            if meta.get("x_unit") and not split_metric_label(x_title)[1]:
                x_title = f"{x_title} ({meta['x_unit']})"
            x_index = len(ordered)
            ordered.append((x_title, x))
    return ordered, x_index


def _record_error(data, columns):
    if columns is not None and "error" not in columns:
        return None
    if columns is None:
        upper, lower = data.get("error_upper"), data.get("error_lower")
        if upper is not None or lower is not None:
            return upper if lower is None else lower if upper is None else None
    return data.get("error")


def _record_observation(record, columns):
    data = record if isinstance(record, dict) else record.to_dict()
    meta = dict(data.get("extra") or {})
    meta.update({k: v for k, v in data.items() if k != "extra" and _present(v)})
    # Review supplies the effective rows and its column projection. A deleted
    # Y measurement must never reappear via an old mean or normalized value.
    keys = ("y_value", "mean") if str(data.get("chart_type")).lower() == "boxplot" else (
        "y_value", "mean", "normalized_value")
    value_key = next((k for k in keys if (columns is None or k in columns) and _present(data.get(k))), None)
    value = data.get(value_key)
    error = _record_error(data, columns)
    if not _present(value) and not _present(error):
        return None
    series = data.get("series") if columns is None or "series" in columns else None
    name, family, unit = _record_metric(meta, columns, value_key or "y_value", series)
    if not family:
        return None
    conditions, x_index = _record_conditions(data, meta, columns, series)
    decimal_fields = data.get("_review_decimal_fields", ()) if columns is not None else ()
    count = next((v for k, v in meta.items() if is_leaf_header(k) and _present(v)), None)
    dimensions = []
    condition_decimals = []
    n_decimal = False
    for index, (title, item) in enumerate(conditions):
        marked = index == x_index and "x_value" in decimal_fields
        if is_leaf_header(title):
            if _present(item):
                count = item
                n_decimal = marked
        else:
            dimensions.append((title, item))
            condition_decimals.append(marked)
    kind = "table" if meta.get("table_id") or data.get("chart_type") == "table" else "chart"
    source = _source(meta, kind)
    note = "\n".join(f"{k}={data[k]}" for k in ("source_file", "page", "figure_id", "table_id",
                                                  "panel_id", "series", "error_type") if _present(data.get(k)))
    return Observation(source=source, conditions=dimensions, metric=name, family=family,
                       unit=unit, value=value, error=error, n=count, note=note, error_unit=meta.get("error_unit"),
                       value_decimal=value_key in decimal_fields, error_decimal="error" in decimal_fields,
                       condition_decimals=tuple(condition_decimals), n_decimal=n_decimal)


def legacy_observations(records, tables, *, columns=None):
    from app.tables.paper_observations import table_observations

    for record in records:
        check_stop()
        observation = _record_observation(record, columns)
        if observation is not None:
            yield observation
    project = WorkbenchProject()
    for table in tables:
        check_stop()
        cells = table.get("table_cells", table.get("cells", []))
        if not cells or table.get("merged_into"):
            continue
        target = ExtractionTarget(
            kind="table", figure_no=_source(table, "table"),
            caption=table.get("caption") or "", page_no=table.get("page_no", table.get("page", 1)),
            table_cells=cells, table_header_rows=table.get("table_header_rows", table.get("header_rows", 1)),
            semantic_report=table.get("semantic_report"),
        )
        if table.get("table_id") or table.get("target_id"):
            target.target_id = str(table.get("table_id") or table["target_id"])
        project.targets.append(target)
        yield from table_observations(project, target)
