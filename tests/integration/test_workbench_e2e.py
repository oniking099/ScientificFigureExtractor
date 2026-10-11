"""工作台引擎端到端（真实 OCR，无 LLM）+ 审计 + 导出 v2 + CLI（P5/P11/P12/P13）。

对应验收场景 1/7（第五十节）：PDF → 人工框选 → 图表 → XY 定标 → 点 → 导出，
全程 LLM 关闭。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.generator import ChartFactory  # noqa: E402

import cv2  # noqa: E402
import pymupdf as fitz  # noqa: E402

from app.core.compute_manager import ComputeManager  # noqa: E402
from app.core.config_manager import ConfigManager  # noqa: E402
from app.ocr.ocr_engine import NullOCREngine, get_ocr_engine  # noqa: E402
from app.workbench.engine import WorkbenchEngine  # noqa: E402
from app.workbench.llm_audit import LLM_DEPENDENCIES, LLMAudit, core_llm_free  # noqa: E402
from app.workbench.models import ReviewState, SelectionMethod  # noqa: E402


def _chart_pdf(tmp_path: Path):
    factory = ChartFactory()
    canvas, gt = factory.line_chart(
        [0, 2, 4, 6, 8, 10],
        [("A", [1.0, 3.5, 2.2, 5.1, 4.3, 6.0], {"color": "tab:blue", "marker": "o"}),
         ("B", [0.5, 1.2, 1.8, 2.4, 3.0, 3.6], {"color": "tab:red", "marker": "s", "linestyle": "--"})],
    )
    png = tmp_path / "chart.png"
    cv2.imwrite(str(png), canvas[..., ::-1])
    doc = fitz.open()
    page = doc.new_page(width=480, height=400)
    page.insert_text((20, 25), "Figure 1. Synthetic response curve for testing.")
    page.insert_image(fitz.Rect(20, 40, 460, 360), filename=str(png))
    pdf = tmp_path / "paper.pdf"
    doc.save(str(pdf))
    doc.close()
    return pdf, gt


@pytest.fixture(scope="module")
def engine():
    ocr = get_ocr_engine(ComputeManager("cpu"), ConfigManager())
    if isinstance(ocr, NullOCREngine):
        pytest.skip("PaddleOCR 不可用")
    return WorkbenchEngine(ocr_provider=lambda: ocr)


def test_manual_selection_to_points(engine, tmp_path):
    """场景 1：人工框选 → 只处理该区域 → 自动定标 → 自动取点（无 LLM）。"""
    pdf, gt = _chart_pdf(tmp_path)
    engine.load_document(pdf)

    # 人工框选（page pt）：图所在区域
    target = engine.create_manual_target(1, (25.0, 45.0, 455.0, 355.0), kind="chart")
    assert target.selection_method == SelectionMethod.MANUAL
    # 高 DPI 重渲染（非屏幕截图）
    image = engine.get_analysis_image(target)
    assert image.shape[1] == pytest.approx(430 * 300 / 72, abs=6)

    engine.analyze_target(target)
    assert len(target.panels) >= 1
    panel = target.panels[0]
    # 自动定标
    x_group = panel.group("x")
    y_group = panel.group("y")
    assert x_group and len(x_group.ticks) >= 3
    assert y_group and y_group.confidence > 0.3
    # 自动取点
    points = [p for s in panel.series for p in s.points]
    assert len(points) >= 10, f"点数 {len(points)}"
    # 数值正确性（GT 对照）
    y_range = gt.axes["y"]["ylim"][1] - gt.axes["y"]["ylim"][0]
    matched = 0
    for point in points:
        for gp in gt.series[0]["points"] + gt.series[1]["points"]:
            if abs(point.x_value - gp["x"]) < 0.3 and abs(point.y_value - gp["y"]) <= 0.04 * y_range + 0.1:
                matched += 1
                break
    assert matched >= 8, f"匹配 GT {matched}/{len(points)}"
    # 机器原始值已快照
    assert all(p.original_y_value is not None for p in points)


def test_axis_edit_recalc_flow(engine, tmp_path):
    """场景 3：改 Tick → 立即重拟合 → 所有点更新。"""
    pdf, _ = _chart_pdf(tmp_path)
    engine.load_document(pdf)
    target = engine.create_manual_target(1, (25.0, 45.0, 455.0, 355.0))
    engine.analyze_target(target)
    panel = target.panels[0]
    y_group = panel.group("y")
    point = panel.series[0].points[0]
    y_before = point.y_value
    # 用户改一个 tick 值
    y_group.ticks[0].value *= 2
    y_group.ticks[0].text = f"{y_group.ticks[0].value:g}"
    y_group.ticks[0].source = "manual"
    engine.recalc.refit_axis_group(y_group)
    engine.recalc.recompute_panel(panel)
    assert panel.series[0].points[0].y_value != pytest.approx(y_before)


def test_auto_discover_entry(engine, tmp_path):
    """入口 B：机器自动发现（未框选时）。"""
    pdf, _ = _chart_pdf(tmp_path)
    engine.load_document(pdf)
    targets = engine.auto_discover(1)
    assert targets, "应发现 Figure 1"
    assert all(t.selection_method == SelectionMethod.AUTO for t in targets)
    manual_and_auto = [t.selection_method for t in engine.auto_discover(1)]
    assert "AUTO" in manual_and_auto


def test_llm_audit_and_dependencies():
    """P11：核心零依赖声明 + 审计记录 + 失败降级。"""
    assert core_llm_free()
    assert LLM_DEPENDENCIES["Axis Calibration"] == "NO"
    assert LLM_DEPENDENCIES["Marker Detection"] == "NO"
    assert LLM_DEPENDENCIES["Error Type Interpretation"] == "OPTIONAL"

    audit = LLMAudit()

    class FakeResolver:
        enabled = True
        _base_url = "http://fake/v1"
        _model = "m1"

        def resolve_error_type(self, texts):
            return "SEM"

    result = audit.audit(FakeResolver(), "resolve_error_type", ["mean ± SEM"], used_for="error_type")
    assert result == "SEM"
    summary = audit.summary()
    assert summary["total_calls"] == 1 and summary["enabled_steps"]

    # 失败 → None，不抛出（第四十九节）
    class Broken:
        enabled = True
        _base_url = "x"
        _model = "m"

        def resolve_error_type(self, texts):
            raise RuntimeError("API down")

    assert audit.audit(Broken(), "resolve_error_type", ["x"], used_for="error_type") is None
    assert audit.summary()["failed_calls"] == 1

    # 禁用 → 不调用
    audit2 = LLMAudit()

    class Disabled:
        enabled = False

    assert audit2.audit(Disabled(), "resolve_error_type", ["x"]) is None
    assert audit2.status_text(False).startswith("当前使用纯算法模式")


def test_export_workbench_five_sheets(engine, tmp_path):
    """P12：Excel 五 sheet + 图像 + 工程 JSON。"""
    from app.io.exporter import export_workbench
    from app.workbench.models import WorkbenchProject

    pdf, _ = _chart_pdf(tmp_path)
    engine.load_document(pdf)
    target = engine.create_manual_target(1, (25.0, 45.0, 455.0, 355.0))
    engine.analyze_target(target)
    # 模拟一次人工修正
    panel = target.panels[0]
    point = panel.series[0].points[0]
    point.y_value += 0.5
    point.review_state = ReviewState.MANUAL_CORRECTED
    point.correction_reason = "测试修正"

    project = WorkbenchProject(document_path=str(pdf), document_hash="x",
                               corrections_log=[{
                                   "target_id": target.target_id, "panel": panel.label,
                                   "series": panel.series[0].name, "point_id": point.point_id,
                                   "field": "y_value", "original": point.original_y_value,
                                   "corrected": point.y_value, "reason": "测试修正",
                                   "timestamp": 1.0,
                               }])
    project.targets.append(target)

    out = tmp_path / "export"
    outputs = export_workbench(project, engine, out)
    from openpyxl import load_workbook

    workbook = load_workbook(outputs["xlsx"])
    for sheet in ("Raw_Auto_Result", "Final_Confirmed_Result", "Corrections",
                  "Warnings", "Traceability"):
        assert sheet in workbook.sheetnames
    raw = workbook["Raw_Auto_Result"]
    assert raw.max_row >= 10
    final = workbook["Final_Confirmed_Result"]
    corrected_row = [r for r in final.iter_rows(min_row=2, values_only=True)
                     if r[7] == "MANUAL_CORRECTED"]
    assert corrected_row, "人工修正应出现在 Final（区分 Raw）"
    trace = workbook["Traceability"]
    first = list(trace.iter_rows(min_row=2, max_row=2, values_only=True))[0]
    assert first[0] == "paper.pdf" and first[1] == 1     # 文档/页可溯
    assert "MANUAL" in first[2]                          # 选择方式可溯
    # 图像与工程文件
    assert Path(outputs["project"]).exists()
    assert Path(outputs[f"crop:{target.target_id}"]).exists()
    assert Path(outputs[f"overlay:{target.target_id}"]).exists()
    # 工程可重新加载（corrections 保留）
    saved = json.loads(Path(outputs["project"]).read_text(encoding="utf-8"))
    assert saved["corrections_log"][0]["reason"] == "测试修正"


def test_cli_auto_mode(tmp_path, monkeypatch):
    """P13：CLI 无界面 AUTO 模式（无 LLM）。"""
    pdf, _ = _chart_pdf(tmp_path)
    from app import cli

    out = tmp_path / "cli_out"
    code = cli.main([str(pdf), "--out", str(out), "--pages", "1"])
    assert code == 0
    assert (out / "cli_results.xlsx").exists()
