"""【V4 Phase 1】裁剪隔离 / 延长线网格 / 数量校验 / 后处理编排 单测。

覆盖 Phase 1 验收门：
- 门③ 双向换算 round-trip 误差 <0.1px
- 门④ 参考区间多/少/乱序 fixture（多点→数量提示、漏点→疑似、乱序→排序）
- 隔离：框外污染点剔除（含贴边保留/人工锁定不剔除）
- 吸附：等间隔锁 x、容差外不动、人工不碰、幂等
- 序列化：sub_origin/sub_scale、isolation_bbox 往返兼容（旧工程缺键可载入）
"""

from __future__ import annotations

from app.workbench.cardinality import (cardinality_warnings,
                                       find_duplicate_points,
                                       find_missing_slots)
from app.workbench.crop_isolation import (compute_isolation_bbox,
                                          gridline_positions,
                                          snap_points_to_gridlines,
                                          sort_series_points_by_x,
                                          split_outside_isolation,
                                          x_axis_uniform)
from app.workbench.models import (AxisGroup, AxisTick, CropTransform,
                                  DataPoint, ExtractionTarget, Panel,
                                  ReviewState, Series)
from app.workbench.v4_pipeline import post_process_panel, post_process_target


def _panel(uniform=True, kind="numeric"):
    panel = Panel(label="a", bbox_analysis=(0, 0, 1000, 800))
    xs = [100, 300, 500, 700, 900] if uniform else [100, 300, 500, 1500]
    xg = AxisGroup(role="x")
    xg.ticks = [AxisTick(pixel=p, value=i, kind=kind) for i, p in enumerate(xs)]
    yg = AxisGroup(role="y", side="left")
    yg.ticks = [AxisTick(pixel=p, value=i) for i, p in enumerate(
        [100, 250, 400, 550, 700])]
    panel.axis_groups = [xg, yg]
    panel.series = [Series(name="S1", axis_group_id=yg.group_id)]
    return panel


def _pt(x, y, source="auto", review=ReviewState.PENDING):
    return DataPoint(pixel_x=x, pixel_y=y, source=source, review_state=review)


# ---------------------------------------------------------------- 门③ 换算
def test_transform_roundtrip_sub_pixel():
    t = CropTransform(page_no=1, bbox_pt=(0, 0, 100, 100), dpi=300,
                      sub_origin=(120.0, 80.0), sub_scale=1.0)
    for x, y in [(0, 0), (123.4, 567.8), (999.9, 0.1)]:
        bx, by = t.to_analysis(*t.to_display(x, y))
        assert abs(bx - x) < 0.1 and abs(by - y) < 0.1
    t2 = CropTransform(page_no=1, bbox_pt=(0, 0, 100, 100), dpi=300,
                       sub_origin=(50.0, 60.0), sub_scale=2.0)
    sx, sy = t2.to_display(150.0, 260.0)
    assert (sx, sy) == (200.0, 400.0)
    bx, by = t2.to_analysis(sx, sy)
    assert abs(bx - 150.0) < 1e-9 and abs(by - 260.0) < 1e-9


def test_transform_serialization_compat():
    tgt = ExtractionTarget()
    tgt.transform = CropTransform(
        page_no=2, bbox_pt=(1, 2, 3, 4), dpi=300,
        clip_pt=(1, 2, 3, 4), sub_origin=(11.0, 22.0), sub_scale=1.5)
    data = tgt.to_dict()
    restored = ExtractionTarget.from_dict(data)
    assert restored.transform.sub_origin == (11.0, 22.0)
    assert restored.transform.sub_scale == 1.5
    # 旧工程（无 sub 键）必须可载入且取默认值
    legacy = dict(data)
    legacy["transform"] = {k: v for k, v in data["transform"].items()
                           if k not in ("sub_origin", "sub_scale")}
    old = ExtractionTarget.from_dict(legacy)
    assert old.transform.sub_origin == (0.0, 0.0)
    assert old.transform.sub_scale == 1.0


