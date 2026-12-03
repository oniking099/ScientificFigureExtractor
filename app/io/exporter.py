"""导出器（Phase 13）：Excel / CSV / JSON（规格第三十四节字段全量）。"""

from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..core.exceptions import ExportError
from ..core.logger import get_logger
from ..models.schemas import DataRecord

logger = get_logger("io.exporter")

# 导出列顺序（第三十四节）
RECORD_COLUMNS = [
    "source_file", "page", "figure_id", "panel_id", "table_id", "chart_type",
    "series", "category", "x", "x_value", "x_unit", "y", "y_unit",
    "mean", "error", "error_type",
    "q1", "median", "q3", "lower", "upper", "outliers",
    "significance", "confidence", "source_bbox", "raw_value", "normalized_value",
]


def _single_error_record(record: DataRecord) -> dict:
    data = record.to_dict()
    upper, lower = data.pop("error_upper", None), data.pop("error_lower", None)
    if upper is not None or lower is not None:
        data["error"] = upper if lower is None else lower if upper is None else None
    return data


def _record_row(record: DataRecord, columns=None) -> dict:
    data = _single_error_record(record) if columns is None else (
        record if isinstance(record, dict) else record.to_dict())
    row = {}
    for column in RECORD_COLUMNS if columns is None else columns:
        value = data.get(column)
        if isinstance(value, (list, tuple)):
            value = json.dumps(value, ensure_ascii=False)
        elif isinstance(value, dict):
            value = json.dumps(value, ensure_ascii=False)
        row[column] = value
    return row


