# -*- coding: utf-8 -*-
"""【V3-M4】结构化 Panel 分割（纲领 11-12 条）：多证据，不依赖空白缝。

证据（全部尺度归一——相对框宽/高，无固定像素）：
  axis_lines    内部长横线/竖线（子图轴线/分隔线）：每子图底轴/边框线
  tick_rows     刻度标签行的重复（每个子图一套 X 标签行 / Y 标签列）
  data_density  数据墨密度剖面（投影谷=子图间隙或子图内空白带）
  vector_objects 矢量 marker/线簇的分布（重复坐标系检测）

流程：行切分（横轴证据+密度谷）→ 列切分（竖轴证据+密度谷）→ 候选打分
→ 输出 BBox 列表（与旧链 region 结构兼容）。
连体子图（无空白缝）由轴线证据主导；常规图密度谷即可。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np

from ..models.schemas import BBox


@dataclass
class SegResult:
    regions: list[BBox]
    evidence_log: list[str]


def independent_xy_frames(image: np.ndarray, items, *, include_single=False) -> list[BBox]:
    """Separate L-shaped axes, each supported by its own X row and numeric Y column.

    A connected baseline, a bar/error stem, and a legend without ticks cannot
    establish another coordinate system. All spatial thresholds scale with the crop.
    """
    import cv2
    import re
    h, w = image.shape[:2]
    if not items or min(h, w) < 20:
        return []
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    mask = (gray < 160).astype(np.uint8)
    horizontal = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((1, max(1, round(.18*w))), np.uint8))
    vertical = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((max(1, round(.18*h)), 1), np.uint8))
    hs = cv2.connectedComponentsWithStats(horizontal, 8)[2][1:]
    vs = cv2.connectedComponentsWithStats(vertical, 8)[2][1:]
    # Stacked plots sometimes print X labels only below the last frame.
    # Require all four borders and a separate, repeated numeric Y scale.
    closed = []
    for x, y, sw, sh, _ in vs:
        if sw > .012*w:
            continue
        edges = [(hy, hx + hw) for hx, hy, hw, hh, _ in hs
                 if abs(hx-x) <= .025*w and hh <= .015*h]
        for top, right in edges:
            if abs(top-y) > .015*h:
                continue
            for bottom, end in edges:
                if abs(bottom-y-sh) > .025*h or abs(right-end) > .015*w or bottom-top < .18*h:
                    continue
                if not any(abs(vx-end) <= .015*w and abs(vy-top) <= .015*h
                           and -.005*h <= vy+vh-bottom <= .025*h and vw <= .012*w for vx,vy,vw,vh,_ in vs):
                    continue
                values = {i.text.strip() for i in items if x-.12*w <= i.bbox.x2 <= x+.004*w
                          and top <= i.bbox.center.y <= bottom+.01*h
                          and re.fullmatch(r"[+−-]?\d+(?:[.,]\d+)?", i.text.strip())}
                if len(values) >= 2:
                    closed.append((BBox(float(x),float(top),float(end),float(bottom)),values))
    closed.sort(key=lambda pair: pair[0].y1)
    if len(closed) >= 2 and all(
            a.y2 < b.y1 and abs(a.x1-b.x1) < .02*w and abs(a.x2-b.x2) < .02*w
            and len(va & vb) >= 2 for (a,va),(b,vb) in zip(closed, closed[1:])):
        return [box for box,_ in closed]
    frames = []
    for x, y, width, height, _ in hs:
        if height > .015*h:
            continue
        spines = [(vx+vw/2, vy) for vx, vy, vw, vh, _ in vs
                  if vw <= .012*w and abs(vx-x) <= .012*w
                  and abs(vy+vh-(y+height)) <= .025*h and vh >= .18*h]
        if not spines:
            continue
        left, top = min(spines, key=lambda xy: abs(xy[0]-x))
        bottom = y + (height-1)/2
        right = x+width-1
        ys = [i for i in items if top-.03*h <= i.bbox.center.y <= bottom+.03*h
              and left-.08*w <= i.bbox.x2 <= left+.004*w
              and re.fullmatch(r"[+−-]?\d+(?:[.,]\d+)?[−-]?", i.text.strip())]
        xs = [i for i in items if left <= i.bbox.center.x <= right
              and bottom <= i.bbox.center.y <= bottom+.12*h and i.text.strip()]
        if (len(ys) < 2 or len(xs) < 2
                or max(i.bbox.center.y for i in ys)-min(i.bbox.center.y for i in ys) < .2*(bottom-top)):
            continue
        frames.append(BBox(float(left),float(top),float(right),float(bottom)))
    if len(frames) == 1 and include_single:
        return frames
    if len(frames) < 2:
        return []
    columns = sorted(frames, key=lambda box: box.x1)
    if all(b.x1-a.x2 >= .035*w and abs(a.y2-b.y2) <= .04*h
           for a,b in zip(columns,columns[1:])):
        return columns
    rows = sorted(frames, key=lambda box: box.y1)
    if all(b.y1-a.y2 >= .035*h
           and min(a.x2,b.x2)-max(a.x1,b.x1) >= .7*min(a.width,b.width)
           for a,b in zip(rows,rows[1:])):
        return rows
    return []


def _ink_profile(image: np.ndarray, axis: int) -> np.ndarray:
    """非背景墨量沿轴投影（0=x 剖面按列求和，1=y 剖面按行求和），归一化。"""
    if image.ndim == 3:
        gray = image.mean(axis=2)
    else:
        gray = image.astype(float)
    # 背景=众数亮度；墨=偏离背景的量
    hist, _ = np.histogram(gray, bins=64)
    bg = float(np.argmax(hist)) / 64 * 255 + 2
    ink = np.abs(gray - bg)
    ink = np.where(ink < 18, 0.0, ink)      # 噪声门（相对亮度，非固定像素）
    prof = ink.sum(axis=1 - axis) if axis == 0 else ink.sum(axis=0)
    m = prof.max()
    return prof / m if m > 0 else prof


def _find_valleys(prof: np.ndarray, min_depth: float = 0.25) -> list[int]:
    """剖面谷：局部极小且 depth（两侧峰值均值-谷值）≥ min_depth。"""
    n = len(prof)
    if n < 10:
        return []
    valleys = []
    i = int(n * 0.08)                       # 忽略边缘
    while i < n - int(n * 0.08):
        w = max(5, n // 60)
        seg = prof[i - w:i + w]
        if prof[i] == seg.min() and prof[i] < 0.5:
            left = prof[max(0, i - 4 * w):i].max()
            right = prof[i:i + 4 * w].min()
            depth = (left + right) / 2 - prof[i]
            if depth >= min_depth * max(left, 1e-9):
                valleys.append(i)
                i += w
                continue
        i += 1
    return valleys


def _long_lines_axis(image: np.ndarray, axis: int, ratio: float = 0.25) -> list[float]:
    """贯穿性长线位置（子图轴线）：对墨剖面找尖峰（线=窄而强）。
    用简化 Hough 替代：投影剖面上的窄高峰。"""
    try:
        import cv2
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
        edges = cv2.Canny(gray, 40, 120)
        lines = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=60,
                                minLineLength=int((image.shape[1 - axis]) * ratio),
                                maxLineGap=8)
        if lines is None:
            return []
        pos = []
        for ln in lines:
            x1, y1, x2, y2 = ln[0]
            if axis == 1 and abs(y2 - y1) < 3:          # 横线 → 行位置
                pos.append((y1 + y2) / 2)
            elif axis == 0 and abs(x2 - x1) < 3:        # 竖线 → 列位置
                pos.append((x1 + x2) / 2)
        return pos
    except Exception:
        return []


def _cluster_positions(positions: list[float], tol_frac: float, span: float) -> list[float]:
    """位置一维聚类 → 代表（中位）。tol_frac 相对 span。"""
    if not positions:
        return []
    tol = tol_frac * span
    ps = sorted(positions)
    groups, cur = [], [ps[0]]
    for v in ps[1:]:
        if v - cur[-1] <= tol:
            cur.append(v)
        else:
            groups.append(cur)
            cur = [v]
    groups.append(cur)
    return [float(np.median(g)) for g in groups]


def _axis_repeat_ok(image: np.ndarray, band: tuple, axis: int,
                    items=None) -> bool:
    """【轴重复校验】切出的区必须自带一套刻度标签（行=底部数字/日期行，
    列=左侧数字列）——真子图边界 vs 子图内部密度谷的本质判据。
    无 items（文本层）时退化为墨结构校验：区内须有"底部横带短墨簇"或
    "左侧竖带短墨簇"（刻度带特征）。"""
    y1, y2, x1, x2 = band
    h_, w_ = y2 - y1, x2 - x1
    if h_ < 20 or w_ < 20:
        return False
    crop = image[int(y1):int(y2), int(x1):int(x2)]
    if items is not None:
        import numpy as _np
        if axis == 0:   # 行切：区内底部 18% 带须 ≥3 个数值/日期标签
            t0 = y2 - 0.18 * h_
            n = sum(1 for it in items
                    if x1 - 6 <= it.bbox.center.x <= x2 + 6
                    and t0 <= (it.bbox.y1 + it.bbox.y2) / 2 <= y2 + 6
                    and _label_like(it.text))
            return n >= 3
        t0 = x1         # 列切：区内左侧 15% 带须 ≥3 个数值标签
        n = sum(1 for it in items
                if y1 - 6 <= it.bbox.center.y <= y2 + 6
                and x1 - 6 <= it.bbox.x2 <= x1 + 0.15 * w_
                and _label_like(it.text))
        return n >= 3
    # 无文本层：刻度带墨特征（底部/左侧带内短簇密度高于区中部）
    try:
        prof = _ink_profile(crop, 1 if axis == 0 else 0)
        if axis == 0:
            tail = prof[-max(3, int(0.18 * len(prof))):].mean()
            mid = prof[len(prof) // 3: 2 * len(prof) // 3].mean()
            return tail > mid * 1.2
        head = prof[:max(3, int(0.15 * len(prof)))].mean()
        mid = prof[len(prof) // 3: 2 * len(prof) // 3].mean()
        return head > mid * 1.2
    except Exception:
        return False


def _label_like(t: str) -> bool:
    t = (t or "").strip()
    if not (1 <= len(t) <= 7):
        return False
    try:
        float(t.replace("−", "-").replace(",", ""))
        return True
    except Exception:
        for sep in ("-", "/"):
            p = t.split(sep)
            if len(p) == 2 and p[0].isdigit() and len(p[0]) == 4 and p[1].isdigit():
                return True
        return False


def _panel_label_grid(panel_items, w: float, h: float):
    """【M4-2】panel 标签网格证据：'(a)' 'b' 'C' 等单字母/带括号标签按规则
    网格分布 → 直接给出行列数与切分线（连体子图的强证据——标签必然每
    子图一个）。返回 (row_cut_ys, col_cut_xs) 或 None。"""
    import re as _re
    pat = _re.compile(r"^[\(\[]?([a-hA-H])[\)\]]?$")
    labs = []
    for it in (panel_items or []):
        t = (it.text or "").strip()
        if pat.fullmatch(t) and t:
            labs.append((t.lower().strip("()[]"), it.bbox.center.x, it.bbox.y1))
    if len(labs) < 4:                     # ≥2×2 才有切分信息
        return None
    # 字母序列完整性（a,b,c,...连续）——随机单字母词（变量名）不构成网格
    letters = [l for l, _, _ in labs]
    uniq = sorted(set(letters))
    if uniq != [chr(ord('a') + i) for i in range(len(uniq))] or len(uniq) < 4:
        return None
    # 行列聚类
    ys = sorted(set(round(y / (0.06 * h)) for _, _, y in labs))
    xs = sorted(set(round(x / (0.12 * w)) for _, x, _ in labs))
    # 一维切分线 = 标签行/列间距中点
    def _cuts(vals_scaled, scale):
        vals = sorted(v * scale for v in vals_scaled)
        return [(vals[i] + vals[i + 1]) / 2 for i in range(len(vals) - 1)]
    row_cuts = [c for c in _cuts(ys, 0.06 * h) if 0.15 * h < c < 0.85 * h]
    col_cuts = [c for c in _cuts(xs, 0.12 * w) if 0.15 * w < c < 0.85 * w]
    if not row_cuts and not col_cuts:
        return None
    return row_cuts, col_cuts


def segment_panels(image: np.ndarray, region: BBox, panel_items=None) -> Optional[SegResult]:
    """结构化分割入口：行 → 列。返回 None=证据不足（调用方回退旧链）。

    判据（归一化）：
    - 行切：横线簇（≥0.25 框宽的线）≥2 行 OR y 密度谷 ≥1；
    - 列切：竖线簇 ≥2 OR x 密度谷 ≥1；
    - 每格宽高 ≥15% 框（碎片段丢弃，与旧链碎片过滤协同）。
    """
    h, w = image.shape[:2]
    if w < 40 or h < 40:
        return None
    log: list[str] = []

    # 【M4-2】panel 标签网格证据（最强）：标签网格直接给切分线
    grid = _panel_label_grid(panel_items, w, h)
    label_rows = label_cols = None
    if grid:
        label_rows, label_cols = grid
        log.append(f"标签网格证据：行切 {len(label_rows)}、列切 {len(label_cols)}")

    # ---- 行切分
    hlines = _cluster_positions(_long_lines_axis(image, 1, 0.25), 0.02, h)
    prof_y = _ink_profile(image, 1)
    vy = _find_valleys(prof_y)
    if label_rows:
        # 【M4-2 直通】标签网格=最强证据（连续字母完整性已验证）：切线
        # 直接用标签行列切线——轴重复校验与共享轴网格冲突（sharex 下中
        # 间行底部无刻度、sharey 下非左列无刻度，校验会把正确切分全部
        # 合并回退——r3x3 全灭根因），故标签成立时不做校验/不掺密度谷
        row_bounds = [0.0] + sorted(int(v) for v in label_rows) + [float(h)]
        rows = [(row_bounds[i], row_bounds[i + 1])
                for i in range(len(row_bounds) - 1)
                if (row_bounds[i + 1] - row_bounds[i]) >= 0.15 * h]
        log.append(f"行切分（标签直通）：{len(rows)} 行")
    else:
        row_bounds = [0.0]
        # 横线作为行界（连体子图的分隔证据），密度谷补充
        cuts_y = sorted(set([int(v) for v in hlines if 0.15 * h < v < 0.85 * h]
                            + [int(v) for v in vy if 0.15 * h < v < 0.85 * h]))
        # 相邻切点过近合并（<10% 高）
        merged_y: list[int] = []
        for c in cuts_y:
            if not merged_y or c - merged_y[-1] > 0.10 * h:
                merged_y.append(c)
        row_bounds += merged_y + [float(h)]
        rows = [(row_bounds[i], row_bounds[i + 1])
                for i in range(len(row_bounds) - 1)
                if (row_bounds[i + 1] - row_bounds[i]) >= 0.15 * h]
        if len(rows) <= 1:
            rows = [(0.0, float(h))]
        log.append(f"行切分：{len(rows)} 行（横线证据 {len(hlines)}、密度谷 {len(vy)}）")

        # 【轴重复校验·行】逐行验证：该行底部须自带刻度标签带；多行中校验
        # 失败的行=假切点（子图内部密度谷）→ 与相邻行合并回大区（或全体失败
        # → 单行回退）
        if len(rows) > 1:
            def _row_ticks(a, b):
                t0 = b - 0.18 * (b - a)
                t1 = b + 0.06 * h          # 行界稍下（共享 X 标在下一行顶部）
                return sum(1 for it in (panel_items or [])
                           if t0 <= (it.bbox.y1 + it.bbox.y2) / 2 <= t1
                           and _label_like(it.text)) >= 3
            ok_rows = [(a, b) for (a, b) in rows if _row_ticks(a, b)]
            if not ok_rows:
                rows = [(0.0, float(h))]
            elif len(ok_rows) < len(rows):
                # 重建边界：通过的行保留，失败区间并入邻近（简单法：按通过行
                # 的边界重排——首行向上扩、末行向下扩、中间失败区间对半分）
                rows = ok_rows
                rows[0] = (0.0, rows[0][1])
                rows[-1] = (rows[-1][0], float(h))
                for i in range(1, len(rows)):
                    rows[i] = (rows[i - 1][1], rows[i][1])
            log.append(f"行校验：{len(ok_rows)}/{len(rows)} 行带刻度证据")

    # ---- 列切分（逐行内部）
    regions: list[BBox] = []
    for (ry1, ry2) in rows:
        band = image[int(ry1):int(ry2), :]
        if label_cols:
            # 【M4-2 直通】同行切分：标签列切线直通（列校验与 sharey 冲突）
            col_bounds = [0.0] + sorted(int(v) for v in label_cols) + [float(w)]
            cols = [(col_bounds[i], col_bounds[i + 1])
                    for i in range(len(col_bounds) - 1)
                    if (col_bounds[i + 1] - col_bounds[i]) >= 0.15 * w]
            if len(cols) <= 1:
                cols = [(0.0, float(w))]
        else:
            vlines = _cluster_positions(_long_lines_axis(band, 0, 0.25), 0.02, w)
            prof_x = _ink_profile(band, 0)
            vx = _find_valleys(prof_x)
            cuts_x = sorted(set([int(v) for v in vlines if 0.15 * w < v < 0.85 * w]
                                + [int(v) for v in vx if 0.15 * w < v < 0.85 * w]))
            merged_x: list[int] = []
            for c in cuts_x:
                if not merged_x or c - merged_x[-1] > 0.10 * w:
                    merged_x.append(c)
            col_bounds = [0.0] + merged_x + [float(w)]
            cols = [(col_bounds[i], col_bounds[i + 1])
                    for i in range(len(col_bounds) - 1)
                    if (col_bounds[i + 1] - col_bounds[i]) >= 0.15 * w]
            if len(cols) <= 1:
                cols = [(0.0, float(w))]
            # 【轴重复校验·列】每列左侧须自带刻度标签列；失败列与邻列合并
            if len(cols) > 1:
                def _col_ticks(a, b):
                    t0 = a - 0.10 * w       # 列界稍左（共享 Y 标在左邻列右缘）
                    t1 = a + 0.15 * (b - a)
                    return sum(1 for it in (panel_items or [])
                               if ry1 - 6 <= it.bbox.center.y <= ry2 + 6
                               and t0 <= it.bbox.x2 <= t1
                               and _label_like(it.text)) >= 3
                ok_cols = [c for c in cols if _col_ticks(c[0], c[1])]
                if not ok_cols:
                    cols = [(0.0, float(w))]
                elif len(ok_cols) < len(cols):
                    cols = ok_cols
                    cols[0] = (0.0, cols[0][1])
                    cols[-1] = (cols[-1][0], float(w))
                    for i in range(1, len(cols)):
                        cols[i] = (cols[i - 1][1], cols[i][1])
        for (cx1, cx2) in cols:
            regions.append(BBox(region.x1 + cx1, region.y1 + ry1,
                                region.x1 + cx2, region.y1 + ry2))
    log.append(f"列切分：共 {len(regions)} 区")
    if len(regions) <= 1:
        return None                          # 单区=没切开，回退旧链
    return SegResult(regions=regions, evidence_log=log)
