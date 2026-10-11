"""表格结构（第二十八节）：Table → Row → Column → Cell。

两种建格路径：
- 有边框：矢量横竖线（原生 PDF graphics）交点 → 网格
- 无边框：OCR/文本 x/y 投影聚类推断
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from ..models.schemas import BBox


@dataclass
class TableCell:
    row: int                # 0-based
    col: int                # 0-based
    rowspan: int = 1
    colspan: int = 1
    bbox: Optional[BBox] = None
    text: str = ""
    confidence: float = 1.0
    is_header: bool = False
    page: int = 1           # 跨页合并后保留来源页（第三十节）
    source_page: int = 1
    row_bbox: Optional[BBox] = None  # 该行原始 bbox（回溯用）

    def to_dict(self) -> dict:
        return {
            "row": self.row, "col": self.col, "rowspan": self.rowspan, "colspan": self.colspan,
            "bbox": None if self.bbox is None else [self.bbox.x1, self.bbox.y1, self.bbox.x2, self.bbox.y2],
            "text": self.text, "confidence": round(self.confidence, 3), "is_header": self.is_header,
        }


@dataclass
class TableData:
    table_id: str
    caption: str = ""
    cells: list[TableCell] = field(default_factory=list)
    n_rows: int = 0
    n_cols: int = 0
    header_rows: int = 1          # 多级表头行数（第二十八节）
    source: str = "grid"          # grid | borderless
    confidence: float = 0.9
    page: int = 1
    notes: list[str] = field(default_factory=list)

    @property
    def grid(self) -> dict[tuple[int, int], TableCell]:
        return {(c.row, c.col): c for c in self.cells}

    def row_texts(self, row: int) -> list[str]:
        cells = sorted([c for c in self.cells if c.row == row], key=lambda c: c.col)
        return [c.text for c in cells]

    def to_dict(self) -> dict:
        return {
            "table_id": self.table_id, "caption": self.caption,
            "n_rows": self.n_rows, "n_cols": self.n_cols, "header_rows": self.header_rows,
            "source": self.source, "confidence": round(self.confidence, 3), "page": self.page,
            "cells": [c.to_dict() for c in self.cells], "notes": self.notes,
        }


def cluster_1d(values: list[float], tol: float) -> list[float]:
    """1D 聚类中心（用于线位置/投影切分）。"""
    if not values:
        return []
    ordered = sorted(values)
    groups = [[ordered[0]]]
    for value in ordered[1:]:
        if value - groups[-1][-1] <= tol:
            groups[-1].append(value)
        else:
            groups.append([value])
    return [float(np.mean(g)) for g in groups]


def grid_from_lines(
    horizontal_ys: list[float], vertical_xs: list[float],
    table_bbox: BBox, *, line_tol: float = 3.0,
) -> tuple[list[float], list[float]]:
    """横竖线位置聚类成行列边界。"""
    row_edges = cluster_1d(horizontal_ys, line_tol)
    col_edges = cluster_1d(vertical_xs, line_tol)
    row_edges = [e for e in row_edges if table_bbox.y1 - 5 <= e <= table_bbox.y2 + 5]
    col_edges = [e for e in col_edges if table_bbox.x1 - 5 <= e <= table_bbox.x2 + 5]
    return row_edges, col_edges


def grid_from_alignment(
    item_boxes: list[BBox], *, col_tol: float = 12.0, row_tol: float = 8.0,
) -> tuple[list[float], list[float]]:
    """无边框表：文本 x1 投影聚类 → 列锚点；y 中心聚类成行带 → 行边界。

    行带（而非上/下缘各自聚类）保证一行文本只产生一条边界。
    """
    if not item_boxes:
        return [], []
    col_starts = cluster_1d([b.x1 for b in item_boxes], col_tol)
    centers = sorted(item_boxes, key=lambda b: b.center.y)
    bands: list[list[BBox]] = [[centers[0]]]
    for box in centers[1:]:
        band_center = float(np.mean([b.center.y for b in bands[-1]]))
        if box.center.y - band_center <= row_tol:
            bands[-1].append(box)
        else:
            bands.append([box])
    row_edges = [float(min(b.y1 for b in band)) for band in bands]
    row_edges.append(float(max(b.y2 for b in bands[-1])))
    return row_edges, col_starts


def cell_bbox(row_edges: list[float], col_edges: list[float], row: int, col: int) -> Optional[BBox]:
    if row + 1 >= len(row_edges) or col + 1 >= len(col_edges):
        return None
    return BBox(col_edges[col], row_edges[row], col_edges[col + 1], row_edges[row + 1])
