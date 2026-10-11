"""箱线图解析器（第二十四节）：箱体/中位线/须线/端帽/离群点。

每组（x 列）内：最大矩形 = 箱体（Q1-Q3）；箱内横线 = 中位数；
箱外细竖线 = whisker；whisker 端点短横线 = 端帽；孤立小斑 = 离群点。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from .base_parser import ParseContext, RawChartResult


@dataclass(frozen=True)
class BoxGroup:
    """一个箱线组（原始像素证据）。"""

    center_x: float
    label: str
    box_top_y: float = 0.0        # Q3（值大，像素小）
    box_bottom_y: float = 0.0     # Q1
    median_y: float = 0.0
    whisker_top_y: float = 0.0    # upper
    whisker_bottom_y: float = 0.0  # lower
    outliers_y: tuple[float, ...] = ()
    confidence: float = 0.5


@dataclass
class BoxplotParseResult(RawChartResult):
    groups: list[BoxGroup] = field(default_factory=list)


class BoxplotParser:
    def parse(self, ctx: ParseContext) -> RawChartResult:
        result = BoxplotParseResult(figure_id=ctx.figure_id, panel_id=ctx.panel_id, chart_type="boxplot")
        plot = ctx.axis_detection.plot_bbox
        if plot is None:
            result.notes.append("缺少 plot_bbox")
            return result
        image = ctx.image
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        mask = (gray < 225).astype(np.uint8)
        # 箱体填充常为近白（默认样式）——不能依赖实心块；
        # 用结构检测：同 x 的 顶边+中位线+底边 三条横线 = 箱体。
        # 方向开运算提取横/竖结构（横核 (9,1)、竖核 (1,9)），1px 线不会被破坏。
        h_mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 1)))
        v_mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 9)))

        hbars, vlines, blobs = [], [], []
        # 结构必须在 plot 区域内：排除 Y 轴刻度短线、X 轴刻度短线与轴脊
        n_h, _lh, stats_h, _ch = cv2.connectedComponentsWithStats(h_mask, 8)
        for label in range(1, n_h):
            x, y, w, h, area = stats_h[label]
            if w >= 9 and h <= 14 and w / max(h, 1) >= 1.6                     and x >= plot.x1 - 2 and x + w <= plot.x2 + 4 and w < 0.5 * plot.width:
                hbars.append((float(x), float(y), float(w), float(h)))
        n_v, _lv, stats_v, _cv = cv2.connectedComponentsWithStats(v_mask, 8)
        for label in range(1, n_v):
            x, y, w, h, area = stats_v[label]
            if h >= 9 and w <= 12 and h / max(w, 1) >= 1.5                     and y >= plot.y1 - 2 and y + h <= plot.y2 + 4:
                vlines.append((float(x), float(y), float(w), float(h)))
        n_b, _lb, stats_b, _cb = cv2.connectedComponentsWithStats(mask, 8)
        for label in range(1, n_b):
            x, y, w, h, area = stats_b[label]
            if 3 <= w <= 26 and 3 <= h <= 26 and 0.5 <= w / max(h, 1) <= 2.0                     and x >= plot.x1 - 2 and y >= plot.y1 - 2:
                blobs.append((float(x), float(y), float(w), float(h)))

        groups: list[BoxGroup] = []
        x_labels = self._x_label_map(ctx)
        # 列条带 + 行剖面算法：每行的最大横向游程 = 该行覆盖宽度。
        # 箱体行覆盖 ≈ 箱宽（实心填充或左右边线），须/帽行覆盖远小于箱宽；
        # 对实心（patch_artist）与空心箱体一致成立。
        plot_x1, plot_x2 = int(plot.x1), int(plot.x2)
        strip_x1 = max(0, plot_x1)
        strip_x2 = min(image.shape[1], plot_x2)
        strip = mask[:, strip_x1:strip_x2]

        n_s, _ls, stats_s, _cs = cv2.connectedComponentsWithStats(strip, 8)
        glyphs = []
        for label in range(1, n_s):
            x, y, w, h, area = stats_s[label]
            # 箱线图元：宽度 20..250、高度 30..0.9*plot 高（排除轴脊与零碎）
            if 20 <= w <= 250 and 30 <= h <= 0.9 * plot.height and area >= 300:
                glyphs.append((x + strip_x1, y, w, h, label))

        for gx, gy, gw, gh, label in glyphs:
            comp = (_ls == label)
            center_x = gx + gw / 2
            row_run = []
            for row_y in range(gy, gy + gh):
                row = comp[row_y].astype(np.int8)
                transitions = np.diff(np.concatenate(([0], row, [0])))
                starts = np.nonzero(transitions == 1)[0]
                ends = np.nonzero(transitions == -1)[0]
                lengths = ends - starts if len(starts) else np.array([])
                row_run.append(float(lengths.max()) if len(lengths) else 0.0)
            row_run = np.array(row_run)
            box_width = float(row_run.max())
            if box_width < 20:
                continue
            box_rows = np.nonzero(row_run >= 0.75 * box_width)[0]
            if len(box_rows) < 6:
                continue
            box_top = float(gy + box_rows.min())
            box_bottom = float(gy + box_rows.max())
            # 中位线：箱体内部的整宽行。实心箱所有内部行都整宽 →
            # 用颜色对比（中位线颜色与箱体填充不同）；空心箱只有一条整宽内行
            interior = [i for i in range(len(row_run))
                        if box_rows.min() + 3 <= i <= box_rows.max() - 3
                        and row_run[i] >= 0.9 * box_width]
            median_y = None
            if interior:
                fill_color = np.median(image[int(box_top):int(box_bottom) + 1, int(center_x - box_width / 2):int(center_x + box_width / 2)].reshape(-1, 3), axis=0)
                contrast = []
                for i in interior:
                    yy = gy + i
                    row_colors = image[yy, int(center_x - box_width / 2):int(center_x + box_width / 2)].reshape(-1, 3)
                    row_median = np.median(row_colors, axis=0)
                    contrast.append(float(np.linalg.norm(row_median - fill_color)))
                best = int(np.argmax(contrast))
                if contrast[best] > 25:  # 明显异色行 = 中位线
                    median_y = float(gy + interior[best])
                else:
                    median_y = float((box_top + box_bottom) / 2)  # 无法区分时取中点并降置信
            else:
                median_y = float((box_top + box_bottom) / 2)
            # whisker 端与离群点：从箱体向上下扫描——与箱体连续的窄行（游程 <
            # 0.5 箱宽）为须；与须隔断 ≥4px 后的 fg 行为离群点（可能吞进同一图元）
            fg = row_run >= 3
            box_top_idx = int(box_rows.min())
            box_bottom_idx = int(box_rows.max())

            def scan_whisker(start: int, step: int) -> tuple[float, list[float]]:
                whisker_end = float(gy + start)
                y = start + step
                gap = 0
                outlier_rows: list[tuple[int, int]] = []
                run_start = None
                while 0 <= y < len(fg):
                    if fg[y]:
                        if gap <= 3:
                            whisker_end = float(gy + y)
                            run_start = None
                        else:
                            if run_start is None:
                                run_start = y
                        gap = 0
                    else:
                        gap += 1
                        if gap > 3 and run_start is not None:
                            outlier_rows.append((run_start, y - gap))
                            run_start = None
                    y += step
                if run_start is not None:
                    outlier_rows.append((run_start, len(fg) - 1))
                outliers = [float(gy + (a + b) / 2) for a, b in outlier_rows]
                return whisker_end, outliers

            top_whisker_end, upper_outliers = scan_whisker(box_top_idx, -1)
            bottom_whisker_end, lower_outliers = scan_whisker(box_bottom_idx, +1)
            outliers = sorted(upper_outliers + lower_outliers) + [
                float(byy + bhh / 2) for bx2, byy, bw2, bhh in blobs
                if abs((bx2 + bw2 / 2) - center_x) <= box_width * 1.2
                and plot.y1 + 2 < byy < plot.y2 - 2  # 必须在 plot 内（排除轴外标签）
                and (byy + bhh / 2 < top_whisker_end - 3 or byy + bhh / 2 > bottom_whisker_end + 3)
            ]
            label = ""
            for tick_px, tick_label in x_labels.items():
                if abs(tick_px - center_x) <= 60:
                    label = tick_label
                    break
            groups.append(BoxGroup(
                center_x=center_x, label=label,
                box_top_y=box_top, box_bottom_y=box_bottom, median_y=median_y,
                whisker_top_y=top_whisker_end, whisker_bottom_y=bottom_whisker_end,
                outliers_y=tuple(outliers), confidence=0.7 if interior else 0.5,
            ))

        groups.sort(key=lambda g: g.center_x)
        result.groups = groups
        result.notes.append(f"箱线组 {len(groups)} 个")
        return result

    @staticmethod
    def _same_column(a: tuple, b: tuple) -> bool:
        """两条横线 x 范围基本重合（同一箱体的上下边）。"""
        ax1, ax2 = a[0], a[0] + a[2]
        bx1, bx2 = b[0], b[0] + b[2]
        overlap = min(ax2, bx2) - max(ax1, bx1)
        return overlap > 0.7 * min(a[2], b[2]) and abs(a[2] - b[2]) <= 0.3 * max(a[2], b[2])

    @staticmethod
    def _x_label_map(ctx: ParseContext) -> dict[int, str]:
        """x 位置 → 类别标签（X 为 category 轴时）。"""
        if ctx.x_model.axis_type != "category":
            return {}
        mapping = {}
        for tick in ctx.x_model.ticks:
            mapping[round(tick.pixel)] = tick.text
        return mapping


def box_values(ctx: ParseContext, groups: list[BoxGroup]) -> list[dict]:
    """像素 → 数值（Q1/median/Q3/whisker/outliers）。"""
    y = ctx.y_model
    x = ctx.x_model
    out = []
    for group in groups:
        out.append({
            "label": group.label or None,
            "x_pixel": group.center_x,
            "x_value": x.pixel_to_value(group.center_x),
            "q3": float(y.pixel_to_value(group.box_top_y)),
            "q1": float(y.pixel_to_value(group.box_bottom_y)),
            "median": float(y.pixel_to_value(group.median_y)),
            "upper": float(y.pixel_to_value(group.whisker_top_y)),
            "lower": float(y.pixel_to_value(group.whisker_bottom_y)),
            "outliers": [float(y.pixel_to_value(py)) for py in group.outliers_y],
            "confidence": group.confidence,
        })
    return out
