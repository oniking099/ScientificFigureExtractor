"""Regressions for confirmed word-source and panel-boundary failures."""

from types import SimpleNamespace

import numpy as np
import pytest

from app.detection.caption_detector import TextItem
from app.models.schemas import BBox
from app.ocr.ocr_result import OCRItem, OCRPageResult
from app.workbench import engine as module
from app.workbench.engine import WorkbenchEngine, _items_to_text, _nearest_tick_row
from app.workbench.models import DataPoint, ExtractionTarget, Panel, Series


def word(text, x=10, y=10, width=20):
    return TextItem(text=text, bbox=BBox(x, y, x + width, y + 12),
                    confidence=0.9, source="ocr")


def test_axis_row_ignores_closer_singleton_instead_of_mixing_rows():
    months = [word(c, 50 + 25 * i, 112) for i, c in enumerate("JFMAMJJASOND")]
    other_rows = [word("0", 5, 89), word("1999", 120, 145),
                  word("2000", 280, 145)]
    picked = _nearest_tick_row(other_rows + months, 100)
    assert [w.text for w in picked] == list("JFMAMJJASOND")


def test_axis_row_does_not_merge_separate_singletons():
    picked = _nearest_tick_row([word("0", y=98), word("1999", y=145)], 100)
    assert [w.text for w in picked] == ["0"]


def test_ocr_category_is_not_split_as_months():
    words = [OCRItem(text=t, raw_text=t, confidence=0.9,
                     bbox=BBox(10 + i * 80, 10, 70 + i * 80, 22), page=1)
             for i, t in enumerate(("WW", "DS", "MDS"))]
    assert [w.text for w in _items_to_text(OCRPageResult(page=1, items=words))] == [
        "WW", "DS", "MDS"]


@pytest.mark.parametrize("text", ["JFMAM", "SOND", "DJF"])
def test_consecutive_month_letters_still_split(text):
    item = OCRItem(text=text, raw_text=text, confidence=0.9,
                   bbox=BBox(10, 10, 70, 22), page=1)
    assert [w.text for w in _items_to_text(OCRPageResult(page=1, items=[item]))] == list(text)


def stub_analysis(monkeypatch, *, no_split, vector_bars=0):
    eng = WorkbenchEngine()
    image = np.full((240, 400, 3), 255, dtype=np.uint8)
    initial = OCRPageResult(page=1, items=[OCRItem(
        text="fused", raw_text="fused", confidence=0.9,
        bbox=BBox(50, 5, 130, 20), page=1)])
    captured = {}
    monkeypatch.setattr(eng, "_build_analysis_image", lambda t: image)
    monkeypatch.setattr(eng, "_ocr_page", lambda *a: initial)
    monkeypatch.setattr(eng, "_pdf_text_items", lambda *a: [])
    monkeypatch.setattr(eng, "_large_bitmap_rects", lambda *a: [])
    monkeypatch.setattr(eng, "_count_vector_bars", lambda *a: vector_bars)
    monkeypatch.setattr(eng._axis_detector, "detect", lambda *a: SimpleNamespace(
        x_axis_y=200, y_axis_x=20))
    from app.charts import bar_structure
    monkeypatch.setattr(bar_structure, "bar_structure_evidence", lambda *a: False)

    def regions(image, items, boxes, *args):
        captured["items"] = items
        captured["boxes"] = boxes
        return [Panel(label="main", bbox_analysis=(0, 0, 400, 240),
                      series=[Series(points=[DataPoint(pixel_x=80, pixel_y=80)])])]

    monkeypatch.setattr(eng, "_analyze_regions", regions)
    monkeypatch.setattr(eng, "_drop_fragment_panels", lambda t, p, **kw: p)
    monkeypatch.setattr(eng, "_inherit_and_refill", lambda t, p, im: p)
    return eng, ExtractionTarget(no_split=no_split), captured


def test_single_panel_contract_blocks_spine_fallback(monkeypatch):
    eng, target, captured = stub_analysis(monkeypatch, no_split=True)
    calls = []

    def spines(*args):
        calls.append(True)
        return [BBox(0, 0, 200, 240), BBox(200, 0, 400, 240)]

    monkeypatch.setattr(module, "_split_grid_by_spines", spines)
    eng.analyze_target(target)
    assert calls == []
    assert len(captured["boxes"]) == 1


def test_automatic_bar_hint_still_allows_strong_grid_evidence(monkeypatch):
    # Small filled marker rectangles can also produce the weak bar-count hint.
    eng, target, captured = stub_analysis(monkeypatch, no_split=False, vector_bars=3)
    monkeypatch.setattr(module, "_split_grid_by_spines", lambda *args: [
        BBox(0, 0, 200, 240), BBox(200, 0, 400, 240)])
    eng.analyze_target(target)
    assert len(captured["boxes"]) == 2


def test_semantic_filter_reaches_initial_words_and_panel_titles(monkeypatch):
    eng, target, captured = stub_analysis(monkeypatch, no_split=True)
    monkeypatch.setattr(module, "_split_grid_by_spines", lambda *a: None)

    def repair(items):
        return [word("corrected", 50, 5, 80) if i.text == "fused" else i for i in items]

    eng.analyze_target(target, semantic_filter=repair)
    assert [i.text for i in captured["items"]] == ["corrected"]
    assert module._panel_title(captured["items"], BBox(0, 0, 400, 240)) == "corrected"
