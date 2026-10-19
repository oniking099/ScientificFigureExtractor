"""【V4 批次2】轴救援两通用护栏的单测（真 Key 实测暴露，缓存实锤）：

①双轴合并读——VLM 把左/右 Y 轴刻度读成一串（0,2,4..12 + 0,5,10..20），
  整体非单调被旧单调校验全弃；修法=按原始输出序切最长单调游程。
②X 类别轴——品种/处理名（undel/urdan/3-146…）非数值被全弃；
  修法=类别组（text=标签，value=序数，数值换算仍走轴模型——LLM 不产数值）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import app.vlm.propose as propose_mod
from app.workbench.models import ExtractionTarget, Panel, Series
from app.workbench.recalc import RecalcEngine

W, H = 1000, 1100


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


def _panel():
    panel = Panel(label="a", bbox_analysis=(0, 0, W, H))
    panel.axis_groups = []
    series = Series(name="S1")
    series.points = []
    panel.series = [series]
    return panel


# 来自 2026-10-17 Chaudhary 真实缓存响应（tasks/vlm_cache.json）
DUAL_Y_TICKS = [
    {"value": "0", "axis_pixel": 1010}, {"value": "2", "axis_pixel": 890},
    {"value": "4", "axis_pixel": 770}, {"value": "6", "axis_pixel": 650},
    {"value": "8", "axis_pixel": 530}, {"value": "10", "axis_pixel": 410},
    {"value": "12", "axis_pixel": 290},
    {"value": "0", "axis_pixel": 1010}, {"value": "5", "axis_pixel": 890},
    {"value": "10", "axis_pixel": 770}, {"value": "15", "axis_pixel": 650},
    {"value": "20", "axis_pixel": 530},
]
CATEGORY_X_TICKS = [
    {"value": "undel", "axis_pixel": 120}, {"value": "urdan", "axis_pixel": 245},
    {"value": "3-146", "axis_pixel": 370}, {"value": "Fahli", "axis_pixel": 495},
    {"value": "Saidi", "axis_pixel": 620}, {"value": "scavi", "axis_pixel": 745},
]


def test_longest_monotonic_run_dual_axis_merge():
    parsed = [(t["axis_pixel"], float(t["value"]))
              for t in DUAL_Y_TICKS]
    run = propose_mod._longest_monotonic_run(parsed)
    values = sorted(v for _p, v in run)
    assert len(run) == 7, f"应保留左轴 7 个刻度，实际 {len(run)}"
    assert values == [0.0, 2.0, 4.0, 6.0, 8.0, 10.0, 12.0]


def test_axis_rescue_y_dual_merge_keeps_left_axis(monkeypatch):
    monkeypatch.setattr(
        propose_mod, "vlm_call",
        lambda *a, **k: {"ticks": DUAL_Y_TICKS})
    eng = FakeEngine(np.full((H, W, 3), 255, np.uint8))
    panel = _panel()
    note = propose_mod.axis_ticks_rescue(
        ExtractionTarget(kind="chart"), panel, eng, {"enabled": True}, None)
    yg = panel.group("y", "left") or panel.group("y")
    assert yg is not None, "y 轴组未建立"
    vals = [t.value for t in yg.ticks if t.value is not None]
    assert len(vals) == 7, f"应保留 7 刻度（左轴），实际 {vals}"
    assert sorted(vals) == [0.0, 2.0, 4.0, 6.0, 8.0, 10.0, 12.0]
    assert note and "y 轴" in note


def test_axis_rescue_x_category_labels(monkeypatch):
    monkeypatch.setattr(
        propose_mod, "vlm_call",
        lambda *a, **k: {"ticks": CATEGORY_X_TICKS})
    eng = FakeEngine(np.full((H, W, 3), 255, np.uint8))
    panel = _panel()
    note = propose_mod.axis_ticks_rescue(
        ExtractionTarget(kind="chart"), panel, eng, {"enabled": True}, None)
    xg = panel.group("x")
    assert xg is not None, "x 类别轴组未建立"
    texts = [t.text for t in xg.ticks]
    assert len(texts) == 6, f"应保留 6 个类别标签，实际 {texts}"
    assert texts[0] == "undel" and texts[-1] == "scavi"
    assert all(t.kind == "category" for t in xg.ticks)
    assert [t.value for t in xg.ticks] == [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]
    assert any(w["code"] == "VLM_AXIS_RESCUED" for w in panel.warnings)
    assert note and "类别" in note
