"""重构测试：文档层（P2）、数据模型与坐标变换（P4）、局部重算（P9）。"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.generator import ChartFactory  # noqa: E402

import pymupdf as fitz  # noqa: E402

from app.io.document import Document  # noqa: E402
from app.workbench.models import (  # noqa: E402
    AxisGroup, AxisTick, CropTransform, DataPoint, ExtractionTarget, Panel,
    ReviewState, Series, WorkbenchProject, ViewTransform,
)
from app.workbench.recalc import RecalcEngine, axis_model_of  # noqa: E402


def _pdf_with_chart(tmp_path: Path):
    factory = ChartFactory()
    canvas, gt = factory.line_chart(
        [0, 2, 4, 6, 8, 10],
        [("A", [1.0, 3.5, 2.2, 5.1, 4.3, 6.0], {"color": "tab:blue", "marker": "o"}),
         ("B", [0.5, 1.2, 1.8, 2.4, 3.0, 3.6], {"color": "tab:red", "marker": "s", "linestyle": "--"})],
    )
    import cv2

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


# ---------------------------------------------------------------- Document（P2）

def test_document_render_and_search(tmp_path):
    pdf, _ = _pdf_with_chart(tmp_path)
    document = Document(pdf)
    assert document.page_count == 1
    # 三图像分离：显示低 DPI / 分析高 DPI 互不影响
    view_image = document.render_page(1, dpi=96)
    analysis_image = document.render_page(1, dpi=300)
    assert abs(view_image.shape[1] / analysis_image.shape[1] - 96 / 300) < 0.02

    hits = document.search("Synthetic")
    assert hits and hits[0].page == 1
    captions = document.figure_captions()
    assert any("Figure 1" in c.text for c in captions)
    document.close()


def test_document_crop_high_dpi(tmp_path):
    """框选后按原始坐标高分辨率重渲染（第六节）。"""
    pdf, _ = _pdf_with_chart(tmp_path)
    document = Document(pdf)
    bbox_pt = (30.0, 50.0, 450.0, 350.0)
    crop = document.render_crop(1, bbox_pt, dpi=300)
    expected_w = (450 - 30) * 300 / 72
    assert abs(crop.shape[1] - expected_w) < 4
    # 非屏幕截图：分辨率与 DPI 一致
    assert crop.shape[1] > 1500
    document.close()


def test_docx_input_fallback_render(tmp_path):
    """DOCX：无 Word 时走内置渲染（文本+图片页面化）。"""
    from docx import Document as DocxDocument

    docx_path = tmp_path / "test.docx"
    doc = DocxDocument()
    doc.add_paragraph("Figure 1. Test paragraph for docx rendering.")
    doc.save(str(docx_path))

    document = Document(docx_path)
    assert document.page_count >= 1
    text = document.page_text(1)
    assert "Test paragraph" in text
    document.close()


# ---------------------------------------------------------------- 模型（P4）

def test_crop_transform_roundtrip():
    transform = CropTransform(page_no=1, bbox_pt=(100, 80, 400, 360), dpi=300)
    x_px, y_px = transform.page_to_analysis(200.5, 150.25)
    x_pt, y_pt = transform.analysis_to_page(x_px, y_px)
    assert (x_pt, y_pt) == pytest.approx((200.5, 150.25), abs=1e-6)


def test_model_serialization_roundtrip(tmp_path):
    pdf = tmp_path / "a.pdf"
    with fitz.open() as document:
        document.new_page()
        document.save(pdf)
    project = WorkbenchProject(document_path=str(pdf), mode="SEMI_AUTO")
    target = ExtractionTarget(page_no=7, bbox_pt=(1, 2, 3, 4), kind="chart",
                              selection_method="MANUAL", analysis_dpi=300)
    panel = Panel(label="a", bbox_analysis=(0, 0, 100, 80))
    x_group = AxisGroup(role="x", side="bottom", model_type="linear",
                        model_params={"a": 0.5, "b": -10}, confidence=0.9)
    x_group.ticks = [AxisTick(pixel=100, value=0, text="0"),
                     AxisTick(pixel=200, value=5, text="5")]
    y_group = AxisGroup(role="y", side="right", model_type="log10",
                        model_params={"a": -0.01, "b": 3}, confidence=0.8)
    panel.axis_groups = [x_group, y_group]
    series = Series(name="PM2.5", axis_group_id=y_group.group_id, color_bgr=(1, 2, 3))
    series.points = [DataPoint(pixel_x=120, pixel_y=50, x_value=10, y_value=99.5,
                               original_y_value=99.5, review_state=ReviewState.PENDING)]
    panel.series = [series]
    target.panels = [panel]
    project.targets = [target]
    project.corrections_log.append({"field": "y", "original": 99.5, "corrected": 98.0,
                                    "reason": "人工修正"})

    from app.workbench.project_store import load_project, save_project

    path = save_project(project, tmp_path_cache())
    loaded = load_project(path)
    assert loaded.targets[0].selection_method == "MANUAL"
    panel2 = loaded.targets[0].panels[0]
    assert panel2.series[0].points[0].original_y_value == 99.5   # 原始值保留
    assert panel2.series[0].axis_group_id == y_group.group_id
    assert panel2.group("y", "right").model_type == "log10"       # 双 Y 轴结构
    assert loaded.corrections_log[0]["corrected"] == 98.0


def tmp_path_cache() -> Path:
    import tempfile

    return Path(tempfile.mkdtemp()) / "t.sfeproj"


# ---------------------------------------------------------------- 重算（P9）

def _panel_with_linear_axes():
    """Y 轴按真实图像方向：像素向下增大、数值向下减小（100px→20, 200px→0）。"""
    panel = Panel(label="main")
    x_group = AxisGroup(role="x", side="bottom")
    x_group.ticks = [AxisTick(pixel=100, value=0, text="0"),
                     AxisTick(pixel=200, value=10, text="10")]
    y_group = AxisGroup(role="y", side="left")
    y_group.ticks = [AxisTick(pixel=100, value=20, text="20"),
                     AxisTick(pixel=200, value=0, text="0")]
    engine = RecalcEngine()
    engine.refit_axis_group(x_group)
    engine.refit_axis_group(y_group)
    panel.axis_groups = [x_group, y_group]
    series = Series(name="S", axis_group_id=y_group.group_id)
    series.points = [DataPoint(pixel_x=150, pixel_y=150)]
    panel.series = [series]
    return panel, x_group, y_group, engine


def test_recalc_linear_mapping():
    panel, x_group, y_group, engine = _panel_with_linear_axes()
    engine.recompute_panel(panel)
    point = panel.series[0].points[0]
    # x: 100px→0, 200px→10 ⇒ 150px→5；y: 100px→20, 200px→0 ⇒ 150px→10
    assert point.x_value == pytest.approx(5.0)
    assert point.y_value == pytest.approx(10.0)


def test_recalc_after_tick_edit():
    """用户改一个 Tick 值 → 重拟合 → 所有点立即更新（第三十二节）。"""
    panel, x_group, y_group, engine = _panel_with_linear_axes()
    engine.recompute_panel(panel)
    assert panel.series[0].points[0].y_value == pytest.approx(10.0)
    # 用户把上端刻度（100px 的 20）改成 30：斜率变化，150px 由 10 → 15
    y_group.ticks[0].value = 30.0
    y_group.ticks[0].text = "30"
    y_group.ticks[0].source = "manual"
    engine.refit_axis_group(y_group)
    engine.recompute_panel(panel)
    point = panel.series[0].points[0]
    assert point.y_value == pytest.approx(15.0)



def test_recalc_errorbars():
    panel, _x, _y, engine = _panel_with_linear_axes()
    point = panel.series[0].points[0]
    point.error_pixel_upper = 100  # 误差上端像素
    point.error_pixel_lower = 200
    engine.recompute_panel(panel)
    assert point.error is point.error_lower is point.error_upper is None
    assert point.error_pixel_upper is point.error_pixel_lower is None
    assert point.extra["error_review_reason"]


def test_recalc_log10_axis():
    panel = Panel(label="m")
    y_group = AxisGroup(role="y", side="left")
    y_group.ticks = [
        AxisTick(pixel=100, value=1, text="1"),
        AxisTick(pixel=200, value=10, text="10"),
        AxisTick(pixel=300, value=100, text="100"),
        AxisTick(pixel=400, value=1000, text="1000"),
    ]
    engine = RecalcEngine()
    engine.refit_axis_group(y_group)
    assert y_group.model_type == "log10"
    panel.axis_groups = [y_group]
    series = Series(name="S", axis_group_id=y_group.group_id)
    series.points = [DataPoint(pixel_x=10, pixel_y=250)]
    panel.series = [series]
    engine.recompute_panel(panel)
    assert panel.series[0].points[0].y_value == pytest.approx(31.62, rel=0.01)  # 10^1.5


def test_recalc_series_axis_switch():
    """双 Y 轴：系列换到 Y2 → 仅该系列用 Y2 换算（第三十二节）。"""
    panel, _x, y1, engine = _panel_with_linear_axes()
    y2 = AxisGroup(role="y", side="right")
    y2.ticks = [AxisTick(pixel=100, value=0, text="0"),
                AxisTick(pixel=200, value=200, text="200")]
    engine.refit_axis_group(y2)
    panel.axis_groups.append(y2)
    series_b = Series(name="B", axis_group_id=y2.group_id)
    series_b.points = [DataPoint(pixel_x=150, pixel_y=150)]
    panel.series.append(series_b)
    engine.recompute_panel(panel)
    assert panel.series[0].points[0].y_value == pytest.approx(10.0)   # Y1
    assert panel.series[1].points[0].y_value == pytest.approx(100.0)  # Y2: 100px→0, 200px→200 ⇒ 150px→100


def test_forced_model_type():
    """用户强制坐标类型（第十四节）：Linear → Log10 立即重拟合。"""
    panel = Panel(label="m")
    y_group = AxisGroup(role="y", side="left")
    y_group.ticks = [
        AxisTick(pixel=100, value=1, text="1"),
        AxisTick(pixel=200, value=10, text="10"),
        AxisTick(pixel=300, value=100, text="100"),
        AxisTick(pixel=400, value=1000, text="1000"),
    ]
    engine = RecalcEngine()
    engine.refit_axis_group(y_group)          # 机器自动 → log10
    assert y_group.model_type == "log10"
    engine.refit_axis_group(y_group, force_type="linear")  # 用户强制 linear
    assert y_group.model_type == "linear"
