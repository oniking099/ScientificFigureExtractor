"""误差棒检测（第二十节）：独立检测，禁止把误差棒长度当数据值。

在 marker 所在的理论 X 垂直条带内寻找细长垂直结构与端帽；
只输出像素坐标，数值转换由 AxisModel 完成。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

from ..markers.marker_detector import non_background_mask
from ..models.schemas import Point


@dataclass(frozen=True)
class ErrorbarPixels:
    center: Point
    upper_y: float          # 上端像素 y（图像坐标，向下增大）
    lower_y: float          # 下端像素 y
    symmetric: bool
    has_caps: bool
    confidence: float


class ErrorbarDetector:
    def __init__(self, cap_width_ratio: float = 1.6) -> None:
        self._cap_ratio = cap_width_ratio

    def detect_at(
        self,
        image: np.ndarray,
        marker_center: Point,
        marker_size: float,
        *,
        plot_y_top: float,
        plot_y_bottom: float,
    ) -> Optional[ErrorbarPixels]:
        """在 marker 正上/正下方寻找垂直误差棒。"""
        strip_half = max(3.0, marker_size * 0.45)
        x_lo = int(max(0, marker_center.x - strip_half))
        x_hi = int(min(image.shape[1], marker_center.x + strip_half + 1))
        if x_hi - x_lo < 2:
            return None

        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
        mask = non_background_mask(image)

        # 垂直条带内每行的命中宽度（判断端帽：宽度突变增大）
        def run_extent(y: int) -> tuple[float, float]:
            row = mask[max(0, y - 1):y + 2, x_lo:x_hi].max(axis=0)
            xs = np.nonzero(row)[0]
            if len(xs) == 0:
                return (float("nan"), 0.0)
            return (float(xs.min() + x_lo), float(xs.max() - x_lo + 1))

        marker_top = int(marker_center.y - marker_size * 0.75)
        marker_bottom = int(marker_center.y + marker_size * 0.75)

        upper_end = self._scan_direction(mask, x_lo, x_hi, marker_top, -1, int(plot_y_top), marker_size)
        lower_end = self._scan_direction(mask, x_lo, x_hi, marker_bottom, +1, int(plot_y_bottom), marker_size)
        if upper_end is None and lower_end is None:
            return None
        has_caps = self._has_cap(mask, x_lo, x_hi, upper_end if upper_end is not None else marker_top) \
            or self._has_cap(mask, x_lo, x_hi, lower_end if lower_end is not None else marker_bottom)
        # 单侧且无端帽 → 大概率是穿过 marker 的数据线，不是误差棒
        if (upper_end is None) != (lower_end is None) and not has_caps:
            return None
        upper_y = float(upper_end) if upper_end is not None else float(marker_top)
        lower_y = float(lower_end) if lower_end is not None else float(marker_bottom)

        up_span = marker_center.y - upper_y
        low_span = lower_y - marker_center.y
        denom = max(up_span + low_span, 1e-6)
        symmetric = abs(up_span - low_span) / denom < 0.35
        confidence = 0.5 + (0.2 if has_caps else 0.0) + (0.15 if symmetric else 0.0)
        confidence = min(0.9, confidence + 0.1 if (upper_end is not None and lower_end is not None) else 0.0)
        return ErrorbarPixels(
            center=marker_center, upper_y=float(upper_y), lower_y=float(lower_y),
            symmetric=symmetric, has_caps=has_caps, confidence=float(confidence),
        )

    def _scan_direction(self, mask, x_lo, x_hi, start_y, direction, boundary, marker_size):
        """从 marker 边缘向外扫，越过 gap 容忍度仍无像素则停止；返回最远连续端点。"""
        gap_tolerance = max(2, int(marker_size * 0.5))
        y = start_y
        gap = 0
        last_hit = None
        while (direction < 0 and y > boundary) or (direction > 0 and y < boundary):
            row = mask[max(0, y - 1):y + 2, x_lo:x_hi].max(axis=0)
            if row.any():
                last_hit = y
                gap = 0
            else:
                gap += 1
                if gap > gap_tolerance:
                    break
            y += direction
        if last_hit is None:
            return None
        return float(last_hit)

    def _has_cap(self, mask, x_lo, x_hi, y: float) -> bool:
        """端帽：端点附近行宽度显著大于条带平均宽度。"""
        y = int(round(y))
        if y < 1 or y >= mask.shape[0] - 1:
            return False
        strip_w = x_hi - x_lo
        row = mask[y - 1:y + 2, x_lo:x_hi].max(axis=0)
        width = float(row.sum())
        return width >= self._cap_ratio * max(2.0, strip_w * 0.35)
