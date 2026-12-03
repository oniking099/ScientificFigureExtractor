"""【A02】P1 真实 VLM 定标契约迁移专项（离线，全部 mock vlm_call）。

统一处理契约 P1 条款的验收边界：
- 刻度必须归属本轴（右 Y/共享轴/邻图数字不混入）；
- 真实短线优先，像素容差按刻度线间距归一化；
- 本轴无短线时保留有来源的文字位置候选（缺短线回退，不因无墨删除）；
- 参考延长线上没有数据墨迹不构成删刻度理由（本链不做网格无墨剔除）；
- 拟合 R² / 模型自评不作为真值——全部断言用合成图按构造精确已知的
  刻度位置与数值（真值独立），数值换算一律经本地轴模型。

真实在线 VLM 效果另属 F05；本文件只锁离线契约与守卫逻辑。
"""

from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.vlm.propose as propose_mod
from app.vlm.prompt_loader import load_prompt
from app.vlm.prompt_render import render_p1
from app.workbench.models import (AxisGroup, AxisTick, ExtractionTarget,
                                  Panel, Series)
from app.workbench.recalc import RecalcEngine, axis_model_of

W, H = 400, 300


# ---------------------------------------------------------------- 合成图
# 真值由构造给定：轴线位置、短线刻度位置、刻度值全部精确已知。

def _white(w=W, h=H):
    return np.full((h, w, 3), 255, np.uint8)


def _left_axis_image(rows=(100, 150, 200), h=None):
    """左轴竖线（x=60）+ 朝外短横刻度线（y=rows，x∈[44,60]）。

    轴线 2px（进入检测窗）、短线 1px（CV 行检测合并中心=构造值，
    真值精确已知）。"""
    h = h or max(H, max(rows) + 80)
    img = _white(W, h)
    cv2.line(img, (60, 40), (60, h - 40), (0, 0, 0), 2)
    for y in rows:
        cv2.line(img, (44, y), (60, y), (0, 0, 0), 1)
    return img


def _right_axis_image(rows=(100, 200, 300), w=400, h=340):
    """右轴竖线（x=w-60）+ 朝右短横刻度线（y=rows，x∈[axis,axis+16]）。"""
    img = _white(w, h)
    axis_x = w - 60
    cv2.line(img, (axis_x, 40), (axis_x, h - 20), (0, 0, 0), 2)
    for y in rows:
        cv2.line(img, (axis_x, y), (axis_x + 16, y), (0, 0, 0), 1)
    return img


def _bottom_axis_image(cols=(100, 200, 300), w=400, h=300):
    """底轴横线（y=h-50）+ 朝下短竖刻度线（x=cols，y∈[axis,axis+16]）。"""
    img = _white(w, h)
    axis_y = h - 50
    cv2.line(img, (40, axis_y), (w - 40, axis_y), (0, 0, 0), 2)
    for x in cols:
        cv2.line(img, (x, axis_y), (x, axis_y + 16), (0, 0, 0), 1)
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


def _panel(image_shape=None, bbox=None):
    h, w = (image_shape[:2] if image_shape is not None else (H, W))
    panel = Panel(label="a", bbox_analysis=bbox or (0, 0, w, h))
    panel.axis_groups = []
    panel.series = [Series(name="S1", points=[])]
    return panel


def _healthy_group(role, side, ticks):
    g = AxisGroup(role=role, side=side)
    g.ticks = [AxisTick(pixel=p, value=v) for p, v in ticks]
    RecalcEngine().refit_axis_group(g)
    return g


def _ticks_response(pairs):
    """构造 P1 ticks 响应：[(value_text, axis_pixel), ...]。"""
    return {"ticks": [{"value": str(v), "axis_pixel": float(p)}
                      for v, p in pairs]}


