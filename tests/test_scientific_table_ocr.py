"""Check the actual offline models, including the scientific sign and empty slots."""
import numpy as np
import pymupdf

from app.tables.scientific_ocr import get_table_ocr


def test_offline_table_recognizer_keeps_signs_and_empty_boxes():
    with pymupdf.open() as doc:
        page = doc.new_page(width=230, height=44)
        page.insert_text((10, 26), "16.76 ± 1.23", fontname="tiro", fontsize=13)
        page.insert_text((117, 26), "9.05 ± 0.09", fontname="tiro", fontsize=13)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(3, 3), alpha=False)
        image = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)

    ocr = get_table_ocr()
    boxes = [(330, 20, 595, 110), (620, 20, 670, 110), (5, 20, 300, 110)]
    cells = ocr.read_cells(image, boxes)
    assert [c["bbox"] for c in cells] == boxes
    assert [c["text"].replace(" ", "") for c in cells] == ["9.05±0.09", "", "16.76±1.23"]
    words = sorted(ocr.detect(image), key=lambda item: item["bbox"][0])
    assert [w["text"].replace(" ", "") for w in words] == ["16.76±1.23", "9.05±0.09"]
