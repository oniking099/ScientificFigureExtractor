"""F01 本批最小验收门反例：真值驱动的工程/Excel 逐对象对照与坏输入拒绝。

反例工件全部由真值文件合成（tmp_path 内），不复制真实工程；
真实工件的只读核验在开发侧证据目录单独执行，不入 pytest。
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from scripts.validate_f01_batch import (GateError, excel_report, load_truth,
                                        main, project_report)

FIXTURES = Path(__file__).resolve().parents[1] / "tests/fixtures/v4_review/f01_gate"
TRUTH_PATHS = {"A": FIXTURES / "r03_a_five_points.json",
               "D": FIXTURES / "r03_d_five_points.json"}


def load(case: str) -> dict:
    return load_truth(TRUTH_PATHS[case])


# ---------------------------------------------------------------- 合成工件构造

def build_project(truth: dict, corruption: str | None = None) -> dict:
    expected = truth["expected"]
    dpi = 300.0
    scale = dpi / 72.0
    transform = {"page_no": 1, "bbox_pt": [0.0, 0.0, 240.0, 220.0], "dpi": dpi,
                 "clip_pt": [0.0, 0.0, 240.0, 220.0], "sub_origin": [0.0, 0.0], "sub_scale": 1.0}
    panel = {"panel_id": "p0", "label": "main", "series": [], "axis_groups": [], "warnings": []}
    bind = expected["series_bind_to"]
    bind_axis = next(a for a in expected["axes"]
                     if a["role"] == bind["role"] and a.get("side") == bind.get("side")
                     and sorted(a["tick_values"]) == sorted(bind["tick_values"]))
    for axis in expected["axes"]:
        panel["axis_groups"].append({
            "group_id": f"g-{axis['axis_id']}", "role": axis["role"],
            "side": axis.get("side", ""), "model_type": "linear",
            "ticks": [{"text": str(v), "value": float(v), "pixel": 0}
                      for v in axis["tick_values"]]})
    series = [{"series_id": f"s{i}", "name": f"Series {i + 1}",
               "axis_group_id": f"g-{bind_axis['axis_id']}", "points": []}
              for i in range(expected["series_count"])]
    for obj in expected["objects"]:
        series[obj.get("series_index", 0)]["points"].append({
            "point_id": f"pt-{obj['object_id']}", "pixel_x": obj["x_pt"] * scale,
            "pixel_y": obj["y_pt"] * scale, "x_value": obj["x_value"],
            "y_value": obj["y_value"], "review_state": "AUTO_PASSED", "extra": {}})
    panel["series"] = series
    project = {"document_hash": truth["source"]["pdf_sha256"],
               "targets": [{"target_id": "t0", "page_no": 1, "transform": transform,
                            "non_metric_series": [], "panels": [panel]}]}
    points = series[0]["points"]
    if corruption == "miss_plus_duplicate":        # 等数量：一漏一重
        points.pop(0)
        points.append(json.loads(json.dumps(points[0])))
    elif corruption == "extra_point":
        points.append(json.loads(json.dumps(points[0])))
    elif corruption == "miss_point":
        points.pop(0)
    elif corruption == "position_shift":
        points[0]["pixel_x"] += 1.0 * scale
    elif corruption == "value_shift":
        points[0]["y_value"] += 1
    elif corruption == "wrong_axis_binding":
        other_y = [a for a in expected["axes"] if a["role"] == "y"
                   and a["axis_id"] != bind_axis["axis_id"]]
        series[0]["axis_group_id"] = (f"g-{other_y[0]['axis_id']}" if other_y
                                      else "nonexistent-axis")
    elif corruption == "axis_tick_drift":
        panel["axis_groups"][0]["ticks"][0]["value"] = 99.0
    elif corruption == "suggest_delete":
        points[0]["extra"]["suggest_delete"] = True
    elif corruption == "series_split":
        panel["series"].append({"series_id": "s-extra", "name": "Series 2",
                                "axis_group_id": f"g-{bind_axis['axis_id']}",
                                "points": [points.pop()]})
    elif corruption == "sub_frame":
        transform["sub_origin"], transform["sub_scale"] = [5.0, 5.0], 2.0
    elif corruption == "hash_mismatch":
        project["document_hash"] = "0" * 64
    elif corruption is not None:
        raise AssertionError(f"unknown corruption {corruption}")
    return project


def write_project(path: Path, project: dict, as_zip: bool = True) -> Path:
    if as_zip:
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("manifest.json", json.dumps(project, ensure_ascii=False))
        return path
    path.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    return path


def build_xlsx(truth: dict, path: Path, rows_override=None, drop_x_header=False,
               sheet_name=None, first_series_name=None) -> Path:
    from openpyxl import Workbook

    spec, expected = truth["excel"], truth["expected"]
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = sheet_name or spec["sheet"]
    sheet["A1"] = "control"
    header = ["n(leaves)", spec.get("series_header", "treatment"), spec["x_header"],
              spec["metric_header_default"], spec["metric_header_default"] + "-error"]
    if drop_x_header:
        header[2] = "not-x"
    for column, name in enumerate(header, 1):
        sheet.cell(row=spec["header_row"], column=column, value=name)
    if rows_override is None:
        rows_override = []
        series_names = expected.get("series_names") or ["Series 1"]
        for index, obj in enumerate(expected["objects"]):
            x = obj["x_value"]
            x_cell = f"{x:g}" if isinstance(x, float) and x % 1 else x
            name = (first_series_name if first_series_name is not None
                    else series_names[obj.get("series_index", 0)]) if index == 0 else None
            rows_override.append((name, x_cell, obj["y_value"]))
    row_index = spec["header_row"] + 1
    for treatment, x_cell, y_cell in rows_override:
        sheet.cell(row=row_index, column=2, value=treatment)
        sheet.cell(row=row_index, column=3, value=x_cell)
        sheet.cell(row=row_index, column=4, value=y_cell)
        row_index += 1
    workbook.save(path)
    return path


# ---------------------------------------------------------------- 真值文件

@pytest.mark.parametrize("case, axis_count", [("A", 2), ("D", 3)])
def test_truth_files_valid(case, axis_count):
    truth = load(case)
    assert len(truth["expected"]["objects"]) == 5
    assert len(truth["expected"]["axes"]) == axis_count
    assert truth["tolerances"]["position_pt"] == 0.03
    assert truth["tolerances"]["value"] == 0.003


def _truth_variant(tmp_path, **overrides):
    truth = json.loads(TRUTH_PATHS["A"].read_text(encoding="utf-8"))
    truth.update(overrides)
    path = tmp_path / "truth.json"
    path.write_text(json.dumps(truth, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.mark.parametrize("overrides", [
    {"schema": "wrong"},
    {"source": {}},
    {"tolerances": {"position_pt": 0.03}},
    {"expected": {"objects": [], "axes": [{"role": "x", "tick_values": [1]}],
                  "series_bind_to": {"role": "x", "tick_values": [1]}}},
    {"expected": {"objects": [{"object_id": "o", "x_pt": 1, "y_pt": 1}],
                  "axes": [{"role": "x", "tick_values": [1]}],
                  "series_bind_to": {"role": "x", "tick_values": [1]}}},
    {"expected": {"objects": [{"object_id": "o", "x_pt": 1, "y_pt": 1, "x_value": 1, "y_value": "bad"}],
                  "axes": [{"role": "x", "tick_values": [1]}],
                  "series_bind_to": {"role": "x", "tick_values": [1]}}},
])
def test_truth_loader_rejects_invalid(tmp_path, overrides):
    with pytest.raises(GateError):
        load_truth(_truth_variant(tmp_path, **overrides))


def test_truth_loader_rejects_missing_file(tmp_path):
    with pytest.raises(GateError):
        load_truth(tmp_path / "absent.json")


# ---------------------------------------------------------------- project 门

@pytest.mark.parametrize("case", ["A", "D"])
@pytest.mark.parametrize("as_zip", [True, False])
def test_project_control_passes(tmp_path, case, as_zip):
    path = write_project(tmp_path / "control.sfeproj" if as_zip else tmp_path / "control.json",
                         build_project(load(case)), as_zip)
    report = project_report(load(case), path)
    assert report["passed"], report["failures"]
    assert report["input_binding"]["match"] is True


@pytest.mark.parametrize("case", ["A", "D"])
@pytest.mark.parametrize("corruption, kinds", [
    ("miss_plus_duplicate", {"object_match"}),
    ("extra_point", {"object_match", "extra_points"}),
    ("miss_point", {"object_match"}),
    ("position_shift", {"object_match"}),
    ("value_shift", {"object_value"}),
    ("wrong_axis_binding", {"series_binding"}),
    ("axis_tick_drift", {"axis_set"}),
    ("suggest_delete", {"false_delete_flag"}),
    ("series_split", {"series_count", "object_series"}),
    ("sub_frame", {"bad_input"}),
    ("hash_mismatch", {"input_binding"}),
])
def test_project_rejects_corruptions(tmp_path, case, corruption, kinds):
    truth = load(case)
    path = write_project(tmp_path / "corrupt.sfeproj", build_project(truth, corruption))
    report = project_report(truth, path)
    assert report["passed"] is False
    actual_kinds = {failure["kind"] for failure in report["failures"]}
    assert actual_kinds & kinds, f"{corruption}: {report['failures']}"


def test_project_rejects_bad_inputs(tmp_path):
    truth = load("A")
    missing = tmp_path / "absent.sfeproj"
    assert project_report(truth, missing)["failures"][0]["kind"] == "bad_input"

    empty = tmp_path / "empty.sfeproj"
    empty.write_bytes(b"")
    assert project_report(truth, empty)["failures"][0]["kind"] == "bad_input"

    corrupt = tmp_path / "corrupt.sfeproj"
    corrupt.write_bytes(b"PK\x03\x04 not a real zip")
    assert project_report(truth, corrupt)["failures"][0]["kind"] == "bad_input"

    no_targets = tmp_path / "no_targets.json"
    no_targets.write_text("{}", encoding="utf-8")
    assert project_report(truth, no_targets)["failures"][0]["kind"] == "bad_input"

    empty_targets = tmp_path / "empty_targets.json"
    empty_targets.write_text('{"targets": []}', encoding="utf-8")
    assert project_report(truth, empty_targets)["failures"][0]["kind"] == "bad_input"

    multi_targets = tmp_path / "multi.json"
    project = build_project(truth)
    project["targets"].append(json.loads(json.dumps(project["targets"][0])))
    multi_targets.write_text(json.dumps(project), encoding="utf-8")
    report = project_report(truth, multi_targets)
    assert report["passed"] is False
    assert report["failures"][0]["kind"] == "target_count"


# ---------------------------------------------------------------- excel 门

@pytest.mark.parametrize("case", ["A", "D"])
def test_excel_control_passes(tmp_path, case):
    truth = load(case)
    project = write_project(tmp_path / "control.sfeproj", build_project(truth))
    xlsx = build_xlsx(truth, tmp_path / "control.xlsx")
    report = excel_report(truth, project, xlsx)
    assert report["passed"], report["failures"]
    assert report["project_gate_passed"] is True
    assert report["sheet1_data_rows"] == 5


@pytest.mark.parametrize("case", ["A", "D"])
def test_excel_rejects_empty_sheet_while_project_valid(tmp_path, case):
    """02_A 漏导形态的合成复刻：工程 5 点正确、Sheet1 0 数据行。"""
    truth = load(case)
    project = write_project(tmp_path / "control.sfeproj", build_project(truth))
    xlsx = build_xlsx(truth, tmp_path / "empty.xlsx", rows_override=[])
    report = excel_report(truth, project, xlsx)
    assert report["passed"] is False
    assert report["project_gate_passed"] is True      # 工程层正确
    kinds = {f["kind"] for f in report["failures"]}
    assert "excel_missing_object" in kinds             # 独立真值侧点名漏导
    assert all(obj["passed"] is False for obj in report["sheet1_objects"])


@pytest.mark.parametrize("case", ["A", "D"])
@pytest.mark.parametrize("mode", ["wrong_value", "extra_row", "drop_x_header"])
def test_excel_rejects_corrupt_sheets(tmp_path, case, mode):
    truth = load(case)
    project = write_project(tmp_path / "control.sfeproj", build_project(truth))
    rows = [("Series 1", 1.025, 3.8333333333333335), (None, 1.05, 2.5),
            (None, 2.025, 3.2666666666666666), (None, 3.075, 1.5), (None, 4.05, 3.0)]
    if mode == "wrong_value":
        rows[0] = ("Series 1", 1.025, 99.0)
    elif mode == "extra_row":
        rows.append((None, 9.9, 9.9))
    xlsx = build_xlsx(truth, tmp_path / f"{mode}.xlsx", rows_override=rows,
                      drop_x_header=(mode == "drop_x_header"))
    report = excel_report(truth, project, xlsx)
    assert report["passed"] is False
    kinds = {f["kind"] for f in report["failures"]}
    if mode == "wrong_value":
        assert "excel_missing_object" in kinds         # 真值对象错值未出现
    elif mode == "extra_row":
        assert kinds == {"excel_extra_rows"}
    else:
        assert kinds == {"excel_header"}


@pytest.mark.parametrize("case", ["A", "D"])
def test_excel_rejects_bad_files(tmp_path, case):
    truth = load(case)
    project = write_project(tmp_path / "control.sfeproj", build_project(truth))
    assert excel_report(truth, project, tmp_path / "absent.xlsx")["failures"][0]["kind"] == "bad_input"

    corrupt = tmp_path / "corrupt.xlsx"
    corrupt.write_bytes(b"not an excel file")
    assert excel_report(truth, project, corrupt)["failures"][0]["kind"] == "bad_input"

    renamed = build_xlsx(truth, tmp_path / "renamed.xlsx", sheet_name="NotSheet1")
    report = excel_report(truth, project, renamed)
    assert report["passed"] is False
    assert report["failures"][0]["kind"] == "bad_input"


@pytest.mark.parametrize("case", ["A", "D"])
def test_excel_rejects_wrong_series_in_first_data_row(tmp_path, case):
    """补验缺口1：Sheet1 组首行系列名错误而 X/Y 正确，必须 FAIL（错归属）。"""
    truth = load(case)
    project = write_project(tmp_path / "control.sfeproj", build_project(truth))
    xlsx = build_xlsx(truth, tmp_path / "wrong_series.xlsx", first_series_name="WRONG SERIES")
    report = excel_report(truth, project, xlsx)
    assert report["passed"] is False
    kinds = {f["kind"] for f in report["failures"]}
    assert "excel_wrong_series" in kinds


@pytest.mark.parametrize("case", ["A", "D"])
@pytest.mark.parametrize("mode", ["blank_after_first", "repeat_name"])
def test_excel_series_column_formats_not_misjudged(tmp_path, case, mode):
    """正式导出规则：组首行写系列名、后续行留空（空不得误判）；重复同名放行。"""
    truth = load(case)
    project = write_project(tmp_path / "control.sfeproj", build_project(truth))
    series_names = truth["expected"].get("series_names") or ["Series 1"]
    rows = []
    for index, obj in enumerate(truth["expected"]["objects"]):
        x = obj["x_value"]
        x_cell = f"{x:g}" if isinstance(x, float) and x % 1 else x
        name = series_names[obj.get("series_index", 0)] if (
            index == 0 or mode == "repeat_name") else None
        rows.append((name, x_cell, obj["y_value"]))
    xlsx = build_xlsx(truth, tmp_path / f"{mode}.xlsx", rows_override=rows)
    report = excel_report(truth, project, xlsx)
    assert report["passed"], report["failures"]


def _truth_without(tmp_path, mutate) -> Path:
    truth = json.loads(TRUTH_PATHS["A"].read_text(encoding="utf-8"))
    mutate(truth)
    path = tmp_path / "truth.json"
    path.write_text(json.dumps(truth, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.mark.parametrize("label, mutate", [
    ("panel_count", lambda t: t["expected"].pop("panel_count", None)),
    ("series_count", lambda t: t["expected"].pop("series_count", None)),
    ("series_names", lambda t: t["expected"].pop("series_names", None)),
    ("series_header", lambda t: t["excel"].pop("series_header", None)),
    ("axis_role", lambda t: t["expected"]["axes"][0].pop("role", None)),
    ("axis_ticks", lambda t: t["expected"]["axes"][0].pop("tick_values", None)),
    ("bind_role", lambda t: t["expected"]["series_bind_to"].pop("role", None)),
    ("bind_ticks", lambda t: t["expected"]["series_bind_to"].pop("tick_values", None)),
])
def test_cli_truth_missing_required_field_fails_structured(tmp_path, capsys, label, mutate):
    """补验缺口2：真值缺任一必填字段 → 结构化 JSON 失败 + 退出码 1，不裸崩溃。"""
    truth_path = _truth_without(tmp_path, mutate)
    project = write_project(tmp_path / "control.sfeproj", build_project(load("A")))
    code = main(["project", "--truth", str(truth_path), "--project", str(project)])
    assert code == 1, label
    payload = json.loads(capsys.readouterr().out)
    assert payload["passed"] is False, label
    assert payload["failures"] and payload["failures"][0]["kind"] == "bad_input", label


# ---------------------------------------------------------------- CLI 退出码

def test_cli_exit_codes(tmp_path, capsys):
    truth_path = TRUTH_PATHS["A"]
    truth = load("A")
    project = write_project(tmp_path / "control.sfeproj", build_project(truth))
    xlsx = build_xlsx(truth, tmp_path / "control.xlsx")
    assert main(["project", "--truth", str(truth_path), "--project", str(project)]) == 0
    capsys.readouterr()
    assert main(["excel", "--truth", str(truth_path), "--project", str(project),
                 "--xlsx", str(xlsx)]) == 0
    capsys.readouterr()
    empty = build_xlsx(truth, tmp_path / "empty.xlsx", rows_override=[])
    assert main(["excel", "--truth", str(truth_path), "--project", str(project),
                 "--xlsx", str(empty)]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["passed"] is False
    assert any(f["kind"] == "excel_missing_object" for f in payload["failures"])


def test_cli_requires_xlsx_for_excel_stage(tmp_path, capsys):
    truth = load("A")
    project = write_project(tmp_path / "control.sfeproj", build_project(truth))
    code = main(["excel", "--truth", str(TRUTH_PATHS["A"]), "--project", str(project)])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["failures"][0]["kind"] == "bad_input"
