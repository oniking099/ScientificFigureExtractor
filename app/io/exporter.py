"""导出器（Phase 13）：Excel / CSV / JSON（规格第三十四节字段全量）。"""

from __future__ import annotations

import csv
import json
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
    "mean", "error", "error_upper", "error_lower", "error_type",
    "q1", "median", "q3", "lower", "upper", "outliers",
    "significance", "confidence", "source_bbox", "raw_value", "normalized_value",
]


def _record_row(record: DataRecord) -> dict:
    data = record.to_dict()
    row = {}
    for column in RECORD_COLUMNS:
        value = data.get(column)
        if isinstance(value, (list, tuple)):
            value = json.dumps(value, ensure_ascii=False)
        elif isinstance(value, dict):
            value = json.dumps(value, ensure_ascii=False)
        row[column] = value
    return row


def export_json(records: list[DataRecord], tables: list[dict], path: Path,
                validation: Optional[dict] = None) -> Path:
    payload = {
        "records": [r.to_dict() for r in records],
        "tables": tables,
        "validation": validation or {},
        "record_count": len(records),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("JSON 导出: %s（%d 条记录）", path, len(records))
    return path


def export_csv(records: list[DataRecord], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [_record_row(r) for r in records]
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=RECORD_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    logger.info("CSV 导出: %s", path)
    return path


def export_xlsx(records: list[DataRecord], tables: list[dict], path: Path,
                validation: Optional[dict] = None) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()

    # Sheet 1：数据记录
    sheet = workbook.active
    sheet.title = "数据"
    header_fill = PatternFill("solid", fgColor="DDEBF7")
    for column_index, column in enumerate(RECORD_COLUMNS, 1):
        cell = sheet.cell(row=1, column=column_index, value=column)
        cell.font = Font(bold=True)
        cell.fill = header_fill
    for row_index, record in enumerate(records, 2):
        row = _record_row(record)
        for column_index, column in enumerate(RECORD_COLUMNS, 1):
            value = row[column]
            if isinstance(value, str) and len(value) > 200:
                value = value[:200]
            sheet.cell(row=row_index, column=column_index, value=value)
        # 低置信度高亮（进入人工审核的行）
        if record.confidence < 0.6:
            sheet.cell(row=row_index, column=RECORD_COLUMNS.index("confidence") + 1).fill = \
                PatternFill("solid", fgColor="FCE4D6")
    for column_index, column in enumerate(RECORD_COLUMNS, 1):
        sheet.column_dimensions[get_column_letter(column_index)].width = \
            min(max(10, len(column) + 2), 24)

    # Sheet 2+：每张表
    for table_index, table in enumerate(tables, 1):
        table_sheet = workbook.create_sheet(f"表{table_index}")
        cells = table.get("cells", [])
        if not cells:
            continue
        max_col = max(c["col"] for c in cells) + 1
        lookup = {(c["row"], c["col"]): c["text"] for c in cells}
        header_rows = table.get("header_rows", 1)
        for row in range(max(c["row"] for c in cells) + 1):
            for col in range(max_col):
                value = lookup.get((row, col), "")
                cell = table_sheet.cell(row=row + 1, column=col + 1, value=value)
                if row < header_rows:
                    cell.font = Font(bold=True)

    # 校验 sheet
    if validation and validation.get("issues"):
        v_sheet = workbook.create_sheet("校验")
        v_sheet.cell(row=1, column=1, value="level").font = Font(bold=True)
        v_sheet.cell(row=1, column=2, value="code").font = Font(bold=True)
        v_sheet.cell(row=1, column=3, value="message").font = Font(bold=True)
        for row_index, issue in enumerate(validation["issues"], 2):
            v_sheet.cell(row=row_index, column=1, value=issue["level"])
            v_sheet.cell(row=row_index, column=2, value=issue["code"])
            v_sheet.cell(row=row_index, column=3, value=issue["message"])

    workbook.save(path)
    logger.info("XLSX 导出: %s", path)
    return path


def export_all(records, tables, output_dir: Path, validation=None, base_name="results") -> dict:
    """一键三格式导出；返回文件路径字典。"""
    try:
        return {
            "xlsx": str(export_xlsx(records, tables, output_dir / f"{base_name}.xlsx", validation)),
            "csv": str(export_csv(records, output_dir / f"{base_name}.csv")),
            "json": str(export_json(records, tables, output_dir / f"{base_name}.json", validation)),
        }
    except Exception as exc:
        raise ExportError(f"导出失败: {exc}") from exc


# ====================================================================== 工作台导出 v2（P12，第四十节）

# ---------------------------------------------------------------- E2 用户格式 Sheet1

def _schema_of(target):
    return getattr(target, "figure_schema", None)


def _rule_a1_semantic(target) -> str:
    """A1 语义段规则兜底：从 Y 轴 label/指标名拼（"Asat & gs"型）。"""
    names = []
    for panel in target.panels:
        for group in panel.axis_groups:
            if group.role == "y" and group.label and group.label not in names:
                names.append(group.label)
    return " & ".join(names[:3])


def collect_user_columns(project) -> dict:
    """【E2】收集 Sheet1 列结构：A1 / 表头 / 因子（一文献一文件，多目标合并
    同一组列——跨图合并规则：因子全挤进 treatment 多列、指标并排成对、
    x 列语义取其一、A1 跨图用 & 连接）。"""
    targets = [t for t in project.targets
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
    for target in targets:
        schema = _schema_of(target)
        for factor in (schema.experiment_factors if schema else []) or []:
            if factor.get("name") and factor["name"] not in factor_names:
                factor_names.append(factor["name"])
                factor_levels[factor["name"]] = set()
            if factor.get("name"):
                factor_levels[factor["name"]].update(factor.get("levels", []))
    # x 变量：取第一个非空 schema 的 x_var
    x_name = "x"
    for target in targets:
        # Explicitly confirmed local axis text takes precedence over a stale
        # whole-figure x_var. A shared sheet names differing local axes together.
        confirmed = (target.figure_schema.sources.get("semantic_capture", {})
                     if target.figure_schema else {})
        if any(r.get("field") in ("axis_label", "axis_unit") and
               any(g.role == "x" and g.group_id == r.get("axis_group_id")
                   for p in target.panels if p.panel_id == r.get("panel_id") for g in p.axis_groups)
               for r in confirmed.values()):
            labels = list(dict.fromkeys(
                f"{g.label or 'X'}{f' ({g.unit})' if g.unit else ''}"
                for p in target.panels for g in p.axis_groups if g.role == "x"))
            if labels:
                x_name = " / ".join(labels)
                break
        schema = _schema_of(target)
        if schema and schema.x_var.get("name"):
            x_name = schema.x_var["name"]
            break
    # 横轴类别已在 x 列逐点写出，同名实验因子不再另占一列。
    factor_names = [name for name in factor_names
                    if name.strip().casefold() != x_name.strip().casefold()]

    # 只有当前目标的明确因子映射能代表系列；旧 schema 或改名不能丢身份。
    exported_series = [(t, p, s) for t in targets if not getattr(t, "merged_into", "")
                       for p in t.panels for s in p.series
                       if s.points and s.series_id not in t.confirmed_excluded_series_ids]
    series_factor = None
    if not factor_names or any(
            s.name not in _series_factor_cells(t, p, s, factor_names).values()
            for t, p, s in exported_series):
        series_factor = "treatment"
        occupied = {name.strip().casefold() for name in [*factor_names, x_name]}
        suffix = 1
        while series_factor.casefold() in occupied:
            series_factor = "treatment (series)" if suffix == 1 else f"treatment (series {suffix})"
            suffix += 1
        factor_names.append(series_factor)
        factor_levels[series_factor] = {s.name for _, _, s in exported_series}

    from ..workbench.metric_units import (series_metric, metric_key, export_unit,
                                         metric_header, table_metrics)
    # 逐系列绑定原单位，再按指标与量纲归并。
    metrics: list[dict] = []
    seen = set()
    # 【批2·项5】已合并进主表的续段目标不重复导出
    targets = [t for t in targets if not getattr(t, "merged_into", "")]
    series_sources, table_sources = {}, {}
    def add_metric(source):
        key = metric_key(source)
        if key not in seen:
            seen.add(key)
            metrics.append({"name": source["name"], "unit": export_unit(source), "key": key})
        return key
    for target in targets:
        for panel in target.panels:
            for series in panel.series:
                if not series.points or series.series_id in target.confirmed_excluded_series_ids:
                    continue
                source = series_metric(target, panel, series)
                source["key"] = add_metric(source)
                series_sources[(target.target_id, panel.panel_id, series.series_id)] = source
        if target.kind == "table":
            for col, source in table_metrics(target).items():
                source["key"] = add_metric(source)
                table_sources[(target.target_id, col)] = source
    if not metrics:
        # 兜底指标列（预览可改名）：schema/轴标签都没提供指标名时
        add_metric({"name": "value", "unit": ""})

    header = ["n(leaves)"] + list(factor_names) + [x_name]
    # 【M7】误差列名不冒充：点的 error_type 有明确 SD/SE 语义才用 -sd，
    # 缺失/Unknown/混合 → 中性 -error（判不出就不猜，用户可在预览改名）
    for metric in metrics:
        error_names = {"SD": "sd", "STDEV": "sd", "STANDARD DEVIATION": "sd",
                       "SE": "se", "SEM": "se", "STANDARD ERROR": "se", "CI": "ci"}
        error_kinds = {
            error_names.get(str(pt.extra.get("error_type", "")).strip().upper(), "error")
            for target in targets for panel in target.panels for series in panel.series
            if series_sources.get((target.target_id,panel.panel_id,series.series_id),{}).get("key") == metric["key"]
            for pt in series.points
            if any(v is not None for v in (pt.error, pt.error_upper, pt.error_lower))}
        error_suffix = "-" + (next(iter(error_kinds)) if len(error_kinds) == 1 else "error")
        metric["column"] = len(header)
        metric["error_fields"] = ["error"]
        has_asymmetric = any(
            pt.error_upper != pt.error_lower
            for target in targets for panel in target.panels for series in panel.series
            if series_sources.get((target.target_id,panel.panel_id,series.series_id),{}).get("key") == metric["key"]
            for pt in series.points)
        if has_asymmetric:
            metric["error_fields"] += ["error_lower", "error_upper"]
        header += [metric_header(metric), metric_header(metric,error_suffix)]
        if has_asymmetric:
            header += [metric_header(metric,error_suffix+"-lower"), metric_header(metric,error_suffix+"-upper")]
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
            "series_sources": series_sources, "table_sources": table_sources}
    return _with_point_table_columns(project, columns)


def _with_point_table_columns(project, columns):
    """Project panel-local column edits onto the shared workbook without changing values."""
    if not any(getattr(p, "point_table", {}) for t in project.targets for p in t.panels):
        return columns
    from ..workbench.metric_units import metric_header, split_metric_label
    base = columns["header"]
    order = [("base", i) for i in range(len(base))]
    labels = dict(zip(order, base))
    maps, extras, field_maps, used = {}, {}, {}, set()
    metric_by_key = {m["key"]: m for m in columns["metrics"]}
    factor_names = columns["factor_names"]
    x_index = len(factor_names) + 1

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
            for series in panel.series:
                key = (target.target_id, panel.panel_id, series.series_id)
                source = columns["series_sources"].get(key)
                if source is None:
                    continue
                metric = metric_by_key[source["key"]]
                mcol = metric["column"]
                schema = _schema_of(target)
                declared = {f.get("name") for f in (schema.experiment_factors if schema else [])}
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
                         or "series" in settings.get("cleared_fields", []))
                    for field, index in fields.items())
                if separate_series:
                    fields.pop("series")
                    anchors.pop("series", None)
                # Explicit orders belong to this panel. Separate tokens let another
                # panel retain a different order in the same wide-format workbook.
                if settings.get("order"):
                    for field, index in fields.items():
                        token = ("ordered", panel.panel_id, index)
                        add_token(token, base[index], ("base", index))
                        mapping[index] = anchors[field] = token
                field_headers = dict(settings.get("headers", {}))
                if separate_series:
                    field_headers.setdefault("series", "系列")
                if "series" in fields and "series" not in deleted and any(
                        f.startswith("factor:") and f in deleted and i == fields["series"]
                        for f, i in fields.items()):
                    field_headers.setdefault("series", "系列")
                for field, name in field_headers.items():
                    if field.startswith("custom:") or field in deleted:
                        continue
                    if field in fields:
                        index = fields[field]
                        # One displayed Y may span several bound axes. Share a renamed
                        # column only when the output units agree; every row keeps its source.
                        unit = metric["unit"] if field in ("y_value", "error") else ""
                        identity = source["key"] if field in ("y_value", "error") else index
                        token = ("alias", field, name, unit, identity,
                                 panel.panel_id if settings.get("order") else "")
                        label = name
                        if field in ("y_value", "error"):
                            label, _ = split_metric_label(name)
                            label = metric_header({"name": label.removesuffix(" (单位待确认)"), "unit": unit})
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
                relevant = set(range(x_index+1)) | set(range(mcol, mcol+1+len(metric["error_fields"])))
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
    # Identically named custom columns in different panels remain distinct.
    for i, token in enumerate(order):
        if header.count(labels[token]) > 1 and token[0] in ("custom", "alias", "ordered"):
            header[i] = f"{labels[token]} ({i+1})"
    columns["base_header"] = base
    columns["header"] = header
    columns["point_table_projection"] = {
        "positions": positions, "maps": maps, "extras": extras, "order": order,
        "field_maps": field_maps}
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
    layouts = [(t.target_id, p.panel_id, p.point_table) for t in project.targets for p in t.panels
               if p.point_table]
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
    factors = (schema.experiment_factors if schema else []) or []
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
    """与取点页 _fmt_x_display 同义，但保留数值本身，不做显示舍入。"""
    if point.x_value is None:
        return ""
    if "manual_x_value" in point.extra:
        return point.x_value
    x_group = panel.group("x")
    if x_group is not None and x_group.ticks:
        kinds = {tick.kind or "" for tick in x_group.ticks}
        letters = any(len((tick.text or "").strip()) == 1
                      and (tick.text or "").strip().isalpha() for tick in x_group.ticks)
        if kinds & {"month", "category", "full-date"} or letters:
            best = min(x_group.ticks, key=lambda tick: abs(tick.pixel - point.pixel_x))
            text = (best.text or "").strip()
            if text:
                return text
    return point.x_value


