"""Phase 3 区域检测测试。"""

from __future__ import annotations

import pymupdf as fitz

from app.detection.caption_detector import TextItem, match_caption, to_text_items
from app.detection.page_analyzer import PageAnalyzer
from app.io.pdf_loader import PDFLoader
from app.models.schemas import RegionKind
from app.ocr.ocr_result import OCRPageResult


def _caption_match():
    assert match_caption("Figure 1. Ozone effect") == ("figure", "1")
    assert match_caption("Fig. 2A: something") == ("figure", "2A")
    assert match_caption("Table 3 Results") == ("table", "3")
    assert match_caption("Table S1 Supplement") == ("table", "S1")
    assert match_caption("The figure shows...") is None
    assert match_caption("Equation (1)") is None


# ---------------------------------------------------------------- 合成 PDF 工具

def _new_doc():
    return fitz.open()


def _figure_page(doc, caption_y=520, n_lines=3, label="Figure 1"):
    """一页：上方画一个'图表'（矢量线条簇），下方 caption。"""
    page = doc.new_page(width=400, height=600)
    for i in range(n_lines):  # 折线状矢量元素
        page.draw_line(fitz.Point(50, 150 + 40 * i), fitz.Point(350, 120 + 45 * i), color=(0, 0, 0), width=1.5)
    page.draw_rect(fitz.Rect(45, 80, 355, 400), color=(0, 0, 0), width=1)
    page.insert_text((50, caption_y), f"{label}. Test figure about ozone.")
    page.insert_text((50, 570), "Body text line that is long enough to look like a paragraph line here.")
    return page


def _table_page(doc):
    """一页：表格网格（横线 4 条 + 竖线），上方 caption。"""
    page = doc.new_page(width=400, height=600)
    page.insert_text((50, 80), "Table 1. Measurement summary.")
    rows = 4
    x0, x1, y_top, y_bottom = 50, 350, 110, 310
    for i in range(rows + 1):
        y = y_top + (y_bottom - y_top) * i / rows
        page.draw_line(fitz.Point(x0, y), fitz.Point(x1, y), color=(0, 0, 0), width=1)
    for x in (x0, 200, x1):
        page.draw_line(fitz.Point(x, y_top), fitz.Point(x, y_bottom), color=(0, 0, 0), width=1)
    for r in range(rows):
        page.insert_text((58, y_top + 28 + (y_bottom - y_top) * r / rows), f"row {r + 1}")
        page.insert_text((208, y_top + 28 + (y_bottom - y_top) * r / rows), f"{r + 1}.5")
    return page


def _two_figure_page(doc):
    page = doc.new_page(width=400, height=700)
    # 图 1（上半页）
    page.draw_rect(fitz.Rect(40, 60, 360, 250), color=(0, 0, 0), width=1)
    page.insert_text((50, 280), "Figure 1. Top panel.")
    # 图 2（下半页）
    page.draw_rect(fitz.Rect(40, 380, 360, 560), color=(0, 0, 0), width=1)
    page.insert_text((50, 590), "Figure 2. Bottom panel.")
    return page


def _header_footer_page(doc):
    page = doc.new_page(width=400, height=600)
    page.insert_text((150, 20), "Journal of Tests 2026")          # 页眉
    page.insert_text((180, 590), "12")                              # 页码
    page.insert_text((50, 300), "Plain paragraph text occupying middle of the page with enough width.")
    return page


def _borderless_table_page(doc):
    page = doc.new_page(width=400, height=600)
    page.insert_text((50, 80), "Table 2. Borderless data.")
    data = [("Treatment", "Value", "SD"), ("Control", "10.2", "0.5"), ("O3-40", "8.7", "0.4"), ("O3-80", "7.1", "0.6")]
    for i, row in enumerate(data):
        y = 115 + i * 26
        page.insert_text((55, y), row[0])
        page.insert_text((190, y), row[1])
        page.insert_text((290, y), row[2])
    return page


def _analyze(doc_page, dpi=150):
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "t.pdf"
        doc_page.parent.save(str(path))
        page = PDFLoader(target_dpi=dpi).load(path)[0]
    ocr = OCRPageResult(page=page.page_number)
    analyzer = PageAnalyzer()
    return analyzer.analyze(page, ocr)


# ---------------------------------------------------------------- 测试

def test_caption_regex():
    _caption_match()


def test_figure_page_detection():
    doc = _new_doc()
    page = _figure_page(doc)
    analysis = _analyze(page)
    kinds = [r.kind for r in analysis.regions]
    assert RegionKind.FIGURE in kinds
    figure = analysis.regions_of(RegionKind.FIGURE)[0]
    caption = analysis.regions_of(RegionKind.CAPTION)[0]
    assert figure.region_id == "fig_figure1"
    assert figure.confidence >= 0.75
    # 图在 caption 上方
    assert figure.bbox.y2 <= caption.bbox.y1 + 0.35 * caption.bbox.height
    # 图题文字不在 figure 内部（caption 未被吞并）
    assert figure.bbox.iou(caption.bbox) < 0.3
    assert RegionKind.CAPTION in kinds


def test_table_grid_detection():
    doc = _new_doc()
    page = _table_page(doc)
    analysis = _analyze(page)
    tables = analysis.regions_of(RegionKind.TABLE)
    assert len(tables) == 1
    table = tables[0]
    assert table.confidence >= 0.85
    assert "网格" in table.evidence[0]
    # 表格区域应覆盖网格范围（不含 caption 行）
    caption = analysis.regions_of(RegionKind.CAPTION)[0]
    assert table.bbox.y1 > caption.bbox.y1


def test_two_figures_on_one_page():
    doc = _new_doc()
    page = _two_figure_page(doc)
    analysis = _analyze(page)
    figures = analysis.regions_of(RegionKind.FIGURE)
    assert len(figures) == 2  # 一页多图（第十节）
    ids = sorted(f.region_id for f in figures)
    assert ids == ["fig_figure1", "fig_figure2"]
    # 两个 figure 不重叠
    assert figures[0].bbox.iou(figures[1].bbox) < 0.05


def test_header_footer_not_treated_as_data():
    doc = _new_doc()
    page = _header_footer_page(doc)
    analysis = _analyze(page)
    kinds = [r.kind for r in analysis.regions]
    assert RegionKind.HEADER in kinds
    assert RegionKind.FOOTER in kinds
    # 无 figure/table 误报
    assert RegionKind.FIGURE not in kinds
    assert RegionKind.TABLE not in kinds


def test_borderless_table_by_alignment():
    doc = _new_doc()
    page = _borderless_table_page(doc)
    analysis = _analyze(page)
    tables = analysis.regions_of(RegionKind.TABLE)
    assert len(tables) == 1
    assert "对齐" in tables[0].evidence[0]
    assert tables[0].confidence < 0.75  # 无边框推断置信度较低


def test_to_text_items_prefers_native_blocks():
    from app.io.pdf_loader import PageTextBlock
    from app.models.schemas import BBox

    blocks = [PageTextBlock(bbox=BBox(0, 0, 10, 10), text="native", block_no=0, line_no=0)]
    items = to_text_items(blocks, [])
    assert len(items) == 1 and items[0].source == "pdf-text"

    empty_ocr = OCRPageResult(page=1)
    items = to_text_items([], empty_ocr.items)
    assert items == []
