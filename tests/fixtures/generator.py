"""合成测试图生成器（第四十四节）。

用 matplotlib 生成可控变量的科研图表，并保存精确 Ground Truth：
- 数据值 ↔ 像素坐标（通过 ax.transData.transform 换算到图像坐标系）
- 轴类型/刻度/系列样式

生成 PNG（dpi 固定 150）+ gt.json。所有随机性使用固定 seed 保证可复现。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

DPI = 150


@dataclass
class GroundTruth:
    chart_type: str
    image_size: tuple[int, int]
    axes: dict = field(default_factory=dict)  # x/y: {type, ticks:[{text,value,pixel}]}
    series: list = field(default_factory=list)  # [{name,color,marker,points:[{x,y,px,py}]}]
    extras: dict = field(default_factory=dict)

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(self.__dict__, ensure_ascii=False, indent=1), encoding="utf-8")

    def tick_pixels(self, axis: str) -> list[float]:
        return [t["pixel"] for t in self.axes[axis]["ticks"]]

    def tick_values(self, axis: str) -> list[float]:
        return [t["value"] for t in self.axes[axis]["ticks"]]

    def series_points(self, name: str) -> list[dict]:
        for s in self.series:
            if s["name"] == name:
                return s["points"]
        raise KeyError(name)


class ChartFactory:
    """生成各类合成图；每次调用返回 (图像数组, GroundTruth)。"""

    def __init__(self, figsize=(6.4, 4.8)) -> None:
        self.figsize = figsize

    # ------------------------------------------------------------------ 内部工具

    def _new_fig(self):
        fig, ax = plt.subplots(figsize=self.figsize, dpi=DPI)
        fig.subplots_adjust(left=0.15, right=0.95, top=0.9, bottom=0.15)
        return fig, ax

    def _finalize(self, fig, ax, chart_type: str, series: list[dict], extras: Optional[dict] = None):
        fig.canvas.draw()
        width, height = int(fig.get_figwidth() * DPI), int(fig.get_figheight() * DPI)

        def to_img_xy(display_xy) -> tuple[float, float]:
            x, y = ax.transData.transform(display_xy)
            return float(x), float(height - y)  # matplotlib 原点在左下 → 图像坐标左上

        axes_gt = {}
        for axis_name in ("x", "y"):
            axis = ax.xaxis if axis_name == "x" else ax.yaxis
            ticks = []
            locs = axis.get_ticklocs()
            labels = [t.get_text() for t in axis.get_ticklabels()]
            for value, label in zip(locs, labels):
                if label == "" or label in {t["text"] for t in ticks}:
                    continue  # 跳过未绘制/重复标签（日期定位器会产生同文重复 loc）
                px, py = to_img_xy((value, ax.get_ylim()[0]) if axis_name == "x" else (ax.get_xlim()[0], value))
                ticks.append({
                    "text": label,
                    "value": float(value),
                    "pixel": px if axis_name == "x" else py,
                    "pixel_x": px, "pixel_y": py,
                })
            scale = {"linear": "linear", "log": "log10"}.get(ax.get_xscale() if axis_name == "x" else ax.get_yscale(), "linear")
            axes_gt[axis_name] = {"type": scale, "ticks": ticks,
                                  "xlim": list(map(float, ax.get_xlim())), "ylim": list(map(float, ax.get_ylim()))}
        gt = GroundTruth(chart_type=chart_type, image_size=(width, height), axes=axes_gt, series=series, extras=extras or {})
        fig.canvas.draw()
        canvas = np.asarray(fig.canvas.buffer_rgba())[:, :, :3].copy()
        plt.close(fig)
        return canvas, gt

    @staticmethod
    def _points_gt(ax, xs, ys, height: int) -> list[dict]:
        points = []
        for x, y in zip(xs, ys):
            px, py = ax.transData.transform((x, y))
            points.append({"x": float(x), "y": float(y), "px": float(px), "py": float(height - py)})
        return points

    # ------------------------------------------------------------------ 折线图

    def line_chart(
        self,
        xs,
        series_data: list[tuple[str, list[float], dict]],
        *,
        x_type: str = "linear",
        y_type: str = "linear",
        errorbars: Optional[list] = None,
        seed: int = 7,
    ) -> tuple[np.ndarray, GroundTruth]:
        """series_data: [(名称, y值列表, 样式kwargs)]；errorbars: 每系列的误差列表。"""
        fig, ax = self._new_fig()
        rng = np.random.default_rng(seed)
        gt_series = []
        errorbars = errorbars or [None] * len(series_data)
        for (name, ys, style), err in zip(series_data, errorbars):
            style = {**style, "label": name}  # 自动进 legend（多系列图例测试）
            if err is not None:
                ax.errorbar(xs, ys, yerr=err, capsize=3, **style)
            else:
                ax.plot(xs, ys, **style)
        if len(series_data) > 1:
            ax.legend()
        if x_type == "log10":
            ax.set_xscale("log")
        if y_type == "log10":
            ax.set_yscale("log")
        ax.grid(False)
        fig.canvas.draw()  # 触发自动缩放，transData 才是最终坐标系
        height = int(fig.get_figheight() * DPI)
        for (name, ys, style), err in zip(series_data, errorbars):
            points = self._points_gt(ax, xs, ys, height)
            entry = {"name": name, "color": style.get("color"), "marker": style.get("marker"), "linestyle": style.get("linestyle"), "points": points}
            if err is not None:
                entry["errors"] = [float(e) for e in err]
            gt_series.append(entry)
        return self._finalize(fig, ax, "line", gt_series, extras={"rng": float(rng.random())})

    def date_line_chart(self, dates: list[datetime], ys: list[float], name="O3 AOT40") -> tuple[np.ndarray, GroundTruth]:
        fig, ax = self._new_fig()
        ax.plot(dates, ys, marker="o", color="tab:blue", linewidth=1.6)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
        fig.canvas.draw()  # 触发自动缩放，transData 才是最终坐标系
        height = int(fig.get_figheight() * DPI)
        points = self._points_gt(ax, mdates.date2num(dates), ys, height)
        series = [{"name": name, "color": "tab:blue", "marker": "o", "points": points}]
        canvas, gt = self._finalize(fig, ax, "line", series)
        # 时间轴的 GT：value 存 timestamp
        gt.axes["x"]["type"] = "datetime"
        for tick in gt.axes["x"]["ticks"]:
            tick["datetime"] = tick["text"]
        return canvas, gt

    def category_line_chart(self, categories: list[str], ys: list[float]) -> tuple[np.ndarray, GroundTruth]:
        fig, ax = self._new_fig()
        ax.plot(range(len(categories)), ys, marker="s", color="tab:green", linewidth=1.6)
        ax.set_xticks(range(len(categories)))
        ax.set_xticklabels(categories)
        fig.canvas.draw()  # 触发自动缩放，transData 才是最终坐标系
        height = int(fig.get_figheight() * DPI)
        points = self._points_gt(ax, list(range(len(categories))), ys, height)
        series = [{"name": "cat", "color": "tab:green", "marker": "s", "points": points}]
        canvas, gt = self._finalize(fig, ax, "line", series)
        gt.axes["x"]["type"] = "category"
        for tick, label in zip(gt.axes["x"]["ticks"], categories):
            tick["text"] = label
        return canvas, gt

    # ------------------------------------------------------------------ 柱状图

    def bar_chart(self, categories: list[str], heights: list[float], *, ylabel="Yield (t/ha)", grouped: Optional[list[list[float]]] = None, stacked: Optional[list[list[float]]] = None, series_names=None):
        fig, ax = self._new_fig()
        # 先画完所有柱子并确定刻度，再 draw() 固定坐标系，最后计算 GT
        geometry: list[tuple[str, list[tuple[float, float, float, float]]]] = []

        if grouped:
            n = len(grouped)
            width = 0.8 / n
            for si, values in enumerate(grouped):
                offsets = [i - 0.4 + width * (si + 0.5) for i in range(len(categories))]
                name = (series_names or [f"S{si + 1}" for si in range(n)])[si]
                ax.bar(offsets, values, width=width, label=name)
                geometry.append((name, [(o - width / 2, o + width / 2, 0.0, v) for o, v in zip(offsets, values)]))
        elif stacked:
            bottoms = np.zeros(len(categories))
            for si, values in enumerate(stacked):
                name = (series_names or [f"L{si + 1}" for si in range(len(stacked))])[si]
                ax.bar(range(len(categories)), values, bottom=bottoms, label=name)
                geometry.append((name, [(i - 0.4, i + 0.4, float(b), float(b + v)) for i, (b, v) in enumerate(zip(bottoms, values))]))
                bottoms += np.asarray(values)
        else:
            ax.bar(range(len(categories)), heights, width=0.6)
            geometry.append(("bar", [(i - 0.3, i + 0.3, 0.0, v) for i, v in enumerate(heights)]))

        ax.set_xticks(range(len(categories)))
        ax.set_xticklabels(categories)
        ax.set_ylabel(ylabel)
        fig.canvas.draw()  # 自动缩放完成后 transData 才有效
        height_px = int(fig.get_figheight() * DPI)

        def bars_points(x_left, x_right, y0, y1):
            px0, py0 = ax.transData.transform((x_left, y0))
            px1, py1 = ax.transData.transform((x_right, y1))
            return {"x1": float(px0), "y1": height_px - float(py1), "x2": float(px1), "y2": height_px - float(py0), "value": float(y1), "x_center": (float(x_left) + float(x_right)) / 2}

        gt_series = [
            {"name": name, "points": [bars_points(*rect) for rect in rects]}
            for name, rects in geometry
        ]
        canvas, gt = self._finalize(fig, ax, "bar", gt_series)
        gt.axes["x"]["type"] = "category"
        for tick, label in zip(gt.axes["x"]["ticks"], categories):
            tick["text"] = label
        return canvas, gt

    # ------------------------------------------------------------------ 散点/箱线

    def scatter_chart(self, xs, ys, *, with_regression=False, seed=11):
        fig, ax = self._new_fig()
        rng = np.random.default_rng(seed)
        if with_regression:
            k, b = np.polyfit(xs, ys, 1)
            xr = np.linspace(min(xs), max(xs), 50)
            ax.plot(xr, k * xr + b, "r-", linewidth=1.5)
        ax.scatter(xs, ys, color="tab:purple", s=36)
        fig.canvas.draw()  # 触发自动缩放，transData 才是最终坐标系
        height = int(fig.get_figheight() * DPI)
        series = [{"name": "scatter", "color": "tab:purple", "marker": "o",
                   "points": self._points_gt(ax, xs, ys, height),
                   "regression": bool(with_regression)}]
        return self._finalize(fig, ax, "scatter", series)

    def boxplot_chart(self, groups: list[list[float]], labels: list[str]):
        fig, ax = self._new_fig()
        try:
            bp = ax.boxplot(groups, tick_labels=labels, patch_artist=True)
        except TypeError:  # 旧版 matplotlib
            bp = ax.boxplot(groups, labels=labels, patch_artist=True)
        fig.canvas.draw()  # 触发自动缩放，transData 才是最终坐标系
        height = int(fig.get_figheight() * DPI)
        gt_groups = []
        for gi, data in enumerate(groups, start=1):
            q1, med, q3 = np.percentile(data, [25, 50, 75])
            iqr = q3 - q1
            lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
            inliers = [v for v in data if lo <= v <= hi]
            outliers = [v for v in data if not (lo <= v <= hi)]

            def box_y(value):
                _, py = ax.transData.transform((1, value))
                return height - py

            whisk_lo = max(v for v in inliers if v <= q1) if any(v <= q1 for v in inliers) else q1
            whisk_hi = min(v for v in inliers if v >= q3) if any(v >= q3 for v in inliers) else q3
            # matplotlib 箱体的 x 范围（中心 gi，默认宽 0.5 → ±0.25 再乘 patch 宽度）
            px0, _ = ax.transData.transform((gi - 0.25, 0))
            px1, _ = ax.transData.transform((gi + 0.25, 0))
            gt_groups.append({
                "label": labels[gi - 1], "x_center_px": (px0 + px1) / 2,
                "q1": float(q1), "median": float(med), "q3": float(q3),
                "lower": float(min(inliers)), "upper": float(max(inliers)),
                "outliers": [float(v) for v in outliers],
                "q1_px": box_y(q1), "median_px": box_y(med), "q3_px": box_y(q3),
                "lower_px": box_y(min(inliers)), "upper_px": box_y(max(inliers)),
                "x1": float(px0), "x2": float(px1),
            })
        gt = GroundTruth(chart_type="boxplot", image_size=(), axes={}, series=[], extras={"groups": gt_groups})
        fig.canvas.draw()
        canvas = np.asarray(fig.canvas.buffer_rgba())[:, :, :3].copy()
        gt.image_size = (canvas.shape[1], canvas.shape[0])
        # 轴 GT
        for value, label in zip(ax.yaxis.get_ticklocs(), [t.get_text() for t in ax.yaxis.get_ticklabels()]):
            if label == "":
                continue
            _, py = ax.transData.transform((0, value))
            gt.axes.setdefault("y", {"type": "linear", "ticks": []})["ticks"].append(
                {"text": label, "value": float(value), "pixel": gt.image_size[1] - py}
            )
        for gi, label in enumerate(labels, start=1):
            px, _ = ax.transData.transform((gi, 0))
            gt.axes.setdefault("x", {"type": "category", "ticks": []})["ticks"].append(
                {"text": label, "value": float(gi), "pixel": px}
            )
        plt.close(fig)
        return canvas, gt


    # ------------------------------------------------------------------ 组合/多子图

    def composite_chart(self, categories: list[str], bar_heights: list[float], line_ys: list[float]):
        """bar + line 同坐标系组合图（第二十六节）。"""
        fig, ax = self._new_fig()
        ax.bar(range(len(categories)), bar_heights, width=0.55, label="Bar series")
        ax.plot(range(len(categories)), line_ys, marker="o", color="tab:red", label="Line series")
        ax.set_xticks(range(len(categories)))
        ax.set_xticklabels(categories)
        fig.canvas.draw()
        height = int(fig.get_figheight() * DPI)

        def bar_pt(i, v):
            px0, py0 = ax.transData.transform((i - 0.275, 0))
            px1, py1 = ax.transData.transform((i + 0.275, v))
            return {"x1": float(px0), "y1": height - float(py1), "x2": float(px1),
                    "y2": height - float(py0), "value": float(v)}

        line_pts = self._points_gt(ax, list(range(len(categories))), line_ys, height)
        series = [
            {"name": "Bar series", "points": [bar_pt(i, v) for i, v in enumerate(bar_heights)]},
            {"name": "Line series", "marker": "o", "color": "tab:red", "points": line_pts},
        ]
        canvas, gt = self._finalize(fig, ax, "composite", series)
        gt.axes["x"]["type"] = "category"
        for tick, label in zip(gt.axes["x"]["ticks"], categories):
            tick["text"] = label
        return canvas, gt

    def multipanel_chart(self, panels: list[tuple[str, list[float], list[float]]]):
        """2×2 多子图（第二十五节）：panels = [(panel_id, xs, ys), ...]，左上起行优先。"""
        fig, axes_grid = plt.subplots(2, 2, figsize=self.figsize, dpi=DPI)
        fig.subplots_adjust(left=0.12, right=0.96, top=0.92, bottom=0.12, wspace=0.3, hspace=0.4)
        width, height = int(fig.get_figwidth() * DPI), int(fig.get_figheight() * DPI)
        panel_gt = []
        for index, (panel_id, xs, ys) in enumerate(panels):
            ax = axes_grid[index // 2][index % 2]
            ax.plot(xs, ys, marker="o", color="tab:blue")
            ax.set_title(f"({chr(ord('a') + index)})", loc="left", fontsize=11)
            fig.canvas.draw()
            pts = self._points_gt(ax, xs, ys, height)
            px0, _ = ax.transData.transform((ax.get_xlim()[0], 0))
            px1, _ = ax.transData.transform((ax.get_xlim()[1], 0))
            _, py_bottom = ax.transData.transform((0, ax.get_ylim()[0]))
            _, py_top = ax.transData.transform((0, ax.get_ylim()[1]))
            panel_gt.append({
                "panel_id": panel_id,
                "plot_bbox": [float(px0), float(height - py_top), float(px1), float(height - py_bottom)],
                "ylim": list(map(float, ax.get_ylim())),
                "points": pts,
            })
        gt = GroundTruth(chart_type="multipanel", image_size=(width, height), series=[], extras={"panels": panel_gt})
        fig.canvas.draw()
        canvas = np.asarray(fig.canvas.buffer_rgba())[:, :, :3].copy()
        gt.image_size = (canvas.shape[1], canvas.shape[0])
        plt.close(fig)
        return canvas, gt


def save_fixture(directory: Path, name: str, canvas: np.ndarray, gt: GroundTruth) -> tuple[Path, Path]:
    import cv2

    directory.mkdir(parents=True, exist_ok=True)
    png = directory / f"{name}.png"
    cv2.imwrite(str(png), canvas[..., ::-1])  # RGB→BGR
    gt_path = directory / f"{name}.gt.json"
    gt.save(gt_path)
    return png, gt_path
