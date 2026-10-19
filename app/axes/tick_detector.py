"""刻度候选筛选（第十三节）。

依据文字与轴的空间关系筛选候选；支持旋转标签与多级时间轴（年份行+月份行）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from ..models.schemas import BBox
from ..ocr.ocr_result import OCRItem
from ..utils.dates import SemanticTime, combine_year_month, parse_time
from .axis_model import Tick
from .tick_ocr import parse_tick


@dataclass
class TickBand:
    """同轴刻度带（如 X 轴下方的一排刻度文本）。"""

    axis: str                 # x | y
    items: list[OCRItem] = field(default_factory=list)
    y_level: float = 0.0      # x 轴刻度带的基准 y
    x_level: float = 0.0      # y 轴刻度带的基准 x


def _item_center_x(item: OCRItem) -> float:
    return item.bbox.center.x


def _item_center_y(item: OCRItem) -> float:
    return item.bbox.center.y


def _is_short(item: OCRItem, plot_width: float, plot_height: float) -> bool:
    """刻度标签是短文本；旋转标签表现为窄而高。"""
    limit = max(0.18 * plot_width, 60.0)
    rotated_limit = max(0.6 * plot_height, 40.0)
    w, h = item.bbox.width, item.bbox.height
    return (w < limit and h < 0.6 * limit) or (w < 0.35 * limit and h < rotated_limit)


def select_x_tick_items(
    items: list[OCRItem], axis_y: float, x_min: float, x_max: float,
    *, below: bool = True, band_height: Optional[float] = None,
) -> list[OCRItem]:
    """筛选 X 轴刻度候选：位于轴线下方（或上方）、水平落在 plot 范围内的短文本。"""
    if band_height is None:
        band_height = max(48.0, 0.12 * (x_max - x_min))
    candidates = []
    for item in items:
        if not (_is_short(item, x_max - x_min, band_height * 4)):
            continue
        cx = _item_center_x(item)
        if not (x_min - 8 <= cx <= x_max + 8):
            continue
        if below:
            if axis_y - 0.2 * band_height <= item.bbox.y1 and item.bbox.y1 <= axis_y + band_height:
                candidates.append(item)
        else:
            if axis_y - band_height <= item.bbox.y2 <= axis_y + 0.2 * band_height:
                candidates.append(item)
    return candidates


def select_y_tick_items(
    items: list[OCRItem], axis_x: float, y_min: float, y_max: float,
    *, left: bool = True, band_width: Optional[float] = None,
) -> list[OCRItem]:
    """筛选 Y 轴刻度候选：位于轴线左侧、垂直落在 plot 范围内的短文本。"""
    if band_width is None:
        band_width = max(48.0, 0.12 * (y_max - y_min))
    candidates = []
    for item in items:
        if not _is_short(item, band_width * 4, y_max - y_min):
            continue
        cy = _item_center_y(item)
        if not (y_min - 8 <= cy <= y_max + 8):
            continue
        if left:
            if axis_x - band_width <= item.bbox.x2 <= axis_x + 0.25 * band_width:
                candidates.append(item)
        else:
            if axis_x - 0.25 * band_width <= item.bbox.x1 <= axis_x + band_width:
                candidates.append(item)
    return candidates


def items_to_ticks(items: list, *, axis: str) -> list[Tick]:
    """OCR item / TextItem → Tick（语义解析；未解析的保留为 category 候选，降置信）。"""
    ticks: list[Tick] = []
    for item in items:
        raw = getattr(item, "raw_text", None) or item.text
        parsed = parse_tick(item.text)
        pixel = _item_center_x(item) if axis == "x" else _item_center_y(item)
        if parsed:
            kind, value, normalized = parsed
            ticks.append(
                Tick(raw_text=raw, text=normalized, pixel=pixel, value=value,
                     kind=kind, confidence=getattr(item, "confidence", 0.9), bbox=item.bbox)
            )
        else:
            ticks.append(
                Tick(raw_text=raw, text=item.text.strip(), pixel=pixel,
                     value=float("nan"), kind="category",
                     confidence=getattr(item, "confidence", 0.9) * 0.8, bbox=item.bbox)
            )
    return _normalize_pow10_run(ticks)


def _normalize_pow10_run(ticks: list[Tick]) -> list[Tick]:
    """【轴通用】mathtext 上标连读归一：log 轴刻度 10¹/10² 在 PDF 文本层
    读成 '101'/'102'（上标粘字）——被当普通数字 linear 拟合后值域全错。

    判据（序列级，≥2 词）：文本匹配 ^10[0-9]{1,2}$ 且尾数为连续序列（递增
    或递减——Y 轴 pixel 向下=值向下，10⁰ 在 10¹ 下方），像素近等距。转换
    10^n 并降置信留人工复核；真数值序列 101,102,103 作刻度极罕见（正常
    轴不会以 1 为步长标 100+），风险接受。
    """
    import re as _re

    pat = _re.compile(r"^10([0-9]{1,2})$")
    idxs = [i for i, t in enumerate(ticks)
            if t.kind == "numeric" and pat.match(t.text.strip())]
    if len(idxs) < 2:
        return ticks
    seq = [ticks[i] for i in idxs]
    order = sorted(seq, key=lambda t: t.pixel)
    exps = [int(pat.match(t.text.strip()).group(1)) for t in order]
    up = list(range(exps[0], exps[0] + len(exps)))
    down = list(range(exps[0], exps[-1] - 1, -1))  # stop 独占：到 exps[-1] 含
    if exps != up and exps != down:
        return ticks  # 尾数不连续（如 101,105,110）→ 真数值序列，不转
    pixels = [t.pixel for t in order]
    gaps = [b - a for a, b in zip(pixels, pixels[1:])]
    if min(gaps, default=0) < 4 or (max(gaps) - min(gaps)) > max(3.0, 0.25 * min(gaps)):
        return ticks  # 像素非等距（非同一 log 轴刻度行）
    # 【V4 修复】Tick 是 frozen 数据类——重建对象代替直接赋值
    # （与 engine:2007 同类 bug，深度审计补扫到此处）
    replaced = []
    exp_map = {id(t): e for t, e in zip(order, exps)}
    for t in ticks:
        e = exp_map.get(id(t))
        if e is not None:
            replaced.append(type(t)(
                pixel=t.pixel, value=float(10 ** e),
                raw_text=f"10^{e}", text=f"10^{e}",
                kind="pow10",
                confidence=min(t.confidence, 0.85),
                **{k: v for k, v in _tick_extra(t) if k not in
                   ("pixel", "value", "raw_text", "text", "kind", "confidence")}))
        else:
            replaced.append(t)
    return replaced


def _tick_extra(t):
    """安全取出 frozen Tick 的非核心字段（子类扩展字段透传）。"""
    import dataclasses
    if dataclasses.is_dataclass(t):
        return {f.name: getattr(t, f.name) for f in dataclasses.fields(t)
                if f.name not in ("pixel", "value", "raw_text", "text",
                                   "kind", "confidence")}
    return []


def merge_multilevel_time_ticks(ticks: list[Tick]) -> list[Tick]:
    """多级时间轴（第十四节）：年份行 + 月份行 → 完整日期刻度。

    依据 pixel 与 kind 聚类：全部 full-date/numeric 直接返回；
    存在 year-kind 层与 month-kind 层时，每个月份挂到左侧最近年份。
    """
    years = [t for t in ticks if t.kind == "year"]
    months = [t for t in ticks if t.kind == "month"]
    if not years or not months:
        return ticks

    others = [t for t in ticks if t.kind not in ("year", "month")]
    year_times = [SemanticTime("year", _ts_to_dt(t.value), t.text) for t in years]
    merged: list[Tick] = list(others)
    for month in sorted(months, key=lambda t: t.pixel):
        left_years = [y for y in years if y.pixel <= month.pixel + 1e-6]
        if not left_years:
            continue  # 年份未知 → 不强行组合（Unknown 语义保留给上层）
        nearest = min(left_years, key=lambda y: month.pixel - y.pixel)
        combined = combine_year_month(
            SemanticTime("year", _ts_to_dt(nearest.value), nearest.text),
            SemanticTime("month", int(month.value), month.text),
        )
        merged.append(
            Tick(
                raw_text=f"{nearest.raw_text} {month.raw_text}", text=combined.normalized,
                pixel=month.pixel, value=combined.sortable, kind="full-date",
                confidence=min(nearest.confidence, month.confidence), bbox=month.bbox,
            )
        )
    return merged


def _ts_to_dt(timestamp: float):
    from datetime import datetime

    return datetime.fromtimestamp(timestamp)