def build_user_sheet(workbook, project, overrides: Optional[dict] = None,
                     column_offset: int = 0) -> object:
    """【E2】用户格式 Sheet1：精确复刻 78 个人工 xlsx 的布局。

    A1=图名（&连接）→ r2-3 空 → r4 表头 [n(leaves)|treatment×k|x|指标±sd 对]
    → r5+ 数据行（treatment 组首行写法；x 文本格式防 Excel 日期错乱）。
    数值全部来自轴模型换算（像素×定标）；表头语义来自 schema（LLM 标注，
    导出预览可改——overrides {"a1": str, "header": [str]}）。
    """
    from openpyxl.styles import Font
    from ..workbench.metric_units import convert_value, metric_header, split_metric_label

    columns = collect_user_columns(project)
    sheet = workbook.active
    sheet.title = "Sheet1"
    if not columns:
        sheet["A1"] = "（无已提取数据）"
        return sheet
    a1 = (overrides or {}).get("a1") or columns["a1"]
    reviewed = (overrides or {}).get("header")
    if columns.get("point_table_projection") is not None and (
            (overrides or {}).get("header_layout") != _point_table_layout_key(project)):
        reviewed = None
    header = list(reviewed or columns["header"])
    if len(header) != len(columns["header"]):
        header = list(columns["header"])
    base_header = columns.get("base_header", columns["header"])
    projection = columns.get("point_table_projection")
    # 旧工程的人工表头可改名称，但不能让已换算数值挂上旧单位。
    for metric in columns["metrics"]:
        for source_column in range(metric["column"], metric["column"]+1+len(metric["error_fields"])):
            if projection is not None:
                destinations = {projection["positions"][mapping[source_column]]
                                for mapping in projection["maps"].values()
                                if source_column in mapping and mapping[source_column] in projection["positions"]}
            else:
                destinations = {source_column}
            for column in destinations:
                import re
                text = str(header[column])
                suffix = re.search(r"\s+\(\d+\)$", text) if projection is not None else None
                name, _unit = split_metric_label(text[:suffix.start()] if suffix else text)
                name = name.removesuffix(" (单位待确认)")
                header[column] = metric_header({"name": name, "unit": metric["unit"]}) + (suffix.group() if suffix else "")
    sheet["A1"] = a1
    sheet["A1"].font = Font(bold=True)
    for column_index, name in enumerate(header, 1 + column_offset):
        cell = sheet.cell(row=4, column=column_index, value=name)
        if isinstance(name, str):
            cell.data_type = "s"
        cell.font = Font(bold=True)

    factor_names = columns["factor_names"]
    series_factor = columns["series_factor"]
    metrics = columns["metrics"]
    metrics_by_key = {m["key"]: m for m in metrics}
    n_base = len(factor_names) + 2     # n(leaves) + 因子 + x
    row_index = 5
    last_group_key = None
    for target in project.targets:
        if getattr(target, "merged_into", ""):
            continue
        if target.kind == "table" and target.table_cells:
            # 【T3】表格目标合并进同一张 Sheet1（"from Table1" 型 A1）：
            # 数值行直读文字层（不经 LLM/像素换算），表头行粗体、数据行原样
            max_col = max(c["col"] for c in target.table_cells)
            max_row = max(c["row"] for c in target.table_cells)
            lookup = {(c["row"], c["col"]): c["text"] for c in target.table_cells}
            for r in range(max_row + 1):
                for c in range(max_col + 1):
                    value = lookup.get((r, c), "")
                    source = columns["table_sources"].get((target.target_id, c))
                    if source:
                        metric = metrics_by_key[source["key"]]
                        if r < target.table_header_rows:
                            value = metric_header(metric, "-"+source["error_kind"] if source["error_kind"] else "") if r == 0 else ""
                        elif value not in (None, "") and str(value).strip().upper() not in {
                                "-", "—", "–", "ND", "N/D", "NA", "N/A", "NAN", "NOT DETECTED"}:
                            try:
                                numeric = float(value)
                            except (TypeError, ValueError):
                                if source["unit"] != metric["unit"]:
                                    raise ExportError(f"{target.figure_no or target.target_id} 第{r+1}行第{c+1}列无法按单位换算：{value!r}")
                            else:
                                value = convert_value(numeric, source["unit"], metric["unit"], error=bool(source["error_kind"]))
                    cell = sheet.cell(row=row_index, column=c + 1 + column_offset,
                                      value=value)
                    if r < target.table_header_rows:
                        cell.font = Font(bold=True)
                row_index += 1
            row_index += 1     # 表块间空一行
            continue
        schema = _schema_of(target)
        replication = schema.replication if schema else ""
        for panel in target.panels:
            for series in panel.series:
                if not series.points:
                    continue
                if series.series_id in (getattr(target, "confirmed_excluded_series_ids", None) or []):
                    continue
                group_cells = _series_factor_cells(target, panel, series, factor_names)
                from ..workbench.figure_schema import scoped_metadata_value
                replication = scoped_metadata_value(target, panel.panel_id, series.series_id,
                                                    "replication", schema.replication if schema else "")
                if series_factor is not None and series.name not in group_cells.values():
                    group_cells[factor_names.index(series_factor)] = series.name
                source = columns["series_sources"][(target.target_id,panel.panel_id,series.series_id)]
                metric = metrics_by_key[source["key"]]
                metric_col = metric["column"]
                points = sorted(
                    series.points,
                    key=lambda p: (p.x_value is None, p.x_value
                                   if p.x_value is not None else 0))
                # 只有用户明确确认的系列才从 Sheet1 排除；自动疑似不删数据。
                if series.series_id in (getattr(target, "confirmed_excluded_series_ids", None) or []):
                    continue
                group_key = (target.target_id, panel.panel_id, series.series_id)
                for point in points:
                    from ..workbench.recalc import point_for_export
                    point = point_for_export(panel, series, point)
                    first_of_group = group_key != last_group_key
                    last_group_key = group_key
                    row = [""] * len(base_header)
                    if first_of_group:
                        row[0] = replication          # n(leaves) 组首行写
                        for offset, value in group_cells.items():
                            row[1 + offset] = value
                    # XLSX 保留数值精度；字符串原样作为文本，不经过六位有效数格式化。
                    row[len(factor_names) + 1] = _point_x_for_export(panel, point)
                    row[metric_col] = convert_value(point.y_value, source["unit"], metric["unit"])
                    for offset, field in enumerate(metric["error_fields"], 1):
                        row[metric_col + offset] = convert_value(getattr(point, field), source["unit"], metric["unit"], error=True)
                    if len(base_header) > metric_col + 2 and base_header[-1] == "x-error":
                        xl = point.extra.get("error_x_left")
                        xr = point.extra.get("error_x_right")
                        if xl is not None and xr is not None:
                            row[-1] = (f"{xl:g}~{xr:g}"
                                                   if abs(xr - xl) > 1e-9 else f"{xl:g}")
                        elif xl is not None or xr is not None:
                            row[-1] = f"{(xl if xl is not None else xr):g}"
                    row = _project_point_table_row(row, group_key, series, point, columns)
                    for column_index, value in enumerate(row, 1 + column_offset):
                        cell = sheet.cell(row=row_index, column=column_index, value=value)
                        if (projection is not None and isinstance(value, str)
                                and projection["order"][column_index-1-column_offset][0] in ("custom", "raw")):
                            cell.data_type = "s"
                    row_index += 1
    return sheet


