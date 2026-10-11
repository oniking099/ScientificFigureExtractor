"""跨页表格（第三十节）：TableFingerprint 建纹 → 同表判定 → 去重表头合并。

绝不能简单 concat：必须删重复表头、行号重排、保留 page/source_page/row_bbox。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from ..core.logger import get_logger
from .table_structure import TableData, TableCell

logger = get_logger("tables.multipage")

CONTINUED_PATTERN = re.compile(
    r"(continued|cont['’]?d|续表|续上表)", re.IGNORECASE
)
TABLE_NUMBER_PATTERN = re.compile(r"Table\s*(S?\d+)", re.IGNORECASE)


@dataclass(frozen=True)
class TableFingerprint:
    table_title: str
    table_number: str
    column_count: int
    column_names: tuple[str, ...]
    column_order: tuple[str, ...]
    normalized_column_x_positions: tuple[float, ...]
    header_similarity: float = 1.0
    page_number: int = 1
    continued_keyword: bool = False

    def to_dict(self) -> dict:
        return {
            "table_title": self.table_title, "table_number": self.table_number,
            "column_count": self.column_count, "column_names": list(self.column_names),
            "column_order": list(self.column_order),
            "normalized_column_x_positions": [round(v, 4) for v in self.normalized_column_x_positions],
            "header_similarity": round(self.header_similarity, 3),
            "page_number": self.page_number, "continued_keyword": self.continued_keyword,
        }


def extract_table_number(caption: str) -> str:
    hit = TABLE_NUMBER_PATTERN.search(caption or "")
    return hit.group(1) if hit else ""


def build_fingerprint(table: TableData) -> TableFingerprint:
    header_cells = sorted([c for c in table.cells if c.is_header and c.text], key=lambda c: (c.row, c.col))
    names = tuple(c.text for c in header_cells)
    width = max((c.bbox.x2 for c in table.cells if c.bbox), default=1.0) - \
        min((c.bbox.x1 for c in table.cells if c.bbox), default=0.0)
    xs = sorted({round((c.bbox.x1 - min((b.bbox.x1 for b in table.cells if b.bbox), default=0.0)) / max(width, 1e-6), 4)
                 for c in header_cells if c.bbox})
    return TableFingerprint(
        table_title=table.caption,
        table_number=extract_table_number(table.caption),
        column_count=table.n_cols,
        column_names=names,
        column_order=names,
        normalized_column_x_positions=tuple(xs),
        page_number=table.page,
        continued_keyword=bool(CONTINUED_PATTERN.search(table.caption or "")),
    )


def header_similarity(a: TableFingerprint, b: TableFingerprint) -> float:
    """列名集合相似度（顺序无关）+ 列位置匹配。"""
    set_a, set_b = set(a.column_names), set(b.column_names)
    if not set_a and not set_b:
        name_score = 1.0
    elif not set_a or not set_b:
        name_score = 0.0
    else:
        name_score = len(set_a & set_b) / max(len(set_a | set_b), 1)
    if a.normalized_column_x_positions and b.normalized_column_x_positions:
        import numpy as np

        pa = np.array(a.normalized_column_x_positions)
        pb = np.array(b.normalized_column_x_positions)
        if len(pa) == len(pb):
            position_score = float(np.exp(-np.mean(np.abs(pa - pb)) * 20))
        else:
            position_score = 0.0
    else:
        position_score = 0.5
    return 0.7 * name_score + 0.3 * position_score


def is_continuation(previous: TableFingerprint, current: TableFingerprint, *, max_page_gap: int = 2) -> bool:
    """同表判定（第三十节）：关键词直接命中；否则综合表号+结构+页相邻。"""
    if current.continued_keyword:
        return previous.table_number == current.table_number or not current.table_number
    if not previous.table_number or previous.table_number != current.table_number:
        return False
    if current.page_number - previous.page_number > max_page_gap:
        return False
    if previous.column_count != current.column_count:
        return False
    return header_similarity(previous, current) >= 0.6


def merge_continuation(tables: list[TableData]) -> TableData:
    """按页序合并同表：去重复表头、行号重排、保留来源页信息。"""
    if not tables:
        raise ValueError("无表可合并")
    tables = sorted(tables, key=lambda t: t.page)
    base = tables[0]
    base.header_rows = max(t.header_rows for t in tables)
    base.notes.append(f"跨页合并 {len(tables)} 页（pages={[t.page for t in tables]}）")

    merged_cells: list[TableCell] = list(base.cells)
    next_row = base.n_rows
    for continuation in tables[1:]:
        header_rows = continuation.header_rows
        for cell in sorted(continuation.cells, key=lambda c: (c.row, c.col)):
            if cell.row < header_rows:
                continue  # 删除重复表头（第三十节）
            import dataclasses

            merged_cells.append(dataclasses.replace(
                cell, row=next_row + (cell.row - header_rows),
                is_header=False, page=continuation.page, source_page=continuation.page,
            ))
        data_rows = continuation.n_rows - header_rows
        next_row += max(data_rows, 0)

    base.cells = merged_cells
    base.n_rows = next_row
    return base


def group_continuations(page_tables: list[TableData]) -> list[TableData]:
    """把逐页识别的表按指纹分组合并。返回合并后的表列表。"""
    merged: list[TableData] = []
    fingerprints: list[TableFingerprint] = []
    for table in sorted(page_tables, key=lambda t: t.page):
        fingerprint = build_fingerprint(table)
        if fingerprints and is_continuation(fingerprints[-1], fingerprint):
            merged[-1] = merge_continuation([merged[-1], table])
            fingerprints[-1] = fingerprint  # 指纹滚动更新（跨 3+ 页）
            continue
        merged.append(table)
        fingerprints.append(fingerprint)
    return merged
