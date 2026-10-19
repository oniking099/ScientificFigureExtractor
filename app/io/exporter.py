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
    if not factor_names:
        factor_names = ["treatment"]
        factor_levels["treatment"] = {
            s.name for t in targets for p in t.panels for s in p.series
            if not s.name.startswith(("Series", "Unknown"))}

    # x 变量：取第一个非空 schema 的 x_var
    x_name = "x"
    for target in targets:
        schema = _schema_of(target)
        if schema and schema.x_var.get("name"):
            x_name = schema.x_var["name"]
            break

    # 指标列（并排成对 值+-sd）：schema.metrics → 兜底 Y 轴 label
    metrics: list[dict] = []
    seen = set()
    for target in targets:
        schema = _schema_of(target)
        for metric in (schema.metrics if schema else []) or []:
            if metric.get("name") and metric["name"] not in seen:
                seen.add(metric["name"])
                metrics.append(metric)
    # 【批2·项5】已合并进主表的续段目标不重复导出
    targets = [t for t in targets if not getattr(t, "merged_into", "")]
    for target in targets:
        for panel in target.panels:
            for group in panel.axis_groups:
                if group.role == "y" and group.label and group.label not in seen:
                    seen.add(group.label)
                    metrics.append({"name": group.label, "unit": group.unit, "axis": ""})
    if not metrics:
        # 兜底指标列（预览可改名）：schema/轴标签都没提供指标名时
        metrics = [{"name": "value", "unit": "", "axis": ""}]

    header = ["n(leaves)"] + list(factor_names) + [x_name]
    # 【M7】误差列名不冒充：点的 error_type 有明确 SD/SE 语义才用 -sd，
    # 缺失/Unknown/混合 → 中性 -error（判不出就不猜，用户可在预览改名）
    etypes = set()
    for target in targets:
        for panel in target.panels:
            for s in panel.series:
                for pt in s.points:
                    if pt.error is not None or pt.error_upper is not None or pt.error_lower is not None:
                        et = str(pt.extra.get("error_type", "") or "").strip()
                        if et:
                            etypes.add(et.upper())
    error_suffix = "-sd" if etypes and etypes <= {"SD", "SE", "STDEV", "STANDARD DEVIATION"} else "-error"
    for metric in metrics:
        unit = f" ({metric.get('unit')})" if metric.get('unit') else ""
        header += [f"{metric.get('name')}{unit}", f"{metric.get('name')}{error_suffix}"]
    # 【M7 #6】横误差条件列：任一点带 X 方向误差值才追加（不给常规导出加空列）
    has_x_err = any(
        pt.extra.get("error_x_left") is not None or pt.extra.get("error_x_right") is not None
        for target in targets for panel in target.panels
        for s_ in panel.series for pt in s_.points)
    if has_x_err:
        header.append("x-error")
    return {"a1": a1, "header": header, "factor_names": factor_names,
            "factor_levels": {k: sorted(v) for k, v in factor_levels.items()},
            "metrics": metrics, "x_name": x_name}


def _series_metric_key(panel, series, metrics) -> str:
    """系列→指标列名：挂轴 Y 组的 label 优先，退而求其次第 1 个指标。"""
    for group in panel.axis_groups:
        if group.group_id == series.axis_group_id and group.role == "y" and group.label:
            return group.label
    for metric in metrics:
        return metric.get("name", "Y")
    return "Y"


def _series_factor_cells(project, target, panel, series, factor_names, factor_levels) -> dict:
    """系列的各因子列取值：LLM factors 的 levels 含系列名 → 该因子列；其余
    因子列不填（人工补）。无 LLM factors（单列 treatment）→ 系列名。"""
    cells: dict[int, str] = {}
    name = series.name
    if len(factor_names) == 1 and factor_names[0] == "treatment":
        return {0: name}
    for index, factor in enumerate(factor_names):
        if name in factor_levels.get(factor, []):
            cells[index] = name
    return cells


