# -*- coding: utf-8 -*-
"""【V3-M1】Tier1 合成图表生成器：程序生成带精确 Ground Truth 的图表 PDF。

维度（采样组合 ≥N 例）：
  axis:   linear | log | date | category | dual_y | no_spine | no_tickline | broken(暂缓)
  plot:   marker_line(8 形状) | line_only | scatter | bar_v | bar_grouped
  error:  none | sym_v | asym_v | cap_only | band
  layout: single | r1c2 | r2c2 | r3c3 | connected(sharex+sharey 无缝)
  style:  color | gray | bw × dpi{96,150,300,600} × font_scale{0.7,1.0,1.5}

每例产物：<out>/case_xxxx.pdf（单页，图占整页）+ <out>/case_xxxx.json（GT）。
GT：figure/panel bbox(page pt)、各 panel tick 位置与值、轴模型、系列（颜色/形状/点值）、
误差界、柱基线高。数值真值由生成参数直接给出——零标注成本。
"""
from __future__ import annotations

import json
import math
import random
from datetime import date, timedelta
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt   # noqa: E402
import numpy as np                # noqa: E402

MARKERS = ["o", "s", "^", "D", "*", "x", "+", "v"]
AXIS_KINDS = ["linear", "log", "date", "category", "dual_y", "no_spine", "no_tickline"]
PLOT_KINDS = ["marker_line", "line_only", "scatter", "bar_v", "bar_grouped"]
ERR_KINDS = ["none", "sym_v", "asym_v", "cap_only", "band"]
LAYOUTS = ["single", "r1c2", "r2c2", "r3x3", "connected"]
STYLES = ["color", "gray", "bw"]
DPIS = [96, 150, 300, 600]
FONT_SCALES = [0.7, 1.0, 1.5]

PAGE_W, PAGE_H = 8.27, 11.69   # A4 竖版（inch）——图贴满页，框选=整页


def _series_data(nprng, n, kind):
    x = np.arange(1, n + 1, dtype=float)
    base = float(nprng.uniform(1.0, 10.0))
    y = base + np.cumsum(nprng.normal(0, 1.0, n)) * 0.4
    if kind == "log":
        y = np.exp(np.linspace(0.2, 2.6, n)) + nprng.normal(0, 0.05, n).clip(-0.1, 0.1)
        y = np.clip(y, 0.5, None)
    elif kind == "date":
        y = base + np.sin(np.linspace(0, 3 * np.pi, n)) * 3 + nprng.normal(0, 0.2, n)
    return x, y


def _axes_tweak(ax, kind):
    """按轴型调整外观；返回 (x_model, y_model)。"""
    if kind == "log":
        ax.set_yscale("log")
        xm, ym = "linear", "log10"
    elif kind == "dual_y":
        xm, ym = "linear", "linear"
    else:
        xm, ym = "linear", "linear"
    if kind == "no_spine":
        for s in ax.spines.values():
            s.set_visible(False)
    if kind == "no_tickline":
        ax.tick_params(length=0)          # 无刻度短线，仅数值标签
        for s in ax.spines.values():
            s.set_visible(False)
    if kind == "category":
        ax.tick_params(length=0)
    return xm, ym


