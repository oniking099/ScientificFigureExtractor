# -*- coding: utf-8 -*-
"""【批2·项5】跨页表格对齐合并：列结构对齐（不依赖表头重复）。

场景：长表跨页 → 用户框选两次以上，第二次起选「表格（续接上一个）」。
对齐依据（用户钦定：不能假设跨页都重复表头）：
  ① 列数一致 → 列 x 中心逐列配对（相对偏差 <8% 宽，超差警告按序硬对齐）
  ② 列数不一致 → 按位置贪心对齐 + 警告"列结构变化，请人工核对"
表头去重：续段首行与主段表头行文本 Jaccard ≥0.8 → 判重复表头丢弃；
否则保留为数据行（不重复表头的跨页是常态）。
行号：续段数据行接主段末行后续编。
"""

from __future__ import annotations


def _row_texts(cells: list[dict], row: int) -> list[str]:
    return [str(c.get("text", "")).strip()
            for c in cells if c.get("row") == row]


def _header_signature(cells: list[dict], header_rows: int) -> set[str]:
    words: set[str] = set()
    for r in range(header_rows):
        for t in _row_texts(cells, r):
            if t:
                words.add(t.lower())
    return words


def _column_centers(cells: list[dict]) -> list[float]:
    cols: dict[int, list[float]] = {}
    for c in cells:
        cols.setdefault(int(c["col"]), []).append(float(c.get("x", 0)))
    return [sum(v) / len(v) for _k, v in sorted(cols.items())]


def merge_table_targets(main_cells: list[dict], main_header_rows: int,
                        cont_cells: list[dict], cont_header_rows: int,
                        ) -> tuple[list[dict], list[str]]:
    """返回 (合并后 cells, 提示列表)。"""
    notes: list[str] = []
    if not main_cells:
        return cont_cells, ["主段为空——续段按独立表格保留"]
    if not cont_cells:
        return main_cells, ["续段为空——无合并"]

    m_cols = _column_centers(main_cells)
    c_cols = _column_centers(cont_cells)
    if len(m_cols) != len(c_cols):
        notes.append(f"列数不一致（主 {len(m_cols)} / 续 {len(c_cols)}）——"
                     f"按位置顺序对齐，请人工核对列对应")
    else:
        span = max(max(m_cols), max(c_cols), 1e-9)
        drift = max(abs(a - b) for a, b in zip(m_cols, c_cols)) / span
        if drift > 0.08:
            notes.append(f"列位置偏移 {drift:.0%}（>8%）——仍按序对齐，请核对")

    # 表头去重判定（不假设跨页必重复）
    m_head = _header_signature(main_cells, main_header_rows)
    drop_rows = 0
    if m_head:
        first = _row_texts(cont_cells, 0)
        first_words = {t.lower() for t in first if t}
        if first_words and m_head & first_words:
            inter = len(m_head & first_words)
            jac = inter / max(len(m_head | first_words), 1)
            if jac >= 0.8:
                drop_rows = cont_header_rows
                notes.append("续段表头与主段重复——已去重")
    if drop_rows == 0:
        notes.append("续段无重复表头——全部行按数据保留")

    max_row = max(int(c["row"]) for c in main_cells)
    out = list(main_cells)
    for c in cont_cells:
        r = int(c["row"])
        if r < drop_rows:
            continue
        out.append({**c, "row": r - drop_rows + max_row + 1})
    return out, notes
