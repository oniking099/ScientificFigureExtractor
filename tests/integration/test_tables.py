"""Phase 8 表格测试：网格/无边框/多级表头/合并单元格/扫描表。"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pymupdf as fitz  # noqa: E402

from app.core.compute_manager import ComputeManager  # noqa: E402
from app.core.config_manager import ConfigManager  # noqa: E402
from app.detection.caption_detector import TextItem  # noqa: E402
from app.io.pdf_loader import PDFLoader  # noqa: E402
from app.models.schemas import BBox  # noqa: E402
from app.ocr.ocr_engine import get_ocr_engine, NullOCREngine  # noqa: E402
from app.tables.table_parser import TableParser  # noqa: E402


def _text_items_of(page):
    return [TextItem(text=b.text, bbox=b.bbox) for b in page.text_blocks]


def _load(pdf_bytes):
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "t.pdf"
        path.write_bytes(pdf_bytes)
        return PDFLoader(target_dpi=150).load(path)[0]


# ---------------------------------------------------------------- 有边框表（含合并单元格）

def test_grid_table_with_merged_cell():
    doc = fitz.open()
    page = doc.new_page(width=400, height=600)
    page.insert_text((50, 80), "Table 1. Yields.")
    x0, x1 = 50, 350
    rows_y = [110, 150, 190, 230, 270]
    for y in rows_y:
        page.draw_line(fitz.Point(x0, y), fitz.Point(x1, y))
    for x in (50, 150, 250, 350):
        page.draw_line(fitz.Point(x, 110), fitz.Point(x, 270))
    # 表头：Treatment | Value（第二列合并跨 2 子列 → 文本跨列）
    page.insert_text((58, 135), "Treatment")
    page.insert_text((160, 135), "Value")       # 跨 150-350 两格中心附近
    for r, (name, v1, v2) in enumerate([
        ("Control", "10.2", "0.5"), ("O3-40", "8.7", "0.4"), ("O3-80", "7.1", "0.6"),
    ]):
        y = rows_y[1 + r] + 25
        page.insert_text((58, y), name)
        page.insert_text((158, y), v1)
        page.insert_text((258, y), v2)
    page_data = _load(doc.tobytes())
    doc.close()

    caption_bbox = BBox(100, 130, 500, 180)
    table_bbox = BBox(90, 210, 760, 590)  # 150dpi 像素
    parser = TableParser()
    result = parser.parse(
        table_bbox, page_data.graphics, _text_items_of(page_data),
        image=page_data.image, page=1, table_id="tab_1", caption="Table 1. Yields.",
    )
    assert len(result.tables) == 1
    table = result.tables[0]
    assert table.source == "grid"
    grid = table.grid
    assert grid[(0, 0)].text == "Treatment"
    # 数据行文本落位正确
    assert grid[(1, 0)].text == "Control"
    assert grid[(1, 1)].text == "10.2"
    assert grid[(1, 2)].text == "0.5"
    assert grid[(3, 2)].text == "0.6"
    # 表头标记
    assert grid[(0, 0)].is_header and not grid[(1, 0)].is_header


def test_borderless_table():
    doc = fitz.open()
    page = doc.new_page(width=400, height=600)
    page.insert_text((50, 80), "Table 2. Borderless.")
    data = [
        ("Treatment", "Value", "SD"),
        ("Control", "10.2", "0.5"),
        ("O3-40", "8.7", "0.4"),
        ("O3-80", "7.1", "0.6"),
    ]
    for i, row in enumerate(data):
        y = 115 + i * 26
        page.insert_text((55, y), row[0])
        page.insert_text((190, y), row[1])
        page.insert_text((290, y), row[2])
    page_data = _load(doc.tobytes())
    doc.close()

    table_bbox = BBox(90, 210, 640, 430)
    result = TableParser().parse(
        table_bbox, page_data.graphics, _text_items_of(page_data),
        page=1, table_id="tab_2",
    )
    table = result.tables[0]
    assert table.source == "borderless"
    assert table.n_rows >= 4
    grid = table.grid
    assert grid[(0, 0)].text == "Treatment"
    assert grid[(1, 1)].text == "10.2"
    assert table.header_rows == 1


def test_multilevel_header():
    doc = fitz.open()
    page = doc.new_page(width=460, height=600)
    x0, x1 = 50, 420
    rows_y = [110, 140, 170, 205, 240]
    for y in rows_y:
        page.draw_line(fitz.Point(x0, y), fitz.Point(x1, y))
    for x in (50, 120, 220, 340, 420):
        page.draw_line(fitz.Point(x, 110), fitz.Point(x, 240))
    # 两级表头：第一行 Group A/B；第二行子列名
    page.insert_text((70, 130), "Group A")
    page.insert_text((360, 130), "Group B")
    page.insert_text((60, 160), "dry")
    page.insert_text((150, 160), "wet")
    page.insert_text((250, 160), "dry")
    page.insert_text((365, 160), "wet")
    page.insert_text((75, 192), "1.2")
    page.insert_text((160, 192), "2.3")
    page.insert_text((265, 192), "3.4")
    page.insert_text((370, 192), "4.5")
    page_data = _load(doc.tobytes())
    doc.close()

    table_bbox = BBox(90, 210, 890, 510)
    result = TableParser().parse(
        table_bbox, page_data.graphics, _text_items_of(page_data), page=1, table_id="tab_3",
    )
    table = result.tables[0]
    assert table.header_rows == 2  # 多级表头
    grid = table.grid
    assert grid[(0, 0)].text == "Group A"
    assert grid[(1, 1)].text == "wet"
    assert grid[(2, 3)].text == "4.5"


@pytest.fixture(scope="module")
def engine():
    eng = get_ocr_engine(ComputeManager("cpu"), ConfigManager())
    if isinstance(eng, NullOCREngine):
        pytest.skip("PaddleOCR 不可用")
    return eng


def test_scanned_table_ocr_into_cells(engine):
    """扫描表（无文本层）：OCR 文本 + 矢量线不存在 → 对齐推断。"""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (500, 260), "white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 18)
    except Exception:
        font = ImageFont.load_default()
    rows = ["Treatment Value SD", "Control 10.2 0.5", "O3 8.7 0.4"]
    for i, row_text in enumerate(rows):
        parts = row_text.split()
        for j, part in enumerate(parts):
            draw.text((30 + j * 160, 20 + i * 70), part, fill="black", font=font)
    for y in (10, 75, 145, 215):
        draw.line((10, y, 490, y), fill="black", width=2)
    for x in (10, 150, 310, 490):
        draw.line((x, 10, x, 215), fill="black", width=2)

    import cv2

    image = cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)
    result = TableParser(ocr_engine=engine).parse(
        BBox(0, 0, 500, 260), [], [], image=image, page=1, table_id="tab_scan",
    )
    assert result.tables, result.notes
    table = result.tables[0]
    texts = {(c.row, c.col): c.text for c in table.cells}
    flat = " ".join(texts.values())
    assert "Control" in flat and "10.2" in flat
    assert any(c.text == "Control" for c in table.cells)
