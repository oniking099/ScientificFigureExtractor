"""OCR 结果结构测试：JSON 序列化、行/块分组。"""

from __future__ import annotations

from app.models.schemas import BBox
from app.ocr.ocr_result import OCRItem, OCRPageResult, assign_line_block_ids


def _item(x1, y1, text, page=1, conf=0.9, source="ocr", line_id=-1, block_id=-1):
    return OCRItem(
        text=text, raw_text=text, confidence=conf,
        bbox=BBox(x1, y1, x1 + 10 * len(text), y1 + 14),
        page=page, line_id=line_id, block_id=block_id, source=source,
    )


def test_json_roundtrip(tmp_path):
    items = [
        _item(10, 10, "Figure 1"),
        _item(10, 40, "1999-03", conf=0.55),
    ]
    result = OCRPageResult(page=1, items=items, engine="paddleocr", device="cpu", elapsed_s=1.25)
    path = tmp_path / "ocr_001.json"
    result.save(path)
    loaded = OCRPageResult.load(path)
    assert loaded.page == 1 and loaded.engine == "paddleocr"
    assert loaded.mean_confidence == result.mean_confidence
    assert [i.text for i in loaded.items] == ["Figure 1", "1999-03"]
    assert loaded.items[0].bbox == items[0].bbox
    assert loaded.items[1].confidence == 0.55


def test_line_grouping_by_y():
    items = [
        _item(100, 100, "b_mid"),   # 第二行
        _item(10, 100, "a_mid"),    # 第二行（与 b 同行，x 排序在前）
        _item(10, 20, "top"),       # 第一行
        _item(10, 300, "bottom"),   # 第三行
    ]
    grouped = assign_line_block_ids(items)
    by_text = {i.text: (i.line_id, i.block_id) for i in grouped}
    assert by_text["top"][0] == 0
    assert by_text["a_mid"][0] == by_text["b_mid"][0] == 1
    assert by_text["bottom"][0] == 2
    # 同一行同一块
    assert by_text["a_mid"] == by_text["b_mid"]


def test_block_break_on_gap():
    """>1.5 倍行距 → 新块。"""
    items = [
        _item(10, 20, "l1"),
        _item(10, 45, "l2"),   # 紧邻（行高14，间距 11 < 1.5*14）
        _item(10, 200, "l3"),  # 大间距 → 新块
    ]
    grouped = assign_line_block_ids(items)
    by_text = {i.text: i.block_id for i in grouped}
    assert by_text["l1"] == by_text["l2"]
    assert by_text["l3"] > by_text["l1"]


def test_pdf_text_items_keep_native_ids():
    items = [
        OCRItem(text="cap", raw_text="cap", confidence=1.0, bbox=BBox(0, 0, 30, 14),
                page=1, line_id=3, block_id=2, source="pdf-text"),
    ]
    grouped = assign_line_block_ids(items)
    assert grouped[0].line_id == 3 and grouped[0].block_id == 2  # 原生信息不被覆盖


def test_mean_confidence_empty():
    assert OCRPageResult(page=1).mean_confidence == 0.0
