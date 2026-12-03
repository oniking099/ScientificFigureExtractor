"""Marker 系列归属（第十九节）：Legend 样式优先，颜色聚类兜底。"""

from __future__ import annotations

import numpy as np

from ..models.schemas import SeriesStyle
from .marker_detector import MarkerCandidate


class MarkerTracker:
    def assign_series(
        self,
        markers: list[MarkerCandidate],
        styles: list[SeriesStyle],
    ) -> dict[int, str]:
        """返回 marker 下标 → 系列名。无法确定 → Unknown Series N。

        【E3a】形状门：图例样式带 marker_shape（黑白图例靠形状区分系列——
        颜色全同为黑，颜色匹配无法分离）时，形状不符的样式直接跳过；
        形状相符再按颜色距离择近。
        """
        assignment: dict[int, str] = {}
        if styles:
            # Equal-color printed disks and rings need a distinct fill sample
            # for naming. Generic color-only legends cannot merge the two.
            verified = [m for m in markers if "linked-raster-circle" in m.reasons]
            competing = {i for i,m in enumerate(markers) if m in verified and any(
                other.filled != m.filled and max(abs(a-b) for a,b in zip(other.color_bgr,m.color_bgr)) < 45
                for other in verified)}
            clusters = self.assign_series(markers, []) if competing else {}
            for index, marker in enumerate(markers):
                if index in competing:
                    assignment[index] = clusters[index]
                    continue
                best_name, best_dist = None, 10 ** 9
                fallback_name, fallback_dist = None, 10 ** 9
                for style in styles:
                    if style.color_bgr is None:
                        continue
                    dist = float(np.linalg.norm(
                        np.array(marker.color_bgr) - np.array(style.color_bgr)
                    ))
                    if style.marker_shape and marker.shape not in (
                            style.marker_shape, "unknown"):
                        # 形状不符：只作兜底候选（形状相符者优先胜出——黑白
                        # 同色系列靠此分离；形状错采时彩色靠颜色距离兜底）
                        if dist < fallback_dist:
                            fallback_name, fallback_dist = style.name, dist
                        continue
                    if dist < best_dist:
                        best_name, best_dist = style.name, dist
                if best_name is not None:
                    chosen, dist = best_name, best_dist
                else:
                    chosen, dist = fallback_name, fallback_dist
                if chosen is not None and dist <= 100:
                    assignment[index] = chosen   # ≤60 高置信；60-100 最近者仍可
                else:
                    assignment[index] = "Unknown Series"
            return assignment

        # 无 Legend：按 颜色+形状 聚类建系列（灰度图多系列形状不同颜色相同）
        centers = []
        labels: list[int] = []
        for marker in markers:
            color = np.array(marker.color_bgr, dtype=float)
            label = None
            fill = marker.filled if ("vector-pdf" in marker.reasons or
                                     "linked-raster-circle" in marker.reasons) else None
            for cluster_id, (center, shape, filled) in enumerate(centers):
                color_close = np.linalg.norm(color - np.array(center)) <= 45
                shape_same = shape == marker.shape
                if color_close and shape_same and fill == filled:
                    label = cluster_id
                    break
                if not color_close and not shape_same:
                    continue
                # 颜色近但形状不同 / 形状同但颜色远 → 不同系列
            if label is None:
                centers.append((tuple(int(v) for v in marker.color_bgr), marker.shape, fill))
                label = len(centers) - 1
            labels.append(label)
        return {index: f"Series {labels[index] + 1}" for index in range(len(markers))}
