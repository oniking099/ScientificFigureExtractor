"""Phase 9 跨页表格测试：指纹、continued 关键词、无关键词结构匹配、合并去重表头。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.tables.multipage_table import (  # noqa: E402
    TableFingerprint, build_fingerprint, extract_table_number,
    group_continuations, header_similarity, is_continuation, merge_continuation,
)
from app.tables.table_structure import TableData, TableCell  # noqa: E402


def _table(page: int, caption: str, rows_data: list[list[str]], header_rows: int = 1,
           x_base: float = 0.0) -> TableData:
    from app.models.schemas import BBox

    cells = []
    for r, row in enumerate(rows_data):
        for c, text in enumerate(row):
            cells.append(TableCell(
                row=r, col=c, text=text, is_header=r < header_rows, page=page,
                bbox=BBox(x_base + c * 100, r * 30, x_base + c * 100 + 90, r * 30 + 25),
            ))
    return TableData(
        table_id="t", caption=caption, cells=cells,
        n_rows=len(rows_data), n_cols=len(rows_data[0]), header_rows=header_rows,
        page=page,
    )


def test_extract_table_number():
    assert extract_table_number("Table 1. Yields.") == "1"
    assert extract_table_number("Table S2 (continued)") == "S2"
    assert extract_table_number("Figure 1") == ""


def test_continued_keyword_direct_hit():
    p1 = build_fingerprint(_table(1, "Table 1. Data.", [
        ["Treatment", "Value"], ["A", "1.0"], ["B", "2.0"]]))
    p2 = build_fingerprint(_table(2, "Table 1 (continued).", [
        ["Treatment", "Value"], ["C", "3.0"]]))
    assert p2.continued_keyword
    assert is_continuation(p1, p2)


def test_no_keyword_structural_match():
    """无 continued：表号 + 列结构 + 列位置 + 页相邻 → 同表。"""
    p1 = build_fingerprint(_table(1, "Table 3. Long data.", [
        ["Treatment", "Value", "SD"], ["A", "1.0", "0.1"], ["B", "2.0", "0.2"]]))
    p2 = build_fingerprint(_table(2, "Table 3. Long data.", [
        ["Treatment", "Value", "SD"], ["C", "3.0", "0.3"]]))
    assert not p2.continued_keyword
    assert is_continuation(p1, p2)
    assert header_similarity(p1, p2) >= 0.6


def test_different_tables_not_merged():
    p1 = build_fingerprint(_table(1, "Table 1. A.", [["A", "B"], ["1", "2"]]))
    p2 = build_fingerprint(_table(2, "Table 2. B.", [["X", "Y"], ["3", "4"]]))
    assert not is_continuation(p1, p2)


def test_column_count_mismatch_not_merged():
    p1 = build_fingerprint(_table(1, "Table 1. A.", [["A", "B"], ["1", "2"]]))
    p2 = build_fingerprint(_table(2, "Table 1. A.", [["A", "B", "C"], ["1", "2", "3"]]))
    assert not is_continuation(p1, p2)


def test_merge_drops_duplicate_header_and_renumbers():
    t1 = _table(1, "Table 1.", [["Treatment", "Value"], ["A", "1.0"], ["B", "2.0"]])
    t2 = _table(2, "Table 1 (continued).", [["Treatment", "Value"], ["C", "3.0"], ["D", "4.0"]])
    merged = merge_continuation([t1, t2])
    texts = {(c.row, c.col): c.text for c in merged.cells}
    # 表头只出现一次
    assert sum(1 for c in merged.cells if c.text == "Treatment") == 1
    # 行号连续重排
    assert texts[(1, 0)] == "A" and texts[(2, 0)] == "B"
    assert texts[(3, 0)] == "C" and texts[(4, 0)] == "D"
    assert merged.n_rows == 5
    # 来源页保留（第三十节）
    pages = {c.page for c in merged.cells}
    assert pages == {1, 2}
    source = {c.source_page for c in merged.cells}
    assert source == {1, 2}


def test_group_three_page_continuation():
    pages = [
        _table(1, "Table 5.", [["H1", "H2"], ["a", "1"]]),
        _table(2, "Table 5 (continued).", [["H1", "H2"], ["b", "2"]]),
        _table(3, "Table 5 (continued).", [["H1", "H2"], ["c", "3"]]),
        _table(3, "Table 6.", [["X", "Y"], ["z", "9"]]),
    ]
    merged = group_continuations(pages)
    assert len(merged) == 2
    big = merged[0]
    assert big.n_rows == 4  # 表头 + a + b + c
    values = sorted(c.text for c in big.cells if c.col == 0)
    assert values == ["H1", "a", "b", "c"]
