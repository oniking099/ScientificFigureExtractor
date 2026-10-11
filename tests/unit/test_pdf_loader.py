"""PDFLoader 单元测试（用 PyMuPDF 构造真实 PDF）。"""

from __future__ import annotations

import pymupdf as fitz
import pytest

from app.io.pdf_loader import PDFLoader, SCANNED_TEXT_THRESHOLD


def _make_pdf(path, *, with_text=True, pages=2):
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page(width=300, height=200)
        if with_text:
            page.insert_text((20, 30), f"Figure {i + 1}. Test caption text")
            page.insert_text((20, 150), "0 5 10 15 20")
    doc.save(str(path))
    doc.close()
    return path


def test_text_pdf_pages_and_blocks(tmp_path):
    pdf = _make_pdf(tmp_path / "text.pdf")
    pages = PDFLoader(target_dpi=200).load(pdf)
    assert len(pages) == 2
    for index, page in enumerate(pages):
        assert page.page_number == index + 1
        assert page.source == "pdf"
        assert not page.is_scanned
        assert page.width == pytest.approx(300 * 200 / 72, abs=2)
        assert page.image.shape[2] == 3  # BGR
        texts = [b.text for b in page.text_blocks]
        assert any(f"Figure {index + 1}" in t for t in texts)
        # 文本块 bbox 在渲染像素坐标系内
        for block in page.text_blocks:
            assert 0 <= block.bbox.x1 < block.bbox.x2 <= page.width + 1
            assert 0 <= block.bbox.y1 < block.bbox.y2 <= page.height + 1


def test_scanned_page_detected(tmp_path):
    pdf = _make_pdf(tmp_path / "scanned.pdf", with_text=False, pages=1)
    pages = PDFLoader(target_dpi=150).load(pdf)
    assert pages[0].is_scanned
    assert pages[0].text_blocks == []
    assert pages[0].dpi == 150.0


def test_huge_page_dpi_autocapped(tmp_path):
    doc = fitz.open()
    doc.new_page(width=3000, height=2500)  # 大页面，200dpi 会超像素上限
    pdf_path = tmp_path / "big.pdf"
    doc.save(str(pdf_path))
    doc.close()
    loader = PDFLoader(target_dpi=200, max_page_pixels=4_000_000)
    pages = loader.load(pdf_path)
    page = pages[0]
    assert page.width * page.height <= 4_000_000 * 1.1  # 降 dpi 后在限内
    assert page.dpi < 200.0


def test_missing_pdf_rejected(tmp_path):
    from app.core.exceptions import InputError

    try:
        PDFLoader().load(tmp_path / "ghost.pdf")
        raise AssertionError("应抛 InputError")
    except InputError as exc:
        assert "不存在" in str(exc)


def test_scanned_threshold_is_low():
    # 阈值本身是防呆：低于 32 字符即扫描页
    assert SCANNED_TEXT_THRESHOLD >= 16