# ---------------------------------------------------------------- 隔离
def test_isolation_bbox_and_pollution_filter():
    panel = _panel()
    box = compute_isolation_bbox(panel)
    # 量程边界 ±2% 边距（1000 边 → pad=20；夹在 panel bbox 内）
    assert box[0] == 80.0 and box[2] == 920.0
    assert box[1] == 80.0 and box[3] == 720.0
    panel.series[0].points = [
        _pt(300, 400),          # 框内
        _pt(30, 400),           # 框外（邻图溢入污染，x<80-3）
        _pt(970, 400),          # 框外
        _pt(81, 400),           # 贴边 1px——在容差内（>80-3）保留
        _pt(500, 780, source="manual", review=ReviewState.MANUAL_CORRECTED),
    ]                            # 人工点框外——人工优先保留
    inside, outside = split_outside_isolation(panel, box)
    assert len(inside) == 3 and len(outside) == 2
    assert all(p.pixel_x in (30, 970) for p in outside)


def test_isolation_serialization_roundtrip():
    panel = _panel()
    panel.isolation_bbox = (10, 20, 30, 40)
    restored = Panel.from_dict(panel.to_dict())
    assert restored.isolation_bbox == (10.0, 20.0, 30.0, 40.0)
    plain = Panel.from_dict(Panel(label="x").to_dict())
    assert plain.isolation_bbox is None


# ---------------------------------------------------------------- 吸附（门：延长线取点网格）
def test_snap_uniform_locks_x_and_skips_manual():
    panel = _panel()
    pts = [
        _pt(296, 400),                                       # dx=4 → 吸附到 300
        _pt(296, 500, source="manual",
            review=ReviewState.MANUAL_CORRECTED),           # 人工不碰
        _pt(250, 400),                                       # dx=50 > 容差 12 → 不动
    ]
    panel.series[0].points = pts
    changed = snap_points_to_gridlines(panel)
    assert changed == 1
    assert pts[0].pixel_x == 300 and pts[0].extra["cv_snapped"] is True
    assert pts[0].extra["snap_from_x"] == 296
    assert pts[1].pixel_x == 296 and "cv_snapped" not in pts[1].extra
    assert pts[2].pixel_x == 250


def test_snap_non_uniform_axis_off():
    panel = _panel(uniform=False)          # 间距 200/200/1000 → 非等间隔
    panel.series[0].points = [_pt(296, 400)]
    assert snap_points_to_gridlines(panel) == 0
    panel2 = _panel(kind="category")       # 类别轴天然等间隔语义
    assert x_axis_uniform(panel2.group("x")) is True


def test_gridline_positions_sorted():
    panel = _panel()
    assert gridline_positions(panel.group("x")) == [100, 300, 500, 700, 900]


# ---------------------------------------------------------------- 数量校验（门④）
def test_multiple_points_in_slot_are_diagnostic_only():
    panel = _panel()
    panel.series[0].points = [
        _pt(300, 400), _pt(302, 410),      # 同槽位两点（dx=2 < 0.35*200）
        _pt(500, 400),
    ]
    dups = find_duplicate_points(panel)
    assert len(dups) == 1 and dups[0]["count"] == 2
    flagged = [p for p in panel.series[0].points if p.extra.get("suggest_delete")]
    assert not flagged
    codes = [w["code"] for w in cardinality_warnings(panel)]
    assert "POINT_SLOT_MULTIPLE" in codes
    assert "POINT_DUPLICATE_SUSPECT" not in codes