def _mock_vlm(monkeypatch, response, calls):
    def fake(name, xml, version, png, cfg, project_cache=None,
             thinking="disabled", meta=None, **kw):
        calls.append({"name": name, "xml": xml, "version": version,
                      "meta": dict(meta or {})})
        return response
    monkeypatch.setattr(propose_mod, "vlm_call", fake)


# ================================================================ R1 右 Y 轴

def test_right_y_rescue_prompts_right_axis_and_anchors(monkeypatch):
    """右 Y 组缺刻度时：P1 必须 按<轴方位>右</>提问、锚定右轴真实短线、
    建组 side='right'——刻度归属本轴，不得按左轴读。"""
    rows = (100, 200, 300)
    img = _right_axis_image(rows=rows)
    panel = _panel(img.shape)
    panel.axis_groups = [
        _healthy_group("x", "", ((100, 1), (200, 2), (300, 3))),
        _healthy_group("y", "left", ((100, 5), (200, 3), (300, 1))),
        AxisGroup(role="y", side="right"),            # 右组存在但零刻度
    ]
    calls = []
    _mock_vlm(monkeypatch, _ticks_response(
        [(100, 104), (200, 196), (300, 302)]), calls)  # ±4px 估计偏移
    note = propose_mod.axis_ticks_rescue(
        ExtractionTarget(kind="chart"), panel, FakeEngine(img),
        {"enabled": True}, {})
    assert calls, "右 Y 组缺刻度时必须发起 P1 救援"
    assert "<轴方位>右</轴方位>" in calls[0]["xml"], \
        "右轴救援必须告知模型读右轴（当前恒传'左'）"
    rg = panel.group("y", "right")
    assert rg is not None and len(rg.ticks) == 3
    assert [t.pixel for t in rg.ticks] == pytest.approx(
        [100.0, 200.0, 300.0], abs=0.2)               # 锚定到真实短线
    assert [t.value for t in rg.ticks] == [100.0, 200.0, 300.0]
    assert all(t.source == "vlm" for t in rg.ticks)
    assert note and ("右" in note or "y" in note)


# ================================================================ R2 布局/共享

def test_grid_position_rendered_truthfully(monkeypatch):
    """多子图网格中被救 panel 的 P1 必须携带真实<子图位置>，不得谎报单图；
    共享底行刻度的 x 像素落在本 panel 范围内必须保留（局部变换）。"""
    img = _bottom_axis_image(cols=(100, 200, 300))
    top = _panel(img.shape, bbox=(0, 0, 400, 150))
    top.axis_groups = [
        _healthy_group("y", "left", ((50, 5), (100, 3), (140, 1)))
    ]
    bottom = _panel(img.shape, bbox=(0, 150, 400, 300))
    bottom.axis_groups = [
        _healthy_group("y", "left", ((200, 5), (250, 3), (290, 1))),
        _healthy_group("x", "", ((100, 1), (200, 2), (300, 3))),
    ]
    target = ExtractionTarget(kind="chart")
    target.panels = [top, bottom]
    calls = []
    _mock_vlm(monkeypatch, _ticks_response(
        [(1, 100), (2, 200), (3, 300)]), calls)
    propose_mod.axis_ticks_rescue(target, top, FakeEngine(img),
                                  {"enabled": True}, {})
    assert calls, "上排 panel 缺 X 轴时必须发起 P1 救援"
    assert "共2行1列，本图在第1行第1列" in calls[0]["xml"], \
        "网格布局必须如实注入（当前恒传'单图'）"
    xg = top.group("x")
    assert xg is not None and len(xg.ticks) == 3
    assert [t.value for t in xg.ticks] == [1.0, 2.0, 3.0]
    assert [t.pixel for t in xg.ticks] == pytest.approx(
        [100.0, 200.0, 300.0], abs=0.01)              # 范围过滤保留共享刻度


# ================================================================ R3 假刻度/邻图数字

