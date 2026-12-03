"""柱状图解析器（第二十二节）：矩形几何 + 填充色 + 底部对齐。

Grouped：按 x 中心距离聚类分组；Stacked：同 x 色块堆叠边界。
误差棒独立检测（与柱体分开）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import cv2
import numpy as np

from ..errorbars.errorbar_detector import ErrorbarDetector
from ..models.schemas import Point
from .bar_structure import (
    _bar_saturation_gate, bar_face_style, outlined_bar_rectangles, filled_bar_rectangles, textured_bar_rectangles,
)
from .base_parser import ParseContext, RawChartResult


@dataclass(frozen=True)
class BarBlock:
    """一根柱（或 stack 中的一段）。"""

    bbox: tuple[float, float, float, float]   # x1, y1, x2, y2（图像坐标）
    color_bgr: tuple[int, int, int]
    center_x: float
    top_y: float
    bottom_y: float
    group_x: float = 0.0       # 所属 x 组中心（聚类后）
    stack_index: int = 0       # 同组内自下而上的段序（stacked）
    score: float = 0.5
    reason: str = ""
    pattern: str = "plain"


@dataclass
class BarParseResult(RawChartResult):
    bars: list[BarBlock] = field(default_factory=list)


class BarChartParser:
    def __init__(self) -> None:
        self._errorbar = ErrorbarDetector()

    def parse(self, ctx: ParseContext, *, measured_bodies=()) -> RawChartResult:
        result = BarParseResult(figure_id=ctx.figure_id, panel_id=ctx.panel_id, chart_type="bar")
        plot = ctx.axis_detection.plot_bbox
        if plot is None:
            result.notes.append("缺少 plot_bbox")
            return result
        image = ctx.image
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
        y1, y2 = int(max(0, plot.y1)), int(min(image.shape[0], plot.y2))
        x1, x2 = int(max(0, plot.x1)), int(min(image.shape[1], plot.x2))
        # 只采 plot 边缘背景；整区分位数会把占面积较大的低饱和宽柱当背景。
        s_gate = _bar_saturation_gate(hsv[y1:y2, x1:x2])
        # 柱体 = 饱和色实心块（文字/轴为黑，网格为浅灰）。
        # 分桶策略：不同系列颜色不同——按色相分桶后各自取连通域，
        # 相邻不同色柱不会被连通（禁止用全局闭运算，会把成组柱桥接成块）。
        color_mask = ((hsv[..., 1] > s_gate) & (hsv[..., 2] > 50)).astype(np.uint8)
        region = np.zeros_like(color_mask)
        region[y1:y2, x1:x2] = color_mask[y1:y2, x1:x2]
        # 【M5-3 三件套②】图例带排除：图顶部横排图例（色块+右侧词、同一
        # 横行）——色块底部悬空不贴任何基线，但其所在 y 带（多个色块同 y
        # 排布且占少数高度）先行剔除，防其进入候选（锚定过滤兜底）
        rows_any = (region[y1:y2, :] > 0)
        row_density = rows_any.sum(axis=1)
        block_rows = np.nonzero(row_density > 0)[0]
        if len(block_rows) > 4:
            gaps = np.flatnonzero(np.diff(block_rows) > 0.03 * plot.height)
            # 首段终点是空隙前一行，不能取下一段（真柱）的起点。
            top_block_end = y1 + block_rows[gaps[0]] + 1 if len(gaps) else y2
            if top_block_end - y1 < 0.25 * (y2 - y1) and top_block_end < y2 - 0.05 * plot.height:
                # 豁免：顶部带内存在"贴底长柱"（从带内一直延伸到 plot 底）
                # = 真柱的一部分，不剔（合成图矮组柱曾误删）
                col_any = (region[y1:top_block_end, x1:x2] > 0).any(axis=0)
                bottom_any = (region[y2 - max(3, int(0.02 * (y2 - y1))):y2, x1:x2] > 0).any(axis=0)
                if not (col_any & bottom_any).any():
                    region[y1:top_block_end, :] = 0
        hue = hsv[..., 0]

        bars: list[BarBlock] = []
        plot_area = plot.width * plot.height
        small_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (2, 2))

        fill_support = {}
        def _scan_mask(bucket_mask: np.ndarray, dark: bool = False) -> None:
            if dark or "independent_xy_frame" not in ctx.axis_detection.evidence:
                # Keep unverified placeholder/cropped paths unchanged. Coordinate
                # correction is limited to the independently measured frame path.
                bucket_mask = cv2.morphologyEx(bucket_mask, cv2.MORPH_CLOSE, small_kernel, iterations=1)
            else:
                # Complementary anchors close gaps without translating the source
                # or dropping its right/bottom edge when the object touches the ROI.
                bucket_mask = cv2.erode(cv2.dilate(bucket_mask, small_kernel, anchor=(0, 0)),
                                        small_kernel, anchor=(1, 1))
            n, labels, stats, _centroids = cv2.connectedComponentsWithStats(bucket_mask, 8)
            for label in range(1, n):
                bx, by, bw, bh, area = stats[label]
                if area < 0.0005 * plot_area or bw < 4 or bh < 4:
                    continue
                if bh < 8:  # 图例色条等扁平元素（高 <8px）不是柱
                    continue
                if bh < bw and bw < 0.06 * plot.width:
                    # 小扁/方块 = 折线图 marker（分位数门放行后混入），
                    # 不是柱；真柱高瘦或宽大（背景带另有 0.9w 门）
                    continue
                if bw > 0.9 * plot.width:  # 背景色带/边框
                    continue
                if dark and bh < 0.15 * plot.height:  # 暗通道噪声多：要求柱体有一定高度
                    continue
                comp = (labels == label).astype(np.uint8)
                color = self._dominant_color(image, comp)
                bars.append(BarBlock(
                    bbox=(float(bx), float(by), float(bx + bw), float(by + bh)),
                    color_bgr=color, center_x=float(bx + bw / 2),
                    top_y=float(by), bottom_y=float(by + bh),
                    score=0.6 + min(0.3, area / plot_area), reason="实心色块",
                ))
                fill_support[id(bars[-1])] = area / (bw * bh)

        # 彩色桶扫描
        for bucket in np.unique(hue[region > 0] // 8):
            _scan_mask(((region > 0) & (hue // 8 == bucket)).astype(np.uint8))
        # 暗色柱通道（黑白印刷图：黑/灰柱无饱和度，彩色通道检不出）
        gray_full = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        dark_mask = ((gray_full < 130) & (region == 0)).astype(np.uint8)
        dark_region = np.zeros_like(dark_mask)
        dark_region[y1:y2, x1:x2] = dark_mask[y1:y2, x1:x2]
        if dark_region.any():
            _scan_mask(dark_region, dark=True)

        # 优先使用被候选底边支持的真实 X 轴；plot 边界可包含轴下方留白。
        # 无可靠轴时才用下半部密集底边簇，顶部图例不得投票劫持基线。
        anchor_tol = max(12.0, 0.06 * plot.height)
        lower_limit = plot.y1 + 0.45 * plot.height
        bottoms_sorted = np.sort([b.bottom_y for b in bars if b.bottom_y >= lower_limit])
        band_low, band_high = float(plot.y2) - anchor_tol, float(plot.y2) + 6
        axis_y = ctx.axis_detection.x_axis_y
        axis_supported = (
            axis_y is not None and np.isfinite(axis_y)
            and lower_limit <= axis_y <= plot.y2 + anchor_tol
            and any(abs(b.bottom_y - axis_y) <= anchor_tol for b in bars)
        )
        if axis_supported:
            band_low, band_high = axis_y - anchor_tol, axis_y + anchor_tol
        elif len(bottoms_sorted) >= 3:
            best_win, best_cnt = None, 0
            for start in bottoms_sorted:
                win = bottoms_sorted[(bottoms_sorted >= start)
                                     & (bottoms_sorted <= start + 2 * anchor_tol)]
                if len(win) > best_cnt:
                    best_cnt, best_win = len(win), win
            # 多数派密集簇才可信（防 stack 悬空上段/图例块劫持基线）；
            # 锚定带 = 簇实测范围 ±6px（位图柱底散布可跨整个 2*tol 窗）
            if best_win is not None and best_cnt >= max(3, int(0.6 * len(bottoms_sorted))):
                band_low = float(best_win[0]) - 6
                band_high = float(best_win[-1]) + 6
        anchored: list[BarBlock] = []
        pending = sorted(bars, key=lambda b: -b.bottom_y)  # 自下而上
        changed = True
        while pending and changed:
            changed = False
            for bar in list(pending):
                if band_low <= bar.bottom_y <= band_high:
                    anchored.append(bar)
                    pending.remove(bar)
                    changed = True
                elif any(
                    abs(bar.bottom_y - kept.top_y) <= 10
                    and not (bar.bbox[2] < kept.bbox[0] or bar.bbox[0] > kept.bbox[2])
                    for kept in anchored
                ):
                    anchored.append(bar)
                    pending.remove(bar)
                    changed = True
        bars = anchored
        # A sparse outline/letter/stem component may enclose the already detected
        # solid body. Independent filled-pixel evidence prevents counting it twice.
        def enclosed_sparse_component(bar):
            if fill_support.get(id(bar), 1) >= .6:
                return False
            a = bar.bbox
            for other in bars:
                if other is bar or fill_support.get(id(other), 0) < .75:
                    continue
                b = other.bbox
                overlap = max(0,min(a[2],b[2])-max(a[0],b[0])) * max(0,min(a[3],b[3])-max(a[1],b[1]))
                smaller = min((a[2]-a[0])*(a[3]-a[1]), (b[2]-b[0])*(b[3]-b[1]))
                if smaller > 0 and overlap >= .8*smaller:
                    return True
            return False
        bars = [b for b in bars if not enclosed_sparse_component(b)]
        outlines = outlined_bar_rectangles(image, plot, ctx.axis_detection.x_axis_y)
        filled = filled_bar_rectangles(image, plot, ctx.axis_detection.x_axis_y)
        def same_body(a, b):
            intersection = max(0, min(a[2], b[2])-max(a[0], b[0])) * max(0, min(a[3], b[3])-max(a[1], b[1]))
            smaller = min((a[2]-a[0])*(a[3]-a[1]), (b[2]-b[0])*(b[3]-b[1]))
            return smaller > 0 and intersection >= .5*smaller
        outlines += [(box,color) for box,color in filled if not any(
            same_body(box, other) for other,_ in outlines)]
        textured = textured_bar_rectangles(image, plot, outlines)
        patterns = {box: pattern for box,color,pattern in textured}
        outlines = [(box,color) for box,color in outlines
                    if not any(same_body(box, measured) for measured in patterns)]
        outlines.extend((box,color) for box,color,pattern in textured)
        if outlines:
            # A dark connected component can span several touching outlined
            # bodies. Replace that component with the measured individual bodies.
            def overlaps_outline(bar):
                return any(same_body(bar.bbox, box) for box, _color in outlines)
            bars = [b for b in bars if not overlaps_outline(b)]
            bars.extend(BarBlock(bbox=box, color_bgr=color, center_x=(box[0]+box[2])/2,
                                 top_y=box[1], bottom_y=box[3], score=.85,
                                 reason="纹理柱边界" if box in patterns else "闭合柱轮廓",
                                 pattern=patterns.get(box,"plain")) for box, color in outlines)

        if measured_bodies:
            # The baseline detector measures upright, grouped bodies. Keep existing
            # texture identity only when both horizontal boundaries identify the
            # same body; a large component spanning two bars has no single owner.
            measured = []
            for box, color in measured_bodies:
                width = box[2] - box[0]
                matching = [b for b in bars if b.pattern != "plain" and
                            max(abs(box[i] - b.bbox[i]) for i in (0, 2)) < .2 * width]
                margin = max(1, round(.18*width))
                face = image[int(np.ceil(box[1]))+margin:int(box[3])-margin,
                             int(np.ceil(box[0]))+margin:int(box[2])-margin]
                pattern, color = bar_face_style(face, color)
                if pattern == "cross" and box[3]-box[1] < 2*width:
                    # Cropping away a full hatch repeat on a short bar can
                    # make stipple and intersecting lines look identical.
                    margin = max(2, round(.08*width))
                    wider_face = image[int(np.ceil(box[1]))+margin:int(box[3])-margin,
                                       int(np.ceil(box[0]))+margin:int(box[2])-margin]
                    wider_pattern, _ = bar_face_style(wider_face, color)
                    if wider_pattern == "dotted":
                        pattern = wider_pattern
                if min(face.shape[:2]) < 3 and len(matching) == 1:
                    pattern = matching[0].pattern
                measured.append(BarBlock(box, color, (box[0] + box[2]) / 2,
                                         box[1], box[3], reason="raster_baseline_body",
                                         pattern=pattern))
            # Keep independent old detections outside the new bodies. A contour
            # enclosing a narrow strip against the Y spine can be its printed
            # tick marks, as distinct from a free-standing outlined bar.
            width = float(np.median([m.bbox[2]-m.bbox[0] for m in measured]))
            axis_x = ctx.axis_detection.y_axis_x
            def spine_fragment(b):
                return (axis_x is not None and abs(b.bbox[0]-axis_x) < .2*width
                        and b.bbox[2]-b.bbox[0] < .5*width and b.pattern == "plain")
            bars = measured + [b for b in bars if not spine_fragment(b) and
                               not any(same_body(b.bbox, m.bbox) for m in measured)]

        # x 分组：按柱边缘间距聚类——组内柱边缘相接（grouped），
        # 组间有明显空隙；不依赖 x 刻度是否被 OCR 全部读到
        bars.sort(key=lambda b: b.bbox[0])
        groups: list[list[BarBlock]] = []
        for bar in bars:
            if groups:
                prev = groups[-1][-1]
                edge_gap = bar.bbox[0] - prev.bbox[2]
                bar_width = bar.bbox[2] - bar.bbox[0]
                # 组内柱边缘相接或极近（<15% 柱宽）；组间间隙必然大于该比例
                if edge_gap <= max(4.0, 0.15 * bar_width):
                    groups[-1].append(bar)
                    continue
            groups.append([bar])
        tick_pixels = sorted(t.pixel for t in ctx.x_model.ticks)
        for group in groups:
            group_center = float(np.mean([b.center_x for b in group]))
            category_ticks = [t for t in ctx.x_model.ticks if t.kind in ("category", "month", "month_index")]
            if category_ticks:
                nearest = min(category_ticks, key=lambda t: abs(t.pixel-group_center))
                if abs(nearest.pixel-group_center) <= .5 * np.median([b.bbox[2]-b.bbox[0] for b in group]):
                    group_center = nearest.pixel
            group.sort(key=lambda b: -b.bottom_y)  # stack 序：屏幕自下而上
            for stack_index, bar in enumerate(group):
                result.bars.append(BarBlock(
                    bbox=bar.bbox, color_bgr=bar.color_bgr, center_x=bar.center_x,
                    top_y=bar.top_y, bottom_y=bar.bottom_y,
                    group_x=(min(category_ticks, key=lambda t: abs(t.pixel-bar.center_x)).pixel
                             if category_ticks and bar.reason == "raster_baseline_body" else group_center),
                    stack_index=stack_index,
                    score=bar.score, reason=bar.reason, pattern=bar.pattern,
                ))
        result.notes.append(f"检测到 {len(result.bars)} 根柱、{len(groups)} 个 x 组")
        return result

    @staticmethod
    def _dominant_color(image: np.ndarray, comp_mask: np.ndarray) -> tuple[int, int, int]:
        pixels = image[comp_mask > 0]
        if len(pixels) == 0:
            return (0, 0, 0)
        return tuple(int(v) for v in np.median(pixels, axis=0))

    @staticmethod
    def _group_by_x(bars: list[BarBlock], gap: float) -> list[list[BarBlock]]:
        groups: list[list[BarBlock]] = []
        for bar in bars:
            if groups and bar.center_x - groups[-1][-1].center_x <= gap:
                groups[-1].append(bar)
            else:
                groups.append([bar])
        return groups


def bar_values(ctx: ParseContext, bars: list[BarBlock]) -> list[dict]:
    """柱体 → 数值（Y AxisModel）：普通柱 = 顶边值；stack 段 = 上下边界。"""
    y_model = ctx.y_model
    out = []
    for bar in bars:
        top_value = y_model.pixel_to_value(bar.top_y)
        bottom_value = y_model.pixel_to_value(bar.bottom_y)
        out.append({
            "group_x": ctx.x_model.pixel_to_value(bar.group_x)
            if ctx.x_model.axis_type != "category" else ctx.x_model.pixel_to_value(bar.group_x),
            "group_x_pixel": bar.group_x,
            "center_x_pixel": bar.center_x,
            "score": bar.score,
            "top_value": float(top_value),
            "bottom_value": float(bottom_value),
            "height_value": float(top_value - bottom_value),
            "color_bgr": list(bar.color_bgr),
            "stack_index": bar.stack_index,
            "pattern": bar.pattern,
            "reason": bar.reason,
            "bbox": list(bar.bbox),
        })
    return out
