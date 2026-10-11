"""坐标轴检测（第十二节）：plot_bbox + X/Y 轴定位。

综合证据（禁止只找一条黑线）：
1. OpenCV 长直线（Hough）：matplotlib/出版图的轴脊是标准长线
2. OCR 刻度带：短数值/日期文本成排对齐
3. 矢量线（原生 PDF 图）

输出 AxisDetectionResult；无轴线但有刻度带时仍可定位（第十二节要求）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import cv2
import numpy as np

from ..models.schemas import BBox
from ..ocr.ocr_result import OCRItem
from .tick_detector import select_x_tick_items, select_y_tick_items


@dataclass
class AxisDetectionResult:
    plot_bbox: Optional[BBox] = None
    x_axis_y: Optional[float] = None      # X 轴线像素 y
    y_axis_x: Optional[float] = None      # Y 轴线像素 x
    x_tick_items: list[OCRItem] = field(default_factory=list)
    y_tick_items: list[OCRItem] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    confidence: float = 0.0

    def to_dict(self) -> dict:
        return {
            "plot_bbox": None if self.plot_bbox is None else [self.plot_bbox.x1, self.plot_bbox.y1, self.plot_bbox.x2, self.plot_bbox.y2],
            "x_axis_y": self.x_axis_y, "y_axis_x": self.y_axis_x,
            "n_x_ticks": len(self.x_tick_items), "n_y_ticks": len(self.y_tick_items),
            "evidence": self.evidence, "confidence": round(self.confidence, 3),
        }


class AxisDetector:
    def detect(self, image: np.ndarray, items: list[OCRItem], region_bbox: Optional[BBox] = None) -> AxisDetectionResult:
        result = self._detect_with_thresholds(image, items, region_bbox, h_ratio=0.55, v_ratio=0.5)
        if result.x_axis_y is None or result.y_axis_x is None:
            # 宽松重试：子图 crop 常含图例/边距，轴线占宽比低（真实文献踩坑）
            relaxed = self._detect_with_thresholds(image, items, region_bbox, h_ratio=0.3, v_ratio=0.3)
            if relaxed.x_axis_y is not None and relaxed.y_axis_x is not None:
                return relaxed
        return result

    def _detect_with_thresholds(self, image, items, region_bbox, *, h_ratio: float, v_ratio: float) -> AxisDetectionResult:
        result = AxisDetectionResult()
        height, width = image.shape[:2]

        # 证据 1：长直线（轴脊）
        h_lines, v_lines = self._long_lines(image, h_ratio=h_ratio, v_ratio=v_ratio)
        x_axis_y = self._pick_bottom_axis(h_lines, height) if h_lines else None
        y_axis_x = self._pick_left_axis(v_lines, width) if v_lines else None
        if x_axis_y is not None:
            result.evidence.append(f"Hough 长横线 y={x_axis_y:.0f}")
        if y_axis_x is not None:
            result.evidence.append(f"Hough 长竖线 x={y_axis_x:.0f}")

        # 证据 2：刻度带（无轴线时的兜底）
        if x_axis_y is None or y_axis_x is None:
            bands = self._tick_bands_without_axes(items, width, height)
            if x_axis_y is None and bands.get("x") is not None:
                x_axis_y = bands["x"]
                result.evidence.append(f"刻度带定位 X 轴 y={x_axis_y:.0f}")
            if y_axis_x is None and bands.get("y") is not None:
                y_axis_x = bands["y"]
                result.evidence.append(f"刻度带定位 Y 轴 x={y_axis_x:.0f}")

        if x_axis_y is None or y_axis_x is None:
            result.confidence = 0.0
            return result

        # plot_bbox：轴线 + 内容范围推断
        x_min, x_max = y_axis_x, self._right_extent(items, v_lines, width, y_axis_x)
        y_min, y_max = self._top_extent(items, h_lines, height, x_axis_y), x_axis_y
        result.plot_bbox = BBox(x_min, y_min, x_max, y_max)
        result.x_axis_y, result.y_axis_x = x_axis_y, y_axis_x

        # 刻度筛选
        result.x_tick_items = select_x_tick_items(items, x_axis_y, x_min, x_max)
        result.y_tick_items = select_y_tick_items(items, y_axis_x, y_min, y_max)
        result.confidence = 0.6 + 0.1 * min(2, len(result.evidence))
        if len(result.x_tick_items) >= 2 and len(result.y_tick_items) >= 2:
            result.confidence = min(0.95, result.confidence + 0.15)
        return result

    # ------------------------------------------------------------------ 直线证据

    @staticmethod
    def _long_lines(image: np.ndarray, *, h_ratio: float = 0.55, v_ratio: float = 0.5):
        """返回（长横线 y 列表, 长竖线 x 列表）。阈值可调（子图 crop 用宽松值）。"""
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
        edges = cv2.Canny(gray, 60, 160)
        height, width = gray.shape
        h_min, v_min = int(h_ratio * width), int(v_ratio * height)
        lines = cv2.HoughLinesP(edges, 1, np.pi / 720, threshold=80,
                                minLineLength=min(h_min, v_min), maxLineGap=6)
        h_ys, v_xs = [], []
        if lines is None:
            return h_ys, v_xs
        for x1, y1, x2, y2 in lines[:, 0]:
            if abs(y2 - y1) <= 3 and abs(x2 - x1) >= h_min:
                h_ys.append((y1 + y2) / 2)
            elif abs(x2 - x1) <= 3 and abs(y2 - y1) >= v_min:
                v_xs.append((x1 + x2) / 2)
        return h_ys, v_xs

    @staticmethod
    def _pick_bottom_axis(h_ys: list[float], height: int) -> Optional[float]:
        """底部轴：位于下半区的候选中最靠下者（箱线图多横线时取中位线簇下方最近者）。"""
        lower = [y for y in h_ys if y > 0.35 * height]
        if not lower:
            return None
        return float(max(lower))

    @staticmethod
    def _pick_left_axis(v_xs: list[float], width: int) -> Optional[float]:
        left = [x for x in v_xs if x < 0.5 * width]
        if not left:
            return None
        return float(min(left))

    # ------------------------------------------------------------------ 刻度带兜底

    @staticmethod
    def _tick_bands_without_axes(items: list[OCRItem], width: int, height: int) -> dict:
        """无轴线时：短数值文本的成排行/列。"""
        from ..utils.dates import MONTH_LETTER_TEMPLATE

        def tick_like(text: str) -> bool:
            t = text.strip()
            if any(ch.isdigit() for ch in t):
                return True
            # 单字母月份刻度（J/F/M…，含拆分后的 ocr-split 项）
            return len(t) == 1 and t.upper() in MONTH_LETTER_TEMPLATE

        numeric_items = [
            i for i in items
            if i.bbox.width < 0.15 * width and i.bbox.height < 0.05 * height
            and tick_like(i.text)
        ]
        result = {}
        # X 轴带：按 y1 聚类，取底部且数量 ≥2 的带
        ys = sorted(numeric_items, key=lambda i: i.bbox.y1)
        bands: list[tuple[float, list[OCRItem]]] = []
        for item in ys:
            if bands and abs(item.bbox.y1 - bands[-1][0]) < 0.012 * height:
                bands[-1][1].append(item)
            else:
                bands.append([item.bbox.y1, [item]])
        valid_x = [(y, its) for y, its in bands if len(its) >= 2]
        if valid_x:
            y_level, its = max(valid_x, key=lambda p: p[0])
            result["x"] = y_level
        # Y 轴带：按 x2 聚类，取最左且数量 ≥2
        xs = sorted(numeric_items, key=lambda i: i.bbox.x2)
        bands_y: list[tuple[float, list[OCRItem]]] = []
        for item in xs:
            if bands_y and abs(item.bbox.x2 - bands_y[-1][0]) < 0.02 * width:
                bands_y[-1][1].append(item)
            else:
                bands_y.append([item.bbox.x2, [item]])
        valid_y = [(x, its) for x, its in bands_y if len(its) >= 2]
        if valid_y:
            x_level, its = min(valid_y, key=lambda p: p[0])
            result["y"] = x_level
        return result

    # ------------------------------------------------------------------ 边界推断

    @staticmethod
    def _right_extent(items, v_lines, width, y_axis_x) -> float:
        for x in sorted(v_lines or [], reverse=True):
            if x > y_axis_x + 0.2 * width:
                return x
        right_items = [i.bbox.x2 for i in items if i.bbox.x2 > y_axis_x + 0.15 * width]
        if right_items:
            return float(max(right_items)) + 4
        return width * 0.98

    @staticmethod
    def _top_extent(items, h_lines, height, x_axis_y) -> float:
        for y in sorted(h_lines or []):
            if y < x_axis_y - 0.15 * height:
                return y
        top_items = [i.bbox.y1 for i in items if i.bbox.y1 < x_axis_y - 0.15 * height]
        if top_items:
            return float(min(top_items)) - 4
        return height * 0.02
