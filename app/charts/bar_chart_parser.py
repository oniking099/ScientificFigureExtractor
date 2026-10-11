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


@dataclass
class BarParseResult(RawChartResult):
    bars: list[BarBlock] = field(default_factory=list)


class BarChartParser:
    def __init__(self) -> None:
        self._errorbar = ErrorbarDetector()

    def parse(self, ctx: ParseContext) -> RawChartResult:
        result = BarParseResult(figure_id=ctx.figure_id, panel_id=ctx.panel_id, chart_type="bar")
        plot = ctx.axis_detection.plot_bbox
        if plot is None:
            result.notes.append("缺少 plot_bbox")
            return result
        image = ctx.image
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
        # 【M5-3 三件套①】自适应饱和门：固定 S>50 对科研低饱和配色过严
        # （位图实测真柱全筛不到）——改为"plot 区内饱和度分布的高分位"：
        # 若区内存在明显彩色柱（S 分布双峰），门=谷值；全灰图回落固定 50。
        y1, y2 = int(max(0, plot.y1)), int(min(image.shape[0], plot.y2))
        x1, x2 = int(max(0, plot.x1)), int(min(image.shape[1], plot.x2))
        s_plot = hsv[y1:y2, x1:x2, 1]
        # 【M5 续·分位数方案】固定 S>50 对位图低饱和科研配色漏柱（Jothi
        # 实测真柱 S≈40-70 全筛不到，S>50 的域全是图例色块）。改"背景 75
        # 分位 + 25 余量"，边界 [35, 80]：白底合成图背景 S≈0 → 门=35，与
        # 固定 50 检出域相同（背景无 S∈(35,50) 像素带，零回归风险）；浅彩
        # 背景自动抬高防灰噪。上次双峰谷方案因谷值不稳回滚，本方案不找
        # 谷、纯分位数，行为单调可预期。
        bg_s = float(np.percentile(s_plot, 75)) if s_plot.size else 0.0
        s_gate = float(min(80.0, max(35.0, bg_s + 25.0)))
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
            top_block_end = y1 + block_rows[np.argmax(np.diff(block_rows) > 12) + 1]                 if (np.diff(block_rows) > 12).any() else y2
            # 顶部独立带（与主体有 >12px 空隙）且高度 <25% 区高 = 图例带
            if top_block_end - y1 < 0.25 * (y2 - y1) and top_block_end < y2 - 20:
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

        def _scan_mask(bucket_mask: np.ndarray, dark: bool = False) -> None:
            bucket_mask = cv2.morphologyEx(bucket_mask, cv2.MORPH_CLOSE, small_kernel, iterations=1)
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

        # 基线锚定（【M5 续·自锚定】）：真柱底部贴 x 轴基线；位图渲染下
        # 柱底参差（抗锯齿/误差帽遮挡实测散布可达数十 px）且 plot_bbox
        # 不可靠——柱底 y 密集簇（含 plot.y2 先验）即基线带，贴带者保留；
        # 图例色块悬空（远离任何密集底边）→ 排除；stack 链照旧。
        anchor_tol = max(12.0, 0.06 * plot.height)
        bottoms_sorted = np.sort([b.bottom_y for b in bars])
        band_low, band_high = float(plot.y2) - anchor_tol, float(plot.y2) + 6
        if len(bottoms_sorted) >= 3:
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
            group.sort(key=lambda b: -b.bottom_y)  # stack 序：屏幕自下而上
            for stack_index, bar in enumerate(group):
                result.bars.append(BarBlock(
                    bbox=bar.bbox, color_bgr=bar.color_bgr, center_x=bar.center_x,
                    top_y=bar.top_y, bottom_y=bar.bottom_y,
                    group_x=group_center, stack_index=stack_index,
                    score=bar.score, reason=bar.reason,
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
            "top_value": float(top_value),
            "bottom_value": float(bottom_value),
            "height_value": float(top_value - bottom_value),
            "color_bgr": list(bar.color_bgr),
            "stack_index": bar.stack_index,
            "bbox": list(bar.bbox),
        })
    return out
