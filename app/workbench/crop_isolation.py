"""【V4 Phase 1】裁剪隔离与延长线网格（纯函数，engine 零依赖）。

隔离框 = panel 量程边界（X/Y 刻度像素范围 ± 边距，夹在 panel bbox 内）：
污染点（邻图溢入 / 图外标注）落在框外 → 删点证据#3（物理在子图外，
用户钦定的三类"不属于"之一）。贴边 ≤3px 的点视为截断数据保留。
延长线 = 轴组刻度的像素位置列表；等间隔图的点 x 吸附到最近延长线
（消 x 抖动，V4 方案 §1.2 取点网格）。人工锁死（manual /
MANUAL_CORRECTED / CONFIRMED）的点任何自动动作永不触碰。
"""

from __future__ import annotations

from typing import Optional

import numpy as np

from .models import AxisGroup, DataPoint, Panel, ReviewState, Series

EDGE_MARGIN_PX = 3.0   # 贴边容差：框外 ≤3px 视为截断保留（"超出量程不删"条款）
PAD_RATIO = 0.02       # 量程边界外扩（2% panel 长边）
SNAP_MAX_PX = 12.0     # 网格吸附上限（绝对像素）
SNAP_SPACING_RATIO = 0.35  # 吸附上限 = 相邻延长线间距的 35% 与 SNAP_MAX_PX 取小


def manual_locked(point: DataPoint) -> bool:
    """人工锁死：用户碰过的点自动流程永不改（界面原则 6）。"""
    return (point.source == "manual"
            or point.review_state in (ReviewState.MANUAL_CORRECTED,
                                      ReviewState.CONFIRMED))


def only_frame_line(image, point, box):
    """A measured border with no variation along it has no separate marker at this position."""
    x1, y1, x2, y2 = box
    radius = max(2, round(.02 * min(x2-x1, y2-y1)))
    x, y = round(point.pixel_x), round(point.pixel_y)
    near_h = min(abs(y-y1), abs(y-y2)) <= radius
    near_v = min(abs(x-x1), abs(x-x2)) <= radius
    if not (near_h or near_v):
        return False
    patch = image[max(0,y-radius):y+radius+1, max(0,x-radius):x+radius+1]
    if min(patch.shape[:2]) < radius or patch.max() == patch.min():
        return False
    return ((near_h and not np.ptp(patch, axis=1).any()) or
            (near_v and not np.ptp(patch, axis=0).any()))


def _tick_pixels(group: Optional[AxisGroup]) -> list[float]:
    if group is None:
        return []
    return [float(t.pixel) for t in group.ticks if t.pixel is not None]


def gridline_positions(group: Optional[AxisGroup]) -> list[float]:
    """延长线位置 = 刻度像素升序（V4 方案 §1.1）。"""
    return sorted(_tick_pixels(group))


def compute_isolation_bbox(panel: Panel) -> tuple[float, float, float, float]:
    """优先使用实际检测的绘图区，不把首末标签当作量程边界。

    旧工程无绘图区信息时保留兼容回退；人工隔离框由调用者优先使用。
    """
    px1, py1, px2, py2 = panel.bbox_analysis
    if panel.plot_bbox_analysis is not None:
        x1, y1, x2, y2 = panel.plot_bbox_analysis
        box = (max(x1, px1), max(y1, py1), min(x2, px2), min(y2, py2))
        if box[0] < box[2] and box[1] < box[3]:
            return box
    xs = _tick_pixels(panel.group("x"))
    ys = []
    for g in panel.axis_groups:
        if g.role == "y":
            ys.extend(_tick_pixels(g))
    pad = PAD_RATIO * max(px2 - px1, py2 - py1, 1.0)
    if xs and ys:
        box = (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)
    else:
        pts = [(p.pixel_x, p.pixel_y) for s in panel.series for p in s.points]
        if pts:
            box = (min(x for x, _ in pts) - pad, min(y for _, y in pts) - pad,
                   max(x for x, _ in pts) + pad, max(y for _, y in pts) + pad)
        else:
            return (px1, py1, px2, py2)
    # 夹在 panel bbox 内（隔离框只收窄不放大）
    box = (max(box[0], px1), max(box[1], py1), min(box[2], px2), min(box[3], py2))
    if box[2] - box[0] < 4 or box[3] - box[1] < 4:
        return (px1, py1, px2, py2)
    return box


def _outside(box, point: DataPoint) -> bool:
    """框外判定（含贴边容差：≤EDGE_MARGIN_PX 的溢出=截断，保留）。"""
    x1, y1, x2, y2 = box
    return (point.pixel_x < x1 - EDGE_MARGIN_PX
            or point.pixel_x > x2 + EDGE_MARGIN_PX
            or point.pixel_y < y1 - EDGE_MARGIN_PX
            or point.pixel_y > y2 + EDGE_MARGIN_PX)


def split_outside_isolation(panel: Panel,
                            box: Optional[tuple] = None
                            ) -> tuple[list[DataPoint], list[DataPoint]]:
    """返回 (框内点, 框外点)。人工锁定的点即使框外也归"框内"（人工优先）。"""
    if box is None:
        box = panel.isolation_bbox or compute_isolation_bbox(panel)
    inside: list[DataPoint] = []
    outside: list[DataPoint] = []
    for series in panel.series:
        for point in series.points:
            if _outside(box, point) and not manual_locked(point):
                outside.append(point)
            else:
                inside.append(point)
    return inside, outside


def x_axis_uniform(group: Optional[AxisGroup]) -> bool:
    """X 是否等间隔（延长线尺适用判据）：类别/日期型轴或近等距刻度。"""
    if group is None:
        return False
    kinds = {(t.kind or "") for t in group.ticks}
    if kinds & {"category", "month", "full-date"}:
        return True
    xs = sorted(_tick_pixels(group))
    if len(xs) < 2:
        return False
    gaps = [b - a for a, b in zip(xs, xs[1:])]
    return max(gaps) / max(min(gaps), 1e-6) <= 1.6


def snap_points_to_gridlines(panel: Panel) -> int:
    """等间隔图：点 x 吸附到最近 X 延长线（值锁定刻度值，消 x 抖动）。

    仅自动点（人工锁死跳过）；位移 ≤ 容差才吸（防"挪到别处"）。
    改动点写 extra.cv_snapped=True（§5.5 紫）与 extra.snap_from_x（首次吸附
    前的原值）。返回改动数；数值重算由调用方统一执行。
    """
    xg = panel.group("x")
    lines = gridline_positions(xg)
    if len(lines) < 2 or not x_axis_uniform(xg):
        return 0
    gaps = [b - a for a, b in zip(lines, lines[1:])]
    median_gap = sorted(gaps)[len(gaps) // 2]
    tol = min(SNAP_MAX_PX, SNAP_SPACING_RATIO * median_gap)
    changed = 0
    for series in panel.series:
        for point in series.points:
            if manual_locked(point) or point.extra.get("layer") == "bar":
                continue
            nearest = min(lines, key=lambda lx: abs(lx - point.pixel_x))
            dx = nearest - point.pixel_x
            if abs(dx) > 0.5 and abs(dx) <= tol:
                if "snap_from_x" not in point.extra:
                    point.extra["snap_from_x"] = point.pixel_x
                point.extra["cv_snapped"] = True
                point.pixel_x = nearest
                changed += 1
    return changed


def sort_series_points_by_x(panel: Panel) -> None:
    """统一按像素 x 升序（乱序根治，V4 方案 §4.3；确定性纯排序）。"""
    for series in panel.series:
        series.points.sort(key=lambda p: (p.pixel_x is None, p.pixel_x))
