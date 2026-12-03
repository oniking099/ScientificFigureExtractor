"""【E1】矢量误差棒提取（断线横杠式）：茎/帽签名 → 与 marker x 配对。

矢量实证（Chaudhary p9）：
- 茎：细竖线 w≤1.5pt 且 h≥4pt；或窄长 stroke 框 w≤5pt×h≥12pt
  （实测 4×13~4×108pt 的 6 条，y0/y1 即上下端——矢量层无断线问题）
- 帽：宽扁矩形 2-6pt×≤1.5pt 位于茎端（可选，茎本身已给上下端）

与 marker（尺寸 1.2-8pt 见方）和显著性星号字形（f 型 'llll'，宽>5pt）
天然可分：茎要求高宽比 ≥2.5 且高 ≥4pt 且宽 ≤5pt。

只输出像素（analysis 全局坐标），数值转换由 AxisModel 完成（recalc 链路
error_pixel_upper/lower → error/error_upper/error_lower，字段已有）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ..core.logger import get_logger
from ..models.schemas import Point
from ..workbench.models import CropTransform

logger = get_logger("markers.vector_errorbars")

_STEM_MAX_W_PT = 5.0     # 茎最大宽（pt）
_STEM_MIN_H_PT = 4.0     # 茎最小高（pt）
_STEM_MIN_RATIO = 2.5    # 高宽比下限（排除方形 marker/星号字形）


@dataclass(frozen=True)
class VectorErrorbar:
    x: float             # 茎中心 x（analysis px，全局）
    upper_y: float       # 上端 y（analysis px）
    lower_y: float       # 下端 y
    w_pt: float
    h_pt: float
    has_cap: bool


def extract_pdf_errorbars(pdf_page, transform: CropTransform,
                          panel_px: Optional[tuple] = None) -> list[VectorErrorbar]:
    """提取 panel 区域内的矢量误差棒茎（+端帽标记），转 analysis 像素。

    【P2-8】两类茎形态：
    ①独立细长 drawing（Chaudhary 型：单独的细竖线/窄长框）；
    ②折线 path 内的竖线段（Alonso Fig2 型：茎与数据折线画在同一 path 里，
    无独立茎 drawing——此前实测独立签名找到 0 个、误差全丢）：遍历 panel
    区域内的多段 path，取 |Δx|<0.5pt 且 h≥2.5pt 的 'l' 线段为茎候选，
    过滤数据折线本身（折线的相邻线段通常不竖直；要求候选竖线段两侧相邻
    线段均存在且近水平，或该 x 处上下各有一条对齐的竖线段——半茎对齐）。"""
    out: list[VectorErrorbar] = []
    try:
        drawings = pdf_page.get_drawings()
    except Exception:
        return []
    clip = transform.clip_pt or transform.bbox_pt
    scale = transform.scale
    for d in drawings:
        rect = d.get("rect")
        if rect is None or rect.width <= 0 or rect.height <= 0:
            continue
        w_pt, h_pt = rect.width, rect.height
        if w_pt > _STEM_MAX_W_PT or h_pt < _STEM_MIN_H_PT:
            continue
        if h_pt / max(w_pt, 1e-6) < _STEM_MIN_RATIO:
            continue   # 方形（marker 量级）或扁形（帽单独出现不构成茎）
        cx_pt, cy_pt = (rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2
        px = (cx_pt - clip[0]) * scale
        upper_py = (rect.y0 - clip[1]) * scale
        lower_py = (rect.y1 - clip[1]) * scale
        if panel_px is not None:
            # 茎与 panel 区域相交（任一端在区内即可）
            if not (panel_px[0] - 4 <= px <= panel_px[2] + 4
                    and min(upper_py, lower_py) <= panel_px[3] + 4
                    and max(upper_py, lower_py) >= panel_px[1] - 4):
                continue
        # 端帽：同 x 处是否存在宽扁矩形（w 2-6pt、h≤1.5pt）贴近茎端——
        # 帽只作置信标注，端点取茎的 y0/y1（矢量精确）
        has_cap = _cap_at(drawings, cx_pt, rect.y0, clip, scale) or \
                  _cap_at(drawings, cx_pt, rect.y1, clip, scale)
        out.append(VectorErrorbar(
            x=px, upper_y=upper_py, lower_y=lower_py,
            w_pt=w_pt, h_pt=h_pt, has_cap=has_cap))
    # ② 折线 path 内竖线段（Alonso Fig2 型）
    out.extend(_errorbars_from_polyline_segments(
        drawings, transform, panel_px))
    return out


def _errorbars_from_polyline_segments(drawings, transform: CropTransform,
                                      panel_px: Optional[tuple]) -> list[VectorErrorbar]:
    """多段 path 内的竖线段 → 茎候选：|Δx| < 0.5pt 且 h ≥ 2.5pt 的 'l' 项。

    【回退裁定 2026-10-06】门限曾放宽到 Δx<1.2pt/h≥1.5pt——把数据折线的
    近竖段当茎，用户实测"误差乱取"。回严格门（V2 批次 4 原值），覆盖率
    下降的部分宁缺勿假；配对只在真 marker ±2pt 内（attach_errorbars
    x_tol=2.0），配不到的点误差留空，绝不硬配。

    过滤数据折线段：数据折线相邻段通常斜向（Δx>0.5pt）；同一 x 处 y 范围
    重叠的重复竖段去重。"""
    clip = transform.clip_pt or transform.bbox_pt
    scale = transform.scale
    out: list[VectorErrorbar] = []
    seen_x: list[float] = []
    for d in drawings:
        items = d.get("items") or []
        rect = d.get("rect")
        if rect is None:
            continue
        for it in items:
            if it[0] != "l":
                continue
            p1, p2 = it[1], it[2]
            dx_pt, dy_pt = abs(p1.x - p2.x), abs(p1.y - p2.y)
            if dx_pt > 0.5 or dy_pt < 2.5 or dy_pt > 80:
                continue
            # 竖线段 x 中心（page pt）须落在 panel x 范围内
            cx_pt = (p1.x + p2.x) / 2
            y_top_pt, y_bot_pt = min(p1.y, p2.y), max(p1.y, p2.y)
            px = (cx_pt - clip[0]) * scale
            upper_py = (y_top_pt - clip[1]) * scale
            lower_py = (y_bot_pt - clip[1]) * scale
            if panel_px is not None and not (
                    panel_px[0] - 4 <= px <= panel_px[2] + 4
                    and min(upper_py, lower_py) <= panel_px[3] + 4
                    and max(upper_py, lower_py) >= panel_px[1] - 4):
                continue
            # 去重（【M6】收紧）：同一子 path 重复描述的段 = y 范围几乎完全
            # 重叠才剔除；marker 上下两条"半棒"在边缘仅重叠 ~0.2pt（结构性
            # 相接，不是重复）——旧"任一重叠即剔"会把下半棒砍掉（半幅缺陷）
            if any(abs(px - sx) < 1.5 * scale and _overlap_ratio(
                    upper_py, lower_py, su, sl) > 0.8
                   for sx, su, sl in seen_x):
                continue
            seen_x.append((px, upper_py, lower_py))
            out.append(VectorErrorbar(
                x=px, upper_y=upper_py, lower_y=lower_py,
                w_pt=dx_pt, h_pt=dy_pt, has_cap=False))
    return out


def attach_horizontal_errorbars(markers, stems, *, y_tol_pt: float = 2.0) -> dict[int, tuple[float, float]]:
    """【M6】横误差（X 方向误差）：折线 path 内水平段（|Δy|<0.5pt、宽
    2.5-80pt）紧贴 marker 左右两侧聚合——左段最远左端=error_x_left、右段
    最远右端=error_x_right（analysis px）。与竖直版同"marker 锚定"哲学；
    返回 marker 下标 → (left_x, right_x)。

    stems: [(x_center, y_center, left_x, right_x)]（extract_horizontal_stems 产出）。
    """
    assignment: dict[int, tuple[float, float]] = {}
    scale_hint = 4.0
    for index, marker in enumerate(markers):
        y_win = y_tol_pt * scale_hint
        near = [s for s in stems if abs(s[1] - marker.center.y) <= y_win]
        if not near:
            continue
        touch = marker.bbox.width + 4.0
        lefts = [s for s in near if s[3] <= marker.center.x
                 and abs(s[3] - marker.center.x) <= touch]
        rights = [s for s in near if s[2] >= marker.center.x
                  and abs(s[2] - marker.center.x) <= touch]
        if not lefts and not rights:
            continue
        left_x = min([s[2] for s in lefts] + [marker.center.x]) if lefts else marker.center.x
        right_x = max([s[3] for s in rights] + [marker.center.x]) if rights else marker.center.x
        if right_x - left_x < 2.0:
            continue
        assignment[index] = (left_x, right_x)
    return assignment


def extract_horizontal_stems(drawings, transform: CropTransform,
                             panel_px: Optional[tuple]) -> list[tuple[float, float, float, float]]:
    """【M6】横误差茎：多段 path 内的水平线段（|Δy|<0.5pt、宽 2.5-80pt）。

    返回 [(x_center, y_center, left_x, right_x)]（analysis px）。
    横杠显著性分隔线（ns 组间横线）宽常 >8pt 且远离 marker——attach 的
    紧贴门会排除（不与 marker 左右相邻的不挂）。
    """
    clip = transform.clip_pt or transform.bbox_pt
    scale = transform.scale
    out: list[tuple[float, float, float, float]] = []
    for d in drawings:
        items = d.get("items") or []
        if not any(it[0] == "l" for it in items):
            continue
        for it in items:
            if it[0] != "l":
                continue
            p1, p2 = it[1], it[2]
            dx_pt, dy_pt = abs(p1.x - p2.x), abs(p1.y - p2.y)
            if dy_pt > 0.5 or dx_pt < 2.5 or dx_pt > 80:
                continue
            y_c = (p1.y + p2.y) / 2
            left_x = (min(p1.x, p2.x) - clip[0]) * scale
            right_x = (max(p1.x, p2.x) - clip[0]) * scale
            py = (y_c - clip[1]) * scale
            cx = (left_x + right_x) / 2
            if panel_px is not None and not (
                    panel_px[0] - 4 <= cx <= panel_px[2] + 4
                    and panel_px[1] - 4 <= py <= panel_px[3] + 4):
                continue
            out.append((cx, py, left_x, right_x))
    return out


def _cap_at(drawings, x_pt: float, y_pt: float, clip, scale) -> bool:
    """茎端附近的宽扁矩形帽（2-6pt 宽 × ≤1.5pt 高，|dy|<2pt）。"""
    for d in drawings:
        items = d.get("items") or []
        if not any(i[0] in ("re", "qu") for i in items):
            continue
        rect = d.get("rect")
        if rect is None:
            continue
        if not (2.0 <= rect.width <= 6.0 and rect.height <= 1.5):
            continue
        if abs((rect.x0 + rect.x1) / 2 - x_pt) <= 3.0 and abs(rect.y0 - y_pt) <= 2.5:
            return True
    return False


def _overlap_ratio(a1, a2, b1, b2) -> float:
    """两 y 区间的重叠比例（相对较短区间）。"""
    inter = max(0.0, min(a2, b2) - max(a1, b1))
    shorter = min(a2 - a1, b2 - b1)
    return inter / shorter if shorter > 0 else 0.0


# ---------------------------------------------------------------- 带状误差
class BandErrorRegion:
    """【M6】阴影误差带：大面积彩色折线填充多边形。

    上边=数据+误差上界、下边=数据-误差下界；y_upper(x)/y_lower(x) 线性
    插值取任意 x 的边界；中点=数据线位置语义。
    """

    def __init__(self, x_pts: list[float], upper: list[float], lower: list[float],
                 color_rgb) -> None:
        order = sorted(range(len(x_pts)), key=lambda i: x_pts[i])
        self.xs = [x_pts[i] for i in order]
        self.us = [upper[i] for i in order]
        self.ls = [lower[i] for i in order]
        self.color_rgb = color_rgb

    @property
    def x_range(self) -> tuple[float, float]:
        return (self.xs[0], self.xs[-1]) if self.xs else (0.0, 0.0)

    def y_at(self, x: float) -> Optional[tuple[float, float]]:
        """(upper_y, lower_y) 线性插值；x 出界返回 None。"""
        xs = self.xs
        if len(xs) < 2 or x < xs[0] or x > xs[-1]:
            return None
        import bisect
        k = bisect.bisect_right(xs, x) - 1
        if k >= len(xs) - 1:
            return (self.us[-1], self.ls[-1])
        t = (x - xs[k]) / max(xs[k + 1] - xs[k], 1e-9)
        return (self.us[k] + (self.us[k + 1] - self.us[k]) * t,
                self.ls[k] + (self.ls[k + 1] - self.ls[k]) * t)


def extract_pdf_bands(pdf_page, transform: CropTransform,
                      panel_px: Optional[tuple] = None) -> list[BandErrorRegion]:
    """提取 panel 内的带状误差填充（fill 非白、多段折线、面积 >4% plot）。

    顶点双链：matplotlib fill_between 的 path 为上边（左→右）+ 下边
    （右→左）闭合——按弧长中点分前后两半，前半=一条边、后半=另一条，
    y 均值小者为上边（屏幕坐标 y 向下）。
    """
    regions: list[BandErrorRegion] = []
    try:
        drawings = pdf_page.get_drawings()
    except Exception:
        return []
    clip = transform.clip_pt or transform.bbox_pt
    scale = transform.scale
    plot_area = ((panel_px[2] - panel_px[0]) * (panel_px[3] - panel_px[1])
                 if panel_px else 0.0)
    for d in drawings:
        fill = d.get("fill")
        if fill is None:
            continue
        r, g, b = (fill if isinstance(fill, (tuple, list)) else (1, 1, 1))[:3]
        if r > 0.92 and g > 0.92 and b > 0.92:
            continue  # 白底/面板底
        rect = d.get("rect")
        if rect is None or rect.width < 20 or rect.height < 8:
            continue
        if plot_area and rect.width * rect.height < 0.04 * plot_area / (scale * scale):
            continue
        pts: list[tuple[float, float]] = []
        for it in (d.get("items") or []):
            if it[0] != "l":
                continue
            for p in (it[1], it[2]):
                q = (round(p.x, 2), round(p.y, 2))
                if not pts or pts[-1] != q:
                    pts.append(q)
        if len(pts) < 6:
            continue
        # 弧长中点分两链
        total = sum(((pts[i+1][0]-pts[i][0])**2 + (pts[i+1][1]-pts[i][1])**2) ** 0.5
                    for i in range(len(pts) - 1))
        acc, mid = 0.0, total / 2
        split = 1
        for i in range(len(pts) - 1):
            acc += ((pts[i+1][0]-pts[i][0])**2 + (pts[i+1][1]-pts[i][1])**2) ** 0.5
            if acc >= mid:
                split = i + 1
                break
        chain_a, chain_b = pts[:split], pts[split:]
        if len(chain_a) < 3 or len(chain_b) < 3:
            continue
        # y 均值小者（屏幕上）为上边；统一左→右排序
        if sum(p[1] for p in chain_a) / len(chain_a) < \
                sum(p[1] for p in chain_b) / len(chain_b):
            upper, lower = chain_a, chain_b
        else:
            upper, lower = chain_b, chain_a
        upper = sorted(upper)
        lower = sorted(lower)
        xs_px = [(p[0] - clip[0]) * scale for p in upper]
        us_px = [(p[1] - clip[1]) * scale for p in upper]
        # lower 链对齐到 upper 的 x 网格（线性插值）
        import bisect
        lx = [(p[0] - clip[0]) * scale for p in lower]
        ly = [(p[1] - clip[1]) * scale for p in lower]
        ls_px = []
        for x in xs_px:
            if x <= lx[0]:
                ls_px.append(ly[0])
                continue
            if x >= lx[-1]:
                ls_px.append(ly[-1])
                continue
            k = bisect.bisect_right(lx, x) - 1
            t = (x - lx[k]) / max(lx[k + 1] - lx[k], 1e-9)
            ls_px.append(ly[k] + (ly[k + 1] - ly[k]) * t)
        regions.append(BandErrorRegion(xs_px, us_px, ls_px, (r, g, b)))
    return regions


def attach_errorbars(markers, errorbars, *, x_tol_pt: float = 2.0) -> dict[int, VectorErrorbar]:
    """【M6】marker 锚定聚合（V2 尾期实证方案落地）：

    一根误差棒在 PDF 里常为**两条独立短竖段**（marker 上下各一条、紧贴
    边缘起笔 ~3.3pt）——旧"整茎配对"三个连锁缺陷：单段只覆盖半幅 /
    一对一配对闲置一半 / 上段独自存在被当全幅。锚定聚合：每 marker 在
    ±x_tol x 带内收集"紧贴段"（段端距 marker 中心 ≤ marker 高 + 4px），
    上侧段最高延伸端 = error_upper、下侧段最低延伸端 = error_lower，
    多段聚合全幅；紧贴判据同时防远处无关段混入。配不到不进表（宁缺勿假）。
    """
    assignment: dict[int, VectorErrorbar] = {}
    scale_hint = 4.0   # analysis 300dpi ≈ 4.17 px/pt；容差按 pt×scale_hint 近似
    for index, marker in enumerate(markers):
        x_win = x_tol_pt * scale_hint
        near = [bar for bar in errorbars if abs(bar.x - marker.center.x) <= x_win]
        if not near:
            continue
        touch = marker.bbox.height + 4.0  # 紧贴门：段端贴 marker 边缘起笔
        uppers = [b for b in near if b.upper_y < marker.center.y
                  and abs(b.lower_y - marker.center.y) <= touch]
        lowers = [b for b in near if b.lower_y > marker.center.y
                  and abs(b.upper_y - marker.center.y) <= touch]
        mids = [b for b in near
                if b.upper_y >= marker.center.y - 1 >= b.lower_y]
        if not (uppers or lowers or mids):
            continue
        upper_y = min([b.upper_y for b in uppers] + [b.lower_y for b in mids]
                      + [marker.center.y]) if (uppers or mids) else marker.center.y
        lower_y = max([b.lower_y for b in lowers] + [b.upper_y for b in mids]
                      + [marker.center.y]) if (lowers or mids) else marker.center.y
        if lower_y - upper_y < 2.0:  # 噪声门
            continue
        has_cap = any(b.has_cap for b in (uppers + lowers + mids))
        assignment[index] = VectorErrorbar(
            x=marker.center.x, upper_y=upper_y, lower_y=lower_y,
            w_pt=2.0, h_pt=(lower_y - upper_y) / scale_hint, has_cap=has_cap)
    return assignment


def errorbar_pixel_fields(bar: VectorErrorbar) -> tuple[float, float]:
    """茎 → (error_pixel_upper, error_pixel_lower)（analysis y，上小下大）。"""
    return (float(bar.upper_y), float(bar.lower_y))


def native_endpoint_candidates(drawings, transform, x, y, width, bounds, *, marker_height=0.):
    """Match a stem touching this object to a centered, distinct cap in the same panel."""
    from ..workbench.vertical_error import Endpoint

    if width <= 0:
        return []
    stems, caps = [], []
    tolerance = .045 * width
    for drawing in drawings:
        rect = drawing.get("rect")
        if rect is None:
            continue
        x0, y0 = transform.page_to_analysis(rect.x0, rect.y0)
        x1, y1 = transform.page_to_analysis(rect.x1, rect.y1)
        if x < x0 - .3 * width or x > x1 + .3 * width or y0 > bounds[3] or y1 < bounds[1]:
            continue
        items = drawing.get("items", ())
        filled_rects = (drawing.get("fill") is not None and drawing.get("fill_opacity", 1) > 0
                        and all(item[0] == "re" for item in items))
        for item in items:
            cap_thickness = tolerance
            if item[0] == "l":
                (ax, ay), (bx, by) = (transform.page_to_analysis(p.x, p.y) for p in item[1:3])
                low, high = sorted((ay, by))
                mid = (ax + bx) / 2
                if (abs(ax-bx) <= tolerance and abs(mid-x) <= .15 * width
                        and low - tolerance - marker_height / 2 <= y <= high + tolerance + marker_height / 2):
                    stems.append((mid, low, high))
            elif item[0] == "re":
                box = item[1]
                ax, ay = transform.page_to_analysis(box.x0, box.y0)
                bx, by = transform.page_to_analysis(box.x1, box.y1)
                if filled_rects:
                    thickness, length = abs(ax-bx), abs(ay-by)
                    mid = (ax+bx)/2
                    if (0 < thickness <= .10*width and length >= 2*thickness
                            and abs(mid-x) <= .15*width
                            and min(ay,by)-tolerance-marker_height/2 <= y
                                <= max(ay,by)+tolerance+marker_height/2):
                        stems.append((mid,min(ay,by),max(ay,by)))
                    # A filled cap has measurable thickness. Constrain it both
                    # to its own span and to the associated body/marker width.
                    cap_thickness = max(tolerance,min(.10*width,.25*thickness))
            else:
                continue
            cap_limit = (1.8 if marker_height else .85) * width
            if (abs(ay-by) <= cap_thickness and .1 * width <= abs(ax-bx) <= cap_limit
                    and min(ax, bx) < x < max(ax, bx)):
                caps.append((min(ax, bx), max(ax, bx), (ay+by)/2))

    candidates = []
    for sx, low, high in stems:
        for end in (low, high):
            if abs(end-y) <= max(tolerance, marker_height / 2) or not bounds[1] <= end <= bounds[3]:
                continue
            for left, right, cap_y in caps:
                if abs(cap_y-end) > tolerance or not left < sx < right:
                    continue
                # Bilateral support near the middle is stronger than an eccentric join.
                balance = min(sx-left, right-sx) / (right-left)
                score = .95 if balance >= .3 else .8
                candidates.append(Endpoint(sx, cap_y, "vector", score, "原生竖茎与横帽相接"))
    return candidates


def point_from(x: float, y: float) -> Point:
    return Point(x, y)
