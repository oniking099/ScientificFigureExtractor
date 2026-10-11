"""Table 区域检测：矢量网格证据 + caption 配对 + 文字对齐推断（无边框表）。"""

from __future__ import annotations

import numpy as np

from ..models.schemas import BBox, Region, RegionKind
from .caption_detector import TextItem
from .chart_detector import cluster_boxes


class TableDetector:
    def __init__(self, min_grid_lines: int = 3) -> None:
        self._min_grid_lines = min_grid_lines

    def detect(
        self,
        items: list[TextItem],
        captions_table: list[Region],
        graphics: list[BBox] | None,
        page_width: int,
        page_height: int,
    ) -> list[Region]:
        graphics = graphics or []
        tables: list[Region] = []
        used_grid_boxes: set[int] = set()

        for caption in captions_table:
            grid = self._grid_below_caption(caption, graphics, page_height)
            if grid is not None:
                bbox, n_lines, indices = grid
                used_grid_boxes.update(indices)
                tables.append(
                    Region(
                        kind=RegionKind.TABLE, bbox=bbox, page=caption.page,
                        confidence=0.9, evidence=(f"caption下方矢量网格（{n_lines} 条线）",),
                        region_id=f"tab_{caption.linked_to}", linked_to=caption.region_id,
                    )
                )
                continue
            # 无边框表：caption 下方多列对齐文本推断
            region = self._aligned_text_below_caption(caption, items, page_width, page_height)
            if region:
                tables.append(region)
        return tables

    # ------------------------------------------------------------------ 矢量网格

    def _grid_below_caption(self, caption: Region, graphics, page_height):
        """caption 下方由横线主导的矢量线簇 → 网格 bbox。"""
        below = [
            (i, b) for i, b in enumerate(graphics)
            if b.y1 >= caption.bbox.y2 - 0.3 * caption.bbox.height
            and b.y1 < page_height * 0.98
        ]
        horizontals = [(i, b) for i, b in below if b.height <= max(3.0, 0.15 * b.width) and b.width > 0.15 * caption.bbox.width]
        if len(horizontals) < self._min_grid_lines:
            return None
        ys = sorted(float(b.center.y) for _i, b in horizontals)
        # 均匀分布的 3+ 条横线 → 表格
        if not self._roughly_even(ys):
            return None
        boxes = [b for _i, b in horizontals]
        union = BBox(
            min(b.x1 for b in boxes), min(b.y1 for b in boxes),
            max(b.x2 for b in boxes), max(b.y2 for b in boxes),
        )
        return union, len(horizontals), [i for i, _b in horizontals]

    @staticmethod
    def _roughly_even(values: list[float], tol: float = 0.45) -> bool:
        if len(values) < 3:
            return False
        gaps = np.diff(values)
        median = float(np.median(gaps))
        return median > 0 and bool(np.all(np.abs(gaps - median) <= tol * median + 1e-6))

    # ------------------------------------------------------------------ 无边框表

    def _aligned_text_below_caption(
        self, caption: Region, items: list[TextItem], page_width: int, page_height: int
    ) -> Region | None:
        """caption 正下方紧邻的、呈多列对齐的文本块群 → 无边框表候选。"""
        rows: list[TextItem] = []
        y_cursor = caption.bbox.y2
        for item in sorted(items, key=lambda i: i.bbox.y1):
            if item is None:
                continue
            gap = item.bbox.y1 - y_cursor
            if gap > 2.5 * max(caption.bbox.height, 8):  # 距 caption 太远/中间有空隙 → 表结束
                if rows:
                    break
                continue
            # 尚未开始收集时，跳过位于 caption 附近/上方的项（如 caption 本身）；
            # 开始收集后同一行内（y1 早于游标）的其他列不应被跳过
            if not rows and item.bbox.y1 < y_cursor - 0.5 * caption.bbox.height:
                continue
            if item.bbox.width > 0.85 * page_width and item.bbox.height < 2 * caption.bbox.height:
                continue  # 长正文行
            rows.append(item)
            y_cursor = max(y_cursor, item.bbox.y2)
        if len(rows) < 3:
            return None
        # 至少出现 2 个 x 锚点列 → 表格而非段落
        xs = sorted(float(r.bbox.x1) for r in rows)
        column_starts = [x for i, x in enumerate(xs[1:], 1) if x - xs[i - 1] > 0.05 * page_width]
        if not column_starts:
            return None
        union = BBox(
            min(r.bbox.x1 for r in rows), min(r.bbox.y1 for r in rows),
            max(r.bbox.x2 for r in rows), max(r.bbox.y2 for r in rows),
        )
        return Region(
            kind=RegionKind.TABLE, bbox=union, page=caption.page,
            confidence=0.55,
            evidence=(f"caption下方对齐文本推断（{len(rows)} 项，{len(column_starts) + 1} 列锚点）",),
            region_id=f"tab_{caption.linked_to}", linked_to=caption.region_id,
        )
