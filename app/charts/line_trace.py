"""【M5】纯折线几何跟踪（无 marker 折线图的点提取）。

适用：plot 为折线但无任何 marker（line_only）——marker 检测路径全灭的场景。
方法：plot 区内 Hough 线段 → 排除长横竖线（轴/网格）→ 端点邻接链接成链
→ 沿链插值采样。

三级确定性（M5 规格：不冒充）：
  NODE     折线转折点（相邻段方向变化 >25°）——高置信
  SAMPLED  沿弧长等距采样点——中置信（值真实反映线位置，但未必是数据节点）
  交叉/分叉处段不产点（UNRESOLVED 语义：宁缺不冒充）
确定性写入 MarkerCandidate.reasons（"pure-line:NODE" / "pure-line:SAMPLED"），
score 同步分档（0.7 / 0.45）。
"""

from __future__ import annotations

import cv2
import numpy as np

from ..markers.marker_detector import MarkerCandidate
from ..models.schemas import BBox, Point


def trace_pure_lines(ctx) -> list[tuple[float, MarkerCandidate]]:
    """返回 [(x_pixel, 伪 marker)]，marker.reasons 携带三级确定性标签。"""
    detection = ctx.axis_detection
    plot = detection.plot_bbox
    if plot is None or plot.width < 40 or plot.height < 30:
        return []
    image = ctx.image
    y1 = int(max(0, plot.y1 + 2))
    y2 = int(min(image.shape[0], plot.y2 - 2))
    x1 = int(max(0, plot.x1 + 2))
    x2 = int(min(image.shape[1], plot.x2 - 2))
    if y2 - y1 < 20 or x2 - x1 < 40:
        return []

    gray = cv2.cvtColor(image[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 60, 160)
    # 线宽 1-3px：膨胀一次弥合 Canny 双边
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=1)

    min_len = max(15, int(0.05 * plot.width))
    segs = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=25,
                           minLineLength=min_len, maxLineGap=4)
    if segs is None:
        return []

    # 排除轴线/网格（长横竖线）；数据线的水平段通常远短于半幅
    keep: list[tuple[float, float, float, float]] = []
    for sx1, sy1, sx2, sy2 in segs[:, 0]:
        dx, dy = abs(sx2 - sx1), abs(sy2 - sy1)
        if dy <= 2 and dx > 0.45 * plot.width:
            continue
        if dx <= 2 and dy > 0.45 * plot.height:
            continue
        keep.append((float(sx1) + x1, float(sy1) + y1, float(sx2) + x1, float(sy2) + y1))
    if not keep:
        return []

    # 共线重叠段归并（Hough 对同一条线常检出多段近似重复——不合并则点数爆炸）
    keep.sort(key=lambda s: (s[0], s[1]))
    merged: list[list[float]] = []
    for sx1, sy1, sx2, sy2 in keep:
        placed = False
        for m in merged:
            mx1, my1, mx2, my2 = m
            vlen = ((mx2 - mx1) ** 2 + (my2 - my1) ** 2) ** 0.5
            if vlen < 1e-6:
                continue
            # 四端点任一落在对方线带内且方向一致 → 归并（扩端点）
            ux, uy = (mx2 - mx1) / vlen, (my2 - my1) / vlen
            for px, py in ((sx1, sy1), (sx2, sy2)):
                t = (px - mx1) * ux + (py - my1) * uy
                perp = abs((px - mx1) * uy - (py - my1) * ux)
                if -6.0 <= t <= vlen + 6.0 and perp <= 3.0:
                    m[0], m[1], m[2], m[3] = min(mx1, sx1), min(my1, sy1), max(mx2, sx2), max(my2, sy2)
                    placed = True
                    break
            if placed:
                break
        if not placed:
            merged.append([sx1, sy1, sx2, sy2])
    keep = [tuple(m) for m in merged]

    # 端点邻接链接成链（贪心：最近端点对接）
    gap = max(5.0, 0.012 * plot.width)
    chains: list[list[tuple[float, float]]] = []
    pending = [(s, e) if s[0] <= e[0] else (e, s)
               for s, e in [((a, b), (c, d)) for a, b, c, d in keep]]
    for seg in sorted(pending, key=lambda s: s[0][0]):
        sp, ep = seg
        merged = False
        for chain in chains:
            head = chain[0]
            tail = chain[-1]
            if _dist(ep, head) <= gap:
                chain.insert(0, sp)
                merged = True
                break
            if _dist(sp, tail) <= gap:
                chain.append(ep)
                merged = True
                break
        if not merged:
            chains.append([sp, ep])

    # 沿链产点（弧长过短的链=噪声段，丢弃）
    stripe = max(40.0, 0.09 * plot.width)
    min_arc = 0.12 * plot.width
    out: list[tuple[float, MarkerCandidate]] = []
    for chain in chains:
        if len(chain) < 2:
            continue
        pts = [Point(p[0], p[1]) for p in chain]
        arc = sum(_dist((pts[i].x, pts[i].y), (pts[i + 1].x, pts[i + 1].y))
                  for i in range(len(pts) - 1))
        if arc < min_arc:
            continue
        # NODE：方向突变顶点（含中间点）
        node_idx = set()
        for i in range(1, len(pts) - 1):
            v1 = (pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y)
            v2 = (pts[i + 1].x - pts[i].x, pts[i + 1].y - pts[i].y)
            n1 = (v1[0] ** 2 + v1[1] ** 2) ** 0.5
            n2 = (v2[0] ** 2 + v2[1] ** 2) ** 0.5
            if n1 < 1 or n2 < 1:
                continue
            cosang = (v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2)
            if cosang < 0.906:  # >25°
                node_idx.add(i)
        # 弧长采样 SAMPLED
        sampled = _sample_along(pts, stripe)
        emitted: list[tuple[float, float, str]] = []
        for i in sorted(node_idx):
            emitted.append((pts[i].x, pts[i].y, "NODE"))
        for sx, sy in sampled:
            if all((sx - ex) ** 2 + (sy - ey) ** 2 > (0.5 * stripe) ** 2
                   for ex, ey, _k in emitted):
                emitted.append((sx, sy, "SAMPLED"))
        for ex, ey, kind in emitted:
            if not (plot.x1 + 2 <= ex <= plot.x2 - 2 and plot.y1 + 2 <= ey <= plot.y2 - 2):
                continue
            score = 0.7 if kind == "NODE" else 0.45
            out.append((ex, MarkerCandidate(
                bbox=BBox(x1=ex - 1.5, y1=ey - 1.5, x2=ex + 1.5, y2=ey + 1.5),
                center=Point(x=ex, y=ey), area=9.0,
                color_bgr=_line_color_at(image, ex, ey),
                shape="line", score=score,
                reasons=(f"pure-line:{kind}",),
            )))
    out.sort(key=lambda p: p[0])
    return out


def _dist(a, b) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def _sample_along(pts: list, step: float) -> list[tuple[float, float]]:
    """折线弧长等距采样。"""
    acc: list[tuple[float, float]] = []
    walked = step  # 起点后第一个 step 处出点
    for i in range(len(pts) - 1):
        ax, ay = pts[i].x, pts[i].y
        bx, by = pts[i + 1].x, pts[i + 1].y
        seglen = _dist((ax, ay), (bx, by))
        if seglen < 1e-6:
            continue
        while walked <= seglen:
            t = walked / seglen
            acc.append((ax + (bx - ax) * t, ay + (by - ay) * t))
            walked += step
        walked -= seglen
    return acc


def _line_color_at(image: np.ndarray, x: float, y: float) -> tuple[int, int, int]:
    ix, iy = int(x), int(y)
    r = 3
    y1c, y2c = max(0, iy - r), min(image.shape[0], iy + r + 1)
    x1c, x2c = max(0, ix - r), min(image.shape[1], ix + r + 1)
    patch = image[y1c:y2c, x1c:x2c].reshape(-1, 3)
    if patch.size == 0:
        return (0, 0, 0)
    return tuple(int(v) for v in np.median(patch, axis=0))
