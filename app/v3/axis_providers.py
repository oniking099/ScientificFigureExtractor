# -*- coding: utf-8 -*-
"""【V3-M2】轴证据 Provider（首批 3 个，纲领 3/5 条）：

ocr_labels      数值/日期/类别标签行/列 → 轴候选
numeric_sequence 标签值的单调/等差规律 → 支持度
hough_line      长直线（轴脊）——接现有 AxisDetector 检测结果

M2 目标：框架可跑（Provider 注册→融合→置信度）；M3 全面扩到 10 类。
"""
from __future__ import annotations

import numpy as np

from .candidates import Candidate, Evidence
from .evidence import provider


def _num(t: str) -> bool:
    try:
        float(t.replace("−", "-").replace(",", ""))
        return True
    except Exception:
        return False


def _parse_label_value(t: str):
    """标签 → 数值：纯数值；YYYY-MM / YYYY/MM 日期 → 月序数（时间轴 GT 形态
    ——date 档合成例标签 '2020-01' 此前被纯数值门拒导致 date 轴 0%）。"""
    t = (t or "").strip()
    if _num(t):
        try:
            return float(t.replace("−", "-").replace(",", "")), "numeric"
        except Exception:
            return None, None
    for sep in ("-", "/", "."):
        parts = t.split(sep)
        if len(parts) == 2 and parts[0].isdigit() and len(parts[0]) == 4 \
                and parts[1].isdigit():
            y, m = int(parts[0]), int(parts[1])
            if 1 <= m <= 12:
                return y * 12 + (m - 1), "month_index"
    return None, None


@provider("ocr_labels")
def ocr_axis_labels(panel_items, axis: str, plot_bbox=None):
    """数值标签成行/列 → 轴候选（无轴线也能建——纲领 4 条场景 C/F）。

    返回 [(pixel, value, label)]：pixel=标签中心在轴法向上的投影，
    value=解析值，label=原文。要求 ≥3 个同排数值标签。
    """
    nums = []
    for it in panel_items:
        t = (it.text or "").strip()
        if not t:
            continue
        v, kind = _parse_label_value(t)
        if v is None:
            continue
        nums.append((it, v))
    if len(nums) < 2:
        return None   # 两点定线性轴（用户实测：子图 X 轴常只标 2 个刻度）

    def _cluster_1d(values, tol):
        """一维间隔聚类：排序后相邻间隔 >tol 断组（通用，多行/列并存安全）。"""
        order = np.argsort(values)
        groups, cur = [], [order[0]]
        for k in order[1:]:
            if values[k] - values[cur[-1]] <= tol:
                cur.append(k)
            else:
                groups.append(cur)
                cur = [k]
        groups.append(cur)
        return groups

    if axis == "x":
        # X 标签：横排成行——按 y1 一维聚类，取**词数最多**的行（≥3）
        # （中位±σ 窗口在多行并存时会全收——Y 轴带词混入 X 行的根因）
        ys = np.array([it.bbox.y1 for it, _ in nums], dtype=float)
        tol = 0.6 * (float(np.median([it.bbox.height for it, _ in nums])) or 12.0) + 4.0
        best = max(_cluster_1d(ys, tol), key=len, default=[])
        if len(best) < 2:
            return None
        row = [nums[k] for k in sorted(best, key=lambda k: nums[k][0].bbox.x1)]
        out = []
        for it, v in row:
            _, kind = _parse_label_value((it.text or "").strip())
            out.append(((it.bbox.x1 + it.bbox.x2) / 2, v, (it.text or "").strip(), kind))
        return _normalize_pow10_tuples(out)
    # Y 标签：竖排成列——按 x2（右缘）一维聚类，取词数最多的列
    xs = np.array([it.bbox.x2 for it, _ in nums], dtype=float)
    tol = 1.6 * (float(np.median([it.bbox.width for it, _ in nums])) or 20.0) + 6.0
    best = max(_cluster_1d(xs, tol), key=len, default=[])
    if len(best) < 2:
        return None
    col = [nums[k] for k in sorted(best, key=lambda k: nums[k][0].bbox.y1)]
    out = []
    for it, v in col:
        _, kind = _parse_label_value((it.text or "").strip())
        out.append(((it.bbox.y1 + it.bbox.y2) / 2, v, (it.text or "").strip(), kind))
    return _normalize_pow10_tuples(out)


