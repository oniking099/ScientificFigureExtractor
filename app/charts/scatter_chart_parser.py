"""散点图解析器（第二十三节）：全 plot 色斑检测；回归线不得计为点。"""

from __future__ import annotations

import cv2
import numpy as np

from ..markers.marker_detector import MarkerCandidate, classify_shape
from ..models.schemas import Point
from .base_parser import ParseContext, PointDetection, RawChartResult


class ScatterChartParser:
    def parse(self, ctx: ParseContext) -> RawChartResult:
        result = RawChartResult(figure_id=ctx.figure_id, panel_id=ctx.panel_id, chart_type="scatter")
        plot = ctx.axis_detection.plot_bbox
        if plot is None:
            result.notes.append("缺少 plot_bbox")
            return result
        image = ctx.image
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        mask = (gray < 225).astype(np.uint8)
        # 腐蚀断开细回归线，色斑（marker）存活
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
        seeds = cv2.erode(mask, kernel, iterations=2)
        n, labels, stats, centroids = cv2.connectedComponentsWithStats(seeds, 8)

        points: list[PointDetection] = []
        plot_area = plot.width * plot.height
        for label in range(1, n):
            x, y, w, h, area = stats[label]
            if not (4 <= w <= 40 and 4 <= h <= 40):
                continue
            if area < 8 or area > 0.01 * plot_area:
                continue
            aspect = w / max(h, 1)
            if not (0.4 <= aspect <= 2.5):
                continue  # 回归线残段多为细长
            seed_mask = (labels == label).astype(np.uint8)
            grow = cv2.dilate(seed_mask, kernel, iterations=2)
            comp = cv2.bitwise_and(mask, grow)
            n2, l2, stats2, centroids2 = cv2.connectedComponentsWithStats(comp, 8)
            best = max(range(1, n2), key=lambda li: stats2[li][4], default=None)
            if best is None:
                continue
            bx, by, bw, bh, _a = stats2[best]
            center = Point(float(centroids2[best][0]), float(centroids2[best][1]))
            pixels = image[(l2 == best)]
            color = tuple(int(v) for v in np.median(pixels, axis=0)) if len(pixels) else (0, 0, 0)
            shape, filled = classify_shape((l2 == best).astype(np.uint8), bw, bh)
            from ..models.schemas import BBox

            candidate = MarkerCandidate(
                bbox=BBox(bx, by, bx + bw, by + bh), center=center, area=float(_a),
                color_bgr=color, shape=shape, filled=filled,
                score=0.6 if shape != "line-like" else 0.2,
            )
            points.append(PointDetection(marker=candidate, series="Scatter"))

        result.points = points
        result.notes.append(f"散点 {len(points)} 个")
        return result
