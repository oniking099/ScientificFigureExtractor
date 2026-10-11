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


def test_export_xlsx_sheets_and_highlight(tmp_path: Path):
    from openpyxl import load_workbook

    records = [_record(i) for i in range(4)]
    tables = [{
        "cells": [
            {"row": 0, "col": 0, "text": "Treatment", "is_header": True},
            {"row": 0, "col": 1, "text": "Value", "is_header": True},
            {"row": 1, "col": 0, "text": "Control", "is_header": False},
            {"row": 1, "col": 1, "text": "10.2", "is_header": False},
        ],
        "header_rows": 1, "table_id": "t1", "n_rows": 2, "n_cols": 2,
    }]
    validation = {"issues": [{"level": "WARNING", "code": "X_DUPLICATE", "message": "x 重复"}]}
    path = export_xlsx(records, tables, tmp_path / "out.xlsx", validation)
    workbook = load_workbook(path)
    assert "数据" in workbook.sheetnames
    assert "表1" in workbook.sheetnames
    assert "校验" in workbook.sheetnames
    sheet = workbook["数据"]
    assert sheet.cell(row=1, column=1).value == "source_file"
    assert sheet.cell(row=2, column=1).value == "paper.pdf"
    # 表格 sheet 内容
    table_sheet = workbook["表1"]
    assert table_sheet.cell(row=1, column=1).value == "Treatment"
    assert table_sheet.cell(row=2, column=2).value == "10.2"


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
        "mean", "error", "error_upper", "error_lower", "error_type",
        "q1", "median", "q3", "lower", "upper", "outliers",
        "significance", "confidence", "source_bbox", "raw_value", "normalized_value",
    }
    assert required == set(RECORD_COLUMNS)
