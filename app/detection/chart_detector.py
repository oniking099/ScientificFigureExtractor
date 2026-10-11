"""Figure 区域检测：矢量图/内嵌图证据 + caption 配对 + 文本稀疏区推断。"""

from __future__ import annotations

from ..models.schemas import BBox, Region, RegionKind
from .caption_detector import TextItem


def cluster_boxes(boxes: list[BBox], gap: float) -> list[BBox]:
    """把互相距离 < gap 的 bbox 聚成簇，返回各簇并集。"""
    if not boxes:
        return []
    remaining = list(boxes)
    clusters: list[list[BBox]] = [[remaining.pop(0)]]
    while remaining:
        placed = False
        for cluster in clusters:
            union = _union(cluster)
            for box in list(remaining):
                if _gap(union, box) <= gap:
                    cluster.append(box)
                    remaining.remove(box)
                    placed = True
        if not placed:
            clusters.append([remaining.pop(0)])
    return [_union(c) for c in clusters]


def _union(boxes: list[BBox]) -> BBox:
    return BBox(
        min(b.x1 for b in boxes), min(b.y1 for b in boxes),
        max(b.x2 for b in boxes), max(b.y2 for b in boxes),
    )


def _gap(a: BBox, b: BBox) -> float:
    dx = max(a.x1 - b.x2, b.x1 - a.x2, 0)
    dy = max(a.y1 - b.y2, b.y1 - a.y2, 0)
    return max(dx, dy)


class ChartDetector:
    def detect(
        self,
        items: list[TextItem],
        captions_fig: list[Region],
        page_width: int,
        page_height: int,
        graphics: list[BBox] | None = None,
        images: list[BBox] | None = None,
    ) -> list[Region]:
        graphics = graphics or []
        images = images or []
        figures: list[Region] = []

        # 证据 1：caption 上方/下方的图形簇（科研图绝大多数图题在下）
        for caption in captions_fig:
            region = self._figure_for_caption(
                caption, items, graphics, images, page_width, page_height
            )
            if region:
                figures.append(region)
        return figures

    def _figure_for_caption(
        self, caption: Region, items, graphics, images, page_width, page_height
    ) -> Region | None:
        evidence: list[str] = []
        # 候选图形：优先 caption 上方（图题在下是惯例），其次下方
        above_boxes = [
            b for b in graphics + images
            if b.y2 <= caption.bbox.y1 + 0.3 * caption.bbox.height
            and caption.bbox.y1 - b.y1 < page_height * 0.85
        ]
        below_boxes = [
            b for b in graphics + images
            if b.y1 >= caption.bbox.y2 - 0.3 * caption.bbox.height
        ]
        pool = above_boxes if above_boxes else below_boxes
        direction = "caption上方" if above_boxes else "caption下方"
        if pool:
            # 聚类：取与 caption 水平有重叠、距离最近的簇
            clusters = cluster_boxes(pool, gap=page_height * 0.04)
            clusters = [c for c in clusters if self._x_overlap(c, caption.bbox) > 0.05]
            if clusters:
                clusters.sort(key=lambda c: self._vertical_distance(c, caption.bbox))
                union = clusters[0]
                evidence.append(f"{direction}的矢量/栅格图形簇（{len(pool)} 个元素）")
                confidence = 0.9
            else:
                union = None
        else:
            union = None

        if union is None:
            # 证据 2（扫描页兜底）：caption 上方的大段无正文区
            union = self._text_sparse_region_above(caption, items, page_width, page_height)
            if union is None:
                return None
            evidence.append("caption上方文本稀疏区推断")
            confidence = 0.55
        else:
            confidence = 0.9 if caption.confidence >= 0.9 else 0.75

        return Region(
            kind=RegionKind.FIGURE, bbox=union, page=caption.page,
            confidence=confidence, evidence=tuple(evidence),
            region_id=f"fig_{caption.linked_to}", linked_to=caption.region_id,
        )

    @staticmethod
    def _x_overlap(a: BBox, b: BBox) -> float:
        overlap = min(a.x2, b.x2) - max(a.x1, b.x1)
        return max(0.0, overlap) / max(1.0, min(a.width, b.width))

    @staticmethod
    def _vertical_distance(a: BBox, b: BBox) -> float:
        return max(a.y1 - b.y2, b.y1 - a.y2, 0.0)

    def _text_sparse_region_above(self, caption, items, page_width, page_height) -> BBox | None:
        """caption 上方直到最近正文行为止的区间；太矮则视为无图。"""
        top = 0.0
        for item in items:
            if item.bbox.y2 <= caption.bbox.y1 and item.bbox.height > 0.3 * caption.bbox.height:
                # 正文行通常宽 > 40% 页宽
                if item.bbox.width > 0.4 * page_width:
                    top = max(top, item.bbox.y2)
        region = BBox(0.05 * page_width, top, 0.95 * page_width, caption.bbox.y1)
        if region.height < 0.12 * page_height:
            return None
        return region
