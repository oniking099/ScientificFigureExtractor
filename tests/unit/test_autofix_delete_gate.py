"""【V4 批次4/Phase3】自动删点门单测：双票+三类证据 → 真删；否则只标。

方案 §4.4/§4.5：证据类（icon/outside/not_target）×双模型一致（主 P5 +
llm_verify crosscheck）才自动删；VLM_AUTO_DELETED 逐点留痕进 Corrections。
全部 mock vlm_call（主票与验证票按调用次数区分）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import app.vlm.autofix as autofix_mod
from app.workbench.models import (AxisGroup, AxisTick, DataPoint,
                                  ExtractionTarget, Panel, Series)
from app.workbench.recalc import RecalcEngine

W, H = 400, 300


class FakeEngine:
    def __init__(self, image):
        self._image = image
        self.recalc = RecalcEngine()
        self.reextracted = []

    def get_analysis_image(self, target):
        return self._image

    def _reextract_panel(self, target, panel, image):
        self.reextracted.append(panel.panel_id)
        return True


def make_setup():
    panel = Panel(label="a", bbox_analysis=(0, 0, W, H))
    xg = AxisGroup(role="x")
    xg.ticks = [AxisTick(pixel=p, value=v) for p, v in
                ((100, 1.0), (200, 2.0), (300, 3.0))]
    yg = AxisGroup(role="y", side="left")
    yg.ticks = [AxisTick(pixel=p, value=v) for p, v in
                ((100, 10.0), (150, 20.0), (200, 30.0))]
    RecalcEngine().refit_axis_group(xg)
    RecalcEngine().refit_axis_group(yg)
    panel.axis_groups = [xg, yg]
    series = Series(name="S1")
    series.points = [
        DataPoint(pixel_x=100, pixel_y=100),
        DataPoint(pixel_x=280, pixel_y=150),      # 假点候选（主票判 legend_icon）
    ]
    for p in series.points:
        p.x_value, p.y_value = p.pixel_x, p.pixel_y
    panel.series = [series]
    eng = FakeEngine(np.full((H, W, 3), 255, np.uint8))
    target = ExtractionTarget(kind="chart")
    return target, panel, series, eng


# 两点的 PanelCrop 归一化坐标（panel bbox=图像 400×300：nx=px/400, ny=py/300）
NORM = {1: (0.25, 100 / 300), 2: (0.70, 150 / 300)}


def _p5_response(verdicts: dict[int, str]) -> dict:
    """构造 P5 judgments：{编号: verdict}，其余 data_marker。回显坐标必须
    与 verify_panel 生成的 objects 逐位一致（回显三对齐 ±0.01）。"""
    judgments = []
    for i in range(1, 3):
        v = verdicts.get(i, "data_marker")
        if v == "data_marker":
            continue
        judgments.append({"ref": i, "x": NORM[i][0], "y": NORM[i][1],
                          "verdict": v, "reason": "测试"})
    return {"judgments": judgments}


def run_autofix(monkeypatch, main_verdicts, verify_verdicts, verify_cfg):
    """mock 两次 vlm_call（P5 主票 / crosscheck 验证票），relocate 恒 None
    （零墨路径触发删点门）。"""
    calls = {"n": 0}

    def fake_vlm(prompt_name, xml, version, png, cfg, **kw):
        calls["n"] += 1
        if "P2-relocate" in prompt_name:
            return None                      # relocate 失败 → 零墨分支
        if verify_cfg and cfg is verify_cfg:
            return _p5_response(verify_verdicts)
        return _p5_response(main_verdicts)

    monkeypatch.setattr(autofix_mod, "vlm_call", fake_vlm)
    target, panel, series, eng = make_setup()
    note = autofix_mod.autofix_panel(
        target, panel, eng, {"enabled": True}, None,
        verify_cfg=verify_cfg if verify_cfg else None)
    return target, panel, series, note, calls


def test_dual_vote_and_evidence_deletes(monkeypatch):
    """双票一致 + 图标证据 → 真删 + VLM_AUTO_DELETED 留痕。"""
    verify_cfg = {"enabled": True, "model": "v4-pro"}
    target, panel, series, note, calls = run_autofix(
        monkeypatch, {2: "legend_icon"}, {2: "legend_icon"}, verify_cfg)
    assert len(series.points) == 1, "双票一致+证据应真删假点"
    dels = [w for w in panel.warnings if w["code"] == "VLM_AUTO_DELETED"]
    assert len(dels) == 1
    assert dels[0]["series"] == "S1" and "双模型一致" in dels[0]["reason"]
    assert "自动删 1" in (note or "")


def test_second_vote_disagrees_marks_only(monkeypatch):
    """验证模型判 data_marker（不同意）→ 只标不删。"""
    verify_cfg = {"enabled": True, "model": "v4-pro"}
    target, panel, series, note, calls = run_autofix(
        monkeypatch, {2: "legend_icon"}, {}, verify_cfg)
    assert len(series.points) == 2, "单票不得删"
    assert series.points[1].extra.get("suggest_delete") is True
    assert not any(w["code"] == "VLM_AUTO_DELETED" for w in panel.warnings)


def test_no_verify_config_marks_only(monkeypatch):
    """未配验证模型 → 永远只标。"""
    target, panel, series, note, calls = run_autofix(
        monkeypatch, {2: "legend_icon"}, None, None)
    assert len(series.points) == 2
    assert series.points[1].extra.get("suggest_delete") is True


def test_no_evidence_class_marks_only(monkeypatch):
    """verdict 不在三类证据词表（如 uncertain）→ 双票一致也只标。"""
    verify_cfg = {"enabled": True, "model": "v4-pro"}
    target, panel, series, note, calls = run_autofix(
        monkeypatch, {2: "uncertain"}, {2: "uncertain"}, verify_cfg)
    assert len(series.points) == 2
    assert series.points[1].extra.get("suggest_delete") is True


def test_auto_fix_disabled_marks_only(monkeypatch):
    """auto_fix 总开关关 → 只标（风险表4 回滚路径）。"""
    monkeypatch.setattr(autofix_mod, "vlm_call",
                        lambda *a, **k: _p5_response({2: "legend_icon"})
                        if "P5" in a[0] else None)
    target, panel, series, eng = make_setup()
    autofix_mod.autofix_panel(
        target, panel, eng, {"enabled": True}, None,
        verify_cfg={"enabled": True, "model": "x"}, auto_fix_enabled=False)
    assert len(series.points) == 2
    assert series.points[1].extra.get("suggest_delete") is True
