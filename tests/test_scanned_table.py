"""【M7 #5 事实证据】扫描表格还原单测：线框网格提取 / 词落格 / 端到端还原率。"""

from __future__ import annotations

import numpy as np

from app.tables import scanned_table as st


def _grid_image(rows: int = 4, cols: int = 3, cell_w: int = 120,
                cell_h: int = 60, pad: int = 40) -> np.ndarray:
    """合成扫描表格图（黑线网格，白底）。"""
    w = pad * 2 + cols * cell_w
    h = pad * 2 + rows * cell_h
    img = np.full((h, w, 3), 255, dtype=np.uint8)
    for r in range(rows + 1):
        y = pad + r * cell_h
        img[y - 1:y + 1, pad:pad + cols * cell_w] = 0
    for c in range(cols + 1):
        x = pad + c * cell_w
        img[pad:pad + rows * cell_h, x - 1:x + 1] = 0
    return img


# ---------------------------------------------------------------- 网格提取
def test_extract_grid_lines():
    img = _grid_image()
    row_ys, col_xs = st.extract_grid_lines(img)
    assert len(row_ys) == 5   # 4 行 → 5 条横线
    assert len(col_xs) == 4   # 3 列 → 4 条竖线
    assert abs(row_ys[0] - 40) <= 3 and abs(col_ys0(col_xs) - 40) <= 3


def col_ys0(col_xs):
    return col_xs[0]


def test_extract_grid_empty_image():
    blank = np.full((300, 400, 3), 255, dtype=np.uint8)
    assert st.extract_grid_lines(blank) == ([], [])


# ---------------------------------------------------------------- 词落格
def test_words_to_cells():
    row_ys = [40, 100, 160, 220]
    col_xs = [40, 160, 280, 400]
    words = [
        ("treatment", 100, 70), ("yield", 220, 70), ("year", 340, 70),
        ("N0", 100, 130), ("2.1", 220, 130), ("2019", 340, 130),
        ("N100", 100, 190), ("3.4", 220, 190), ("2020", 340, 190),
    ]
    cells = st.words_to_cells(words, row_ys, col_xs)
    by = {(c["row"], c["col"]): c["text"] for c in cells}
    assert by[(0, 0)] == "treatment"
    assert by[(0, 1)] == "yield"
    assert by[(1, 2)] == "2019"
    assert by[(2, 1)] == "3.4"
    assert len(cells) == 9


def test_words_outside_grid_dropped():
    cells = st.words_to_cells(
        [("x", 10, 10)], [40, 100, 160], [40, 160, 280])  # 网格外
    assert cells == []


# ---------------------------------------------------------------- 端到端还原率
def test_restore_scanned_table_end_to_end():
    """3×3 全填表 → 管线还原率 100%（#5 的验收口径）。"""
    rows, cols, cw, ch, pad = 3, 3, 120, 60, 40
    img = _grid_image(rows, cols, cw, ch, pad)
    truth = {}
    words = []
    for r in range(rows):
        for c in range(cols):
            text = f"cell{r}{c}"
            cx = pad + c * cw + cw / 2
            cy = pad + r * ch + ch / 2
            words.append((text, cx, cy))
            truth[(r, c)] = text
    cells = st.restore_scanned_table(img, words)
    got = {(c["row"], c["col"]): c["text"] for c in cells}
    hit = sum(1 for k, v in truth.items() if got.get(k) == v)
    rate = hit / len(truth)
    print(f"\n扫描表格还原率: {hit}/{len(truth)} = {rate:.0%}")
    assert rate == 1.0