def export_paper_workbook(project, path: Path,
                          user_overrides: Optional[dict] = None) -> Path:
    """将该文献已确认的图表字段写成一份用户长表，不产生附件或压缩包。"""
    from openpyxl import Workbook
    from copy import deepcopy
    from ..workbench.models import AxisGroup, WorkbenchProject

    # 完整工程可随时保存；未确认的指标以局部名称保留，不能借用另一子图的指标。
    export_project = WorkbenchProject.from_dict(deepcopy(project.to_dict()))
    from ..workbench.metric_units import enrich_project_units
    export_project.source_document_bytes = project.source_document_bytes
    enrich_project_units(export_project)
    for target_index, target in enumerate(export_project.targets, 1):
        for panel_index, panel in enumerate(target.panels, 1):
            y_groups = [g for g in panel.axis_groups if g.role == "y"]
            if len(target.panels) < 2 and len(y_groups) < 2:
                continue
            fallback_groups = {}
            for series in panel.series:
                if not series.points or series.series_id in (
                        getattr(target, "confirmed_excluded_series_ids", None) or []):
                    continue
                group = next((g for g in panel.axis_groups
                              if g.group_id == series.axis_group_id and g.role == "y"), None)
                if group is None:
                    key = series.axis_group_id
                    if key not in fallback_groups:
                        fallback_groups[key] = AxisGroup(role="y")
                        panel.axis_groups.append(fallback_groups[key])
                    group = fallback_groups[key]
                    series.axis_group_id = group.group_id
                if not group.label.strip():
                    group.label = (f"{target.figure_no or '目标' + str(target_index)} "
                                   f"子图 {panel.label or panel_index} {group.side} 待确认指标")
    path = Path(path).with_suffix(".xlsx")
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    # 人工汇总表在 A/B 留空，取点表头从 C4 起；字段仍按本篇图表生成。
    overrides = dict(user_overrides or {})
    columns = collect_user_columns(export_project)
    if overrides.get("header") and len(overrides["header"]) != len(columns.get("header", [])):
        overrides.pop("header")
    build_user_sheet(workbook, export_project, overrides, column_offset=2)
    temporary = path.with_name(path.stem + ".tmp.xlsx")
    try:
        workbook.save(temporary)
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()
    return path


