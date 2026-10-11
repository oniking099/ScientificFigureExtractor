"""Debug Overlay 渲染（第三十八节）：在页面图上叠加检测层。

图层：regions（区域框）、后续阶段追加 ocr/axes/ticks/markers/errorbars/
bars/boxes/legend/table_cells/values。可保存为图片。
"""

from __future__ import annotations

import cv2
import numpy as np

from ..models.schemas import BBox, PageAnalysisResult, RegionKind

KIND_COLORS = {
    RegionKind.FIGURE: (0, 160, 0),      # 绿
    RegionKind.TABLE: (200, 0, 0),       # 蓝
    RegionKind.CAPTION: (0, 120, 220),   # 橙
    RegionKind.BODY_TEXT: (128, 128, 128),
    RegionKind.HEADER: (128, 128, 200),
    RegionKind.FOOTER: (128, 128, 200),
    RegionKind.LEGEND: (0, 200, 200),
}


def draw_regions(image: np.ndarray, analysis: PageAnalysisResult) -> np.ndarray:
    """绘制区域框与标签。"""
    canvas = image.copy()
    for region in analysis.regions:
        color = KIND_COLORS.get(region.kind, (0, 0, 255))
        x1, y1 = int(region.bbox.x1), int(region.bbox.y1)
        x2, y2 = int(region.bbox.x2), int(region.bbox.y2)
        thickness = 2 if region.kind in (RegionKind.FIGURE, RegionKind.TABLE) else 1
        cv2.rectangle(canvas, (x1, y1), (x2, y2), color, thickness)
        label = f"{region.kind.value} {region.confidence:.2f}"
        _label(canvas, x1, max(0, y1 - 6), label, color)
    return canvas


def draw_boxes(
    image: np.ndarray,
    boxes: list[BBox],
    color=(0, 0, 255),
    labels: list[str] | None = None,
    thickness: int = 1,
) -> np.ndarray:
    """通用 bbox 叠加（marker/errorbar/cells 等复用）。"""
    canvas = image.copy()
    for index, box in enumerate(boxes):
        p1 = (int(box.x1), int(box.y1))
        p2 = (int(box.x2), int(box.y2))
        cv2.rectangle(canvas, p1, p2, color, thickness)
        if labels and index < len(labels) and labels[index]:
            _label(canvas, p1[0], max(0, p1[1] - 4), labels[index], color)
    return canvas


def draw_points(
    image: np.ndarray,
    points_xy: list[tuple[float, float]],
    color=(0, 0, 255),
    radius: int = 4,
    labels: list[str] | None = None,
) -> np.ndarray:
    canvas = image.copy()
    for index, (x, y) in enumerate(points_xy):
        cv2.circle(canvas, (int(x), int(y)), radius, color, -1)
        cv2.circle(canvas, (int(x), int(y)), radius + 2, (255, 255, 255), 1)
        if labels and index < len(labels) and labels[index]:
            _label(canvas, int(x) + radius + 2, int(y) - 2, labels[index], color)
    return canvas


def _label(canvas: np.ndarray, x: int, y: int, text: str, color) -> None:
    (w, h), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1)
    cv2.rectangle(canvas, (x, max(0, y - h - 3)), (x + w + 2, y + 2), (255, 255, 255), -1)
    cv2.putText(canvas, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1, cv2.LINE_AA)


def save_overlay(image: np.ndarray, analysis: PageAnalysisResult, path) -> None:
    import pathlib

    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), draw_regions(image, analysis))
