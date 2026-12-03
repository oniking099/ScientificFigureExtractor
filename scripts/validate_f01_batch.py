"""F01 本批最小独立验收门：工程/Excel 逐对象对照 + 坏输入拒绝。

只读核验真实保存的工件（.sfeproj / 实际导出 xlsx），不重跑引擎、不修复、
不改产品。真值来自独立于被测工程的输入 PDF 矢量层与刻度词几何
（tests/fixtures/v4_review/f01_gate/*.json，schema f01-batch-truth/1）。

stage:
  project  工程逐对象门：输入绑定（document_hash↔真值 pdf_sha256）、面板/
           轴刻度集合/系列数、对象一对一位置与 XY 数值、系列-轴归属、假删点标记。
  excel    在 project 门之上核验实际导出 xlsx 的 Sheet1：真值对象逐一出现（含
           系列归属：组首行写系列名、后续行留空继承的正式导出规则）、工程可
           导出点逐一对应、非目标点不得漏出、无多余行。
缺文件/损坏 zip/空工程/空 xlsx/真值非法均以结构化 JSON + 退出码 1 拒绝。

局限（不在本门 silently 放过的都以显式失败表达）：
- 含裁剪子坐标系（sub_origin/sub_scale 非恒等）的工程显式失败，待 B07/D05 扩展；
- 误差端点/类型（C01）、语义表头（D01/D04）、运行时（E0x）不在本门范围。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRUTH_SCHEMA = "f01-batch-truth/1"

LIMITATION = ("工程逐对象(位置/XY值/归属/假删点)与 Sheet1 逐行对照；误差端点/类型、"
              "语义表头、裁剪子坐标系与运行时属后续门，不以本门通过冒充")


class GateError(Exception):
    """结构化失败（坏输入/真值非法），输出 JSON 报告而非裸崩溃。"""


# ---------------------------------------------------------------- 真值加载

def load_truth(path: Path) -> dict:
    path = Path(path)
    if not path.is_file():
        raise GateError(f"真值文件不存在: {path}")
    try:
        truth = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GateError(f"真值文件不可读: {exc}") from exc
    if not isinstance(truth, dict) or truth.get("schema") != TRUTH_SCHEMA:
        raise GateError(f"真值 schema 不符: 期望 {TRUTH_SCHEMA}, 实际 {truth.get('schema')!r}")
    source = truth.get("source") or {}
    if not isinstance(source.get("pdf_sha256"), str) or len(source["pdf_sha256"]) != 64:
        raise GateError("真值缺少合法 source.pdf_sha256（无法绑定被测输入）")
    tolerances = truth.get("tolerances") or {}
    for key in ("position_pt", "value"):
        value = tolerances.get(key)
        if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise GateError(f"真值容差缺失或非法: tolerances.{key}")
    expected = truth.get("expected") or {}
    objects = expected.get("objects")
    if not isinstance(objects, list) or not objects:
        raise GateError("真值 expected.objects 为空")
    for obj in objects:
        for key in ("object_id", "x_pt", "y_pt", "x_value", "y_value"):
            if key not in obj:
                raise GateError(f"真值对象缺字段 {key}: {obj}")
        for key in ("x_pt", "y_pt", "x_value", "y_value"):
            if not _finite(obj.get(key)):
                raise GateError(f"真值对象字段类型非法 {key}: {obj}")
    if not expected.get("axes"):
        raise GateError("真值 expected.axes 为空")
    for key in ("panel_count", "series_count"):
        value = expected.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise GateError(f"真值 expected.{key} 缺失或非法（须为 ≥1 的整数）")
    series_names = expected.get("series_names")
    if (not isinstance(series_names, list)
            or len(series_names) != expected["series_count"]
            or not all(isinstance(name, str) and name for name in series_names)):
        raise GateError("真值 expected.series_names 缺失/非字符串/与 series_count 不一致")
    for obj in objects:
        index = obj.get("series_index", 0)
        if (not isinstance(index, int) or isinstance(index, bool)
                or not 0 <= index < expected["series_count"]):
            raise GateError(f"真值对象 series_index 非法: {obj}")
    for axis in expected["axes"]:
        for key in ("axis_id", "role", "tick_values"):
            if key not in axis:
                raise GateError(f"真值轴缺字段 {key}: {axis}")
        if not isinstance(axis["axis_id"], str) or not axis["axis_id"] or not axis["role"]:
            raise GateError(f"真值轴 axis_id/role 非法: {axis}")
        ticks = axis["tick_values"]
        if not isinstance(ticks, list) or not ticks or not all(_finite(v) for v in ticks):
            raise GateError(f"真值轴 tick_values 非法: {axis}")
    binding = expected.get("series_bind_to")
    if not isinstance(binding, dict) or not binding.get("role"):
        raise GateError("真值缺少 expected.series_bind_to 或其 role 非法（无法核验系列归属）")
    bind_ticks = binding.get("tick_values")
    if not isinstance(bind_ticks, list) or not bind_ticks or not all(_finite(v) for v in bind_ticks):
        raise GateError("真值 series_bind_to.tick_values 缺失或非法")
    excel_spec = truth.get("excel") or {}
    if not isinstance(excel_spec.get("series_header"), str) or not excel_spec["series_header"]:
        raise GateError("真值缺少 excel.series_header（无法核验 Sheet1 系列归属）")
    return truth


# ---------------------------------------------------------------- 工程读取（坏输入拒绝）

def load_manifest(path: Path) -> dict:
    path = Path(path)
    if not path.is_file():
        raise GateError(f"工程文件不存在: {path}")
    raw = path.read_bytes()
    if not raw:
        raise GateError(f"工程文件为空: {path}")
    try:
        if raw[:4] == b"PK\x03\x04":
            with zipfile.ZipFile(path) as archive:
                if "manifest.json" not in archive.namelist():
                    raise GateError("zip 工程缺少 manifest.json")
                manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        else:
            manifest = json.loads(raw.decode("utf-8"))
    except (zipfile.BadZipFile, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise GateError(f"工程文件损坏或非工程格式: {exc}") from exc
    if not isinstance(manifest, dict):
        raise GateError("工程 manifest 不是对象")
    if not manifest.get("targets"):
        raise GateError("工程 manifest 无 targets（空工程不接受）")
    return manifest


# ---------------------------------------------------------------- 内部工具

def _page_pt(point: dict, transform: dict) -> tuple[float, float]:
    sub_origin = transform.get("sub_origin") or [0.0, 0.0]
    sub_scale = transform.get("sub_scale", 1.0)
    if sub_origin != [0.0, 0.0] or sub_scale != 1.0:
        raise GateError("工程含裁剪子坐标系（sub_origin/sub_scale 非恒等）：本批门不支持该坐标帧，显式失败而非静默通过")
    dpi = transform.get("dpi")
    clip = transform.get("clip_pt") or transform.get("bbox_pt")
    if not dpi or not clip or len(clip) < 2:
        raise GateError("工程 transform 缺 dpi/clip_pt")
    scale = dpi / 72.0
    return (point["pixel_x"] / scale + clip[0], point["pixel_y"] / scale + clip[1])


def _axis_matches(group: dict, axis_expectation: dict) -> bool:
    if group.get("role") != axis_expectation["role"]:
        return False
    if axis_expectation.get("side") and group.get("side") != axis_expectation["side"]:
        return False
    actual = sorted(t.get("value") for t in group.get("ticks", []))
    return actual == sorted(axis_expectation["tick_values"])


def _binding_group_ids(panel: dict, binding: dict) -> set[str]:
    return {g["group_id"] for g in panel.get("axis_groups", []) if _axis_matches(g, binding)}


def _finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


# ---------------------------------------------------------------- project 门

def project_report(truth: dict, project_path: Path) -> dict:
    failures: list[dict] = []
    report = {"stage": "project", "truth": str(truth.get("truth_id", "")),
              "project": str(project_path), "passed": False, "failures": failures,
              "limitation": LIMITATION}
    try:
        manifest = load_manifest(project_path)
    except GateError as exc:
        failures.append({"kind": "bad_input", "detail": str(exc)})
        return report

    document_hash = manifest.get("document_hash")
    expected_hash = truth["source"]["pdf_sha256"]
    report["input_binding"] = {"document_hash": document_hash, "expected": expected_hash,
                               "match": document_hash == expected_hash}
    if document_hash != expected_hash:
        failures.append({"kind": "input_binding",
                         "detail": f"工程原文哈希与真值输入不一致: {document_hash} != {expected_hash}"})

    expected = truth["expected"]
    tolerance_position = truth["tolerances"]["position_pt"]
    tolerance_value = truth["tolerances"]["value"]
    targets = manifest["targets"]
    if len(targets) != 1:
        failures.append({"kind": "target_count",
                         "detail": f"期望单目标工程，实际 {len(targets)} 个 targets"})
        report["passed"] = False
        return report
    target = targets[0]
    transform = target.get("transform") or {}
    sub_origin = transform.get("sub_origin") or [0.0, 0.0]
    sub_scale = transform.get("sub_scale", 1.0)
    if sub_origin != [0.0, 0.0] or sub_scale != 1.0:
        failures.append({"kind": "bad_input",
                         "detail": "工程含裁剪子坐标系（sub_origin/sub_scale 非恒等）："
                                   "本批门不支持该坐标帧，显式失败而非静默通过"})
        report["passed"] = False
        return report

    panels = target.get("panels", [])
    if len(panels) != expected["panel_count"]:
        failures.append({"kind": "panel_count",
                         "detail": f"期望 {expected['panel_count']} 个面板，实际 {len(panels)}"})

    panel_reports = []
    for panel in panels:
        label = panel.get("label", "")
        # 轴集合：每个期望轴恰有一个实际组匹配，且无多余组
        actual_groups = panel.get("axis_groups", [])
        matched_expected, used_groups = [], set()
        for axis_expectation in expected["axes"]:
            hits = [g["group_id"] for g in actual_groups
                    if g["group_id"] not in used_groups and _axis_matches(g, axis_expectation)]
            if len(hits) != 1:
                failures.append({"kind": "axis_set", "panel": label,
                                 "detail": f"期望轴 {axis_expectation['axis_id']} 匹配到 {len(hits)} 个实际轴组（需恰 1 个）"})
            else:
                used_groups.add(hits[0])
                matched_expected.append(axis_expectation["axis_id"])
        extra_groups = [g["group_id"] for g in actual_groups if g["group_id"] not in used_groups]
        if extra_groups:
            failures.append({"kind": "axis_set", "panel": label,
                             "detail": f"存在真值之外的额外轴组: {extra_groups}"})

        # 系列：数量 + 每系列归属到 series_bind_to 指定的本面板轴组
        series_list = panel.get("series", [])
        binding_ids = _binding_group_ids(panel, expected["series_bind_to"])
        if not binding_ids:
            failures.append({"kind": "series_binding", "panel": label,
                             "detail": "面板内找不到 series_bind_to 指定的轴组"})
        for series in series_list:
            if series.get("axis_group_id") not in binding_ids:
                failures.append({"kind": "series_binding", "panel": label,
                                 "series": series.get("name", ""),
                                 "detail": f"系列 axis_group_id={series.get('axis_group_id')!r} "
                                           f"不属于 bind_to 轴组 {sorted(binding_ids)}"})

        # 对象一对一：位置 → 数值 → 系列分布
        points = [(series_index, point)
                  for series_index, series in enumerate(series_list)
                  for point in series.get("points", [])]
        matches, used = [], set()
        for obj in expected["objects"]:
            candidates = []
            for index, (_, point) in enumerate(points):
                try:
                    page_x, page_y = _page_pt(point, transform)
                except (KeyError, TypeError, GateError):
                    continue
                if (math.isfinite(page_x) and math.isfinite(page_y)
                        and max(abs(page_x - obj["x_pt"]), abs(page_y - obj["y_pt"]))
                        <= tolerance_position):
                    candidates.append(index)
            unique = len(candidates) == 1 and candidates[0] not in used
            entry = {"object_id": obj["object_id"], "unique_position_match": unique}
            if unique:
                index = candidates[0]
                used.add(index)
                series_index, point = points[index]
                x_error = (abs(point["x_value"] - obj["x_value"])
                           if _finite(point.get("x_value")) else None)
                y_error = (abs(point["y_value"] - obj["y_value"])
                           if _finite(point.get("y_value")) else None)
                entry.update({
                    "point_id": point.get("point_id"),
                    "series_index": series_index,
                    "expected_series_index": obj.get("series_index", 0),
                    "x_value_error": x_error, "y_value_error": y_error,
                    "suggest_delete": bool(point.get("extra", {}).get("suggest_delete"))})
                series_ok = series_index == obj.get("series_index", 0)
                entry["passed"] = (x_error is not None and y_error is not None
                                   and x_error <= tolerance_value and y_error <= tolerance_value
                                   and series_ok and not entry["suggest_delete"])
                if x_error is None or x_error > tolerance_value:
                    failures.append({"kind": "object_value", "panel": label, "object_id": obj["object_id"],
                                     "point_id": point.get("point_id"), "detail": f"X 值误差 {x_error} 超容差 {tolerance_value}"})
                if y_error is None or y_error > tolerance_value:
                    failures.append({"kind": "object_value", "panel": label, "object_id": obj["object_id"],
                                     "point_id": point.get("point_id"), "detail": f"Y 值误差 {y_error} 超容差 {tolerance_value}"})
                if not series_ok:
                    failures.append({"kind": "object_series", "panel": label, "object_id": obj["object_id"],
                                     "detail": f"对象落在 series[{series_index}]，期望 series[{obj.get('series_index', 0)}]"})
                if entry["suggest_delete"]:
                    failures.append({"kind": "false_delete_flag", "panel": label, "object_id": obj["object_id"],
                                     "point_id": point.get("point_id"), "detail": "真实对象带 suggest_delete 假删点标记"})
            else:
                entry["passed"] = False
                failures.append({"kind": "object_match", "panel": label, "object_id": obj["object_id"],
                                 "detail": f"位置匹配不唯一（候选 {len(candidates)} 个；真值 pt=({obj['x_pt']}, {obj['y_pt']})）"})
            matches.append(entry)
        extra_points = [points[i][1].get("point_id") for i in range(len(points)) if i not in used]
        if extra_points:
            failures.append({"kind": "extra_points", "panel": label,
                             "detail": f"真值之外的额外点 {len(extra_points)} 个: {extra_points}"})
        panel_reports.append({"panel": label, "points": len(points),
                              "matched": len(used), "extra_points": extra_points,
                              "matches": matches})

    total_series = sum(len(p.get("series", [])) for p in panels)
    if total_series != expected["series_count"]:
        failures.append({"kind": "series_count",
                         "detail": f"期望 {expected['series_count']} 个系列，实际 {total_series}"})

    report["panels"] = panel_reports
    report["passed"] = not failures
    return report


# ---------------------------------------------------------------- excel 门

def _cell_float(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except ValueError:
        return None


def _read_sheet_rows(truth: dict, xlsx_path: Path):
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - 环境缺依赖属坏输入
        raise GateError(f"openpyxl 不可用: {exc}") from exc
    xlsx_path = Path(xlsx_path)
    if not xlsx_path.is_file():
        raise GateError(f"xlsx 文件不存在: {xlsx_path}")
    try:
        workbook = load_workbook(xlsx_path, data_only=True)
    except Exception as exc:
        raise GateError(f"xlsx 文件损坏或不可读: {exc}") from exc
    spec = truth.get("excel") or {}
    sheet_name = spec.get("sheet", "Sheet1")
    if sheet_name not in workbook.sheetnames:
        raise GateError(f"xlsx 缺少工作表 {sheet_name!r}（现有: {workbook.sheetnames}）")
    sheet = workbook[sheet_name]
    header_row = int(spec.get("header_row", 4))
    header = [cell.value for cell in sheet[header_row]]
    rows = []
    for row_index, row in enumerate(sheet.iter_rows(min_row=header_row + 1, values_only=True), header_row + 1):
        if any(value not in (None, "") for value in row):
            rows.append((row_index, row))
    return header, rows


def excel_report(truth: dict, project_path: Path, xlsx_path: Path) -> dict:
    sub_project = project_report(truth, project_path)
    failures = list(sub_project["failures"])
    report = {"stage": "excel", "truth": str(truth.get("truth_id", "")),
              "project": str(project_path), "xlsx": str(xlsx_path),
              "project_gate_passed": sub_project["passed"],
              "passed": False, "failures": failures, "limitation": LIMITATION}
    expected = truth["expected"]
    tolerance_value = truth["tolerances"]["value"]
    spec = truth.get("excel") or {}
    try:
        header, rows = _read_sheet_rows(truth, xlsx_path)
    except GateError as exc:
        failures.append({"kind": "bad_input", "detail": str(exc)})
        report["passed"] = False
        return report

    x_header = spec.get("x_header", "x")
    metric_header = spec.get("metric_header_default", "value")
    if x_header not in header:
        failures.append({"kind": "excel_header", "detail": f"Sheet1 表头缺 x 列 {x_header!r}: {header}"})
        report["passed"] = False
        return report
    if metric_header not in header:
        failures.append({"kind": "excel_header", "detail": f"Sheet1 表头缺指标列 {metric_header!r}: {header}"})
        report["passed"] = False
        return report
    x_column, metric_column = header.index(x_header), header.index(metric_header)
    series_header = spec.get("series_header", "")
    if not series_header or series_header not in header:
        failures.append({"kind": "excel_header",
                         "detail": f"Sheet1 表头缺系列列 {series_header!r}: {header}"})
        report["passed"] = False
        return report
    series_column = header.index(series_header)

    def row_values(row):
        x_value = _cell_float(row[x_column]) if x_column < len(row) else None
        y_value = _cell_float(row[metric_column]) if metric_column < len(row) else None
        return x_value, y_value

    # 系列归属按"组首行写系列名、后续行留空继承"的正式导出规则解析：
    # 行的系列 = 自身非空单元格，否则向上最近的非空系列单元格。
    resolved_series, current_series = {}, None
    for row_index, row in rows:
        cell = row[series_column] if series_column < len(row) else None
        if cell not in (None, ""):
            current_series = str(cell)
        resolved_series[row_index] = current_series

    def rows_within(rows_to_scan, x_expected, y_expected):
        return [row_index for row_index, row in rows_to_scan
                if (xy := row_values(row))[0] is not None and xy[1] is not None
                and abs(xy[0] - x_expected) <= tolerance_value
                and abs(xy[1] - y_expected) <= tolerance_value]

    # ① 真值对象 → Sheet1 逐一出现（独立于工程）：位置/数值 + 系列归属
    used_rows = set()
    object_reports = []
    for obj in expected["objects"]:
        candidates = [r for r in rows_within(rows, obj["x_value"], obj["y_value"]) if r not in used_rows]
        if len(candidates) == 1:
            used_rows.add(candidates[0])
            expected_series = expected["series_names"][obj.get("series_index", 0)]
            actual_series = resolved_series.get(candidates[0])
            series_ok = actual_series == expected_series
            object_reports.append({"object_id": obj["object_id"], "excel_row": candidates[0],
                                   "expected_series": expected_series,
                                   "series_in_excel": actual_series,
                                   "passed": series_ok})
            if not series_ok:
                detail = (f"系列归属缺失：行 {candidates[0]} 及其上方无系列名" if actual_series is None
                          else f"系列归属错误：行 {candidates[0]} 为 {actual_series!r}，"
                               f"期望 {expected_series!r}")
                failures.append({"kind": "excel_wrong_series", "object_id": obj["object_id"],
                                 "excel_row": candidates[0], "detail": detail})
        else:
            object_reports.append({"object_id": obj["object_id"], "excel_row": None, "passed": False})
            failures.append({"kind": "excel_missing_object", "object_id": obj["object_id"],
                             "detail": f"真值对象未在 Sheet1 唯一出现（匹配行数 {len(candidates)}；"
                                       f"期望 x={obj['x_value']} y={obj['y_value']}）——工程有点而 Excel 漏导/错值"})
    unmatched_rows = [row_index for row_index, _ in rows if row_index not in used_rows]
    if unmatched_rows:
        failures.append({"kind": "excel_extra_rows",
                         "detail": f"Sheet1 存在未被任何真值对象匹配的数据行: {unmatched_rows}"})

    # ② 工程 ↔ Sheet1 一致性：可导出点逐一出现；被排除系列不得漏出
    manifest = None
    try:
        manifest = load_manifest(project_path)
    except GateError:
        pass  # project 子门已记录坏输入
    if manifest is not None and len(manifest.get("targets", [])) == 1:
        target = manifest["targets"][0]
        excluded = set(target.get("confirmed_excluded_series_ids") or [])
        consistency = []
        for panel in target.get("panels", []):
            for series in panel.get("series", []):
                for point in series.get("points", []):
                    if not _finite(point.get("x_value")) or not _finite(point.get("y_value")):
                        continue
                    hits = rows_within(rows, point["x_value"], point["y_value"])
                    in_excel = len(hits) >= 1
                    if series.get("series_id") in excluded:
                        if in_excel:
                            failures.append({"kind": "excel_consistency", "panel": panel.get("label", ""),
                                             "series": series["name"], "point_id": point.get("point_id"),
                                             "detail": "被排除系列的点出现在 Sheet1（过滤失效）"})
                    elif not in_excel:
                        failures.append({"kind": "excel_consistency", "panel": panel.get("label", ""),
                                         "series": series["name"], "point_id": point.get("point_id"),
                                         "detail": f"工程可导出点未出现在 Sheet1（x={point['x_value']} y={point['y_value']}）"})
                    consistency.append({"point_id": point.get("point_id"), "series": series["name"],
                                        "excluded": series.get("series_id") in excluded, "in_excel": in_excel})
        report["project_excel_consistency"] = consistency

    report["sheet1_objects"] = object_reports
    report["sheet1_data_rows"] = len(rows)
    report["passed"] = sub_project["passed"] and not failures
    return report


# ---------------------------------------------------------------- CLI

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("stage", choices=["project", "excel"])
    parser.add_argument("--truth", type=Path, required=True, help="独立真值 JSON（f01-batch-truth/1）")
    parser.add_argument("--project", type=Path, required=True, help="被测 .sfeproj/.json 工程（只读）")
    parser.add_argument("--xlsx", type=Path, help="实际导出的 xlsx（excel stage 必填）")
    args = parser.parse_args(argv)
    report = None
    try:
        truth = load_truth(args.truth)
        if args.stage == "excel":
            if args.xlsx is None:
                raise GateError("excel stage 需要 --xlsx 指定实际导出文件")
            report = excel_report(truth, args.project, args.xlsx)
        else:
            report = project_report(truth, args.project)
    except GateError as exc:
        report = {"stage": args.stage, "passed": False,
                  "failures": [{"kind": "bad_input", "detail": str(exc)}],
                  "limitation": LIMITATION}
    except (KeyError, TypeError, ValueError) as exc:
        # 兜底：任何未预校验的必填字段缺失/类型错误都转结构化失败，不裸崩溃
        report = {"stage": args.stage, "passed": False,
                  "failures": [{"kind": "bad_input",
                                "detail": f"验收输入不完整或类型错误: {exc!r}"}],
                  "limitation": LIMITATION}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