def test_missing_interior_and_edge_and_alternating():
    panel = _panel()
    # 槽位 100..900（5 条）：系列占 100,500,700,900 → 内部缺 300
    panel.series[0].points = [_pt(100, 400), _pt(500, 400),
                              _pt(700, 400), _pt(900, 400)]
    interior, edges = find_missing_slots(panel)
    assert [m["slot_x"] for m in interior] == [300]
    assert edges == []                     # 占满 100..900 两端，无端缺
    # 占 300..900 → 前端缺 100 → edge note before=1
    panel2 = _panel()
    panel2.series[0].points = [_pt(300, 400), _pt(500, 400), _pt(700, 400)]
    interior2, edges2 = find_missing_slots(panel2)
    assert not interior2                      # 内部无缺（300-700 连续）
    assert any(n.get("before") == 1 for n in edges2)
    # 隔一漏一：占 100,300,700,900 → 缺 500（内部交替）
    panel3 = _panel()
    panel3.series[0].points = [_pt(100, 400), _pt(300, 400),
                               _pt(700, 400), _pt(900, 400)]
    interior3, _ = find_missing_slots(panel3)
    assert [m["slot_x"] for m in interior3] == [500]


def test_missing_warnings_codes():
    panel = _panel()
    panel.series[0].points = [_pt(100, 400), _pt(700, 400)]   # 内部缺 300/500
    codes = [w["code"] for w in cardinality_warnings(panel)]
    assert "POINT_MISSING_SUSPECT" in codes
    panel2 = _panel(uniform=False)
    assert cardinality_warnings(panel2) == []   # 非等间隔不适用延长线尺


# ---------------------------------------------------------------- 排序（乱序根治）
def test_sort_by_x():
    panel = _panel()
    panel.series[0].points = [_pt(700, 1), _pt(100, 2), _pt(500, 3), _pt(300, 4)]
    sort_series_points_by_x(panel)
    xs = [p.pixel_x for p in panel.series[0].points]
    assert xs == sorted(xs) and xs == [100, 300, 500, 700]


# ---------------------------------------------------------------- 后处理编排
class _FakeEngine:
    class recalc:
        @staticmethod
        def recompute_panel(panel):
            for s in panel.series:
                for p in s.points:
                    p.x_value = p.pixel_x


def test_post_process_panel_stats_and_idempotent():
    panel = _panel()
    panel.series[0].points = [
        _pt(296, 400),                       # 保留真实位置，参考线不移动点
        _pt(30, 400),                        # 隔离剔除
        _pt(700, 400), _pt(100, 400),        # 乱序 → 排序
        _pt(500, 400, source="manual",
            review=ReviewState.MANUAL_CORRECTED),   # 人工不碰
    ]
    stats = post_process_panel(panel, engine=_FakeEngine())
    assert stats["removed"] == 1
    assert stats["snapped"] == 0
    pts = panel.series[0].points
    assert len(pts) == 4
    assert [p.pixel_x for p in pts] == [100, 296, 500, 700]
    assert not pts[1].extra.get("cv_snapped")
    assert any(w["code"] == "POINT_REMOVED_OUTSIDE" for w in panel.warnings)
    # 幂等：重复执行不再剔除/位移
    stats2 = post_process_panel(panel, engine=_FakeEngine())
    assert stats2["removed"] == 0 and stats2["snapped"] == 0
    assert len(panel.series[0].points) == 4


def test_post_process_target_summary():
    target = ExtractionTarget()
    panel = _panel()
    panel.series[0].points = [_pt(300, 400), _pt(500, 400), _pt(30, 400)]
    target.panels = [panel]
    msg = post_process_target(target, engine=_FakeEngine())
    assert "隔离剔除" in msg


def test_isolation_guard_suspends_mass_removal():
    """安全线：剔除比例 >40%（切分不完整/拼块 panel）→ 不剔除只告警。"""
    panel = _panel()
    # 9 个点里 8 个在隔离框外（y=780 > 720+3）→ 89% 超线 → 暂停剔除
    panel.series[0].points = ([_pt(300, 780) for _ in range(8)]
                               + [_pt(300, 400)])
    stats = post_process_panel(panel, engine=_FakeEngine())
    assert stats["removed"] == 0
    assert len(panel.series[0].points) == 9      # 一个都没删
    assert any(w["code"] == "ISOLATION_SUSPENDED" for w in panel.warnings)
