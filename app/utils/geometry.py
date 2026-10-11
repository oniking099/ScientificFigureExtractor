"""几何工具：距离、投影、ROI 构造等通用函数。"""

from __future__ import annotations

import math

from app.models.schemas import BBox, Point


def distance(a: Point, b: Point) -> float:
    return math.hypot(a.x - b.x, a.y - b.y)


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def roi_around(center: Point, radius: float, bounds: BBox | None = None) -> BBox:
    """以 center 为圆心构造方形 ROI；bounds 提供时裁剪到界内。"""
    roi = BBox(center.x - radius, center.y - radius, center.x + radius, center.y + radius)
    if bounds is None:
        return roi
    return BBox(
        clamp(roi.x1, bounds.x1, bounds.x2),
        clamp(roi.y1, bounds.y1, bounds.y2),
        clamp(roi.x2, bounds.x1, bounds.x2),
        clamp(roi.y2, bounds.y1, bounds.y2),
    )


def bbox_union(boxes: list[BBox]) -> BBox | None:
    if not boxes:
        return None
    return BBox(
        min(b.x1 for b in boxes), min(b.y1 for b in boxes),
        max(b.x2 for b in boxes), max(b.y2 for b in boxes),
    )


def vertical_overlap_ratio(a: BBox, b: BBox) -> float:
    """两 bbox 垂直方向重叠比例（用于刻度-轴归属判断）。"""
    iy1, iy2 = max(a.y1, b.y1), min(a.y2, b.y2)
    if iy2 <= iy1:
        return 0.0
    return (iy2 - iy1) / min(a.height, b.height)
