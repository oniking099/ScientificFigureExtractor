"""多子图解析（第二十五节）：panel 标签检测 + 空白切割 → 每 panel 独立全流程。

每个 panel 拥有独立坐标系，绝不能共用（spec 明令）。panel_id 贯穿结果。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

import numpy as np

from ..models.schemas import BBox
from ..ocr.ocr_result import OCRItem

PANEL_LABEL = re.compile(r"^\(\s*([a-hA-H])\s*\)$")   # 必须带括号：图例裸字母 C/D/O 不是 panel 标签


@dataclass(frozen=True)
class PanelRegion:
    panel_id: str
    bbox: BBox          # 页面坐标
    label_bbox: BBox


def detect_panel_labels(items: list[OCRItem]) -> list[PanelRegion]:
    """识别 (a)/(b) 等 panel 标签。

    判定规则（防止图例单字母误判）：
    1. 必须带括号 "(a)" 形式；
    2. 标签组在空间上分散（各标签 y 或 x 分属不同带——图例字母往往聚成一列/一排）；
    3. 至少 2 个才有效（单图无 panel）。
    """
    candidates: list[PanelRegion] = []
    for item in items:
        hit = PANEL_LABEL.match(item.text.strip())
        if not hit:
            continue
        candidates.append(PanelRegion(
            panel_id=hit.group(1).lower(),
            bbox=BBox(0, item.bbox.y1, 0, item.bbox.y1),
            label_bbox=item.bbox,
        ))
    if len(candidates) < 2:
        return []
    # 几何分散验证：标签中心需分属不同行带（y 差 > 行高）或不同列带
    centers = sorted((c.label_bbox.center.x, c.label_bbox.center.y) for c in candidates)
    y_spread = max(c[1] for c in centers) - min(c[1] for c in centers)
    x_spread = max(c[0] for c in centers) - min(c[0] for c in centers)
    typical = max(candidates[0].label_bbox.height, 6.0)
    if y_spread < 2 * typical and x_spread < 6 * typical:
        return []  # 聚在一起 → 是图例不是 panel 标签
    return candidates


def split_panels_by_whitespace(
    image: np.ndarray, region: BBox, *, min_gap: int = 12,
    graphic_regions: list[BBox] | None = None,
) -> list[BBox]:
    """按整行/整列空白带切割区域（matplotlib 子图间隙）。

    返回子区域 bbox（页面坐标）；无有效切割时返回整体。
    """
    import cv2

    x1, y1 = int(max(0, region.x1)), int(max(0, region.y1))
    x2, y2 = int(min(image.shape[1], region.x2)), int(min(image.shape[0], region.y2))
    if x2 - x1 < 40 or y2 - y1 < 40:
        return [region]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    mask = (gray < 235)[y1:y2, x1:x2]

    def valleys(profile: np.ndarray, length: int) -> list[tuple[int, int]]:
        gaps: list[tuple[int, int]] = []
        start = None
        for i, value in enumerate(profile):
            if value == 0:
                if start is None:
                    start = i
            else:
                if start is not None and i - start >= min_gap:
                    gaps.append((start, i))
                start = None
        if start is not None and length - start >= min_gap:
            gaps.append((start, length))
        return gaps

    row_empty = mask.sum(axis=1)
    col_empty = mask.sum(axis=0)
    # 行谷（水平分割线）：只取中部 20%-80% 的谷，避开边缘留白
    h = y2 - y1
    h_gaps = [(a, b) for a, b in valleys(row_empty, h)
              if 0.15 * h < (a + b) / 2 < 0.85 * h
              and _graphics_on_both_sides(graphic_regions, region, y1 + (a + b) / 2, "y")]
    if not h_gaps:
        return [region]
    split_ys = [(y1 + a + y1 + b) // 2 for a, b in h_gaps[:1]]  # 最多切一刀（2 行）
    bands = []
    top = y1
    for sy in split_ys:
        bands.append((top, sy))
        top = sy
    bands.append((top, y2))

    regions: list[BBox] = []
    for by1, by2 in bands:
        band_mask = mask[by1 - y1:by2 - y1]
        w = x2 - x1
        v_gaps = [(a, b) for a, b in valleys(band_mask.sum(axis=0), w)
                  if 0.15 * w < (a + b) / 2 < 0.85 * w
                  and _graphics_on_both_sides(graphic_regions, BBox(x1, by1, x2, by2),
                                             x1 + (a + b) / 2, "x")]
        split_xs = [(x1 + a + x1 + b) // 2 for a, b in v_gaps[:1]]
        left = x1
        for sx in split_xs:
            regions.append(BBox(left, by1, sx, by2))
            left = sx
        regions.append(BBox(left, by1, x2, by2))
    return regions


def _graphics_on_both_sides(graphics, region, cut, axis):
    """Native PDF graphics can disprove a whitespace-only panel proposal.

    Axis labels and captions are text, so they cannot supply plot evidence.
    Embedded images count as graphics; unavailable native evidence leaves the
    raster path unchanged. Zero-width/height drawing bounds include axis lines.
    """
    if graphics is None:
        return True
    if axis == "y":
        sides = (BBox(region.x1, region.y1, region.x2, cut),
                 BBox(region.x1, cut, region.x2, region.y2))
    else:
        sides = (BBox(region.x1, region.y1, cut, region.y2),
                 BBox(cut, region.y1, region.x2, region.y2))
    return all(any(g.x2 >= side.x1 and g.x1 <= side.x2
                   and g.y2 >= side.y1 and g.y1 <= side.y2
                   for g in graphics) for side in sides)


class MultipanelParser:
    """编排：标签检测 → 空白切割 → 每 panel 调用传入的解析回调。"""

    def __init__(self, panel_parse: Callable[[BBox, str], object]) -> None:
        self._panel_parse = panel_parse

    def parse(self, image: np.ndarray, items: list[OCRItem], region: BBox):
        labels = detect_panel_labels(items)
        sub_regions = split_panels_by_whitespace(image, region)
        if len(sub_regions) <= 1:
            return None  # 不是多子图
        panels = []
        for index, sub in enumerate(sub_regions):
            label = labels[index].panel_id if index < len(labels) else chr(ord("a") + index)
            result = self._panel_parse(sub, label)
            if result is not None:
                panels.append({"panel_id": label, "bbox": [sub.x1, sub.y1, sub.x2, sub.y2], "result": result})
        return panels


def split_panels_by_all_valleys(image: np.ndarray, region: BBox, *, min_gap: int = 14,
                                max_regions: int = 6,
                                graphic_regions: list[BBox] | None = None) -> list[BBox]:
    """激进模式：切中部全部整行空白谷（支持 3+ 纵向堆叠子图），行内再切列谷。

    仅在"整行空白"处切（谷贯穿整个区域），避免图内留白误切。
    """
    import cv2

    x1, y1 = int(max(0, region.x1)), int(max(0, region.y1))
    x2, y2 = int(min(image.shape[1], region.x2)), int(min(image.shape[0], region.y2))
    if x2 - x1 < 60 or y2 - y1 < 60:
        return [region]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    mask = (gray < 235)[y1:y2, x1:x2]

    def valleys(profile, length, lo, hi):
        gaps, start = [], None
        for i, value in enumerate(profile):
            if value == 0:
                if start is None:
                    start = i
            else:
                if start is not None and i - start >= min_gap:
                    center = (start + i) // 2
                    if lo < center < hi:
                        gaps.append(center)
                start = None
        if start is not None and length - start >= min_gap:
            center = (start + length) // 2
            if lo < center < hi:
                gaps.append(center)
        return gaps

    h, w = y2 - y1, x2 - x1
    row_ys = valleys(mask.sum(axis=1), h, int(0.12 * h), int(0.88 * h))
    row_ys = [gy for gy in row_ys
              if _graphics_on_both_sides(graphic_regions, region, y1 + gy, "y")]
    bands = []
    top = 0
    for gy in row_ys:
        bands.append((top, gy))
        top = gy
    bands.append((top, h))
    regions = []
    for by1, by2 in bands:
        col_xs = valleys(mask[by1:by2].sum(axis=0), w, int(0.15 * w), int(0.85 * w))
        col_xs = [gx for gx in col_xs
                  if _graphics_on_both_sides(graphic_regions,
                      BBox(x1, y1 + by1, x2, y1 + by2), x1 + gx, "x")]
        left = 0
        for gx in col_xs:
            regions.append(BBox(x1 + left, y1 + by1, x1 + gx, y1 + by2))
            left = gx
        regions.append(BBox(x1 + left, y1 + by1, x1 + w, y1 + by2))
    if len(regions) > max_regions:
        # 按面积保留最大几块
        regions = sorted(regions, key=lambda r: r.width * r.height, reverse=True)[:max_regions]
        regions = sorted(regions, key=lambda r: (r.y1, r.x1))
    return regions if len(regions) >= 2 else [region]
