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
    def detect(self, image: np.ndarray, items: list[OCRItem], region_bbox: Optional[BBox] = None,
               *, y_model_type: str | None = None) -> AxisDetectionResult:
        result = self._detect_with_thresholds(image, items, region_bbox, h_ratio=0.55, v_ratio=0.5, y_model_type=y_model_type)
        if result.x_axis_y is None or result.y_axis_x is None:
            # 宽松重试：子图 crop 常含图例/边距，轴线占宽比低（真实文献踩坑）
            relaxed = self._detect_with_thresholds(image, items, region_bbox, h_ratio=0.3, v_ratio=0.3, y_model_type=y_model_type)
            if relaxed.x_axis_y is not None and relaxed.y_axis_x is not None:
                return relaxed
        return result

    def _detect_with_thresholds(self, image, items, region_bbox, *, h_ratio: float, v_ratio: float,
                                y_model_type: str | None = None) -> AxisDetectionResult:
        result = AxisDetectionResult()
        height, width = image.shape[:2]

        # 证据 1：长直线（轴脊）
        h_lines, v_lines, h_spans = self._long_lines(
            image, h_ratio=h_ratio, v_ratio=v_ratio, with_spans=True)
        x_axis_y = self._pick_bottom_axis(h_lines, height) if h_lines else None
        if x_axis_y is None:
            # 【A04 本批】JPEG 8×8 块边界振铃使 Canny 边缘碎裂、Hough 拼不出
            # 长线（Engela 2021 Fig.6 面板 b 实测：x 轴暗核 699px 连续而边缘
            # 散布相邻 5 行全碎）。轴线暗像素的连续游程不依赖边缘锐度，与
            # Hough 同口径兜底；文字行最长游程=单词长、灰柱填充>128 不参与。
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
            x_axis_y = self._pick_bottom_axis(
                self._dark_run_lines(gray, horizontal=True,
                                     min_len=int(h_ratio * width)), height)
            if x_axis_y is not None:
                result.evidence.append(f"暗游程长横线 y={x_axis_y:.0f}")
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
        y_axis_x = (self._pick_left_axis(v_lines, width, h_spans=h_spans,
                                         gray=gray, x_axis_y=x_axis_y)
                    if v_lines else None)
        if y_axis_x is None:
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
            y_axis_x = self._pick_left_axis(
                self._dark_run_lines(gray, horizontal=False,
                                     min_len=int(v_ratio * height)),
                width, h_spans=h_spans, gray=gray, x_axis_y=x_axis_y)
            if y_axis_x is not None:
                result.evidence.append(f"暗游程长竖线 x={y_axis_x:.0f}")
        if x_axis_y is not None and not any(str(e).startswith("暗游程长横线") for e in result.evidence):
            result.evidence.append(f"Hough 长横线 y={x_axis_y:.0f}")
        if y_axis_x is not None and not any(str(e).startswith(("Hough 长竖线", "暗游程长竖线")) for e in result.evidence):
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
        x_min = y_axis_x
        # A tall bar edge is not a right frame. Prefer the measured bottom
        # axis segment that actually meets this panel's left axis.
        tolerance = max(1.0, 0.004 * min(width, height))
        axis_spans = sorted((left, right) for y, left, right in h_spans
                            if abs(y - x_axis_y) <= tolerance)
        axis_right = None
        for left, right in axis_spans:
            if axis_right is None:
                if left <= y_axis_x + tolerance and right > y_axis_x + 0.2 * width:
                    axis_right = right
            elif left <= axis_right + tolerance:
                # Canny can split one axis at bar intersections. Only join
                # collinear segments connected to the already measured span.
                axis_right = max(axis_right, right)
        if axis_right is not None:
            x_max = axis_right
            result.evidence.append(f"X 轴横线范围 x={x_min:.0f}..{x_max:.0f}")
        else:
            x_max = self._right_extent(items, v_lines, width, y_axis_x)
        y_min, y_max = self._top_extent(items, h_lines, height, x_axis_y), x_axis_y
        result.plot_bbox = BBox(x_min, y_min, x_max, y_max)
        result.x_axis_y, result.y_axis_x = x_axis_y, y_axis_x

        # 刻度筛选
        result.x_tick_items = select_x_tick_items(items, x_axis_y, x_min, x_max)
        result.y_tick_items = select_y_tick_items(items, y_axis_x, y_min, y_max, model_type=y_model_type)
        result.confidence = 0.6 + 0.1 * min(2, len(result.evidence))
        if len(result.x_tick_items) >= 2 and len(result.y_tick_items) >= 2:
            result.confidence = min(0.95, result.confidence + 0.15)
        return result

    # ------------------------------------------------------------------ 直线证据

    @staticmethod
    def _long_lines(image: np.ndarray, *, h_ratio: float = 0.55, v_ratio: float = 0.5,
                    with_spans: bool = False):
        """返回（长横线 y 列表, 长竖线 x 列表）。阈值可调（子图 crop 用宽松值）。"""
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
        edges = cv2.Canny(gray, 60, 160)
        height, width = gray.shape
        h_min, v_min = int(h_ratio * width), int(v_ratio * height)
        lines = cv2.HoughLinesP(edges, 1, np.pi / 720, threshold=80,
                                minLineLength=min(h_min, v_min), maxLineGap=6)
        h_ys, v_xs, h_spans = [], [], []
        if lines is None:
            return (h_ys, v_xs, h_spans) if with_spans else (h_ys, v_xs)
        for x1, y1, x2, y2 in lines[:, 0]:
            if abs(y2 - y1) <= 3 and abs(x2 - x1) >= h_min:
                h_ys.append((y1 + y2) / 2)
                h_spans.append(((y1 + y2) / 2, float(min(x1, x2)),
                                float(max(x1, x2))))
            elif abs(x2 - x1) <= 3 and abs(y2 - y1) >= v_min:
                v_xs.append((x1 + x2) / 2)
        return (h_ys, v_xs, h_spans) if with_spans else (h_ys, v_xs)

    @staticmethod
    def _pick_bottom_axis(h_ys: list[float], height: int) -> Optional[float]:
        """底部轴：位于下半区的候选中最靠下者（箱线图多横线时取中位线簇下方最近者）。"""
        lower = [y for y in h_ys if y > 0.35 * height]
        if not lower:
            return None
        return float(max(lower))

    @staticmethod
    def _pick_left_axis(v_xs: list[float], width: int, *,
                        h_spans=None, gray=None,
                        x_axis_y: Optional[float] = None) -> Optional[float]:
        left = [x for x in v_xs if x < 0.5 * width]
        if not left:
            return None
        # 【A04 本批】切分残条（邻面板边框贴裁剪缘，≤0.5% 宽）不是本子图
        # 的轴；存在内侧候选时跳过贴缘线，仅剩贴缘线时保留（贴轴紧框）。
        inner = [x for x in left if x > 0.005 * width]
        if inner:
            pass
        x_edge = float(min(left))
        if not inner or x_edge > 0.005 * width:
            return x_edge
        x_inner = float(min(inner))
        if h_spans and x_axis_y is not None:
            tol = max(2.0, 0.01 * width)
            if any(abs(y - x_axis_y) <= 4 and l <= x_edge + tol and r >= x_inner - tol
                   for y, l, r in h_spans):
                return x_edge
        if gray is not None and x_axis_y is not None and x_inner - x_edge >= 10:
            y0 = max(0, int(round(x_axis_y)) - 2)
            y1 = min(gray.shape[0], int(round(x_axis_y)) + 3)
            xa = min(gray.shape[1], int(round(x_edge)) + 3)
            xb = max(xa + 1, min(gray.shape[1], int(round(x_inner)) - 3))
            strip = gray[y0:y1, xa:xb]
            if strip.size > 0 and float((strip < 160).any(axis=0).mean()) >= 0.7:
                return x_edge
        return x_inner

    @staticmethod
    def _dark_run_lines(gray: np.ndarray, *, horizontal: bool,
                        min_len: int) -> list[float]:
        """长暗游程行/列中心（A04 本批：Canny+Hough 对压缩振铃轴线的兜底）。

        轴线暗核（<128）的连续游程不依赖边缘锐度；文字行/列的最长游程≈
        单词长度（远小于 min_len），灰柱填充>128 不参与。相邻行/列聚簇
        （≤2）取中心。min_len 与该方向 Hough 阈值同口径。
        """
        if min_len <= 0:
            return []
        mask = gray < 128
        hits: list[float] = []
        lines = mask if horizontal else mask.T
        for i, line in enumerate(lines):
            idx = np.flatnonzero(line)
            if idx.size < min_len:
                continue
            breaks = np.flatnonzero(np.diff(idx) > 1)
            runs = np.split(idx, breaks + 1)
            if max(run.size for run in runs) >= min_len:
                hits.append(float(i))
        centers: list[float] = []
        cluster: list[float] = []
        for i in hits:
            if cluster and i - cluster[-1] <= 2:
                cluster.append(i)
            else:
                if cluster:
                    centers.append(float(np.mean(cluster)))
                cluster = [i]
        if cluster:
            centers.append(float(np.mean(cluster)))
        return centers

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
