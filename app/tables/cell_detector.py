"""Cell 检测（第二十八节）：文本落格、跨格合并、表头推断。"""

from __future__ import annotations

from typing import Optional

from ..models.schemas import BBox
from .table_structure import TableCell, cell_bbox


def center_of(bbox: BBox):
    return bbox.center


def place_items(
    row_edges: list[float],
    col_edges: list[float],
    items: list,           # TextItem 或 OCRItem（有 .bbox/.text/.confidence）
    *,
    allow_merged: bool = True,
) -> list[TableCell]:
    """把文本项放入网格；跨多格的文本 → 合并单元格（rowspan/colspan）。

    col_edges 为列左缘锚点（无边框模式）时自动补一条右缘。
    """
    cells: dict[tuple[int, int], dict] = {}
    col_starts = list(col_edges)
    if col_starts and row_edges:
        pass  # col_edges 语义由调用方决定：网格模式含首尾缘；锚点模式补尾缘在 parse 处理
    for item in items:
        cx, cy = item.bbox.center.x, item.bbox.center.y
        row = _find_band(row_edges, cy)
        col = _find_band(col_starts, cx)
        if row is None or col is None:
            continue
        # 合并跨度：文本 bbox 跨越的列/行数
        span_cols = _span(col_starts, item.bbox.x1, item.bbox.x2)
        span_rows = _span(row_edges, item.bbox.y1, item.bbox.y2)
        key = (row, col)
        existing = cells.get(key)
        text = (item.text or "").strip()
        if existing:
            existing["text"] = (existing["text"] + " " + text).strip()
            existing["confidence"] = min(existing["confidence"], item.confidence)
            existing["rowspan"] = max(existing["rowspan"], span_rows)
            existing["colspan"] = max(existing["colspan"], span_cols)
        else:
            cells[key] = {
                "row": row, "col": col,
                "rowspan": max(1, span_rows), "colspan": max(1, span_cols),
                "text": text, "confidence": getattr(item, "confidence", 1.0),
                "bbox": item.bbox,
            }

    result: list[TableCell] = []
    for (row, col), data in cells.items():
        grid_box = cell_bbox(row_edges, col_edges, row, col)
        result.append(TableCell(
            row=row, col=col, rowspan=data["rowspan"], colspan=data["colspan"],
            bbox=grid_box or data["bbox"], text=data["text"],
            confidence=data["confidence"],
        ))
    return result


def _find_band(edges: list[float], value: float) -> Optional[int]:
    """value 落在哪一段（edges[i]..edges[i+1]）。"""
    for i in range(len(edges) - 1):
        if edges[i] <= value < edges[i + 1]:
            return i
    if edges and abs(value - edges[-1]) <= 3:
        return len(edges) - 2
    return None


def _span(edges: list[float], start: float, end: float) -> int:
    count = 0
    for i in range(len(edges) - 1):
        if edges[i] < end and edges[i + 1] > start:
            count += 1
    return max(1, count)


def mark_headers(cells: list[TableCell], n_rows: int) -> int:
    """表头行推断：顶部连续的"非数值主导"行；支持多级表头（第二十八节）。

    返回表头行数，并把对应 cell 标记 is_header。
    """
    def row_numeric_ratio(row: int) -> float:
        row_cells = [c for c in cells if c.row == row and c.text]
        if not row_cells:
            return 0.0
        numeric = sum(
            1 for c in row_cells
            if _is_numeric(c.text)
        )
        return numeric / len(row_cells)

    header_rows = 1  # 首行默认表头
    for row in range(1, min(n_rows, 4)):
        if row_numeric_ratio(row) <= 0.5:  # 连续的非数值行 → 多级表头延续
            header_rows = row + 1
        else:
            break
    for cell in cells:
        cell.is_header = cell.row < header_rows
    return header_rows


def _is_numeric(text: str) -> bool:
    from ..axes.tick_ocr import normalize_minus

    cleaned = normalize_minus(text.strip().replace("±", "").replace("%", ""))
    try:
        float(cleaned)
        return True
    except ValueError:
        return False
