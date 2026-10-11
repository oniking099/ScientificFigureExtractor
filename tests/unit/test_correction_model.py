"""Phase 12 修正模型测试（第三十七节：original/corrected/reason 全程留痕）。"""

from __future__ import annotations

import json
from pathlib import Path

from app.review.correction_model import ReviewSession


def _final_json(tmp_path: Path) -> Path:
    data = {
        "records": [
            {"source_file": "a.pdf", "page": 1, "figure_id": "f1", "chart_type": "line",
             "series": "A", "x_value": 1.0, "y_value": 2.0, "error": 0.2,
             "error_type": "Unknown", "confidence": 0.35},
            {"source_file": "a.pdf", "page": 1, "figure_id": "f1", "chart_type": "line",
             "series": "A", "x_value": 2.0, "y_value": 3.0, "confidence": 0.92},
            {"source_file": "a.pdf", "page": 1, "figure_id": "f1", "chart_type": "line",
             "series": "B", "x_value": 1.0, "y_value": 1.5, "confidence": 0.55},
        ],
        "tables": [], "validation": {},
    }
    path = tmp_path / "final" / "results_a.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def test_edit_records_correction_trail(tmp_path):
    session = ReviewSession.load(_final_json(tmp_path))
    session.edit(0, "y_value", 2.15, "OCR 刻度误差")
    session.edit(0, "series", "A-corrected", "系列归属修正")

    assert session.records[0]["y_value"] == 2.15
    assert len(session.corrections) == 2
    correction = session.corrections[0]
    assert correction.field == "y_value"
    assert correction.original_value == 2.0 and correction.corrected_value == 2.15
    assert correction.correction_reason == "OCR 刻度误差"


def test_delete_and_add(tmp_path):
    session = ReviewSession.load(_final_json(tmp_path))
    session.delete(1, "误检点")
    session.add({"series": "manual", "y_value": 9.9, "confidence": 1.0}, "漏检")

    assert session.deleted_indices == [1]
    effective = session.effective_records()
    assert len(effective) == 3  # 2 原有 - 1 删除 + 1 新增
    assert effective[-1]["series"] == "manual"
    assert any(c.field == "__delete__" for c in session.corrections)
    assert any(c.field == "__add__" for c in session.corrections)


def test_save_and_reload_corrections(tmp_path):
    final = _final_json(tmp_path)
    session = ReviewSession.load(final)
    session.edit(2, "error_type", "SD", "caption 明确写了 ±SD")
    session.delete(0, "重复")
    session.save()

    reloaded = ReviewSession.load(final)
    assert len(reloaded.corrections) == 2
    assert reloaded.deleted_indices == [0]
    assert reloaded.effective_records()[0]["x_value"] == 2.0


def test_low_confidence_filtering(tmp_path):
    session = ReviewSession.load(_final_json(tmp_path))
    assert session.low_confidence_indices() == [0, 2]  # 0.35 与 0.55 < 0.6


def test_stats(tmp_path):
    session = ReviewSession.load(_final_json(tmp_path))
    session.edit(0, "y_value", 2.1, "r")
    session.edit(0, "error_type", "SD", "r2")
    stats = session.stats()
    assert stats["total_corrections"] == 2
    assert stats["by_field"]["y_value"] == 1 and stats["by_field"]["error_type"] == 1
