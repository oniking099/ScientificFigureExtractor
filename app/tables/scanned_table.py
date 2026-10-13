"""【M7 #5】扫描表格还原：线框网格（Hough 长横/竖线）+ OCR 词落格。

适用：扫描件/图片型表格（PDF 无文本层，_extract_table_cells 返回 0 时）。
管线：
  1) 渲染图上检测长横线（≥55% 宽）与长竖线（≥55% 高）→ 行界/列界
  2) 相邻界线围成单元格矩形网格
  3) OCR 词中心落入矩形 → (row, col) → 同格词按 x 序拼接
产出与文本层路径同构的 table_cells（{"row","col","text","x","y"}）。
数值禁区：纯几何+文本拼接，无数值产生。
"""

from __future__ import annotations

import cv2
import numpy as np


def extract_grid_lines(image: np.ndarray, min_frac: float = 0.55):
    """返回 (row_ys, col_xs)：表格线框的横线 y 列表与竖线 x 列表（像素）。"""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    h, w = gray.shape
    edges = cv2.Canny(gray, 50, 150)
    segs = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=40,
                           minLineLength=int(min_frac * max(w, h) * 0.5),
                           maxLineGap=6)
    if segs is None:
        return [], []
    horiz, vert = [], []
    for x1, y1, x2, y2 in segs[:, 0]:
        dx, dy = abs(x2 - x1), abs(y2 - y1)
        if dy <= 3 and dx >= min_frac * w:
            horiz.append((y1 + y2) / 2)
        elif dx <= 3 and dy >= min_frac * h:
            vert.append((x1 + x2) / 2)

    def _cluster(vals, tol):
        out = []
        for v in sorted(vals):
            if out and v - out[-1] <= tol:
                out[-1] = (out[-1] + v) / 2
            else:
                out.append(v)
        return out

    return _cluster(horiz, 6.0), _cluster(vert, 6.0)


def words_to_cells(words: list, row_ys: list, col_xs: list) -> list[dict]:
    """OCR 词按网格落格：词中心 → 最近行/列区间 → 同格拼接。

    words: [(text, cx, cy), ...]（像素坐标）。
    """
    if len(row_ys) < 2 or len(col_xs) < 2:
        return []

    def _band_index(v, lines):
        for i in range(len(lines) - 1):
            if lines[i] <= v <= lines[i + 1]:
                return i
        return None

    cells: dict[tuple[int, int], list] = {}
    for text, cx, cy in words:
        r = _band_index(cy, row_ys)
        c = _band_index(cx, col_xs)
        if r is None or c is None or not str(text).strip():
            continue
        cells.setdefault((r, c), []).append((cx, str(text)))
    out = []
    for (r, c), ws in sorted(cells.items()):
        joined = " ".join(t for _x, t in sorted(ws)).strip()
        out.append({"row": r, "col": c, "text": joined,
                    "x": float((col_xs[c] + col_xs[c + 1]) / 2),
                    "y": float((row_ys[r] + row_ys[r + 1]) / 2)})
    return out


def restore_scanned_table(image: np.ndarray, words: list) -> list[dict]:
    """完整管线：渲染图（线框）+ OCR 词 → table_cells。"""
    row_ys, col_xs = extract_grid_lines(image)
    return words_to_cells(words, row_ys, col_xs)
