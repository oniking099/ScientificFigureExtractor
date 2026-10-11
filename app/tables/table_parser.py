"""TableParser（第四十七节接口）：TableParser.parse(...) → RawTableResult。

输入优先级（第二十九节）：PDF 矢量线 + 原生文本 > OCR 空间推断。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from ..core.logger import get_logger
from ..detection.caption_detector import TextItem
from ..models.schemas import BBox
from .cell_detector import mark_headers, place_items
from .table_structure import TableData, grid_from_alignment, grid_from_lines

logger = get_logger("tables.parser")


@dataclass
class RawTableResult:
    tables: list[TableData] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"tables": [t.to_dict() for t in self.tables], "notes": self.notes}


class TableParser:
    def __init__(self, ocr_engine=None) -> None:
        from .table_ocr import TableOCR

        self._table_ocr = TableOCR(ocr_engine)

    def parse(
        self,
        table_bbox: BBox,
        graphics: list[BBox],
        text_items: list[TextItem],
        image: Optional[np.ndarray] = None,
        *,
        page: int = 1,
        table_id: str = "tab1",
        caption: str = "",
        ocr_engine=None,
    ) -> RawTableResult:
        """graphics/table_bbox 为页面像素坐标。"""
        result = RawTableResult()

        # 区域内证据
        inside = lambda b: (table_bbox.x1 - 3 <= b.center.x <= table_bbox.x2 + 3
                            and table_bbox.y1 - 3 <= b.center.y <= table_bbox.y2 + 3)
        h_lines, v_lines = [], []
        for g in graphics:
            if not inside(g):
                continue
            if g.width >= 0.6 * table_bbox.width and g.height <= max(4.0, 0.12 * g.width):
                h_lines.append(g.center.y)
            elif g.height >= 0.25 * table_bbox.height and g.width <= max(4.0, 0.12 * g.height):
                v_lines.append(g.center.x)

        items = [t for t in text_items if inside(t.bbox)]

        # 文本来源：原生文本优先，无则整图 OCR
        ocr_items = []
        if not items and image is not None:
            engine = ocr_engine or self._table_ocr
            raw = engine.ocr_region(image) if hasattr(engine, "ocr_region") else []
            ocr_items = [
                TextItem(text=i.text, bbox=i.bbox, confidence=i.confidence, source="ocr")
                for i in raw
            ]
            items = ocr_items
            result.notes.append("无边框/扫描表：OCR 文本")

        if not items:
            result.notes.append("表格区域无文本证据")
            return result

        if len(h_lines) >= 3 and len(v_lines) >= 2:
            row_edges, col_edges = grid_from_lines(h_lines, v_lines, table_bbox)
            source = "grid"
        else:
            row_edges, col_starts = grid_from_alignment([i.bbox for i in items])
            # 锚点模式：补右缘使 col_edges 可当区间边界
            col_edges = col_starts + ([table_bbox.x2] if col_starts else [])
            source = "borderless"

        if len(row_edges) < 3 or len(col_edges) < 2:
            result.notes.append(f"网格推断失败 rows_edges={len(row_edges)} col_edges={len(col_edges)}")
            return result

        cells = place_items(row_edges, col_edges, items)
        n_rows = len(row_edges) - 1
        n_cols = len(col_edges) - 1
        header_rows = mark_headers(cells, n_rows)

        table = TableData(
            table_id=table_id, caption=caption, cells=cells,
            n_rows=n_rows, n_cols=n_cols, header_rows=header_rows,
            source=source, confidence=0.9 if source == "grid" else 0.6,
            page=page,
        )
        # 行数按实际内容行收缩（网格边缘行可能空）
        used_rows = {c.row for c in cells}
        if used_rows:
            table.n_rows = max(used_rows) + 1
        result.tables.append(table)
        result.notes.append(f"{source} 网格：{table.n_rows} 行 × {n_cols} 列，表头 {header_rows} 行")
        return result
