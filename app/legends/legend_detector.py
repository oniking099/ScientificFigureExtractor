"""Legend 检测与解析（第二十七节）：图例 marker 绝不作为数据点。

LegendDetector：在 plot_bbox 外、figure 区域内寻找成排短文本 + 色块的图例区。
LegendParser：文本 ↔ 左侧色块配对 → SeriesStyle。
"""

from __future__ import annotations

import cv2
import numpy as np

from ..models.schemas import BBox, Point, SeriesStyle
from ..ocr.ocr_result import OCRItem
from ..axes.axis_detector import AxisDetectionResult


class LegendDetector:
    def detect(
        self, items: list[OCRItem], figure_bbox: BBox, axis: AxisDetectionResult,
        exclude_items: list[OCRItem] | None = None,
    ) -> BBox | None:
        """图例区域：成排对齐的短非数字文本（plot 内外皆可——matplotlib 默认画在 plot 内）。

        排除坐标轴刻度；色块验证由 LegendParser 完成（文本左侧无彩色块的排除）。
        """
        if axis.plot_bbox is None:
            return None
        excluded = {id(i) for i in (exclude_items or [])} | {
            id(i) for i in list(axis.x_tick_items) + list(axis.y_tick_items)
        }
        # 候选：短的非纯数字文本（图例名 vs 刻度数字）
        short_texts = [
            i for i in items
            if id(i) not in excluded
            and figure_bbox.contains(i.bbox.center)
            and i.bbox.width < 0.4 * figure_bbox.width
            and not _is_numeric_text(i.text)
        ]
        if len(short_texts) < 2:
            return None
        # 图例两种排布：竖排（左对齐堆叠，x1 一致）/ 横排（y 中心一致）
        by_x = _cluster([i.bbox.x1 for i in short_texts], tol=12.0)
        groups = [g for g in by_x if len(g) >= 2]
        if not groups:
            by_y = _cluster([i.bbox.center.y for i in short_texts],
                            tol=max(12.0, 0.02 * figure_bbox.height))
            groups = [g for g in by_y if len(g) >= 2]
        if not groups:
            return None
        boxes = [i.bbox for i in short_texts if i.bbox.x1 in groups[0] or i.bbox.center.y in groups[0]]
        return _union(boxes) if boxes else None


def _is_numeric_text(text: str) -> bool:
    cleaned = (text or "").strip().replace(".", "").replace("-", "").replace("−", "").replace(",", "")
    return cleaned.isdigit()


def _inside_ratio(box: BBox, plot: BBox) -> float:
    ix1 = max(box.x1, plot.x1)
    iy1 = max(box.y1, plot.y1)
    ix2 = min(box.x2, plot.x2)
    iy2 = min(box.y2, plot.y2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    return inter / max(box.width * box.height, 1e-9)


def _cluster(values: list[float], tol: float) -> list[list[float]]:
    values = sorted(values)
    groups: list[list[float]] = [[values[0]]]
    for value in values[1:]:
        if value - groups[-1][-1] <= tol:
            groups[-1].append(value)
        else:
            groups.append([value])
    return groups


def _union(boxes: list[BBox]) -> BBox:
    return BBox(
        min(b.x1 for b in boxes), min(b.y1 for b in boxes),
        max(b.x2 for b in boxes), max(b.y2 for b in boxes),
    )


class LegendParser:
    def parse(
        self, image: np.ndarray, legend_bbox: BBox, items: list[OCRItem]
    ) -> list[SeriesStyle]:
        """图例文本 + 左侧色块/marker → SeriesStyle（名称/颜色/形状）。

        【E3a】黑白文献图例（Alonso 型：同黑不同形状 ●▲■ 区分系列）——
        近黑墨色是有效线索（不再当背景排除），并采样左侧 marker 形状供
        tracker 形状匹配；中灰/浅灰仍排除。
        """
        styles: list[SeriesStyle] = []
        legend_items = [i for i in items if _inside_ratio(i.bbox, legend_bbox) > 0.5]
        legend_items.sort(key=lambda i: (i.bbox.y1, i.bbox.x1))
        for item in legend_items:
            name = item.text.strip()
            # 【P1-5】样式名门：纯数值词（刻度数字行——E3b 框到轴刻度带时
            # 系列曾全变 '2'）、纯符号（'*'/'–'）、单位词（'(μmol'）不做
            # 系列样式名；单字母系列名（'A'/'B' 基因型图例）合法保留
            if not (1 <= len(name) <= 20) \
                    or _is_numeric_text(name) \
                    or set(name) <= set("*.nsNS–—- ") \
                    or any(ch in name for ch in "()μµ/"):
                continue
            color = self._sample_color_left(image, item.bbox, legend_bbox)
            if color is None:
                continue
            shape = self._shape_left(image, item.bbox)
            styles.append(SeriesStyle(
                name=name, color_bgr=color,
                marker_shape=shape, source="legend",
            ))
        return styles

    @staticmethod
    def _shape_left(image: np.ndarray, text_bbox: BBox) -> str:
        """文本左侧 marker 的形状分类（黑白图例的系列区分靠形状）。"""
        h, w = image.shape[:2]
        text_h = max(8.0, text_bbox.height)
        x1 = int(max(0, text_bbox.x1 - 2.5 * text_h))
        x2 = int(max(0, text_bbox.x1 - 2))
        y1 = int(max(0, text_bbox.y1 + 0.2 * text_bbox.height))
        y2 = int(min(h, text_bbox.y2 - 0.2 * text_bbox.height))
        if x2 - x1 < 6 or y2 - y1 < 6:
            return ""
        patch = image[y1:y2, x1:x2]
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY) if patch.ndim == 3 else patch
        mask = (gray < 200).astype(np.uint8)
        n_labels, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        if n_labels <= 1:
            return ""
        best = max(range(1, n_labels), key=lambda i: stats[i][4])
        x, y, bw, bh, area = stats[best]
        if area < 20 or bw < 4 or bh < 4:
            return ""    # 太小分类不可靠——不填形状（tracker 退回纯颜色匹配）
        from ..markers.marker_detector import classify_shape
        return classify_shape((labels == best).astype(np.uint8), bw, bh)[0]

    @staticmethod
    def _sample_color_left(image: np.ndarray, text_bbox: BBox, legend_bbox: BBox) -> tuple | None:
        """采样文本左侧图例色块（固定窗口：左侧 2.5 倍字高，避免依赖 legend bbox 覆盖色块）。"""
        h, w = image.shape[:2]
        text_h = max(8.0, text_bbox.height)
        x1 = int(max(0, text_bbox.x1 - 2.5 * text_h))
        x2 = int(max(0, text_bbox.x1 - 2))
        y1 = int(max(0, text_bbox.y1 + 0.2 * text_bbox.height))
        y2 = int(min(h, text_bbox.y2 - 0.2 * text_bbox.height))
        if x2 - x1 < 3 or y2 - y1 < 3:
            return None
        patch = image[y1:y2, x1:x2]
        if patch.ndim != 3 or patch.shape[0] < 3 or patch.shape[1] < 3:
            return None
        flat = patch.reshape(-1, 3)
        msk = (flat < 225).any(axis=1)
        pixels = flat[msk]
        if len(pixels) < 6:
            return None
        color = tuple(int(v) for v in np.median(pixels, axis=0))
        if max(color) - min(color) < 25:
            # 无彩色：近黑是黑白图例的有效墨色（marker 本体）；中灰/浅灰是背景
            return color if max(color) < 90 else None
        return color
