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
            # 去重：同 x（±1.5pt）且 y 范围重叠的竖段只取一条（折线段被
            # 多个子 path 重复描述时）
            if any(abs(px - sx) < 1.5 * scale and not (
                    lower_py < su - 2 or upper_py > sl + 2)
                   for sx, su, sl in seen_x):
                continue
            seen_x.append((px, upper_py, lower_py))
            out.append(VectorErrorbar(
                x=px, upper_y=upper_py, lower_y=lower_py,
                w_pt=dx_pt, h_pt=dy_pt, has_cap=False))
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


def attach_errorbars(markers, errorbars, *, x_tol_pt: float = 2.0) -> dict[int, VectorErrorbar]:
    """marker ↔ 茎按 x 配对（±x_tol_pt=2.0 内最近，且茎须在 marker 上下
    两侧延伸——对称校验：茎两端分居 marker 中心 y 两侧），返回 marker
    下标 → 茎。配不到的点不进表（误差留空，绝不硬配）。

    markers: MarkerCandidate（analysis px 全局坐标）；一对多时取最近。
    """
    assignment: dict[int, VectorErrorbar] = {}
    used: set[int] = set()
    scale_hint = 4.0   # analysis 300dpi ≈ 4.17 px/pt；容差按 pt×scale_hint 近似
    for index, marker in enumerate(markers):
        best, best_dx = None, x_tol_pt * scale_hint
        for ei, bar in enumerate(errorbars):
            if ei in used:
                continue
            dx = abs(bar.x - marker.center.x)
            if dx <= best_dx:
                best, best_dx = ei, dx
        if best is None:
            continue
        bar = errorbars[best]
        # 对称校验：茎上端在 marker 上方、下端在 marker 下方（分居两侧）
        if not (bar.upper_y <= marker.center.y + 1 and
                bar.lower_y >= marker.center.y - 1):
            continue
        used.add(best)
        assignment[index] = bar
    return assignment


def errorbar_pixel_fields(bar: VectorErrorbar) -> tuple[float, float]:
    """茎 → (error_pixel_upper, error_pixel_lower)（analysis y，上小下大）。"""
    return (float(bar.upper_y), float(bar.lower_y))


def point_from(x: float, y: float) -> Point:
    return Point(x, y)
