"""Rotated labels from real PDF text geometry must survive render scaling."""
import pymupdf
import pytest

from app.workbench.engine import WorkbenchEngine, _vertical_tick_row
from app.workbench.models import ExtractionTarget


@pytest.mark.parametrize("dpi", [150, 300, 600, 1200])
@pytest.mark.parametrize("font_size", [6, 10])
def test_rotated_category_row_uses_text_scale_and_rejects_other_rows(tmp_path, dpi, font_size):
    path = tmp_path / "rotated-categories.pdf"
    expected = ["Treatment-A", "Treatment-B", "Treatment-C"]
    with pymupdf.open() as doc:
        page = doc.new_page(width=300, height=300)
        for x, text in zip((70, 130, 190), expected):
            length = pymupdf.get_text_length(text, fontsize=font_size)
            page.insert_text((x, 145 + length), text, fontsize=font_size, rotate=90)
            page.insert_text((x, 235 + length), "Other-Row", fontsize=font_size, rotate=90)
        for x, text in ((10, "Left-Title"), (270, "Right-Title")):
            length = pymupdf.get_text_length(text, fontsize=font_size)
            page.insert_text((x, 145 + length), text, fontsize=font_size, rotate=90)
        page.insert_text((100, 110), "Above-A", fontsize=font_size, rotate=90)
        page.insert_text((150, 110), "Above-B", fontsize=font_size, rotate=90)
        doc.save(path)
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        target = ExtractionTarget(page_no=1, bbox_pt=(0, 0, 300, 300), analysis_dpi=dpi)
        image = engine._build_analysis_image(target)
        items = engine._pdf_text_items(target, 0, 0, image.shape[1], image.shape[0])
        scale = dpi / 72
        result = _vertical_tick_row(items, 140 * scale, 30 * scale, 240 * scale)
        assert [t.text for t in sorted(result, key=lambda t: t.bbox.center.x)] == expected
    finally:
        engine.document.close()
