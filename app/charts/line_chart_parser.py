"""折线图解析器（第十七-二十节）：理论 X 锚定 ROI → marker → 误差棒 → 系列。

流程（禁止全图找点）：
1. X AxisModel → 每个刻度/类别的理论 pixel_x
2. ROI 自适应半径（分辨率 × 点距 × marker 尺寸 × 局部密度）
3. ROI 内 marker 候选评分（颜色/形状/距离/尺寸）
4. 误差棒独立检测
5. 系列归属：Legend 样式优先，颜色聚类兜底；不确定 → Unknown Series
"""

from __future__ import annotations

import cv2
import numpy as np

from ..errorbars.errorbar_detector import ErrorbarDetector
from ..legends.legend_detector import LegendDetector, LegendParser
from ..markers.marker_detector import MarkerCandidate, MarkerDetector
from ..markers.marker_tracker import MarkerTracker
from ..models.schemas import BBox, Point
from .base_parser import ParseContext, PointDetection, RawChartResult

# ROI 半径：相邻理论 X 间距的比例（保证不吞并相邻点）
ROI_GAP_FRACTION = 0.42


class LineChartParser:
    def __init__(self) -> None:
        self._marker_detector = MarkerDetector()
        self._errorbar_detector = ErrorbarDetector()
        self._tracker = MarkerTracker()

    def parse(self, ctx: ParseContext) -> RawChartResult:
        # 分辨率当量：960px@150dpi 为 1.0（高分辨率 crop 下断线/尺寸自适应）
        self._marker_detector.set_resolution_scale(ctx.image.shape[1] / 960.0)
        result = RawChartResult(figure_id=ctx.figure_id, panel_id=ctx.panel_id, chart_type="line")
        plot = ctx.axis_detection.plot_bbox
        if plot is None or not ctx.x_model.ticks:
            result.notes.append("缺少 plot_bbox 或 X 轴刻度，无法定位理论 X")
            return result

        # 理论 X 像素（刻度位置即数据点位置；数值轴取刻度像素）
        theoretical_xs = self._theoretical_xs(ctx)
        if len(theoretical_xs) < 2:
            result.notes.append("理论 X 少于 2 个")
            return result

        # 图例样式（第二十七节：图例 marker 不进入数据点）
        styles = ctx.legend_styles or self._parse_legend(ctx)

        # ROI 半径自适应（第十七节）：点距、marker 尺寸、plot 高度
        gaps = np.diff(sorted(theoretical_xs))
        min_gap = float(np.min(gaps)) if len(gaps) else 40.0
        radius = float(np.clip(ROI_GAP_FRACTION * min_gap, 12.0, 0.25 * plot.height))
        first_pass_markers: list[tuple[float, MarkerCandidate]] = []
        max_series = max(len(styles), 3) if styles else 3

        # 图例 bbox（第二十七节：图例 marker 不进入数据点）——首轮/兜底统一排除。
        # 检测器常只圈到文字：marker glyph 画在文本左侧，向左扩容覆盖
        try:
            legend_box = LegendDetector().detect(ctx.items, ctx.region_bbox, ctx.axis_detection)
        except Exception:
            legend_box = None
        if legend_box is not None:
            pad = max(2.5 * (legend_box.x2 - legend_box.x1), 45.0)
            legend_box = BBox(legend_box.x1 - pad, legend_box.y1 - 6,
                              legend_box.x2 + 6, legend_box.y2 + 6)

        for x_pixel in theoretical_xs:
            candidates = self._detect_marker_at(ctx, x_pixel, radius, styles)
            # 横向门限/分数门限（真实文献验证调优：窄间距多系列需要更宽的接受域）
            near = [c for c in candidates if abs(c.center.x - x_pixel) <= 0.5 * radius]
            near = [c for c in near if c.score >= 0.33]
            if legend_box is not None:
                near = [c for c in near if not legend_box.contains(c.center)]
            selected = self._select_distinct_colors(near, max_series)
            if not selected:
                result.candidates_rejected.append({
                    "theoretical_x": round(x_pixel, 1),
                    "reason": "ROI 内无有效候选（横向门限/分数门限过滤）",
                    "candidates": [c.to_dict() for c in candidates[:3]],
                })
            for marker in selected:
                first_pass_markers.append((x_pixel, marker))

        # marker 尺寸自适应：用第一轮结果修正 expected_size 再复检缺失点
        # （复检仍走横向门限/分数门限——ROI 内最高分未必在刻度上，盲取会造垃圾点）
        if first_pass_markers:
            sizes = [m.bbox.width for _x, m in first_pass_markers]
            expected = float(np.median(sizes))
            for x_pixel in theoretical_xs:
                if any(abs(x - x_pixel) < 1e-6 for x, _m in first_pass_markers):
                    continue
                candidates = self._detect_marker_at(ctx, x_pixel, radius, styles, expected_size=expected)
                near = [c for c in candidates
                        if abs(c.center.x - x_pixel) <= 0.5 * radius and c.score >= 0.33]
                if near:
                    first_pass_markers.append((x_pixel, max(near, key=lambda c: c.score)))

        # 兜底条带扫描：测量型图表的数据点常落在刻度之间（如每 2-3 月测一次），
        # 刻度锚定 + 横向门限会漏点。对 plot 按竖条带扫描（每带以带中心为
        # 理论 X，距离分数公平），与已有点按位置去重合并；图例 bbox 区域排除
        stripe = max(120.0, 4.0 * radius)
        centers = [float(c) for c in np.arange(plot.x1 + stripe / 2, plot.x2, stripe)]
        if not centers:
            centers = [(plot.x1 + plot.x2) / 2.0]
        if centers[-1] + stripe / 2 < plot.x2 - 2:
            centers.append(float(plot.x2 - stripe / 2))
        expected = None
        if first_pass_markers:
            expected = float(np.median([m.bbox.width for _x, m in first_pass_markers]))
        expected = None
        if first_pass_markers:
            expected = float(np.median([m.bbox.width for _x, m in first_pass_markers]))
        merged = len(first_pass_markers)
        # 【M5】Unknown 形状保留（不消失）：白名单放行 unknown——未识别
        # 形状以原始候选分进结果，panel note 留痕待人工核（score<0.33 门
        # 与文本/图例过滤仍生效）；line-like 仍排除（线段非点）
        marker_shapes = ("circle", "square", "triangle", "diamond", "cross",
                         "star", "unknown")
        n_unknown = 0
        for cx in centers:
            whole = self._detect_marker_at(
                ctx, float(cx), max(stripe / 2 + 2.0, radius),
                styles, expected_size=expected)
            for marker in whole:
                if marker.score < 0.33:
                    continue
                if marker.shape not in marker_shapes:
                    continue
                if marker.shape == "unknown":
                    n_unknown += 1
                if legend_box is not None and legend_box.contains(marker.center):
                    continue
                dup = any(
                    (marker.center.x - m.center.x) ** 2 + (marker.center.y - m.center.y) ** 2
                    < max(8.0, 0.9 * marker.bbox.width) ** 2
                    for _x, m in first_pass_markers)
                if not dup:
                    first_pass_markers.append((marker.center.x, marker))
        if len(first_pass_markers) > merged:
            result.notes.append(
                f"条带兜底扫描补 {len(first_pass_markers) - merged} 点（数据点在刻度间）")
        if n_unknown:
            result.notes.append(
                f"未识别形状候选 {n_unknown} 个已保留（附候选分），请人工核验")

        # 文本重叠过滤：OCR 识别出的字符（显著性星号、图例文字、游离标签）
        # 不是数据点——marker 中心落入任一 OCR 文本框则剔除
        if getattr(ctx, "items", None):
            text_boxes = [i.bbox for i in ctx.items]
            kept = [
                (x, m) for x, m in first_pass_markers
                if not any(b.x1 - 2 <= m.center.x <= b.x2 + 2 and
                           b.y1 - 2 <= m.center.y <= b.y2 + 2 for b in text_boxes)
            ]
            if len(kept) < len(first_pass_markers):
                result.notes.append(f"剔除与文本重叠候选 {len(first_pass_markers) - len(kept)} 个")
            first_pass_markers = kept

        from ..markers.linked_circles import linked_circles, circle_error_caps
        circles = linked_circles(ctx.image, plot, theoretical_xs, ctx.items)
        if circles:
            # Erosion can split one rim into several differently shaped seeds.
            # Only replace seeds inside a measured, line-connected symbol.
            first_pass_markers = [
                (x, m) for x, m in first_pass_markers
                if not any(np.hypot(m.center.x-c.center.x, m.center.y-c.center.y)
                           <= .64*c.bbox.width for c in circles)]
            first_pass_markers.extend((m.center.x, m) for m in circles)
        measured_caps = circle_error_caps(ctx.image, plot, circles) if circles else {}

        first_pass_markers.sort(key=lambda pair: pair[0])

        # 【M5】纯折线几何跟踪：marker 全空（line_only 无 marker 图）时启用
        # Hough 段链接跟踪——NODE（转折点）/SAMPLED（弧长采样）三级确定性
        # 见 marker.reasons（"pure-line:NODE"/"pure-line:SAMPLED"），不冒充
        if len(first_pass_markers) < 2:
            from .line_trace import trace_pure_lines

            traced = trace_pure_lines(ctx)
            if traced:
                n_node = sum(1 for _x, m in traced if "NODE" in m.reasons[0])
                result.notes.append(
                    f"纯折线几何跟踪 {len(traced)} 点（NODE {n_node} / "
                    f"SAMPLED {len(traced) - n_node}）——SAMPLED 为沿线采样，"
                    f"非数据节点，请人工核对")
                first_pass_markers = traced

        # 系列归属
        markers = [m for _x, m in first_pass_markers]
        assignment = self._tracker.assign_series(markers, styles)

        # 误差棒
        detections: list[PointDetection] = []
        plot_y_top = plot.y1 + 2
        plot_y_bottom = plot.y2 - 2
        for (x_pixel, marker), (index, _m) in zip(first_pass_markers, enumerate(markers)):
            errorbar = None
            if marker in circles:
                errorbar = measured_caps.get(marker)
            elif index < len(markers):
                errorbar = self._errorbar_detector.detect_at(
                    ctx.image, marker.center, max(marker.bbox.width, 6.0),
                    plot_y_top=plot_y_top, plot_y_bottom=plot_y_bottom,
                )
            detections.append(PointDetection(
                marker=marker, errorbar=errorbar,
                series=assignment.get(index, "Unknown Series"),
                x_theoretical_pixel=x_pixel,
            ))

        result.points = detections
        result.series_styles = styles
        return result

    # ------------------------------------------------------------------ 内部

    @staticmethod
    def _select_distinct_colors(candidates: list[MarkerCandidate], max_series: int) -> list[MarkerCandidate]:
        """同一理论 X 下按颜色去重：每个颜色簇取最高分候选（多系列共存，第十九节）。"""
        import numpy as np

        selected: list[MarkerCandidate] = []
        for candidate in candidates:  # 已按分数降序
            color = np.array(candidate.color_bgr, dtype=float)
            same_color = any(
                np.linalg.norm(color - np.array(s.color_bgr, dtype=float)) < 55
                for s in selected)
            # 灰度图多系列：颜色相同但形状不同（■▲●）仍是不同系列的数据点
            same_shape = any(s.shape == candidate.shape for s in selected)
            if same_color and same_shape:
                continue
            selected.append(candidate)
            if len(selected) >= max_series:
                break
        return selected

    def _detect_marker_at(self, ctx: ParseContext, x_pixel: float, radius: float,
                          styles, expected_size=None) -> list[MarkerCandidate]:
        image = ctx.image
        height, width = image.shape[:2]
        x1 = int(max(0, x_pixel - radius))
        x2 = int(min(width, x_pixel + radius + 1))
        # ROI 垂直方向取 plot 范围（y 搜索带）
        plot = ctx.axis_detection.plot_bbox
        y1 = int(max(0, plot.y1))
        y2 = int(min(height, plot.y2))
        if x2 - x1 < 4 or y2 - y1 < 4:
            return []
        roi = image[y1:y2, x1:x2]
        return self._marker_detector.detect_in_roi(
            roi, theoretical_x=x_pixel, roi_origin=Point(float(x1), float(y1)),
            expected_size=expected_size, series_color=None, roi_radius=radius,
        )

    def _theoretical_xs(self, ctx: ParseContext) -> list[float]:
        plot = ctx.axis_detection.plot_bbox
        xs: list[float] = []
        for tick in ctx.x_model.ticks:
            x = tick.pixel
            if plot.x1 - 2 <= x <= plot.x2 + 2:
                xs.append(float(x))
        return sorted(set(round(x, 2) for x in xs))

    def _parse_legend(self, ctx: ParseContext):
        detector = LegendDetector()
        bbox = detector.detect(ctx.items, ctx.region_bbox, ctx.axis_detection)
        if bbox is None:
            return []
        parser = LegendParser()
        styles = parser.parse(ctx.image, bbox, ctx.items)
        if styles:
            ctx.legend_styles = styles  # 供后续阶段复用（只增不改）
        return styles