def test_fabricated_tick_without_line_support_rejected(monkeypatch):
    """【邻图数字0/假刻度】底轴真实短线只有 3 根；VLM 多报一个无短线支撑的
    '0'（像素 40，模拟邻图数字）。该候选与真值线不共线：实测整体拟合
    R²≈0.988 仍过 0.98 门但斜率偏差 ~12%——R² 门挡不住，必须靠短线锚定拒绝。"""
    img = _bottom_axis_image(cols=(100, 200, 300))
    panel = _panel(img.shape)
    panel.axis_groups = [
        _healthy_group("y", "left", ((50, 5), (100, 3), (140, 1)))]
    calls = []
    _mock_vlm(monkeypatch, _ticks_response(
        [(0, 40), (1, 100), (2, 200), (3, 300)]), calls)
    propose_mod.axis_ticks_rescue(
        ExtractionTarget(kind="chart"), panel, FakeEngine(img),
        {"enabled": True}, {})
    xg = panel.group("x")
    assert xg is not None, "3 个真刻度不得因 1 个假刻度连坐整组弃用"
    assert [t.value for t in xg.ticks] == [1.0, 2.0, 3.0], \
        "无短线支撑的候选刻度必须被拒绝"
    assert [t.pixel for t in xg.ticks] == pytest.approx(
        [100.0, 200.0, 300.0], abs=0.2)
    assert axis_model_of(xg).pixel_to_value(200.0) == pytest.approx(
        2.0, abs=0.001), "换算必须回到构造真值（本地轴模型）"
    assert any(w["code"] == "VLM_TICKS_UNANCHORED" for w in panel.warnings), \
        "拒绝必须 100% 留痕"


def test_neighbor_digit_pollution_not_killing_good_ticks(monkeypatch):
    """【邻图污染→整组误杀】左轴 3 根真实短线（值 2/1/0 自上而下）；VLM 混入
    邻图数字 '9'（像素 90，贴近首线但非本轴刻度）。无锚定守卫时该污染点使
    R²≈0.47 → 整组被拒、3 个真刻度陪葬。锚定后须保住 3 个真刻度。"""
    img = _left_axis_image(rows=(100, 200, 300))
    panel = _panel(img.shape)
    panel.axis_groups = [
        _healthy_group("x", "", ((100, 1), (200, 2), (300, 3)))]
    _mock_vlm(monkeypatch, _ticks_response(
        [(9, 90), (2, 102), (1, 197), (0, 298)]), [])
    propose_mod.axis_ticks_rescue(
        ExtractionTarget(kind="chart"), panel, FakeEngine(img),
        {"enabled": True}, {})
    yg = panel.group("y", "left") or panel.group("y")
    assert yg is not None and len(yg.ticks) == 3, \
        "污染点必须剔除而不是让 3 个真刻度整组被拒"
    assert [t.value for t in yg.ticks] == [2.0, 1.0, 0.0]
    assert [t.pixel for t in yg.ticks] == pytest.approx(
        [100.0, 200.0, 300.0], abs=0.2)
    assert axis_model_of(yg).pixel_to_value(250.0) == pytest.approx(
        0.5, abs=0.001)


# ================================================================ R4 去重

def test_duplicate_estimates_on_same_line_deduped(monkeypatch):
    """两个估计争用同一根真实短线（98/103 → 同吸附到 100）：不得产生
    同像素双值刻度；每线只取最近估计，落选者按无支撑拒绝留痕。"""
    img = _left_axis_image(rows=(100, 150, 200))
    panel = _panel(img.shape)
    panel.axis_groups = [
        _healthy_group("x", "", ((100, 1), (200, 2), (300, 3)))]
    _mock_vlm(monkeypatch, _ticks_response(
        [(10, 98), (20, 103), (30, 196)]), [])
    propose_mod.axis_ticks_rescue(
        ExtractionTarget(kind="chart"), panel, FakeEngine(img),
        {"enabled": True}, {})
    yg = panel.group("y", "left") or panel.group("y")
    assert yg is not None and len(yg.ticks) >= 2, \
        "重复争用不得导致整组弃用（真实刻度必须保住）"
    pixels = sorted(t.pixel for t in yg.ticks)
    assert len(pixels) == len(set(pixels)), \
        f"同一短线不得挂两个刻度：{pixels}"
    assert set(round(p) for p in pixels) <= {100, 150, 200}
    assert all(t.source == "vlm" for t in yg.ticks)


