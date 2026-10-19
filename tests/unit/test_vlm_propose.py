"""【V4 Phase 2】snap 原语 / B 路径提点 / 轴刻度救援 / 自动修正 单测。

全部 mock 网络（monkeypatch vlm_call），真值=合成图按构造精确已知。
核心断言（方案门）：
- snap 三结局：单墨点质心数值精确、双墨点取最近+multi、零墨=empty
- 提点：DataPoint 像素==snap 质心（==真圆心），vlm_proposed+FORCED_REVIEW，
  零墨候选 100% 丢弃留痕
- 轴救援：VLM 估计 → CV 吸附到真实刻度线 → 建组、R² 门、单调守卫
- autofix：可疑点挪到 snap 质心（位移限值内）、留痕 vlm_auto_fix；
  零墨 → 只标 suggest_delete；人工锁定全程不碰
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import cv2

import app.vlm.autofix as autofix_mod
import app.vlm.propose as propose_mod
from app.markers.snap import snap_to_ink
from app.workbench.models import (AxisGroup, AxisTick, DataPoint,
                                   ExtractionTarget, Panel, ReviewState,
                                   Series)
from app.workbench.recalc import RecalcEngine


# ---------------------------------------------------------------- 合成图

W, H = 400, 300


def _white():
    return np.full((H, W, 3), 255, np.uint8)


def _marker_image():
    """白底 + 3 个实心红圆（质心真值精确已知）+ 一个空白区（零墨测试）。"""
    img = _white()
    centers = [(100, 100), (200, 150), (300, 200)]
    for cx, cy in centers:
        cv2.circle(img, (cx, cy), 8, (60, 60, 200), -1)
    return img, centers


def _left_axis_image():
    """左轴竖线 + 3 条朝外短横刻度线（y=100/150/200）。"""
    img = _white()
    cv2.line(img, (60, 40), (60, 260), (0, 0, 0), 2)
    for y in (100, 150, 200):
        cv2.line(img, (44, y), (60, y), (0, 0, 0), 2)
    return img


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


def _panel(points=None, ticks=True):
    panel = Panel(label="a", bbox_analysis=(0, 0, W, H))
    if ticks:
        xg = AxisGroup(role="x")
        xg.ticks = [AxisTick(pixel=p, value=v) for p, v in
                    ((100, 1.0), (200, 2.0), (300, 3.0))]
        yg = AxisGroup(role="y", side="left")
        yg.ticks = [AxisTick(pixel=p, value=v) for p, v in
                    ((100, 10.0), (150, 20.0), (200, 30.0))]
        RecalcEngine().refit_axis_group(xg)
        RecalcEngine().refit_axis_group(yg)
        panel.axis_groups = [xg, yg]
    else:
        panel.axis_groups = []
    if points is not None:
        series = Series(name="S1")
        series.points = points
        panel.series = [series]
    return panel


# ---------------------------------------------------------------- snap 三结局

def test_snap_single_centroid_exact():
    img, centers = _marker_image()
    snap = snap_to_ink(img, 104, 103, radius=20)     # 偏 4px 的候选
    assert snap.status == "single"
    assert snap.centroid == pytest.approx((100.0, 100.0), abs=0.3)


def test_snap_multi_takes_nearest():
    img = _white()
    cv2.circle(img, (100, 100), 6, (60, 60, 200), -1)
    cv2.circle(img, (118, 100), 6, (60, 60, 200), -1)   # 两墨团相距 18px
    snap = snap_to_ink(img, 106, 100, radius=20)
    assert snap.status == "multi" and snap.candidates >= 2
    assert snap.centroid == pytest.approx((100.0, 100.0), abs=0.3)  # 取最近


def test_snap_empty_is_fuse():
    img, _ = _marker_image()
    snap = snap_to_ink(img, 350, 60, radius=15)      # 空白区（零墨）
    assert snap.status == "empty" and snap.centroid is None


# ---------------------------------------------------------------- B 路径提点

def test_propose_snaps_and_marks(monkeypatch):
    img, centers = _marker_image()
    panel = _panel(points=[])                       # 0 点 → 触发
    target = ExtractionTarget(kind="chart")
    engine = FakeEngine(img)
    pc = propose_mod.PanelCrop(panel, img.shape)

    def fake_call(name, xml, version, png, cfg, project_cache=None,
                  thinking="disabled", meta=None, **kw):
        # 候选略偏真值 3px + 一个零墨候选（幻觉保险丝测试）
        pts = [{"x": (cx + 3 - pc.x1) / pc.w, "y": (cy + 2 - pc.y1) / pc.h}
               for cx, cy in centers]
        pts.append({"x": 350 / pc.w, "y": 60 / pc.h})   # 空白区
        return {"points": pts, "scope_complete": True}

    monkeypatch.setattr(propose_mod, "vlm_call", fake_call)
    note = propose_mod.propose_for_panel(target, panel, engine,
                                         {"enabled": True}, {})
    assert note and "3 个" in note
    series = panel.series[0]
    assert len(series.points) == 3
    for point, (cx, cy) in zip(series.points, centers):
        assert (point.pixel_x, point.pixel_y) == pytest.approx((cx, cy), abs=0.3)
        assert point.source == "vlm_proposed"
        assert point.review_state == ReviewState.FORCED_REVIEW
        assert point.extra.get("vlm_proposed") is True
        assert point.extra.get("snap_status") == "single"
    codes = [w["code"] for w in panel.warnings]
    assert "VLM_BPATH_ADDED" in codes
    assert "VLM_ZERO_INK_DROPPED" in codes          # 零墨 100% 留痕


def test_propose_skips_when_points_exist():
    panel = _panel(points=[DataPoint(pixel_x=100, pixel_y=100)])
    ok, _ = propose_mod.should_trigger_b_path(panel)
    assert ok is False


def test_propose_dense_guard(monkeypatch):
    img, _ = _marker_image()
    panel = _panel(points=[])

    def fake_call(*a, **kw):
        return {"points": [{"x": 0.1 * i / 40, "y": 0.5} for i in range(40)]}

    monkeypatch.setattr(propose_mod, "vlm_call", fake_call)
    note = propose_mod.propose_for_panel(ExtractionTarget(kind="chart"),
                                         panel, FakeEngine(img),
                                         {"enabled": True}, {})
    assert note is None
    assert any(w["code"] == "VLM_BPATH_DENSE" for w in panel.warnings)


# ---------------------------------------------------------------- 轴刻度救援

def test_axis_rescue_y_with_cv_snap(monkeypatch):
    img = _left_axis_image()
    panel = _panel(points=[], ticks=False)          # 轴组全空 → 救援
    panel.series = []                               # propose 不触发（只测救援）
    target = ExtractionTarget(kind="chart")
    engine = FakeEngine(img)

    def fake_call(name, xml, version, png, cfg, project_cache=None,
                  thinking="disabled", meta=None, **kw):
        assert name == "P1-axis-ticks" and thinking == "disabled"
        # VLM 估计带 ±4px 误差 → CV 吸附应回到真实刻度线
        return {"ticks": [
            {"value": "10", "axis_pixel": 104.0},
            {"value": "20", "axis_pixel": 153.0},
            {"value": "30", "axis_pixel": 196.0}]}

    monkeypatch.setattr(propose_mod, "vlm_call", fake_call)
    note = propose_mod.axis_ticks_rescue(target, panel, engine,
                                         {"enabled": True}, {})
    assert note and "y 轴" in note
    yg = panel.group("y")
    assert yg is not None and len(yg.ticks) == 3
    pixels = sorted(t.pixel for t in yg.ticks)
    assert pixels == pytest.approx([100.0, 150.0, 200.0], abs=0.2)  # CV 吸附
    assert all(t.source == "vlm" for t in yg.ticks)
    assert (yg.fit_error or {}).get("r2", 0) >= 0.98
    assert engine.reextracted                                # 救援后重取
    assert any(w["code"] == "VLM_AXIS_RESCUED" for w in panel.warnings)


def test_axis_rescue_skips_healthy_axis(monkeypatch):
    img, _ = _marker_image()
    panel = _panel(points=[])                        # x/y 组都有 3 刻度
    called = []
    monkeypatch.setattr(propose_mod, "vlm_call",
                        lambda *a, **k: called.append(1))
    note = propose_mod.axis_ticks_rescue(ExtractionTarget(kind="chart"),
                                         panel, FakeEngine(img),
                                         {"enabled": True}, {})
    assert note is None and not called                # 健康轴零调用


def test_axis_rescue_nonmonotonic_rejected(monkeypatch):
    img = _left_axis_image()
    panel = _panel(points=[], ticks=False)
    panel.series = []

    def fake_call(*a, **kw):
        return {"ticks": [                           # 值乱序 → 单调守卫拒绝
            {"value": "10", "axis_pixel": 104.0},
            {"value": "5", "axis_pixel": 153.0},
            {"value": "30", "axis_pixel": 196.0}]}

    monkeypatch.setattr(propose_mod, "vlm_call", fake_call)
    note = propose_mod.axis_ticks_rescue(ExtractionTarget(kind="chart"),
                                         panel, FakeEngine(img),
                                         {"enabled": True}, {})
    assert note is None
    assert panel.group("y") is None                   # 未建组


# ---------------------------------------------------------------- autofix

def _autofix_fixture(offset=(112, 100)):
    """好点(贴圆1) + 偏移点(圆1 旁 12px 空白，位移限值内) + 人工点。
    verify mock 标偏移点可疑（ref=2，回显坐标与输入一致）。"""
    img, centers = _marker_image()
    panel = _panel(points=[
        DataPoint(pixel_x=100, pixel_y=100),                     # 好点
        DataPoint(pixel_x=offset[0], pixel_y=offset[1]),         # 偏移点
        DataPoint(pixel_x=200, pixel_y=150, source="manual",
                  review_state=ReviewState.MANUAL_CORRECTED),    # 人工锁定
    ])
    target = ExtractionTarget(kind="chart")
    _norm.panel = panel            # 夹具绑定：_norm 需要隔离框上下文
    return img, panel, target


def _norm(shape, px, py):
    pc = propose_mod.PanelCrop(_norm.panel, shape)
    return pc.px_to_norm(px, py)


def test_autofix_moves_to_snap_centroid(monkeypatch):
    img, panel, target = _autofix_fixture(offset=(112, 100))
    engine = FakeEngine(img)
    offset_point = panel.series[0].points[1]
    good_point = panel.series[0].points[0]

    def fake_call(name, xml, version, png, cfg, project_cache=None,
                  thinking="disabled", meta=None, **kw):
        if name == "P5-verify":
            assert thinking == "enabled"            # 判别必须开思考（Phase 0）
            return {"judgments": [
                {"ref": 1, "x": _norm(img.shape, 100, 100)[0],
                 "y": _norm(img.shape, 100, 100)[1],
                 "verdict": "data_marker", "reason": "", "confident": True},
                {"ref": 2, "x": _norm(img.shape, 112, 100)[0],
                 "y": _norm(img.shape, 112, 100)[1],
                 "verdict": "line_artifact", "reason": "空白处无标记",
                 "confident": True}]}
        assert name == "P2-relocate" and thinking == "disabled"
        nx, ny = _norm(img.shape, 100, 100)   # 指向真圆心（在 scope 内）
        return {"points": [{"x": nx, "y": ny, "series_index": 1,
                            "on_gridline": False, "grid_value": "",
                            "confident": True, "overlap_suspected": False,
                            "occlusion_suspected": False}]}

    monkeypatch.setattr(autofix_mod, "vlm_call", fake_call)
    note = autofix_mod.autofix_panel(target, panel, engine, {"enabled": True}, {})
    assert note and "挪点 1" in note
    assert (offset_point.pixel_x, offset_point.pixel_y) == pytest.approx(
        (100.0, 100.0), abs=0.3)                     # 挪到 snap 质心
    fix = offset_point.extra["vlm_auto_fix"]
    assert fix["from"] == [112.0, 100.0] and fix["to"] == [100.0, 100.0]
    assert "line_artifact" in fix["reason"]
    assert (good_point.pixel_x, good_point.pixel_y) == (100.0, 100.0)  # 好点不动


def test_autofix_zero_ink_suggests_delete_only(monkeypatch):
    img, panel, target = _autofix_fixture(offset=(340, 50))   # 空白远处
    engine = FakeEngine(img)
    offset_point = panel.series[0].points[1]

    def fake_call(name, *a, **kw):
        if name == "P5-verify":
            return {"judgments": [
                {"ref": 2, "x": _norm(img.shape, 340, 50)[0],
                 "y": _norm(img.shape, 340, 50)[1],
                 "verdict": "text", "reason": "x", "confident": True}]}
        return None                                  # relocate 失败 → 零墨路径

    monkeypatch.setattr(autofix_mod, "vlm_call", fake_call)
    note = autofix_mod.autofix_panel(target, panel, engine, {"enabled": True}, {})
    # 【Phase3】note 契约更新：建议删（自动删 0——单模型模式不删）
    assert note and "建议删 1" in note and "自动删 0" in note
    assert offset_point.extra.get("suggest_delete") is True
    assert (offset_point.pixel_x, offset_point.pixel_y) == (340.0, 50.0)  # 未动
    assert any(w["code"] == "VLM_SUGGEST_DELETE" for w in panel.warnings)


def test_autofix_move_limit_rejects_far_snap(monkeypatch):
    img, panel, target = _autofix_fixture(offset=(120, 100))
    engine = FakeEngine(img)
    offset_point = panel.series[0].points[1]

    def fake_call(name, *a, **kw):
        if name == "P5-verify":
            return {"judgments": [
                {"ref": 2, "x": _norm(img.shape, 120, 100)[0],
                 "y": _norm(img.shape, 120, 100)[1],
                 "verdict": "line_artifact", "reason": "r",
                 "confident": True}]}
        return {"points": [{"x": 0.75, "y": 0.67}]}   # 指向 300,200 的远圆

    monkeypatch.setattr(autofix_mod, "vlm_call", fake_call)
    autofix_mod.autofix_panel(target, panel, engine, {"enabled": True}, {})
    # 位移 ~206px >> 限值 16px → 拒挪，转建议删除
    assert "vlm_auto_fix" not in offset_point.extra
    assert offset_point.extra.get("suggest_delete") is True
