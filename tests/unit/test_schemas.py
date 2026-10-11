"""基础数据结构（BBox / ConfidenceLevel）与几何工具测试。"""

from __future__ import annotations

from app.models.schemas import BBox, ConfidenceLevel, Point
from app.utils.geometry import bbox_union, clamp, distance, roi_around, vertical_overlap_ratio


def test_bbox_normalizes_and_properties():
    box = BBox(10, 20, 4, 8)  # 乱序输入自动归一
    assert (box.x1, box.y1, box.x2, box.y2) == (4, 8, 10, 20)
    assert box.width == 6 and box.height == 12
    assert box.center == Point(7, 14)
    assert box.contains(Point(5, 10))
    assert not box.contains(Point(0, 0))


def test_bbox_iou():
    a = BBox(0, 0, 10, 10)
    assert a.iou(BBox(0, 0, 10, 10)) == 1.0
    # 交集 5×5=25，并集 100+100-25=175
    assert a.iou(BBox(5, 5, 15, 15)) == 25 / 175
    assert a.iou(BBox(20, 20, 30, 30)) == 0.0


def test_confidence_levels():
    assert ConfidenceLevel.of(0.95) is ConfidenceLevel.HIGH
    assert ConfidenceLevel.of(0.7) is ConfidenceLevel.MEDIUM
    assert ConfidenceLevel.of(0.3) is ConfidenceLevel.LOW
    assert ConfidenceLevel.of(0.6) is ConfidenceLevel.MEDIUM


def test_geometry_helpers():
    assert distance(Point(0, 0), Point(3, 4)) == 5.0
    assert clamp(5, 0, 3) == 3

    roi = roi_around(Point(50, 50), 10, bounds=BBox(45, 45, 100, 100))
    assert roi.x1 == 45 and roi.y1 == 45  # 裁剪到边界

    union = bbox_union([BBox(0, 0, 5, 5), BBox(10, 10, 20, 20)])
    assert (union.x1, union.y1, union.x2, union.y2) == (0, 0, 20, 20)
    assert bbox_union([]) is None

    assert vertical_overlap_ratio(BBox(0, 0, 10, 10), BBox(0, 5, 10, 15)) == 0.5