def preview_user_sheet(project) -> dict:
    """导出预览（GUI 可见可改）：A1 + 表头 + 来源标注。"""
    columns = collect_user_columns(project)
    if not columns:
        return {"a1": "", "header": [], "sources": {}}
    sources = {}
    for target in project.targets:
        schema = _schema_of(target)
        if schema:
            for field in schema.sources:
                sources[field] = schema.sources[field]
    return {"a1": columns["a1"], "header": columns["header"], "sources": sources,
            "header_layout": _point_table_layout_key(project)}


def export_workbench(project, engine, output_dir: Path, base_name: str = "workbench",
                     user_overrides: Optional[dict] = None) -> dict:
    """校核工作台导出：【E2 用户格式 Sheet1（精确复刻人工 xlsx 布局）】+
    参考 sheet（Raw_Auto/Final_Confirmed/Corrections/Warnings/Traceability）
    + 高分辨率 Crop + Debug Overlay + 工程 JSON + LLM 审计。"""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    from ..workbench.models import ReviewState

    output_dir.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()

    # ---- 【E2】用户格式 Sheet1（必须是第一个 sheet）
    build_user_sheet(workbook, project, user_overrides)

    # ---- Raw_Auto_Result：机器原始值（人工修正前的快照）
    sheet = workbook.create_sheet("Raw_Auto_Result")
    _ws_header(sheet, ["target", "panel", "series", "point_id", "x", "y_auto", "error",
                       "confidence", "pixel_x", "pixel_y", "source"])
    row_index = 2
    for target in project.targets:
        for panel in target.panels:
            for series in panel.series:
                for point in series.points:
                    sheet.append([target.target_id, panel.label, series.name, point.point_id,
                                  point.x_value, point.original_y_value, point.error,
                                  point.confidence, point.pixel_x, point.pixel_y, "auto"])
                    row_index += 1

    # ---- Final_Confirmed_Result：当前确认值
    sheet = workbook.create_sheet("Final_Confirmed_Result")
    _ws_header(sheet, ["target", "panel", "series", "x", "y", "error", "error_type",
                       "state", "confirmed_by"])
    for target in project.targets:
        for panel in target.panels:
            for series in panel.series:
                for point in series.points:
                    sheet.append([target.target_id, panel.label, series.name,
                                  point.x_value, point.y_value, point.error,
                                  point.extra.get("error_type", "Unknown"),
                                  point.review_state,
                                  "USER" if point.review_state in
                                  (ReviewState.CONFIRMED, ReviewState.MANUAL_CORRECTED)
                                  else "AUTO"])

    # ---- Corrections
    sheet = workbook.create_sheet("Corrections")
    _ws_header(sheet, ["target", "panel", "series", "point_id", "field",
                       "original", "corrected", "reason", "timestamp"])
    for entry in project.corrections_log:
        sheet.append([entry.get("target_id", ""), entry.get("panel", ""),
                      entry.get("series", ""), entry.get("point_id", ""),
                      entry.get("field", ""), entry.get("original"),
                      entry.get("corrected"), entry.get("reason", ""),
                      entry.get("timestamp", "")])
    # 【§九-3】任何含自动删点的导出，Corrections 必附逐点对账（像素/值/理由）
    for target in project.targets:
        for panel in target.panels:
            for w in panel.warnings:
                if w.get("code") == "VLM_AUTO_DELETED":
                    sheet.append([target.target_id, panel.label,
                                  w.get("series", ""), w.get("point_id", ""),
                                  "auto_delete", w.get("original", ""),
                                  "（已删除）", w.get("reason", ""),
                                  w.get("timestamp", "")])

    # ---- Warnings
    sheet = workbook.create_sheet("Warnings")
    _ws_header(sheet, ["level", "code", "target", "panel", "point", "message"])
    for target in project.targets:
        for panel in target.panels:
            for warning in panel.warnings:
                sheet.append([warning.get("level", "WARNING"), warning.get("code", ""),
                              target.target_id, panel.label, "",
                              warning.get("message", "")])

    # ---- Traceability（第三十九节：完整溯源链）
    sheet = workbook.create_sheet("Traceability")
    _ws_header(sheet, ["document", "page", "target(selection)", "panel", "series",
                       "point_id", "source_bbox_pt", "pixel(analysis)", "axis_group",
                       "axis_model", "final_value", "review"])
    for target in project.targets:
        for panel in target.panels:
            groups = {g.group_id: g for g in panel.axis_groups}
            for series in panel.series:
                y_group = groups.get(series.axis_group_id)
                for point in series.points:
                    sheet.append([
                        Path(project.document_path).name, target.page_no,
                        f"{target.selection_method}:{target.target_id}", panel.label,
                        series.name, point.point_id,
                        str(list(target.bbox_pt)),
                        f"({point.pixel_x:.1f}, {point.pixel_y:.1f})",
                        y_group.group_id if y_group else "",
                        f"{y_group.model_type} a={y_group.model_params.get('a', 0):.5g} "
                        f"b={y_group.model_params.get('b', 0):.5g}" if y_group else "",
                        point.y_value, point.review_state,
                    ])

    xlsx_path = output_dir / f"{base_name}.xlsx"
    workbook.save(xlsx_path)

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


def _ws_header(sheet, columns: list[str]) -> None:
    from openpyxl.styles import Font

    for column_index, column in enumerate(columns, 1):
        cell = sheet.cell(row=1, column=column_index, value=column)
        cell.font = Font(bold=True)
