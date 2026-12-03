"""Marker 检测（第十七、十八节）：理论 X 锚定的局部 ROI + 候选评分。

绝对禁止：全图找黑点、connected component 直接当数据点、"删线找点"。
线与误差棒像素保留原样，只作为评分时的结构先验（细长低曲率降权）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import cv2
import numpy as np

from ..models.schemas import BBox, Point


@dataclass(frozen=True)
class MarkerCandidate:
    bbox: BBox
    center: Point
    area: float
    color_bgr: tuple[int, int, int]
    shape: str = "unknown"
    filled: bool = True
    score: float = 0.0
    reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "bbox": [self.bbox.x1, self.bbox.y1, self.bbox.x2, self.bbox.y2],
            "center": [self.center.x, self.center.y], "area": self.area,
            "color_bgr": list(self.color_bgr), "shape": self.shape,
            "filled": self.filled, "score": round(self.score, 3), "reasons": list(self.reasons),
        }


def non_background_mask(roi: np.ndarray) -> np.ndarray:
    """非背景（白/近白）像素掩码；线条、marker、误差棒都保留。"""
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi
    return (gray < 225).astype(np.uint8)


def dominant_color(roi: np.ndarray, mask: np.ndarray) -> tuple[int, int, int]:
    """掩码内主色（BGR）。掩码必须与 roi 同形。"""
    pixels = roi[mask > 0]
    if len(pixels) == 0:
        return (0, 0, 0)
    return tuple(int(v) for v in np.median(pixels, axis=0))


def _segment_dominant_color(roi: np.ndarray, ys: np.ndarray, xs: np.ndarray) -> tuple[int, int, int]:
    """段内坐标采样主色（P1）：_split_vertical_stack 返回的段是 ROI 的
    子数组，与 ROI 同形的掩码形状不匹配（原 dominant_color 调用 IndexError）。"""
    if len(ys) == 0:
        return (0, 0, 0)
    pixels = roi[ys, xs]
    if pixels.size == 0:
        return (0, 0, 0)
    return tuple(int(v) for v in np.median(pixels, axis=0))


class MarkerDetector:
    def __init__(
        self,
        *,
        min_size: int = 4,
        max_size: int = 64,
        max_candidates: int = 12,
    ) -> None:
        self._min_size = min_size
        self._max_size = max_size
        self._max_candidates = max_candidates
        self._scale = 1.0  # 分辨率当量（960px@150dpi = 1.0；300dpi crop ≈ 1.9）

    def set_resolution_scale(self, scale: float) -> None:
        """按分析图宽度设定分辨率当量：腐蚀强度与尺寸上限随之缩放。

        固定 2 次腐蚀只能断 ~4px 线；300dpi 渲染下实线宽 ~6px 会与 marker
        粘连成大块——按比例增强断线能力（通用规则，非图特判）。
        """
        self._scale = max(1.0, float(scale))

    def detect_in_roi(
        self,
        roi: np.ndarray,
        theoretical_x: float,
        roi_origin: Point,
        *,
        expected_size: Optional[float] = None,
        series_color: Optional[tuple[int, int, int]] = None,
        roi_radius: float = 30.0,
    ) -> list[MarkerCandidate]:
        """在局部 ROI 内寻找 marker 候选并评分。

        theoretical_x / roi_origin 均为全图坐标；roi 为裁剪图。
        分割策略：腐蚀断开细线（line 穿过 marker 不删线），再在原掩码上
        重建每个 marker 的精确形状——线与误差棒像素保留参与评分。
        """
        mask = non_background_mask(roi)
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
        # 暗度判据预计算：误差棒帽/浅灰注记是"浅填充"形状（暗像素占比低），
        # 真数据 marker（实心或深色描边）暗像素占比高——按组分内 <150 占比过滤
        if roi.ndim == 3:
            roi_gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        else:
            roi_gray = roi
        # 腐蚀断线：迭代数按分辨率当量缩放（150dpi 当量 ×2 断 ~4px 线；
        # 300dpi 当量 ×4 断 ~6px 实线），marker 中心区存活为种子。
        # 双档并集：实心 marker 在深档存活，空心/薄壁 marker 只在浅档存活
        # ——两档候选都收（按位置去重，长线残段由尺寸门限剔除）
        erode_iters = max(2, int(round(2 * self._scale)))
        trials = [it for it in sorted({erode_iters, 1}, reverse=True) if it >= 1]
        candidates: list[MarkerCandidate] = []

        size_lo = max((self._min_size - 2) * self._scale, (expected_size or 0) * 0.5)
        size_hi = min(self._max_size * self._scale, (expected_size or 10) * 2.2 * self._scale)

        for iters in trials:
            seeds = cv2.erode(mask, kernel, iterations=iters)
            seeds = cv2.morphologyEx(seeds, cv2.MORPH_CLOSE, kernel, iterations=1)
            n_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(
                seeds, connectivity=8)
            for label in range(1, n_labels):
                x, y, w, h, area = stats[label]
                if not (size_lo <= w <= size_hi and size_lo <= h <= size_hi):
                    continue
                aspect = w / max(h, 1)
                # 扁长形状（虚线短划 ~10×4）非 marker——marker 宽高接近
                if not (0.45 <= aspect <= 1.65):
                    continue
                # 种子膨胀回原掩码：恢复 marker 的真实边界（线区域被限制在邻域内）
                seed_mask = (labels == label).astype(np.uint8)
                grow = cv2.dilate(seed_mask, kernel, iterations=2)
                comp_mask = cv2.bitwise_and(mask, grow)
                n2, _l2, stats2, centroids2 = cv2.connectedComponentsWithStats(comp_mask, 8)
                # 取与种子重叠的最大分块
                best = max(range(1, n2), key=lambda li: stats2[li][4], default=None)
                if best is None:
                    continue
                sel = (_l2 == best)
                # 垂直堆叠切分：同日期不同系列的 marker 常被误差棒竖线粘连成
                # 一个高组分（h≫w）——按行密度谷切成多个 marker（茎行窄、体行宽）
                segments = _split_vertical_stack(sel)
                for seg in segments:
                    seg_ys, seg_xs = np.nonzero(seg)
                    if len(seg_ys) < 6:
                        continue
                    sy0, sy1 = int(seg_ys.min()), int(seg_ys.max())
                    sx0, sx1 = int(seg_xs.min()), int(seg_xs.max())
                    sw, sh = sx1 - sx0 + 1, sy1 - sy0 + 1
                    # bbox 填充率：细对角线/交叉残段 bbox 大而墨水少（≤0.43），
                    # 真实 marker（实心圆/方、环、三角）≥0.5
                    if len(seg_ys) < 0.45 * sw * sh:
                        continue
                    seg_ratio = float((roi_gray[seg_ys, seg_xs] < 150).mean())
                    if seg_ratio < 0.15:
                        continue  # 近背景浅填充（大片浅灰）非数据 marker
                    center = Point(roi_origin.x + float(seg_xs.mean()),
                                   roi_origin.y + float(seg_ys.mean()))
                    color = _segment_dominant_color(roi, seg_ys, seg_xs)
                    shape, filled = classify_shape(seg.astype(np.uint8), sw, sh)
                    bbox = BBox(roi_origin.x + sx0, roi_origin.y + sy0,
                                roi_origin.x + sx1 + 1, roi_origin.y + sy1 + 1)
                    score, reasons = self._score(
                        MarkerCandidate(bbox=bbox, center=center, area=float(len(seg_ys)),
                                        color_bgr=color, shape=shape, filled=filled),
                        theoretical_x, roi_radius, series_color, expected_size,
                    )
                    candidates.append(MarkerCandidate(
                        bbox=bbox, center=center, area=float(len(seg_ys)), color_bgr=color,
                        shape=shape, filled=filled, score=score, reasons=tuple(reasons),
                    ))

        # 双档并集去重：同一 marker 在两档腐蚀下都会出现——保留高分者
        deduped: list[MarkerCandidate] = []
        for cand in sorted(candidates, key=lambda c: c.score, reverse=True):
            if any((cand.center.x - d.center.x) ** 2 + (cand.center.y - d.center.y) ** 2
                   < max(5.0, 0.5 * cand.bbox.width) ** 2 for d in deduped):
                continue
            deduped.append(cand)
        return deduped[: self._max_candidates]

    @staticmethod
    def _score(candidate, theoretical_x, roi_radius, series_color, expected_size) -> tuple[float, list[str]]:
        reasons: list[str] = []
        score = 0.35
        # 1. 距理论 X 的水平距离（最重证据，指数衰减）
        dx = abs(candidate.center.x - theoretical_x)
        distance_score = float(np.exp(-3.0 * (dx / max(roi_radius, 1e-6)) ** 2))
        score += 0.3 * distance_score
        reasons.append(f"dx={dx:.0f}px(dist_score={distance_score:.2f})")
        # 2. 颜色与系列样式匹配
        if series_color is not None:
            dist = np.linalg.norm(np.array(candidate.color_bgr) - np.array(series_color))
            if dist < 40:
                score += 0.2
                reasons.append("颜色匹配系列")
            elif dist > 110:
                score -= 0.2
                reasons.append(f"颜色与系列差 {dist:.0f}")
        # 3. 尺寸一致性
        if expected_size:
            ratio = candidate.bbox.width / max(expected_size, 1)
            if 0.6 <= ratio <= 1.7:
                score += 0.1
                reasons.append("尺寸符合marker量级")
        # 4. 形状可信度（细长线条状低分）
        if candidate.shape in ("circle", "square", "triangle", "diamond", "star", "cross", "plus"):
            score += 0.1
        if candidate.shape == "line-like":
            score -= 0.25
            reasons.append("细长线状结构")
        return max(0.0, min(1.0, score)), reasons


def _split_vertical_stack(comp: np.ndarray) -> list[np.ndarray]:
    """垂直堆叠切分：误差棒茎粘连的多个 marker（高组分 h≫w）按行密度谷切开。

    marker 体行像素宽（≥0.35×组件最大行宽），茎行窄；连续体行成带，
    每带独立成段。非堆叠组分（h 未显著超过 w）原样返回。
    """
    h, w = comp.shape[:2]
    if h < max(1.6 * w, 1.6 * 8) or h < 14:
        return [comp]
    row_counts = comp.sum(axis=1).astype(int)
    wide = int(row_counts.max())
    dense = row_counts >= max(3, int(0.35 * wide))
    bands: list[tuple[int, int]] = []
    start = None
    for i, d in enumerate(dense):
        if d and start is None:
            start = i
        elif not d and start is not None:
            bands.append((start, i - 1))
            start = None
    if start is not None:
        bands.append((start, len(dense) - 1))
    # 合并间隔 ≤2 行的相邻带（marker 内部镂空/笔画断开）
    merged: list[list[int]] = []
    for b in bands:
        if merged and b[0] - merged[-1][1] <= 2:
            merged[-1][1] = b[1]
        else:
            merged.append([b[0], b[1]])
    # The caller samples the original ROI for both position and color. Keep
    # the row origin when a single connected stroke is split at a thin stem.
    segs = []
    for start, stop in merged:
        if stop-start+1 >= 4:
            segment = np.zeros_like(comp)
            segment[start:stop+1] = comp[start:stop+1]
            segs.append(segment)
    return segs if len(segs) >= 2 else [comp]


def classify_shape(comp_mask: np.ndarray, w: int, h: int) -> tuple[str, bool]:
    """轮廓几何分类（第十八节形状族 + filled/open）。"""
    contours, _ = cv2.findContours(comp_mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return ("unknown", True)
    contour = max(contours, key=cv2.contourArea)
    area = cv2.contourArea(contour)
    perimeter = cv2.arcLength(contour, True)
    filled = True
    if len(contours) > 1:  # 有内孔 → open marker
        filled = False
    if perimeter == 0:
        return ("unknown", filled)
    circularity = 4 * np.pi * area / (perimeter * perimeter)
    hull = cv2.convexHull(contour)
    hull_area = cv2.contourArea(hull) or 1.0
    solidity = area / hull_area
    approx = cv2.approxPolyDP(contour, 0.04 * perimeter, True)
    vertices = len(approx)

    aspect = w / max(h, 1)
    if aspect > 3.5 or aspect < 0.28:
        return ("line-like", filled)
    if circularity > 0.78 and 0.75 <= aspect <= 1.33:
        return ("circle", filled)
    if solidity < 0.55:  # 强凹形
        return ("cross", filled) if vertices > 8 else ("star", filled)
    if vertices <= 5:
        if 0.75 <= aspect <= 1.3:
            return ("square", filled)
        return ("triangle", filled)
    if vertices <= 8:
        if 0.6 <= aspect <= 1.7:
            return ("diamond", filled)
        return ("triangle", filled)
    return ("circle", filled)


def estimate_marker_size(samples: list[BBox]) -> Optional[float]:
    """从已检出样本估计典型 marker 尺寸（ROI 半径自适应输入之一）。"""
    widths = [s.width for s in samples]
    return float(np.median(widths)) if widths else None