def build_user_sheet(workbook, project, overrides: Optional[dict] = None) -> object:
    """【E2】用户格式 Sheet1：精确复刻 78 个人工 xlsx 的布局。

    A1=图名（&连接）→ r2-3 空 → r4 表头 [n(leaves)|treatment×k|x|指标±sd 对]
    → r5+ 数据行（treatment 组首行写法；x 文本格式防 Excel 日期错乱）。
    数值全部来自轴模型换算（像素×定标）；表头语义来自 schema（LLM 标注，
    导出预览可改——overrides {"a1": str, "header": [str]}）。
    """
    from openpyxl.styles import Font

    columns = collect_user_columns(project)
    sheet = workbook.active
    sheet.title = "Sheet1"
    if not columns:
        sheet["A1"] = "（无已提取数据）"
        return sheet
    a1 = (overrides or {}).get("a1") or columns["a1"]
    header = (overrides or {}).get("header") or columns["header"]
    sheet["A1"] = a1
    sheet["A1"].font = Font(bold=True)
    for column_index, name in enumerate(header, 1):
        cell = sheet.cell(row=4, column=column_index, value=name)
        cell.font = Font(bold=True)

    factor_names = columns["factor_names"]
    factor_levels = columns["factor_levels"]
    metrics = columns["metrics"]
    n_base = len(factor_names) + 2     # n(leaves) + 因子 + x
    row_index = 5
    last_group_key = None
    for target in project.targets:
        if target.kind == "table" and target.table_cells:
            # 【T3】表格目标合并进同一张 Sheet1（"from Table1" 型 A1）：
            # 数值行直读文字层（不经 LLM/像素换算），表头行粗体、数据行原样
            max_col = max(c["col"] for c in target.table_cells)
            max_row = max(c["row"] for c in target.table_cells)
            lookup = {(c["row"], c["col"]): c["text"] for c in target.table_cells}
            for r in range(max_row + 1):
                for c in range(max_col + 1):
                    value = lookup.get((r, c), "")
                    cell = sheet.cell(row=row_index, column=c + 1, value=value)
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
                group_cells = _series_factor_cells(
                    project, target, panel, series, factor_names, factor_levels)
                metric_key = _series_metric_key(panel, series, metrics)
                metric_col = next(
                    (n_base + 2 * i for i, m in enumerate(metrics)
                     if m.get("name") == metric_key), n_base)
                points = sorted(
                    series.points,
                    key=lambda p: (p.x_value is None, p.x_value
                                   if p.x_value is not None else 0))
                # 【批2·项4】参数域过滤：非参数系列跳过长表（数据仍在
                # Raw/追溯 sheet，Warnings 说明）
                if series.name in (getattr(target, "non_metric_series", None) or []):
                    continue
                group_key = (target.target_id, panel.label, series.name)
                for point in points:
                    first_of_group = group_key != last_group_key
                    last_group_key = group_key
                    row = [""] * len(header)
                    if first_of_group:
                        row[0] = replication          # n(leaves) 组首行写
                        for offset, value in group_cells.items():
                            row[1 + offset] = value
                    # x 列文本格式（str 写入即文本，防 1999-05 被转日期）
                    x_value = point.x_value
                    row[len(factor_names) + 1] = (
                        "" if x_value is None else
                        (f"{x_value:g}" if isinstance(x_value, float) and x_value % 1 else x_value))
                    row[metric_col] = point.y_value if point.y_value is not None else ""
                    row[metric_col + 1] = point.error if point.error is not None else ""
                    if len(header) > metric_col + 2 and header[-1] == "x-error":
                        xl = point.extra.get("error_x_left")
                        xr = point.extra.get("error_x_right")
                        if xl is not None and xr is not None:
                            row[metric_col + 2] = (f"{xl:g}~{xr:g}"
                                                   if abs(xr - xl) > 1e-9 else f"{xl:g}")
                        elif xl is not None or xr is not None:
                            row[metric_col + 2] = f"{(xl if xl is not None else xr):g}"
                    for column_index, value in enumerate(row, 1):
                        sheet.cell(row=row_index, column=column_index, value=value)
                    row_index += 1
    return sheet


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
    return {"a1": columns["a1"], "header": columns["header"], "sources": sources}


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