# ================================================================ 缺短线回退（锁）

def test_text_only_axis_ticks_kept_without_lines(monkeypatch):
    """【缺短线】本轴无任何刻度短线（纯白图）：文字位置候选必须保留
    （有来源回退），不得因参考线上无墨而删除。"""
    img = _white()
    panel = _panel(img.shape)
    panel.axis_groups = [
        _healthy_group("x", "", ((100, 1), (200, 2), (300, 3)))]
    _mock_vlm(monkeypatch, _ticks_response(
        [(10, 100.0), (20, 150.0), (30, 200.0)]), [])
    propose_mod.axis_ticks_rescue(
        ExtractionTarget(kind="chart"), panel, FakeEngine(img),
        {"enabled": True}, {})
    yg = panel.group("y", "left") or panel.group("y")
    assert yg is not None and len(yg.ticks) == 3
    assert [t.pixel for t in yg.ticks] == pytest.approx(
        [100.0, 150.0, 200.0], abs=0.01), "无线时位置按文字候选原样保留"
    assert [t.value for t in yg.ticks] == [10.0, 20.0, 30.0]
    assert axis_model_of(yg).pixel_to_value(175.0) == pytest.approx(
        25.0, abs=0.001)
    assert not any(w["code"] == "VLM_TICKS_UNANCHORED" for w in panel.warnings)


# ================================================================ 反向轴（锁）

def test_reversed_y_axis_accepted(monkeypatch):
    """【反向轴】数值随像素增大而增大（向下递增，如深度轴）：单调门对两个
    方向等价，锚定与建组不得因方向反转拒绝。"""
    img = _left_axis_image(rows=(100, 200, 300))
    panel = _panel(img.shape)
    panel.axis_groups = [
        _healthy_group("x", "", ((100, 1), (200, 2), (300, 3)))]
    _mock_vlm(monkeypatch, _ticks_response(
        [(0, 104), (1, 197), (2, 302)]), [])
    propose_mod.axis_ticks_rescue(
        ExtractionTarget(kind="chart"), panel, FakeEngine(img),
        {"enabled": True}, {})
    yg = panel.group("y", "left") or panel.group("y")
    assert yg is not None and len(yg.ticks) == 3
    assert [t.value for t in yg.ticks] == [0.0, 1.0, 2.0]
    assert axis_model_of(yg).pixel_to_value(250.0) == pytest.approx(
        1.5, abs=0.001)


# ================================================================ log 轴（锁）

def test_log_axis_fits_log10_locally(monkeypatch):
    """【log 轴】1/10/100/1000 等像素距：本地轴模型必须选 log10 且换算回
    构造真值（数值 100% 本地换算，不信模型自评 is_log）。"""
    img = _left_axis_image(rows=(100, 200, 300, 400))
    panel = _panel(img.shape)
    panel.axis_groups = [
        _healthy_group("x", "", ((100, 1), (200, 2), (300, 3)))]
    _mock_vlm(monkeypatch, _ticks_response(
        [(1, 104), (10, 197), (100, 302), (1000, 403)]), [])
    propose_mod.axis_ticks_rescue(
        ExtractionTarget(kind="chart"), panel, FakeEngine(img),
        {"enabled": True}, {})
    yg = panel.group("y", "left") or panel.group("y")
    assert yg is not None, "log 轴必须被救援建组"
    assert yg.model_type in ("log10", "ln"), \
        f"等比数值+等像素距必须选对数模型，实际 {yg.model_type}"
    assert axis_model_of(yg).pixel_to_value(250.0) == pytest.approx(
        10 ** 1.5, abs=0.5)


