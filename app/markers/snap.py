"""【V4 Phase 2】墨点质心吸附原语（重定位/提点共用的落地机制）。

三结局（V4 方案 §4.2）：single=吸附成功 / multi=取最近+AMBIGUOUS /
empty=丢弃（幻觉保险丝——零墨=VLM 无法凭空造点）。
纯 CV 无状态无 LLM → 天然确定性。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np


@dataclass(frozen=True)
class SnapResult:
    status: str                          # single | multi | empty
    centroid: Optional[tuple[float, float]] = None   # 全图坐标
    candidates: int = 0                  # ROI 内墨团数（multi 证据）


def snap_to_ink(image: np.ndarray, x_px: float, y_px: float,
                radius: int = 26, min_area: int = 12,
                dark_thresh: int = 225) -> SnapResult:
    """在 (x,y)±radius 的 ROI 内找墨团，返回最近墨团质心（亚像素）。

    候选=ROI 内面积 ≥ min_area 的连通域（质心在半径内）；
    0 个=empty（幻觉保险丝）；≥2 个=multi（取最近，调用方标 AMBIGUOUS）。
    """
    h, w = image.shape[:2]
    x0, x1 = max(0, int(x_px - radius)), min(w, int(x_px + radius))
    y0, y1 = max(0, int(y_px - radius)), min(h, int(y_px + radius))
    if x1 <= x0 or y1 <= y0:
        return SnapResult(status="empty")
    roi = image[y0:y1, x0:x1]
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi
    mask = (gray < dark_thresh).astype(np.uint8)
    n, _labels, stats, centroids = cv2.connectedComponentsWithStats(mask, 8)
    found: list[tuple[float, float, float]] = []   # (dist, gx, gy)
    for i in range(1, n):
        if stats[i][4] < min_area:
            continue
        gx, gy = x0 + centroids[i][0], y0 + centroids[i][1]
        dist = ((gx - x_px) ** 2 + (gy - y_px) ** 2) ** 0.5
        if dist <= radius:
            found.append((dist, float(gx), float(gy)))
    if not found:
        return SnapResult(status="empty")
    found.sort(key=lambda t: t[0])
    status = "single" if len(found) == 1 else "multi"
    return SnapResult(status=status, centroid=(found[0][1], found[0][2]),
                      candidates=len(found))
