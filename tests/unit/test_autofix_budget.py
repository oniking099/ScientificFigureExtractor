"""【V4 批次1】autofix 时间预算（A8 修复的守门测试）。

A8 根因：verify_panel 每 8 点一批循环调 P5（开思考每批 ≤180s）且循环内零
预算检查——670 点文献=84 批，用户卡死在"正在验证数据点…"。本文件锁死：
deadline 到期→零批执行+留痕；未到期→分批进度逐批回报。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import app.vlm.autofix as autofix_mod
from app.workbench.models import DataPoint, ExtractionTarget, Panel, Series

W, H = 400, 300


class FakeEngine:
    def __init__(self, image):
        self._image = image

    def get_analysis_image(self, target):
        return self._image


def _panel(n_points=20):
    panel = Panel(label="a", bbox_analysis=(0, 0, W, H))
    series = Series(name="S1")
    series.points = [DataPoint(pixel_x=50 + i * 15, pixel_y=150)
                     for i in range(n_points)]
    panel.series = [series]
    panel.axis_groups = []
    return panel


def _run(monkeypatch, deadline, n_points=20, progress=None):
    calls = []
    monkeypatch.setattr(autofix_mod, "vlm_call",
                        lambda *a, **k: calls.append(1) or {"judgments": []})
    panel = _panel(n_points)
    target = ExtractionTarget(kind="chart")
    engine = FakeEngine(np.full((H, W, 3), 255, np.uint8))
    suspects = autofix_mod.verify_panel(target, panel, engine,
                                        {"enabled": True}, {},
                                        deadline=deadline,
                                        progress_cb=progress)
    return suspects, calls, panel


def test_verify_deadline_expired_blocks_all_batches(monkeypatch):
    suspects, calls, panel = _run(monkeypatch, deadline=time.monotonic() - 1)
    assert calls == [], "deadline 已过不应执行任何批次"
    assert suspects == []
    assert any(w["code"] == "VLM_VERIFY_BUDGET" for w in panel.warnings), \
        "预算跳过必须留痕（用户可见）"


def test_verify_progress_cb_per_batch(monkeypatch):
    msgs = []
    suspects, calls, panel = _run(
        monkeypatch, deadline=time.monotonic() + 60, progress=msgs.append)
    assert len(calls) == 3, f"20 点应分 3 批，实际 {len(calls)}"
    assert len(msgs) == 3
    assert "第 1/3 批" in msgs[0] and "第 3/3 批" in msgs[-1]
    assert not any(w["code"] == "VLM_VERIFY_BUDGET" for w in panel.warnings)


def test_verify_no_deadline_runs_all(monkeypatch):
    suspects, calls, panel = _run(monkeypatch, deadline=None)
    assert len(calls) == 3, "deadline=None（探针/手动触发）不限批"