# ================================================================ 断轴（锁）

def test_skipped_values_stay_linear_not_fake_broken(monkeypatch):
    """【伪断轴】0,1,2,3,4,10,20,30 跳值但像素严格成比例（真线性轴）：
    不得被误判 broken（断轴须有独立证据：整体线性残差大且分段极好）。"""
    values = (0, 1, 2, 3, 4, 10, 20, 30)
    cols = tuple(100 + v * 10 for v in values)
    img = _bottom_axis_image(cols=cols, w=520)
    panel = _panel(img.shape)
    panel.axis_groups = [
        _healthy_group("y", "left", ((50, 5), (100, 3), (140, 1)))]
    _mock_vlm(monkeypatch, _ticks_response(
        [(v, p + 3) for v, p in zip(values, cols)]), [])
    propose_mod.axis_ticks_rescue(
        ExtractionTarget(kind="chart"), panel, FakeEngine(img),
        {"enabled": True}, {})
    xg = panel.group("x")
    assert xg is not None and len(xg.ticks) == 8
    assert xg.model_type == "linear" and not xg.model_params.get("broken")
    assert axis_model_of(xg).pixel_to_value(350.0) == pytest.approx(
        25.0, abs=0.01)


def test_real_break_accepted_with_segment_evidence(monkeypatch):
    """【真断轴】0-3 段与 10-30 段像素斜率突变（真实断轴证据）：
    分段模型被接受且两段换算各自回构造真值。"""
    pairs = [(0, 100), (1, 120), (2, 140), (3, 160),
             (10, 220), (20, 260), (30, 300)]
    cols = tuple(p for _v, p in pairs)
    img = _bottom_axis_image(cols=cols)
    panel = _panel(img.shape)
    panel.axis_groups = [
        _healthy_group("y", "left", ((50, 5), (100, 3), (140, 1)))]
    _mock_vlm(monkeypatch, _ticks_response(
        [(v, p + 3) for v, p in pairs]), [])
    propose_mod.axis_ticks_rescue(
        ExtractionTarget(kind="chart"), panel, FakeEngine(img),
        {"enabled": True}, {})
    xg = panel.group("x")
    assert xg is not None and xg.model_params.get("broken"), \
        "两段各自完美但整体线性差 → 应识别为断轴"
    model = axis_model_of(xg)
    assert model.pixel_to_value(130.0) == pytest.approx(1.5, abs=0.01)
    assert model.pixel_to_value(280.0) == pytest.approx(25.0, abs=0.01)


# ================================================================ P1 版本/缓存契约（锁）

def test_p1_body_enum_and_version_intact():
    """契约迁移不得改动 XML 围栏内正文：轴方位枚举、版本 token、
    槽位渲染照旧；正文未动则缓存版本号不升。"""
    xml, version = load_prompt("P1-定标-读轴刻度.md")
    assert version == "P1-v6", "XML 正文未改动时版本 token 必须保持"
    assert "左 | 下 | 右" in xml and "共享轴" in xml
    rendered, _ = render_p1("右", "y")
    assert "<轴方位>右</轴方位>" in rendered


def test_axis_side_slot_changes_cache_key():
    """轴方位/布局槽值变化必须派生不同缓存 key（E07 最小隔离），
    旧缓存不得被复用到新轴侧提问。"""
    from app.semantics.vlm_cache import make_key
    xml_left, ver = render_p1("左", "y")
    xml_right, _ = render_p1("右", "y")
    k_left = make_key("https://x", "m", ver, xml_left, b"img",
                      max_tokens=512, thinking="disabled")
    k_right = make_key("https://x", "m", ver, xml_right, b"img",
                       max_tokens=512, thinking="disabled")
    assert k_left != k_right