def _draw_one(ax, nprng, axis_kind, plot_kind, err_kind, style, palette):
    n = int(nprng.choice([7, 10, 13]))
    x, y = _series_data(nprng, n, axis_kind)
    xticks = list(range(1, n + 1, max(1, n // 6)))
    if axis_kind == "category":
        cats = [f"C{i}" for i in range(n)]
        xi = np.arange(n)
        ax.set_xticks(xi); ax.set_xticklabels(cats)
        xt_vals = list(range(n)); xt_pix_ref = "category"
    elif axis_kind == "date":
        d0 = date(2020, 1, 1)
        days = [d0 + timedelta(days=int((i - 1) * 30)) for i in x]
        xi = np.arange(n)
        ax.set_xticks(xi[::max(1, n // 5)])
        ax.set_xticklabels([d.strftime("%Y-%m") for d in days][::max(1, n // 5)],
                           rotation=0, fontsize=7)
        xt_vals = [int((d - d0).days) for d in days]; xt_pix_ref = "date_days"
        x = xi.astype(float)
    else:
        ax.set_xticks(xticks)
        xt_vals = [float(t) for t in xticks]; xt_pix_ref = xticks
    series_gt = []
    n_series = 1 if plot_kind in ("line_only",) else nprng.choice([1, 2, 3])
    if plot_kind == "bar_v":
        n_series = 1
    if plot_kind == "bar_grouped":
        n_series = nprng.choice([2, 3])
    for si in range(n_series):
        xs, ys = x, (y if si == 0 else y + nprng.uniform(-2, 2) * (si + 1))
        err = None
        if err_kind != "none":
            lo = np.abs(nprng.normal(0.5, 0.2, n)).clip(0.05)
            hi = np.abs(nprng.normal(0.7, 0.25, n)).clip(0.05) if err_kind == "asym_v" else lo
            err = (lo, hi)
        color = palette[si % len(palette)]
        mk = MARKERS[si % len(MARKERS)]
        common = dict(color=color if style != "bw" else "black")
        edge = dict(markeredgecolor=color if style != "bw" else "black")
        if plot_kind == "marker_line":
            if err_kind in ("sym_v", "asym_v", "cap_only"):
                ax.errorbar(xs, ys, yerr=err, fmt=mk + "-", capsize=3 if err_kind != "none" else 0,
                            markersize=5, **common, **edge)
            else:
                ax.plot(xs, ys, mk + "-", markersize=5, **common, **edge)
        elif plot_kind == "line_only":
            ax.plot(xs, ys, "-", **common)
        elif plot_kind == "scatter":
            # 【GT 口径修】抖动只给连续轴——category 轴数据点=类位置（整数
            # 索引），加 jitter 后 GT x 与 category 模型语义错位致命中全灭
            if axis_kind != "category":
                xs = x + nprng.normal(0, 0.15, n)
            ax.scatter(xs, ys, marker=mk, s=28, color=common["color"], edgecolors=common["color"])
        elif plot_kind == "bar_v":
            ax.bar(xs, ys, color=color if style != "bw" else "0.2")
        elif plot_kind == "bar_grouped":
            w = 0.8 / n_series
            ax.bar(xs + (si - n_series / 2) * w, ys, width=w,
                   color=color if style != "bw" else f"{0.2 + 0.25 * si}")
        if err_kind == "band" and si == 0:
            ax.fill_between(xs, ys - err[0], ys + err[1], alpha=0.25,
                            color=color if style != "bw" else "0.5")
        gt_x = xs
        if axis_kind == "date":
            # 【GT 口径修】date 轴 GT 记天序数真值（索引×30 天/档，保留
            # scatter jitter 的连续性——像素与值必须同源）
            gt_x = [float(v * 30) for v in xs]
        series_gt.append({
            "x": [float(v) for v in gt_x], "y": [float(v) for v in ys],
            "color": matplotlib.colors.to_hex(color), "marker": mk,
            "err_lower": [float(v) for v in err[0]] if err else None,
            "err_upper": [float(v) for v in err[1]] if err else None,
        })
    _axes_tweak(ax, axis_kind)
    ax.set_xlabel("X var"); ax.set_ylabel("Y var (unit)")
    return {
        "series": series_gt, "n": n,
        "xtick_vals": xt_vals, "xtick_ref": xt_pix_ref,
        "err_kind": err_kind, "plot_kind": plot_kind}


def gen_case(case_id, rng, out_dir: Path):
    axis_kind = rng.choice(AXIS_KINDS)  # 维度选择用 random.Random 可复现
    plot_kind = rng.choice(PLOT_KINDS)
    err_kind = rng.choice(ERR_KINDS)
    layout = rng.choice(LAYOUTS)
    style = rng.choice(STYLES)
    dpi = rng.choice(DPIS)
    fs = rng.choice(FONT_SCALES)

    nprng = np.random.default_rng(case_id * 7919)
    palette = list(plt.cm.tab10.colors)
    if style == "gray":
        palette = [(0.3, 0.3, 0.3), (0.55, 0.55, 0.55), (0.75, 0.75, 0.75)]

    rows, cols, share = {
        "single": (1, 1, False), "r1c2": (1, 2, False), "r2c2": (2, 2, False),
        "r3x3": (3, 3, True), "connected": (2, 2, True),
    }[layout]
    fig, axes = plt.subplots(rows, cols, figsize=(PAGE_W, PAGE_H),
                             sharex=share, sharey=share,
                             dpi=dpi, squeeze=False)
    fig.subplots_adjust(left=0.10, right=0.94, top=0.94, bottom=0.08,
                        wspace=0.06 if layout == "connected" else 0.22,
                        hspace=0.06 if layout == "connected" else 0.22)
    panels_gt = []
    flat = [a for row in axes for a in row]
    for pi, ax in enumerate(flat):
        gt = _draw_one(ax, nprng, axis_kind, plot_kind, err_kind, style, palette)
        if rows * cols > 1:
            # 【M4-2 验证】多 panel 子图标签 (a)(b)…——确定性分支（不加
            # rng.choice，随机流不移位，与旧套件同分布同数据）：接通引擎
            # 的"标签网格强证据"结构化分割（r3x3 档 0% 的靶点）
            ax.text(0.02, 0.97, f"({chr(ord('a') + pi)})", transform=ax.transAxes,
                    fontsize=9 * fs, fontweight="bold", va="top")
        if axis_kind == "dual_y" and pi % 2 == 1:
            ax2 = ax.twinx()
            ax2.set_ylabel("Y2 (unit2)")
        panels_gt.append(gt)
    fig.suptitle(f"Synthetic case {case_id}", fontsize=10 * fs)

    # panel bbox：从**原 fig** 的 axes 取归一化位置（含 subplots_adjust 后的
    # 实际布局）→ 页面 pt；savefig 前取（savefig 不改位置）
    pan_boxes = []
    for ax in flat:
        bb = ax.get_position()
        pan_boxes.append([round(bb.x0 * PAGE_W * 72, 1), round((1 - bb.y1) * PAGE_H * 72, 1),
                          round(bb.x1 * PAGE_W * 72, 1), round((1 - bb.y0) * PAGE_H * 72, 1)])

    pdf_path = out_dir / f"case_{case_id:04d}.pdf"
    fig.savefig(pdf_path)
    plt.close(fig)

    gt = {
        "case_id": case_id,
        "page_pt": [0, 0, round(PAGE_W * 72, 1), round(PAGE_H * 72, 1)],
        "figure_bbox": [round(0.10 * PAGE_W * 72, 1), round(0.06 * PAGE_H * 72, 1),
                        round(0.94 * PAGE_W * 72, 1), round(0.92 * PAGE_H * 72, 1)],
        "dims": {"axis": axis_kind, "plot": plot_kind, "err": err_kind,
                 "layout": layout, "style": style, "dpi": dpi, "font_scale": fs},
        "panels": [
            {"panel_label": chr(ord("a") + i), "bbox": pan_boxes[i], **pg}
            for i, pg in enumerate(panels_gt)
        ],
    }
    (out_dir / f"case_{case_id:04d}.json").write_text(
        json.dumps(gt, ensure_ascii=False), encoding="utf-8")
    return gt


def main(n_cases=520, out=r"D:\project\ACP\v3test\tier1"):
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(20261006)
    made = 0
    for cid in range(1, n_cases + 1):
        try:
            gen_case(cid, rng, out_dir)
            made += 1
        except Exception as exc:   # 单例失败不阻塞
            print(f"case {cid} 失败: {exc}")
    print(f"生成完成: {made}/{n_cases} → {out_dir}")


if __name__ == "__main__":
    import sys
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 520
    main(n)
