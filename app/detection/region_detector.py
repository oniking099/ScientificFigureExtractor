"""区域编排：页眉/页脚/正文切分 → caption/figure/table 检测 → 冲突消解。"""

from __future__ import annotations

from ..models.schemas import BBox, Region, RegionKind
from .caption_detector import TextItem, detect_captions
from .chart_detector import ChartDetector
from .table_detector import TableDetector

HEADER_RATIO = 0.06   # 页面顶部 6% 内的横排文字 → 页眉
FOOTER_RATIO = 0.06   # 底部 6% → 页脚


class RegionDetector:
    def __init__(self) -> None:
        self._chart = ChartDetector()
        self._table = TableDetector()

    def detect(
        self,
        items: list[TextItem],
        page_number: int,
        page_width: int,
        page_height: int,
        graphics: list[BBox] | None = None,
        images: list[BBox] | None = None,
    ) -> list[Region]:
        regions: list[Region] = []

        # 1. 页眉/页脚（第十节：不得误当图表数据）
        body_items, header_items, footer_items = self._split_header_footer(
            items, page_width, page_height
        )
        for group, kind in ((header_items, RegionKind.HEADER), (footer_items, RegionKind.FOOTER)):
            if group:
                regions.append(self._merge_group(group, kind, page_number, page_width))

        # 2. caption 锚点
        captions = detect_captions(body_items, page_number)
        fig_caps = [c for c in captions if c.linked_to.startswith("figure")]
        tab_caps = [c for c in captions if c.linked_to.startswith("table")]

        # 3. figure / table
        figures = self._chart.detect(
            body_items, fig_caps, page_width, page_height, graphics, images
        )
        tables = self._table.detect(body_items, tab_caps, graphics, page_width, page_height)

        # 4. 冲突消解：figure 与 table 重叠 → 谁证据强归谁；caption 不并入 figure
        tables, figures = self._resolve_overlap(tables, figures)

        regions.extend(captions)
        regions.extend(figures)
        regions.extend(tables)

        # 5. 剩余文字 → 正文
        consumed = self._covered_bbox(regions)
        remaining = [
            item for item in body_items
            if not self._covered(item.bbox, consumed, threshold=0.6)
        ]
        if remaining:
            # 按块聚合成正文区域（每连续段落一块）
            regions.extend(self._body_regions(remaining, page_number))

        return regions

    # ------------------------------------------------------------------ 分区

    @staticmethod
    def _split_header_footer(items, page_width, page_height):
        """页眉/页脚按位置判定（顶部/底部 6% 内的文字），不限宽度——
        页码往往很窄，期刊名也可能短。"""
        header, footer, body = [], [], []
        for item in items:
            if item.bbox.y2 < HEADER_RATIO * page_height:
                header.append(item)
            elif item.bbox.y1 > (1 - FOOTER_RATIO) * page_height:
                footer.append(item)
            else:
                body.append(item)
        return body, header, footer

    def _merge_group(self, items: list[TextItem], kind: RegionKind, page_number: int, page_width: int) -> Region:
        bbox = BBox(
            min(i.bbox.x1 for i in items), min(i.bbox.y1 for i in items),
            max(i.bbox.x2 for i in items), max(i.bbox.y2 for i in items),
        )
        name = {"header": "页眉", "footer": "页脚"}.get(kind.value, kind.value)
        return Region(
            kind=kind, bbox=bbox, page=page_number, confidence=0.85,
            evidence=(f"{name}位置（页面边沿 {HEADER_RATIO:.0%} 内横排文字）",),
            region_id=f"{kind.value}_p{page_number}",
        )

    # ------------------------------------------------------------------ 冲突

    @staticmethod
    def _resolve_overlap(tables, figures):
        kept_tables, kept_figures = [], []
        for table in tables:
            conflict = None
            for figure in figures:
                if figure.bbox.iou(table.bbox) > 0.15:
                    conflict = figure
                    break
            if conflict is None:
                kept_tables.append(table)
            elif table.confidence >= conflict.confidence:
                kept_tables.append(table)
            else:
                kept_figures.append(conflict)
        for figure in figures:
            if figure not in kept_figures and not any(
                figure.bbox.iou(t.bbox) > 0.15 for t in kept_tables
            ):
                kept_figures.append(figure)
        return kept_tables, kept_figures

    @staticmethod
    def _covered_bbox(regions) -> list[BBox]:
        return [r.bbox for r in regions]

    @staticmethod
    def _covered(bbox: BBox, boxes: list[BBox], threshold: float) -> bool:
        return any(bbox.iou(b) > threshold or bbox.iou(b) > 0 and b.contains(bbox.center) for b in boxes)

    @staticmethod
    def _body_regions(items: list[TextItem], page_number: int) -> list[Region]:
        """按 y 距离把剩余文字合成正文段区域。"""
        items = sorted(items, key=lambda i: i.bbox.y1)
        groups: list[list[TextItem]] = []
        for item in items:
            if groups:
                prev = groups[-1][-1]
                gap = item.bbox.y1 - prev.bbox.y2
                if gap <= 1.5 * max(prev.bbox.height, 6):
                    groups[-1].append(item)
                    continue
            groups.append([item])
        regions = []
        for gi, group in enumerate(groups, 1):
            bbox = BBox(
                min(i.bbox.x1 for i in group), min(i.bbox.y1 for i in group),
                max(i.bbox.x2 for i in group), max(i.bbox.y2 for i in group),
            )
            regions.append(
                Region(
                    kind=RegionKind.BODY_TEXT, bbox=bbox, page=page_number,
                    confidence=0.9, evidence=(f"连续文本 {len(group)} 项",),
                    region_id=f"body_p{page_number}_{gi}",
                )
            )
        return regions