def export_json(records: list[DataRecord], tables: list[dict], path: Path,
                validation: Optional[dict] = None, *, columns=None) -> Path:
    payload = {
        "records": [_single_error_record(r) if columns is None else
                    {key: (r if isinstance(r, dict) else r.to_dict()).get(key) for key in columns}
                    for r in records],
        "tables": tables,
        "validation": validation or {},
        "record_count": len(records),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("JSON 导出: %s（%d 条记录）", path, len(records))
    return path


def export_csv(records: list[DataRecord], path: Path, *, columns=None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [_record_row(r, columns) for r in records]
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=RECORD_COLUMNS if columns is None else list(columns))
        if columns is None:
            writer.writeheader()
        elif columns:
            writer.writerow(columns)
        writer.writerows(rows)
    logger.info("CSV 导出: %s", path)
    return path


def export_xlsx(records: list[DataRecord], tables: list[dict], path: Path,
                validation: Optional[dict] = None, *, columns=None) -> Path:
    from openpyxl import Workbook
    from .legacy_paper import legacy_observations
    from .paper_sheet import write_observations
    from .paper_xlsx import save_paper_xlsx

    path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    try:
        write_observations(workbook, legacy_observations(records, tables, columns=columns))
        save_paper_xlsx(workbook, path)
    finally:
        workbook.close()
    logger.info("XLSX 导出: %s", path)
    return path


def export_all(records, tables, output_dir: Path, validation=None, base_name="results", *, columns=None) -> dict:
    """一键三格式导出；返回文件路径字典。"""
    try:
        return {
            "xlsx": str(export_xlsx(records, tables, output_dir / f"{base_name}.xlsx", validation, columns=columns)),
            "csv": str(export_csv(records, output_dir / f"{base_name}.csv", columns=columns)),
            "json": str(export_json(records, tables, output_dir / f"{base_name}.json", validation, columns=columns)),
        }
    except Exception as exc:
        raise ExportError(f"导出失败: {exc}") from exc


# ====================================================================== 工作台导出 v2（P12，第四十节）

# ---------------------------------------------------------------- E2 用户格式 Sheet1

def _schema_of(target):
    return getattr(target, "figure_schema", None)


def _rule_a1_semantic(target) -> str:
    """A1 语义段规则兜底：从 Y 轴 label/指标名拼（"Asat & gs"型）。"""
    from ..workbench.metric_units import split_metric_label
    from ..workbench.point_table import scoped_point_settings
    names = []
    for panel in target.panels:
        groups = [group for group in panel.axis_groups if group.role == "y"]
        for group in groups:
            settings = scoped_point_settings(panel, group.group_id)
            alias, _ = split_metric_label(settings.get("headers", {}).get("y_value", ""))
            has_binding = (len(groups) == 1 or group.group_id in panel.point_table.get("axis_y_headers", {})
                           or group.group_id == panel.point_table.get("header_unit_axis"))
            label = alias if alias and has_binding else group.label
            if label and label not in names:
                names.append(label)
    return " & ".join(names)


def collect_user_columns(project, *, unit_plan=None) -> dict:
    """【E2】收集 Sheet1 列结构：A1 / 表头 / 因子（一文献一文件，多目标合并
    同一组列——跨图合并规则：因子全挤进 treatment 多列、指标并排成对、
    x 列语义取其一、A1 跨图用 & 连接）。"""
    candidates = project.targets
    if any(t.kind == 'table' for t in candidates):
        from ..tables.blank_dimensions import compact_saved_table
        candidates = [compact_saved_table(t) if t.kind == 'table' else t for t in candidates]
    targets = [t for t in candidates
               if any(s.points for p in t.panels for s in p.series)
               or (t.kind == "table" and t.table_cells)]
    if not targets:
        return {}
    a1_parts = []
    for target in targets:
        schema = _schema_of(target)
        semantic = (schema.a1_semantic if schema else "") or _rule_a1_semantic(target)
        number = (target.figure_no or "").replace(" ", "").replace(".", "")
        part = f"{semantic} from {number}" if semantic and number else (semantic or number)
        if part:
            a1_parts.append(part)
    a1 = " & ".join(a1_parts) or "Extraction"

    # 因子列：LLM schema 的 experiment_factors；无则规则兜底——全部系列名
    # 归一列 treatment（78-xlsx 普查：系列多对应熏气/品种因子）
    factor_names: list[str] = []
    factor_levels: dict[str, set] = {}
    from ..workbench.figure_schema import point_table_factors
    for target in targets:
        schema = _schema_of(target)
        for factor in (f for p in target.panels for f in point_table_factors(schema, p)):
            if factor.get("name") and factor["name"] not in factor_names:
                factor_names.append(factor["name"])
                factor_levels[factor["name"]] = set()
            if factor.get("name"):
                factor_levels[factor["name"]].update(factor.get("levels", []))
    from ..workbench.metric_units import UNKNOWN_X_TITLE, split_metric_label, x_axis_heading
    exported_series = [(t,p,s) for t in targets if not t.merged_into
                       for p in t.panels for s in p.series
                       if s.series_id not in t.confirmed_excluded_series_ids
                       and any(not point.extra.get('table_draft') for point in s.points)]
    panel_axes = {}
    printed = []
    manual_axes = set()
    for t,p,_ in exported_series:
        key = (t.target_id,p.panel_id)
        if key in panel_axes or 'x_value' in p.point_table.get('deleted', ()):
            continue
        title = x_axis_heading(t,p)
        supplied = p.point_table.get('headers', {}).get('x_value')
        axis = p.group('x')
        source_unit = (axis.unit if axis else '') or split_metric_label(title)[1]
        if not source_unit and t.figure_schema:
            shared_unit = (t.figure_schema.x_var or {}).get('unit') or ''
            if shared_unit and title.endswith(f' ({shared_unit})'):
                source_unit = shared_unit
        identity = (supplied or title, source_unit)
        panel_axes[key] = identity
        if supplied:
            manual_axes.add(identity)
        else:
            printed.append(identity)
    first_x = next(iter(printed or panel_axes.values()), (UNKNOWN_X_TITLE,''))
    x_name = first_x[0]
    mixed_x = len(set(panel_axes.values())) > 1
    # 横轴类别已在 x 列逐点写出，同名实验因子不再另占一列。
    factor_names = [name for name in factor_names
                    if mixed_x or name.strip().casefold() != x_name.strip().casefold()]

    # 只有当前目标的明确因子映射能代表系列；旧 schema 或改名不能丢身份。
    series_factor = None
    if not factor_names or any(
            s.name not in _series_factor_cells(t, p, s, factor_names).values()
            for t, p, s in exported_series):
        series_factor = "treatment"
        occupied = {name.strip().casefold() for name in [*factor_names, *(v[0] for v in panel_axes.values())]}
        suffix = 1
        while series_factor.casefold() in occupied:
            series_factor = "treatment (series)" if suffix == 1 else f"treatment (series {suffix})"
            suffix += 1
        factor_names.append(series_factor)
        factor_levels[series_factor] = {s.name for _, _, s in exported_series}

    from ..workbench.metric_units import (series_metric, metric_key, export_unit,
                                         metric_header, table_metrics, point_export_unit)
    # 逐系列绑定原单位，再按指标与量纲归并。
    metrics: list[dict] = []
    by_key = {}
    # 【批2·项5】已合并进主表的续段目标不重复导出
    targets = [t for t in targets if not getattr(t, "merged_into", "")]
    from ..tables.numeric_export import numeric_table_view
    series_sources, table_sources, table_views = {}, {}, {}
    def add_metric(source, *, chart=False):
        key = metric_key(source)
        if key not in by_key:
            unit = unit_plan[key] if unit_plan and key in unit_plan else export_unit(source)
            by_key[key] = {"name": source["name"], "unit": unit, "key": key}
            metrics.append(by_key[key])
        flux_unit = point_export_unit(source) if chart else None
        if flux_unit:
            by_key[key]["point_flux"] = True
            by_key[key]["conversion_unit"] = flux_unit
            by_key[key]["unit"] = "umol.m-2.s-1"
        return key
    for target in targets:
        for panel in target.panels:
            for series in panel.series:
                if not series.points or series.series_id in target.confirmed_excluded_series_ids:
                    continue
                source = series_metric(target, panel, series)
                source["key"] = add_metric(source, chart=True)
                series_sources[(target.target_id, panel.panel_id, series.series_id)] = source
        if target.kind == "table" and target.table_cells:
            view = numeric_table_view(target)
            table_views[target.target_id] = view
            for col, source in table_metrics(view).items():
                source["key"] = add_metric(source)
                table_sources[(target.target_id, col)] = source
    if not metrics:
        # 兜底指标列（预览可改名）：schema/轴标签都没提供指标名时
        add_metric({"name": "value", "unit": ""})

    header = ["n(leaves)"] + list(factor_names) + [x_name]
    # 【M7】误差列名不冒充：点的 error_type 有明确 SD/SE 语义才用 -sd，
    # 缺失/Unknown/混合 → 中性 -error（判不出就不猜，用户可在预览改名）
    from ..semantics.error_type_parser import ERROR_RULES
    caption_types = {}
    for target in targets:
        # A mixed caption cannot assign a statistic to an individual point.
        caption = (target.caption or "").replace("þSEM", "+SEM")
        kinds = {kind for kind, pattern in ERROR_RULES if pattern.search(caption)}
        if "SEM" in kinds:
            kinds.discard("SE")
        if "95% CI" in kinds:
            kinds.discard("CI")
        if len(kinds) == 1:
            caption_types[target.target_id] = kinds.pop()
    for metric in metrics:
        error_names = {"SD": "sd", "STDEV": "sd", "STANDARD DEVIATION": "sd",
                       "SE": "se", "SEM": "se", "STANDARD ERROR": "se", "CI": "ci"}
        stated_types = {
            (str(pt.extra.get("error_type") or "").strip().upper()
             if str(pt.extra.get("error_type") or "").strip().upper() not in ("", "UNKNOWN")
             else caption_types.get(target.target_id, ""))
            for target in targets for panel in target.panels for series in panel.series
            if series_sources.get((target.target_id,panel.panel_id,series.series_id),{}).get("key") == metric["key"]
            for pt in series.points
            if pt.error is not None}
        metric["statistic"] = next(iter(stated_types)) if len(stated_types) == 1 else ""
        error_kinds = {error_names.get(kind, "error") for kind in stated_types}
        error_suffix = "-" + (next(iter(error_kinds)) if len(error_kinds) == 1 else "error")
        metric["column"] = len(header)
        metric["error_fields"] = ["error"]
        header += [metric_header(metric), metric_header(metric,error_suffix)]
    # 【M7 #6】横误差条件列：任一点带 X 方向误差值才追加（不给常规导出加空列）
    has_x_err = any(
        pt.extra.get("error_x_left") is not None or pt.extra.get("error_x_right") is not None
        for target in targets for panel in target.panels
        for s_ in panel.series for pt in s_.points)
    if has_x_err:
        header.append("x-error")
    columns = {"a1": a1, "header": header, "factor_names": factor_names,
            "factor_levels": {k: sorted(v) for k, v in factor_levels.items()},
            "metrics": metrics, "x_name": x_name, "series_factor": series_factor,
            "series_sources": series_sources, "table_sources": table_sources, "table_views": table_views}
    if mixed_x:
        columns.update(panel_axes=panel_axes, first_x=first_x, manual_axes=manual_axes)
    return _with_point_table_columns(project, columns)


def _with_point_table_columns(project, columns):
    """Project panel-local column edits onto the shared workbook without changing values."""
    from ..workbench.point_rows import column_settings
    if not columns.get('panel_axes') and not any(column_settings(p) for t in project.targets for p in t.panels):
        return columns
    from ..workbench.metric_units import metric_header, split_metric_label
    base = columns["header"]
    order = [("base", i) for i in range(len(base))]
    labels = dict(zip(order, base))
    maps, extras, field_maps, used = {}, {}, {}, set()
    unscaled_aliases = {}
    metric_by_key = {m["key"]: m for m in columns["metrics"]}
    factor_names = columns["factor_names"]
    x_index = len(factor_names) + 1
    mixed_axes = columns.get('panel_axes', {})

    def add_token(token, label, anchor, side="right"):
        if token not in labels:
            labels[token] = label
            at = order.index(anchor) if anchor in order else len(order)
            order.insert(at + (side == "right" and at < len(order)), token)
        return token

    for target in project.targets:
        if getattr(target, "merged_into", ""):
            continue
        if target.kind == "table" and target.table_cells:
            used.update(("base", i) for i in range(len(base)))
        for panel in target.panels:
            settings = getattr(panel, "point_table", {})
            deleted = set(settings.get("deleted", []))
            panel_tokens = {}
            axis = mixed_axes.get((target.target_id,panel.panel_id))
            for series in panel.series:
                key = (target.target_id, panel.panel_id, series.series_id)
                source = columns["series_sources"].get(key)
                if source is None or not any(not point.extra.get('table_draft') for point in series.points):
                    continue
                metric = metric_by_key[source["key"]]
                mcol = metric["column"]
                schema = _schema_of(target)
                from ..workbench.figure_schema import point_table_factors
                declared = {f.get("name") for f in point_table_factors(schema, panel)}
                fields = {f"factor:{name}": 1+i for i, name in enumerate(factor_names) if name in declared}
                fields.update(x_value=x_index, y_value=mcol, error=mcol+1)
                if columns["series_factor"] is not None:
                    fields["series"] = 1+factor_names.index(columns["series_factor"])
                mapping = {i: ("base", i) for i in range(len(base))}
                extra = []
                anchors = {field: mapping[i] for field, i in fields.items()}
                if "series" not in anchors:
                    represented = _series_factor_cells(target, panel, series, factor_names)
                    factor = next((i for i, value in represented.items() if value == series.name), None)
                    if factor is not None:
                        anchors["series"] = mapping[1+factor]
                        fields["series"] = 1+factor
                # 单元格清空可让原本同值的“系列”和“处理条件”变得不同；
                # 分开导出，不能让一个字段的人工空白抹掉另一个字段。
                separate_series = "series" in fields and any(
                    field != "series" and index == fields["series"] and field not in deleted
                    and (field in settings.get("cleared_fields", [])
                         or "series" in settings.get("cleared_fields", [])
                         or field in settings.get("edited_factors", [])
                         or any("series" in p.extra.get("table_values", {}) for p in series.points))
                    for field, index in fields.items())
                if separate_series:
                    fields.pop("series")
                    anchors.pop("series", None)
                # Explicit orders belong to this panel. Separate tokens let another
                # panel retain a different order in the same wide-format workbook.
                if settings.get("order"):
                    for field, index in fields.items():
                        token = ("ordered", panel.panel_id, index)
                        label = axis[0] if field == 'x_value' and axis else base[index]
                        add_token(token, label, ("base", index))
                        mapping[index] = anchors[field] = token
                from ..workbench.point_table import effective_headers, scoped_point_settings, treatment_header
                field_headers = effective_headers(scoped_point_settings(panel, series.axis_group_id), base[mcol])
                if axis and not settings.get('order') and 'x_value' not in deleted:
                    if axis == columns['first_x']:
                        field_headers.pop('x_value',None)
                    elif axis in columns['manual_axes']:
                        field_headers['x_value'] = axis[0]
                    else:
                        token = ('axis_x', *axis)
                        anchor = next((v for v in reversed(order) if v[0]=='axis_x'), ('base',x_index))
                        add_token(token,axis[0],anchor)
                        mapping[x_index] = anchors['x_value'] = token
                if "series" in field_headers and "series" not in settings.get("manual_headers", ()):
                    field_headers["series"] = treatment_header(field_headers["series"])
                if separate_series:
                    field_headers.setdefault("series", "treatment")
                if "series" in fields and "series" not in deleted and any(
                        f.startswith("factor:") and f in deleted and i == fields["series"]
                        for f, i in fields.items()):
                    field_headers.setdefault("series", "treatment")
                for field, name in field_headers.items():
                    if field.startswith("custom:") or field in deleted:
                        continue
                    if field in fields:
                        index = fields[field]
                        # One displayed Y may span several bound axes. Share a renamed
                        # column only when the output units agree; every row keeps its source.
                        unit = metric["unit"] if field in ("y_value", "error") else ""
                        identity = source["key"] if field in ("y_value", "error") else index
                        if field == 'x_value' and axis:
                            unit = axis[1]
                        token = ("alias", field, name, unit, identity,
                                 panel.panel_id if settings.get("order") else "")
                        label = name
                        if field in ("y_value", "error"):
                            label, _ = split_metric_label(name)
                            label = metric_header({"name": label.removesuffix(" (单位待确认)"), "unit": unit})
                            if not unit:
                                unscaled_aliases[token] = name
                        add_token(token, label, ("base", index))
                        mapping[index] = anchors[field] = token
                    elif field == "series":
                        token = ("raw", "series", name, panel.panel_id if settings.get("order") else "")
                        add_token(token, name, ("base", x_index), "left")
                        anchors[field] = token
                        extra.append((token, "series"))
                for custom in settings.get("custom_columns", []):
                    field = custom["id"]
                    if field in deleted:
                        continue
                    token = ("custom", panel.panel_id, field)
                    name = settings.get("headers", {}).get(field, custom["name"])
                    add_token(token, name, anchors.get(custom.get("anchor")), custom.get("side", "right"))
                    anchors[field] = token
                    extra.append((token, field))
                relevant = {0, x_index, *fields.values(), *range(mcol, mcol+1+len(metric["error_fields"]))}
                if base[-1] == "x-error":
                    relevant.add(len(base)-1)
                removed = {fields[field] for field in deleted if field in fields
                           and not any(other not in deleted and index == fields[field]
                                       for other, index in fields.items())}
                if "error" in deleted:
                    removed.update(range(mcol+1, mcol+1+len(metric["error_fields"])))
                    if base[-1] == "x-error":
                        removed.add(len(base)-1)
                for index in removed:
                    mapping.pop(index, None)
                relevant -= removed
                for field, token in anchors.items():
                    if field in deleted:
                        continue
                    tokens = panel_tokens.setdefault(field, [])
                    if token not in tokens:
                        tokens.append(token)
                    if field == "error":
                        for index in range(mcol+2, mcol+1+len(metric["error_fields"])):
                            if mapping[index] not in tokens:
                                tokens.append(mapping[index])
                used.update(mapping[i] for i in relevant)
                used.update(token for token, _ in extra)
                maps[key], extras[key] = mapping, extra
                field_maps[key] = {field: mapping[i] for field, i in fields.items() if i in mapping}
            if settings.get("order"):
                desired = []
                for field in [*settings["order"], *panel_tokens]:
                    for token in panel_tokens.get(field, []):
                        if token not in desired:
                            desired.append(token)
                if desired:
                    at = min(order.index(token) for token in desired)
                    order = [token for token in order if token not in desired]
                    order[at:at] = desired
    order = [token for token in order if token in used]
    positions = {token: i for i, token in enumerate(order)}
    header = [labels[token] for token in order]
    # Roles and per-panel tokens already keep values apart. A literal column
    # title may match another title and must survive the projection verbatim.
    literal_titles = {labels[t] for t in order if t[0] in ("custom", "raw")
                      or (t[0] == "alias" and t[1] not in ("y_value", "error"))}
    for i, token in enumerate(order):
        if (labels[token] not in literal_titles and header.count(labels[token]) > 1
                and token[0] in ("alias", "ordered")):
            header[i] = f"{labels[token]} ({i+1})"
    columns["base_header"] = base
    columns["header"] = header
    columns["point_table_projection"] = {
        "positions": positions, "maps": maps, "extras": extras, "order": order,
        "field_maps": field_maps,
        "unscaled_aliases": {positions[t]: name for t, name in unscaled_aliases.items() if t in positions}}
    return columns


def _project_point_table_row(row, key, series, point, columns):
    projection = columns.get("point_table_projection")
    if projection is None:
        return row
    positions = projection["positions"]
    result = [""] * len(columns["header"])
    for index, token in projection["maps"].get(key, {}).items():
        if token in positions:
            result[positions[token]] = row[index]
    for token, field in projection["extras"].get(key, []):
        result[positions[token]] = point.extra.get("table_values", {}).get(
            field, series.name if field == "series" else "")
    for field, value in point.extra.get("table_values", {}).items():
        token = projection["field_maps"].get(key, {}).get(field)
        if token in positions:
            result[positions[token]] = value
    return result


def _point_table_layout_key(project):
    """Bind positional export-preview edits to the panel layouts they reviewed."""
    import hashlib
    import json
    from ..workbench.point_rows import column_settings
    layouts = [(t.target_id, p.panel_id, layout) for t in project.targets for p in t.panels
               if (layout := column_settings(p))]
    return hashlib.sha256(json.dumps(layouts, sort_keys=True, ensure_ascii=False).encode("utf8")).hexdigest()


def _series_metric_key(panel, series, metrics) -> str:
    """系列→指标列名：挂轴 Y 组的 label 优先，退而求其次第 1 个指标。"""
    for group in panel.axis_groups:
        if group.group_id == series.axis_group_id and group.role == "y" and group.label:
            return group.label
    for metric in metrics:
        return metric.get("name", "Y")
    return "Y"


def _series_factor_cells(target, panel, series, factor_names) -> dict:
    """只采用本目标的唯一系列匹配或明确、无冲突的子图映射。"""
    schema = _schema_of(target)
    from ..workbench.figure_schema import point_table_factors
    factors = point_table_factors(schema, panel)
    cells: dict[int, str] = {}
    series_matches = []
    for index, name in enumerate(factor_names):
        definitions = [f for f in factors if f.get("name") == name]
        if len(definitions) != 1:
            continue
        factor = definitions[0]
        from ..workbench.figure_schema import bound_factor_value
        bound, value = bound_factor_value(factor, panel.panel_id, series.series_id)
        if bound:
            if value:
                cells[index] = value
            continue
        levels = factor.get("levels", [])
        if "panel_map" in factor:
            mapping = factor["panel_map"]
            if not isinstance(mapping, dict):
                continue
            value = mapping.get(panel.label)
            if (isinstance(value, str) and value and value in levels
                    and sum(p.label == panel.label for p in target.panels) == 1
                    and (not panel.title or panel.title == value)):
                cells[index] = value
        elif factor.get("value_source") != "panel_title" and series.name in levels:
            series_matches.append(index)
    # 一个系列名命中多个因子时，不能据此猜出它属于哪一个。
    if len(series_matches) == 1:
        cells[series_matches[0]] = series.name
    return cells


def _point_x_for_export(panel, point):
    from ..workbench.category_axis import displayed_x
    value = displayed_x(panel.group("x"), point)
    return "" if value is None else value


def _write_table_blocks(sheet, columns, *, separate_blocks):
    """Tables have local header/value pairs starting at column A, including intentional blanks."""
    from openpyxl.styles import Alignment, Font
    from ..tables.numeric_export import (numeric_workbook_value, pending_cell, table_display_value,
                                        table_spans, visible_table_value)
    from ..workbench.metric_units import convert_value, point_export_unit, table_metric_title

    metrics = {m['key']: m for m in columns['metrics']}
    row = 1
    font = Font(name="宋体", size=11)
    alignment = Alignment(vertical="center")
    if columns['table_views']:
        sheet.sheet_format.defaultColWidth = 9
    for table in sorted(columns['table_views'].values(),
                        key=lambda t: (t.page_no, t.bbox_pt[0], t.bbox_pt[1])):
        skip = 0
        if not separate_blocks:
            heads = [c for c in table.table_cells if c['row'] < table.table_header_rows]
            titles = (table_display_value(c) for c in heads)
            if not any(pending_cell(c) for c in heads) and not any(v is not None and str(v).strip() for v in titles):
                skip = table.table_header_rows
        height = max(c['row'] + c.get('rowspan', 1) for c in table.table_cells) - skip
        for worksheet_row in range(row, row+height):
            sheet.row_dimensions[worksheet_row].height = 13.5
        for entry in table.table_cells:
            r, c = entry['row'], entry['col']
            if r < skip:
                continue
            value = visible_table_value(entry)
            source = columns['table_sources'].get((table.target_id, c))
            if source and value is not None:
                metric = metrics[source['key']]
                flux_unit = point_export_unit(source)
                destination = flux_unit or metric.get('conversion_unit', metric['unit'])
                if r < table.table_header_rows:
                    if not source['error_kind']:
                        value = table_metric_title(source['name'], destination)
                elif (entry.get('row_role') != 'statistic' and not pending_cell(entry)
                      and not (isinstance(value, str) and entry.get('manual_edit'))):
                    value = numeric_workbook_value(table, entry)
                    if value is not None:
                        value = convert_value(value, source['unit'], destination, error=bool(source['error_kind']))
            cell = sheet.cell(row=row+r-skip, column=c+1)
            cell.font = font
            if value is None:
                continue
            cell.value = value
            if isinstance(value, str):
                cell.data_type = 's'
            cell.alignment = alignment
        for r, c, h, w in table_spans(table.table_cells):
            if r >= skip:
                sheet.merge_cells(start_row=row+r-skip, start_column=c+1, end_row=row+r-skip+h-1, end_column=c+w)
                sheet.cell(row+r-skip, c+1).alignment = Alignment(horizontal="center", vertical="center")
        row += height + int(separate_blocks)
    return row


def _chart_columns(project, columns):
    """Exclude raw table fields from chart headers while retaining the paper's unit choices."""
    from copy import copy
    if not columns.get("table_views"):
        return project, columns
    charts = copy(project)
    charts.targets = [t for t in project.targets if t.kind != 'table']
    units = {m['key']: m['unit'] for m in columns['metrics']}
    return charts, collect_user_columns(charts, unit_plan=units)


def _destinations(columns, index):
    """Physical positions of a shared field after panel-local column edits."""
    projection = columns.get("point_table_projection")
    if projection is None:
        return {index}
    positions = projection["positions"]
    return {positions[mapping[index]] for mapping in projection["maps"].values()
            if index in mapping and mapping[index] in positions}


def _paper_chart_layout(project, columns):
    """Keep each result and its error together; retain explicitly ordered columns."""
    order = list(range(len(columns["header"])))
    header = list(columns["header"])
    endpoints = set()
    metrics = columns["metrics"]
    ids = {m["key"][0] for m in metrics}
    photo_pair = ids <= {"asat", "gs", "gsw"} and "asat" in ids and len(ids) > 1
    a1 = columns["a1"]
    manual_title = any((t.figure_schema and (t.figure_schema.sources.get("a1_semantic") == "manual" or
                       any(r.get("field") == "a1_semantic" for r in
                           t.figure_schema.sources.get("semantic_capture", {}).values())))
                       for t in project.targets)
    if photo_pair and not manual_title:
        numbers = list(dict.fromkeys(re.sub(r"[.\s]", "", t.figure_no) for t in project.targets
                                    if t.figure_no and any(s.points for p in t.panels for s in p.series)))
        if numbers and all(re.fullmatch(r"Fig\d+[a-z]?", n, re.I) for n in numbers):
            a1 = "A & Gs from " + "&".join([numbers[0], *(n[3:] for n in numbers[1:])])
    from ..workbench.metric_units import metric_header
    projection = columns.get("point_table_projection")
    aliases = {pos for token,pos in projection["positions"].items()
               if token[0]=="alias"} if projection else set()
    alias_titles = {pos: token[2] for token, pos in projection["positions"].items()
                    if token[0] == "alias"} if projection else {}
    if projection:
        for position, title in projection["unscaled_aliases"].items():
            suffix = re.search(r"\s+\(\d+\)$", header[position])
            header[position] = title + (suffix.group() if suffix else "")
    for metric in metrics:
        source_label = metric["name"]
        if metric.get("point_flux"):
            from ..workbench.metric_units import split_metric_label
            for offset in (0, 1):
                for position in _destinations(columns, metric["column"] + offset):
                    text = alias_titles.get(position, source_label + ("-error" if offset else ""))
                    name, old_unit = split_metric_label(text)
                    suffix = re.search(r"\s+\(\d+\)$", header[position])
                    label = name if offset and not old_unit else f"{name}({metric['unit']})"
                    header[position] = label + (suffix.group() if suffix else "")
            continue
        if photo_pair and len(ids)==2 and metric["key"][0]=="gsw":
            source_label = "gs"
        if metric["unit"]:
            for position in _destinations(columns, metric["column"])-aliases:
                if header[position] == metric_header(metric):
                    header[position] = source_label + "\n" + metric["unit"]
        symbol = "A" if metric["key"][0]=="asat" else source_label
        for position in _destinations(columns, metric["column"]+1)-aliases:
            match = re.fullmatch(re.escape(metric["name"])+r"-(sd|se|ci|error) \(.+\)", header[position])
            if match:
                header[position] = f"{symbol}-{match[1]}"
        for offset, field in enumerate(metric["error_fields"], 1):
            if field in ("error_lower", "error_upper"):
                endpoints.update(_destinations(columns, metric["column"] + offset))
    return a1, header, [i for i in order if i not in endpoints]


@dataclass
class _ChartRow:
    cells: list
    continued: list
    group: tuple
    match: tuple | None
    metric: tuple
    treatment_columns: tuple
    observations: dict
    ordered: bool = False


def _paired_chart_rows(records):
    """Pivot only unique treatment/X observations. Repeated readings remain separate."""
    buckets = defaultdict(list)
    for record in records:
        if record.match is not None:
            buckets[record.match].append(record)
    pairs = {key: bucket for key, bucket in buckets.items()
             if len(bucket) > 1 and len({r.metric for r in bucket}) == len(bucket)}
    ordered = any(r.ordered for r in records)
    if ordered and pairs:
        # A wide row takes the position of its first constituent. If that
        # would reverse a panel's explicit sequence, keep its observations separate.
        positions = {id(r): i for i, r in enumerate(records)}
        last = {}
        for r in records:
            if not r.ordered:
                continue
            owner = r.group[:2]
            position = positions[id(pairs[r.match][0])] if r.match in pairs else positions[id(r)]
            if position <= last.get(owner, -1):
                pairs = {k: v for k, v in pairs.items() if not any(member.ordered for member in v)}
                break
            last[owner] = position
    groups = {}
    for record in records:
        pair = pairs.get(record.match)
        if pair is None:
            groups[id(record)] = [record]
            continue
        if record is not pair[0]:
            continue
        # The match includes every non-measurement field at its projected position.
        for other in pair[1:]:
            record.observations.update(other.observations)
            for index, value in enumerate(other.cells):
                if value not in (None, ""):
                    record.cells[index] = value
        record.continued = record.cells.copy()
        for index in record.treatment_columns:
            record.continued[index] = ""
        record.group = ("paired", *record.match[:-1])
        groups.setdefault(id(record) if ordered else record.group, []).append(record)
    return (row for group in groups.values() for row in group)


def _chart_rows(project, columns, paper_layout, *, trace=False):
    from ..workbench.metric_units import convert_value
    base_header = columns.get("base_header", columns["header"])
    projection = columns.get("point_table_projection")
    factor_names = columns["factor_names"]
    series_factor = columns["series_factor"]
    metrics = columns["metrics"]
    metrics_by_key = {m["key"]: m for m in metrics}
    records = []
    measure_columns = set().union(*(_destinations(columns, i) for m in metrics
        for i in range(m["column"], m["column"]+1+len(m["error_fields"]))))
    for target in project.targets:
        if getattr(target, "merged_into", ""):
            continue
        schema = _schema_of(target)
        replication = schema.replication if schema else ""
        if paper_layout and replication and schema.sources.get("replication") in ("caption", "llm"):
            count = re.escape(str(replication).strip())
            leaf = r"(?:leaves|leaf samples?|leaf replicates?|片叶片|片叶|叶片)"
            stated = (rf"\bn\s*=\s*{count}\s*(?:individual\s+|independent\s+)?{leaf}(?!\w)"
                      rf"|{leaf}\s*[(（,:：]?\s*n\s*=\s*{count}(?![\d.])")
            if not re.search(stated, target.caption or "", re.I):
                replication = ""
        elif replication and schema.sources.get("replication") == "caption" and re.search(
                r"\bn\s*=\s*"+re.escape(str(replication))+
                r"\s+(?:plots?|trees?|plants?|pots?|chambers?|replicates?)\b", target.caption or "", re.I):
            replication = ""
        for panel in target.panels:
            from ..workbench.point_rows import table_rows
            included = [s for s in panel.series if s.points and s.series_id not in target.confirmed_excluded_series_ids]
            series_cells = {s.series_id: _series_factor_cells(target, panel, s, factor_names) for s in included}
            included_ids = {s.series_id for s in included}
            rows = [(s,p) for s,p in table_rows(panel)
                    if s.series_id in included_ids and not p.extra.get('table_draft')]
            for series, point in rows:
                group_cells = series_cells[series.series_id]
                from ..workbench.figure_schema import scoped_metadata_value
                local_n = scoped_metadata_value(target, panel.panel_id, series.series_id, "replication", replication)
                if series_factor is not None and series.name not in group_cells.values():
                    group_cells[factor_names.index(series_factor)] = series.name
                source = columns["series_sources"][(target.target_id,panel.panel_id,series.series_id)]
                metric = metrics_by_key[source["key"]]
                metric_col = metric["column"]
                group_key = (target.target_id, panel.panel_id, series.series_id)
                from ..workbench.recalc import point_for_export
                point = point_for_export(panel, series, point)
                row = [""] * len(base_header)
                row[0] = local_n
                for offset, value in group_cells.items():
                    row[1 + offset] = value
                # XLSX 保留数值精度；字符串原样作为文本，不经过六位有效数格式化。
                row[len(factor_names) + 1] = _point_x_for_export(panel, point)
                destination = metric.get("conversion_unit", metric["unit"])
                row[metric_col] = convert_value(point.y_value, source["unit"], destination)
                for offset, field in enumerate(metric["error_fields"], 1):
                    row[metric_col + offset] = convert_value(getattr(point, field), source["unit"], destination, error=True)
                if len(base_header) > metric_col + 2 and base_header[-1] == "x-error":
                    xl = point.extra.get("error_x_left")
                    xr = point.extra.get("error_x_right")
                    if xl is not None and xr is not None:
                        row[-1] = (f"{xl:g}~{xr:g}"
                                               if abs(xr - xl) > 1e-9 else f"{xl:g}")
                    elif xl is not None or xr is not None:
                        row[-1] = f"{(xl if xl is not None else xr):g}"
                x_index = len(factor_names) + 1
                continuation = [""]*x_index + row[x_index:]
                if paper_layout:
                    continuation[0] = row[0]
                continued = _project_point_table_row(continuation, group_key, series, point, columns)
                cells = _project_point_table_row(row, group_key, series, point, columns)
                match = None
                treatment_columns = ()
                if paper_layout and len(metrics) > 1:
                    table_values = point.extra.get("table_values", {})
                    series_name = table_values.get("series", series.name)
                    x_value = table_values.get("x_value", row[x_index])
                    x_group = panel.group("x")
                    x_kind = ((x_group.label, x_group.unit, tuple(sorted({t.kind or "" for t in x_group.ticks})))
                              if x_group else ())
                    fields = projection["field_maps"].get(group_key, {}) if projection else {}
                    xi = projection["positions"].get(fields.get("x_value")) if projection else x_index
                    local_x = columns.get('panel_axes', {}).get(group_key[:2], (columns['x_name'],''))[0]
                    yi = projection["positions"].get(fields.get("y_value")) if projection else metric_col
                    if projection:
                        mapping = projection["maps"][group_key]
                        tokens = [mapping.get(i) for i in range(1,x_index)] + [fields.get("series")]
                        tokens.extend(t for t, f in projection["extras"][group_key] if f == "series")
                        treatment_columns = tuple(projection["positions"][t] for t in tokens
                                                  if t in projection["positions"])
                    else:
                        treatment_columns = tuple(range(1,x_index))
                    if (xi is not None and yi is not None and cells[yi] not in (None, "") and
                            x_value not in (None, "") and series_name and
                            not re.fullmatch(r"(?:series|系列)\s*\d+", str(series_name), re.I) and
                            (local_x not in ("x", "横轴名称待确认") or (x_group and x_group.label))):
                        identity = tuple(cells[i] for i in range(len(cells)) if i not in measure_columns and i != xi)
                        # Different figures can share an observation only with named
                        # axes and matching, fully bound experimental dimensions.
                        scope = target.target_id
                        if (schema and schema.x_var.get("name") and series_factor is None and
                                len(group_cells) == len(factor_names)):
                            scope = ("paper", schema.x_var["name"], schema.x_var.get("unit", ""))
                        match = (scope, x_kind, xi, series_name, identity, x_value)
                observations = {}
                if trace:
                    fields = projection["field_maps"].get(group_key, {}) if projection else {}
                    trace_col = (next((projection["positions"][fields[field]]
                                       for field in ("y_value", "error", "x_value") if field in fields), None)
                                 if projection else metric_col)
                    if trace_col is not None:
                        edits = point.extra.get("table_values", {})
                        series_name = edits.get("series", series.name)
                        x = edits.get("x_value", row[x_index])
                        observations[trace_col] = (point.point_id,
                            f"系列={series_name}\nX={x if x is not None else ''}\n"
                            f"{target.figure_no} · 第 {target.page_no} 页 · 子图 {panel.label}\n"
                            f"target_id={target.target_id}\npanel_id={panel.panel_id}\n"
                            f"series_id={series.series_id}\npoint_id={point.point_id}")
                records.append(_ChartRow(cells, continued, group_key, match, metric["key"], treatment_columns,
                                         observations, 'row_order' in panel.point_table))
    return records


def _observed_columns(project, columns, records):
    """Keep the common leaf-count cell, actual observations and explicit table fields."""
    used = _destinations(columns, 0)
    used.update(i for record in records for i, value in enumerate(record.cells)
                if value is not None and (not isinstance(value, str) or value.strip()))
    used.update(i for record in records for i in record.observations)
    projection = columns.get("point_table_projection")
    if projection:
        positions = projection["positions"]
        used.update(i for token, i in positions.items() if token[0] in ("custom", "alias", "raw"))
        for target in project.targets:
            for panel in target.panels:
                chosen = set(panel.point_table.get("cleared_fields", [])) | set(panel.point_table.get("order", []))
                if chosen:
                    for series in panel.series:
                        fields = projection["field_maps"].get((target.target_id, panel.panel_id, series.series_id), {})
                        used.update(positions[fields[f]] for f in chosen if fields.get(f) in positions)
    return used


def _reviewed_headers(project, columns, order, used, overrides):
    reviewed = (overrides or {}).get("header")
    if not reviewed:
        return {}
    layout = overrides.get("header_layout")
    key = _point_table_layout_key(project)
    current = _preview_layout_id(key,columns)
    projection = columns.get("point_table_projection")
    legacy_mixed = bool(columns.get('panel_axes') and layout != current)
    compatible = (key, "paper2:"+key, "paper3:"+key,current)
    if projection is not None and layout not in compatible:
        from ..workbench.point_rows import column_settings
        if (not legacy_mixed or layout or
                any(column_settings(p) for t in project.targets for p in t.panels)):
            return {}
    positions = list(range(len(columns["header"])))
    if legacy_mixed:
        # Old previews used one automatic X slot. Newly split columns have no
        # positional alias in those previews. Retain offsets of the other fields.
        new_positions = {position for token,position in projection['positions'].items() if token[0]=='axis_x'}
        positions = [i for i in positions if i not in new_positions]
        order = [i for i in order if i not in new_positions]
    if layout in ("paper3:"+key,current):
        positions = order if len(reviewed) == len(order) else [i for i in order if i in used]
    elif layout == "paper2:"+key and not any(p.point_table.get("order") or p.point_table.get("custom_columns")
                                              for t in project.targets for p in t.panels):
        positions = order + sorted(set(positions).difference(order))
    if layout in (key, "paper2:"+key) and len(reviewed) > len(positions):
        from ..workbench.metric_units import metric_header
        # Match full generated pairs, including the metric and unit. A custom field
        # called "upper" or an unrelated pair must keep its original position.
        legacy_pairs = {(metric_header(m, suffix+"-lower"), metric_header(m, suffix+"-upper"))
                        for m in columns["metrics"] for suffix in ("-error", "-sd", "-se", "-ci")}
        obsolete = set()
        for i, pair in enumerate(zip(reviewed, reviewed[1:])):
            if pair in legacy_pairs:
                obsolete.update((i, i+1))
        if len(reviewed) - len(obsolete) == len(positions):
            reviewed = [value for i, value in enumerate(reviewed) if i not in obsolete]
    return dict(zip(positions, reviewed)) if len(reviewed) == len(positions) else {}


def _preview_layout_id(key, columns):
    axes = columns.get('panel_axes')
    if not axes:
        return "paper3:"+key
    import hashlib
    import json
    identities = [(t,p,*identity) for (t,p),identity in axes.items()]
    digest = hashlib.sha256(json.dumps(identities,ensure_ascii=False).encode('utf8')).hexdigest()
    return "paper4:"+key+":"+digest


def build_user_sheet(workbook, project, overrides: Optional[dict] = None,
                     column_offset: int = 0, *, paper_layout: bool = False) -> object:
    """Build the same finished paper sheet for project save, preview and public callers."""
    from .paper_sheet import write_paper_sheet

    return write_paper_sheet(workbook, project)


def export_paper_workbook(project, path: Path, user_overrides: Optional[dict] = None,
                          *, chart_evidence=None) -> Path:
    """Save the paper's measurements with the same fields shown by the preview."""
    from openpyxl import Workbook
    from .paper_xlsx import save_paper_xlsx

    path = Path(path).with_suffix(".xlsx")
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    try:
        build_user_sheet(workbook, project, user_overrides)
        save_paper_xlsx(workbook, path)
    finally:
        workbook.close()
    return path


def preview_user_sheet(project, *, chart_evidence=None) -> dict:
    """Read the exact summary cells written on project save, alongside the editable source grids."""
    from openpyxl import Workbook
    from .visible_workbook import visible_blocks

    workbook = Workbook()
    try:
        sheet = build_user_sheet(workbook, project)
        header = [cell.value for cell in sheet[4][2:]]
        rows = [list(row) for row in sheet.iter_rows(min_row=5, min_col=3, values_only=True)]
        a1 = sheet["A1"].value
    finally:
        workbook.close()
    blocks = list(visible_blocks(project))
    return {"a1": a1, "header": header, "rows": rows, "sources": {},
            "full_header": list(header), "visible_positions": list(range(len(header))),
            "header_layout": [list(b.fields) for b in blocks], "blocks": blocks}


def export_workbench(project, engine, output_dir: Path, base_name: str = "workbench",
                     user_overrides: Optional[dict] = None) -> dict:
    """Export the paper workbook, crop/overlay images and the reopenable project JSON."""
    output_dir.mkdir(parents=True, exist_ok=True)
    xlsx_path = export_paper_workbook(project, output_dir / f"{base_name}.xlsx", user_overrides)

    # ---- 图像文件：高分辨率 crop + overlay + 原始页
    outputs = {"xlsx": str(xlsx_path)}
    images_dir = output_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    import cv2

    for target in project.targets:
        image = engine.get_analysis_image(target)
        if image is not None:
            crop_path = images_dir / f"{target.target_id}_crop.png"
            cv2.imwrite(str(crop_path), image)
            overlay = image.copy()
            for panel in target.panels:
                for series in panel.series:
                    for point in series.points:
                        cv2.circle(overlay, (int(point.pixel_x), int(point.pixel_y)),
                                   5, (0, 0, 255), 2)
            overlay_path = images_dir / f"{target.target_id}_overlay.png"
            cv2.imwrite(str(overlay_path), overlay)
            outputs[f"crop:{target.target_id}"] = str(crop_path)
            outputs[f"overlay:{target.target_id}"] = str(overlay_path)

    # ---- 工程 JSON（可重新打开继续校核）
    project_path = output_dir / f"{base_name}.sfeproj.json"
    project_path.write_text(
        json.dumps(project.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    outputs["project"] = str(project_path)
    logger.info("工作台导出完成: %s", xlsx_path)
    return outputs