def _normalize_pow10_tuples(ticks):
    """【轴通用】mathtext 上标连读归一（与 tick_detector._normalize_pow10_run
    同口径的 v3 链版本）：log 轴刻度 10⁰/10¹ 在文本层粘连成 '100'/'101'——
    ≥2 词、尾数连续（增或减）、像素等距 → 值转 10^n（'100'→1、'101'→10）。
    """
    import re as _re

    pat = _re.compile(r"^10([0-9]{1,2})$")
    hits = [(i, int(pat.match(t[2]).group(1))) for i, t in enumerate(ticks)
            if pat.match(t[2])]
    if len(hits) < 2:
        return ticks
    order = sorted(hits, key=lambda h: ticks[h[0]][0])
    exps = [e for _i, e in order]
    up = list(range(exps[0], exps[0] + len(exps)))
    down = list(range(exps[0], exps[-1] - 1, -1))  # stop 独占：到 exps[-1] 含
    if exps != up and exps != down:
        return ticks
    pix = [ticks[i][0] for i, _e in order]
    gaps = [b - a for a, b in zip(pix, pix[1:])]
    if min(gaps, default=0) < 4 or (max(gaps) - min(gaps)) > max(3.0, 0.25 * min(gaps)):
        return ticks
    return [t if i not in {j for j, _e in hits}
            else (t[0], float(10 ** dict(hits)[i]), f"10^{dict(hits)[i]}", "pow10")
            for i, t in enumerate(ticks)]


@provider("numeric_sequence")
def numeric_sequence_support(ticks) -> float:
    """标签值序列规律 → [0,1] 支持度：单调 + 近等差得分高。"""
    vals = np.array([t[1] for t in ticks], dtype=float)
    if len(vals) < 3:
        return 0.0
    mono = np.all(np.diff(vals) > 0) or np.all(np.diff(vals) < 0)
    d = np.diff(vals)
    span = max(abs(vals.max() - vals.min()), 1e-9)
    regularity = 1.0 - float(np.std(d) / max(np.mean(np.abs(d)), 1e-9)) / 3.0
    return (0.6 + 0.4 * max(0.0, regularity)) if mono else max(0.0, regularity) * 0.4


@provider("hough_line")
def hough_axis_line(spine_pos: float, tick_pixels, tol: float = 12.0) -> float:
    """轴线（长直线）与标签行的贴合度 → [0,1]。"""
    if spine_pos is None or not tick_pixels:
        return 0.0
    ds = [abs(p - spine_pos) for p in tick_pixels]
    return float(np.mean([1.0 if d <= tol else max(0.0, 1 - (d - tol) / tol)
                          for d in ds]))


def build_axis_candidate(role: str, ticks, seq_support: float,
                         spine_fit: float = 0.0) -> Candidate:
    """组装轴候选（M2 形态）：数值标签 + 序列规律 + 轴线贴合三证据融合。"""
    cand = Candidate(kind="axis", geometry={
        "role": role,
        "pixels": [t[0] for t in ticks],
        "labels": [t[2] for t in ticks],
    }, data={
        "tick_values": [t[1] for t in ticks],
    })
    n = len(ticks)
    cand.add(Evidence("ocr_labels", f"{n} 个数值标签成{'行' if role == 'x' else '列'}",
                      support=min(1.0, 0.5 + 0.1 * n)))
    cand.add(Evidence("numeric_sequence", f"数值序列规律度 {seq_support:.2f}",
                      support=seq_support))
    if spine_fit > 0:
        cand.add(Evidence("hough_line", f"轴线贴合度 {spine_fit:.2f}", support=spine_fit))
    return cand
