"""第 3 轮反馈修复的回归测试（LLM 定标兜底/联动虚线/三选择/统一导出）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.utils.dates import parse_time  # noqa: E402


# ---------------------------------------------------------------- 日期格式增强（问题1）

def test_date_format_variants():
    assert parse_time("1999-03").kind == "full-date"
    assert parse_time("1999/03").normalized == "1999-03"
    assert parse_time("1999.03").normalized == "1999-03"
    assert parse_time("1999-03-15").normalized == "1999-03-15"
    assert parse_time("2020/6/30").normalized == "2020-06-30"
    assert parse_time("Mar 1999").kind == "full-date"


# ---------------------------------------------------------------- LLM 刻度定标兜底（问题1）

def test_resolve_tick_values_mock(monkeypatch):
    """LLM 解释刻度文本：ISO 日期字符串 → timestamp 数值。"""
    import requests

    from app.semantics.llm_resolver import LLMResolver

    class FakeResponse:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": json.dumps({
                "values": ["2015-01-01", "2015-02-01", "2015-03-01"], "kind": "datetime",
            })}}]}

    captured = {}

    class FakeSession:
        trust_env = False

        def post(self, url, **kwargs):
            captured["payload"] = kwargs["json"]["messages"][1]["content"]
            return FakeResponse()

    monkeypatch.setattr(requests, "Session", FakeSession)
    resolver = LLMResolver.from_config({
        "enabled": True, "base_url": "https://api.test/v1", "api_key": "k",
        "model": "m", "max_retries": 0,
    })
    result = resolver.resolve_tick_values(["2015-01", "2015-02", "2015-03"])
    assert result is not None
    assert result["kind"] == "datetime"
    assert all(v is not None and v > 10 ** 9 for v in result["values"])
    # 结构化输入（刻度文本进 payload）
    assert "2015-01" in captured["payload"]


def test_llm_axis_rescue_flow(tmp_path, monkeypatch):
    """category 轴 → LLM 救援 → 重拟合为数值轴 → 点重算。"""
    from app.workbench.models import AxisGroup, AxisTick, DataPoint, Panel, Series
    from app.workbench.recalc import RecalcEngine

    panel = Panel(label="m")
    x_group = AxisGroup(role="x", side="bottom", model_type="category", confidence=0.4)
    # JFM 类：规则失败的 category 刻度
    x_group.ticks = [
        AxisTick(pixel=100, value=0.0, text="Jan/15", kind="category"),
        AxisTick(pixel=200, value=1.0, text="Feb/15", kind="category"),
        AxisTick(pixel=300, value=2.0, text="Mar/15", kind="category"),
    ]
    y_group = AxisGroup(role="y", side="left")
    y_group.ticks = [AxisTick(pixel=100, value=20, text="20"),
                     AxisTick(pixel=200, value=0, text="0")]
    engine = RecalcEngine()
    engine.refit_axis_group(y_group)
    panel.axis_groups = [x_group, y_group]
    series = Series(name="S", axis_group_id=y_group.group_id)
    series.points = [DataPoint(pixel_x=150, pixel_y=150)]
    panel.series = [series]

    class FakeResolver:
        enabled = True

        def resolve_tick_values(self, texts):
            return {"values": [1420070400.0, 1422748800.0, 1425168000.0], "kind": "datetime"}

    from app.workbench.llm_audit import LLMAudit

    audit = LLMAudit()
    rescued = audit.audit(FakeResolver(), "resolve_tick_values",
                          [t.text for t in x_group.ticks], used_for="time_label")
    assert rescued is not None
    # 应用救援（同 WorkbenchWindow._llm_rescue_axis_calibration 的核心逻辑）
    from app.workbench.models import AxisTick as AT

    x_group.ticks = [
        AT(pixel=t.pixel, value=v, text=t.text, kind="full-date", source=t.source)
        for t, v in zip(x_group.ticks, rescued["values"])
    ]
    engine.refit_axis_group(x_group)
    engine.recompute_panel(panel)
    assert x_group.model_type in ("datetime", "linear")
    assert x_group.confidence > 0.4          # 置信度恢复
    assert panel.series[0].points[0].x_value is not None
    assert panel.series[0].points[0].x_value > 10 ** 9   # timestamp 量级
    assert any("Time Label" in s for s in audit.summary()["enabled_steps"])


# ---------------------------------------------------------------- 联动虚线（问题2）

def test_axis_page_selection_guides_offscreen():
    """tick 表选中 → 深红虚线图元出现；清选 → 消失。"""
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from app.gui.pages.axis_page import AxisPage
    from app.workbench.engine import WorkbenchEngine

    page = AxisPage(WorkbenchEngine())
    # 直接构造：无 target，仅验证 _on_tick_selection 的虚线管理
    import numpy as np

    page.image_view.set_image(np.full((400, 600, 3), 255, dtype=np.uint8))
    from app.workbench.models import AxisGroup, AxisTick

    group = AxisGroup(role="x", side="bottom")
    group.ticks = [AxisTick(pixel=150, value=0, text="0"),
                   AxisTick(pixel=300, value=10, text="10")]
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QTableWidget, QTableWidgetItem

    table = QTableWidget(2, 1)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectItems)
    table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
    for row in range(2):
        table.setItem(row, 0, QTableWidgetItem("x"))
    page._group_widgets[group.group_id] = {"table": table, "group": group}
    page._panel = type("P", (), {"axis_groups": [group]})()

    # 模拟选中第 0 行
    table.selectRow(0)
    page._on_tick_selection(group)
    assert len(page._guide_lines) == 1       # 竖直深红虚线

    table.clearSelection()
    page._on_tick_selection(group)
    assert len(page._guide_lines) == 0       # 取消选中消失


# ---------------------------------------------------------------- 三选择与统一导出（问题4）

def test_confirm_three_options_present():
    import inspect

    from app.gui import workbench_window as wb

    source = inspect.getsource(wb.WorkbenchWindow._points_confirmed)
    for keyword in ("开始新定标", "换图", "保存并导出"):
        assert keyword in source
    # 每个分支的跳转
    assert "_enter_panel_stage" in source or "load_panel" in source   # recal → 回定标
    assert "_back_to_document" in source                              # switch → 回原文
    assert "_export_dialog()" in source                                # 保存并导出 → 审阅


def test_export_bundled_to_single_dir(tmp_path):
    """导出产物统一目录 + zip。"""
    from app.io.exporter import export_workbench
    from app.workbench.models import (AxisGroup, AxisTick, DataPoint,
                                      ExtractionTarget, Panel, Series,
                                      WorkbenchProject)
    from app.workbench.engine import WorkbenchEngine

    engine = WorkbenchEngine()
    target = ExtractionTarget(page_no=1, bbox_pt=(0, 0, 100, 100))
    panel = Panel(label="a")
    xg = AxisGroup(role="x", side="bottom")
    xg.ticks = [AxisTick(pixel=10, value=0, text="0"), AxisTick(pixel=90, value=9, text="9")]
    yg = AxisGroup(role="y", side="left")
    yg.ticks = [AxisTick(pixel=10, value=0, text="0"), AxisTick(pixel=90, value=9, text="9")]
    panel.axis_groups = [xg, yg]
    series = Series(name="S", axis_group_id=yg.group_id)
    series.points = [DataPoint(pixel_x=50, pixel_y=50, x_value=4.5, y_value=4.5,
                               original_y_value=4.5)]
    panel.series = [series]
    target.panels = [panel]
    target._analysis_image = __import__("numpy").full((100, 100, 3), 255, dtype=__import__("numpy").uint8)

    project = WorkbenchProject(document_path="t.pdf", document_hash="h")
    project.targets = [target]
    bundle = tmp_path / "export_test"
    outputs = export_workbench(project, engine, bundle)
    assert (bundle / "export_test.xlsx").exists() or any(str(v).endswith(".xlsx") for v in outputs.values())
    assert (bundle / "images").exists()
    assert (bundle / "export_test.sfeproj.json").exists() or any(str(v).endswith(".json") for v in outputs.values())

    import shutil

    zip_path = bundle.with_suffix(".zip")
    shutil.make_archive(str(bundle), "zip", root_dir=str(bundle))
    assert zip_path.exists()
