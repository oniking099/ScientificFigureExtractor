"""Phase 13 导出测试：xlsx/csv/json 三格式。"""

from __future__ import annotations

import json
from pathlib import Path

from app.io.exporter import RECORD_COLUMNS, export_all, export_csv, export_json, export_xlsx
from app.models.schemas import DataRecord


def _record(index: int) -> DataRecord:
    return DataRecord(
        source_file="paper.pdf", page=1, figure_id=f"fig_figure{index}",
        panel_id="a" if index % 2 else "", chart_type="line",
        series=f"Series {index % 2}", category=f"Cat {index}",
        x_value=float(index), y_value=1.5 * index + 0.5,
        mean=1.5 * index, error=0.2, error_type="SD",
        confidence=0.9 if index % 3 else 0.4,
        source_bbox=(10.0, 20.0, 30.0, 40.0),
        raw_value={"px": 100.0, "py": 200.0}, normalized_value=1.5 * index,
    )


def test_export_json_roundtrip(tmp_path: Path):
    records = [_record(i) for i in range(3)]
    path = export_json(records, [], tmp_path / "out.json", validation={"issues": []})
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["record_count"] == 3
    assert data["records"][0]["series"] == "Series 0"
    assert data["records"][0]["error_type"] == "SD"


def test_export_csv_columns(tmp_path: Path):
    records = [_record(i) for i in range(2)]
    path = export_csv(records, tmp_path / "out.csv")
    lines = path.read_text(encoding="utf-8-sig").strip().splitlines()
    assert lines[0].split(",")[0] == "source_file"
    assert "paper.pdf" in lines[1]
    # 全部规格字段在列头（第三十四节）
    header = lines[0]
    for column in ("error_upper", "q1", "median", "outliers", "significance", "source_bbox"):
        assert column in header


def test_export_xlsx_keeps_chart_and_table_measurements_in_one_sheet(tmp_path: Path):
    from dataclasses import replace
    from openpyxl import load_workbook

    records = [
        replace(_record(1), figure_id="fig_figure7", series="Control", y_value=9.5,
                y_unit="umol.m-2.s-1", extra={"y_label": "Pn"}),
        replace(_record(2), figure_id="Fig. 8", y_value=731,
                extra={"y_label": "Chlorophyll"}),
    ]
    tables = [{
        "cells": [
            {"row": 0, "col": 0, "text": "Treatment", "is_header": True},
            {"row": 0, "col": 1, "text": "gs (umol.m-2.s-1)", "is_header": True},
            {"row": 1, "col": 0, "text": "Control", "is_header": False},
            {"row": 1, "col": 1, "text": "10.2", "is_header": False},
        ],
        "header_rows": 1, "table_id": "tab_table12", "n_rows": 2, "n_cols": 2,
    }]
    validation = {"issues": [{"level": "WARNING", "code": "X_DUPLICATE", "message": "x 重复"}]}
    path = export_xlsx(records, tables, tmp_path / "out.xlsx", validation)
    workbook = load_workbook(path)
    try:
        assert workbook.sheetnames == ["Sheet1"]
        sheet = workbook.active
        assert sheet["A1"].value == "A&GS from fig7 and Table12"
        rows = list(sheet.values)[4:]
        assert any(9.5 in row and "Control" in row for row in rows)
        assert any(10.2 in row and "Control" in row for row in rows)
        assert all(731 not in row for row in rows)
    finally:
        workbook.close()


def test_export_all_three_formats(tmp_path: Path):
    records = [_record(0)]
    paths = export_all(records, [], tmp_path)
    assert Path(paths["xlsx"]).exists()
    assert Path(paths["csv"]).exists()
    assert Path(paths["json"]).exists()


def test_record_columns_complete():
    """规格第三十四节全部字段都在导出列中。"""
    required = {
        "source_file", "page", "figure_id", "panel_id", "table_id", "chart_type",
        "series", "category", "x", "x_value", "x_unit", "y", "y_unit",
        "mean", "error", "error_type",
        "q1", "median", "q3", "lower", "upper", "outliers",
        "significance", "confidence", "source_bbox", "raw_value", "normalized_value",
    }
    assert required == set(RECORD_COLUMNS)
