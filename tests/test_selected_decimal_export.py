from copy import deepcopy
from pathlib import Path

from openpyxl import Workbook, load_workbook

from app.gui.dialogs.workbook_preview import _sheet_text
from app.io.exporter import export_paper_workbook, preview_user_sheet
from app.io.paper_sheet import write_paper_sheet
from app.workbench.models import ExtractionTarget, WorkbenchProject
from app.workbench.project_store import load_project, save_project_pair


def _saved_cells(path):
    book = load_workbook(path)
    try:
        return {cell.coordinate: (cell.value, cell.data_type, cell.number_format, _sheet_text(cell))
                for row in book.active for cell in row if cell.value is not None}
    finally:
        book.close()


def test_project125_rounds_selected_excel_cells_after_unit_conversion(tmp_path):
    archive = (Path(__file__).resolve().parents[1] / "测试产物" / "人工验收" /
               "20261202_01_表格保留小数与工程125纵轴" / "原始证据")
    source = next(archive.glob("*.sfeproj"))
    project = load_project(source)
    before = _saved_cells(export_paper_workbook(project, tmp_path / "before.xlsx"))
    first, second = project.targets[0].panels[:2]
    sample_key = first.point_table["custom_columns"][0]["id"]
    first.point_table["decimal_display_cells"] = {"pt-15cf8419": [sample_key, "x_value", "y_value"]}
    second.point_table["decimal_display_cells"] = {"pt-071246e9": ["y_value", "error"]}
    path, workbook = save_project_pair(project, tmp_path / source.name)
    actual = _saved_cells(workbook)

    # The second panel stores mol and the exported column uses µmol. These
    # expected decimals come from the archived unrounded point and its unit.
    formatted = {
        "C5": (7, "n", "0.00", "7.00"),
        "E5": (9.488, "n", "0.000", "9.488"),
        "G5": (7.498, "n", "0.000", "7.498"),
        "I21": (-152267.428, "n", "0.000", "-152267.428"),
        "J21": (242240.455, "n", "0.000", "242240.455"),
    }
    assert actual == {**before, **formatted}
    reopened = load_project(path)
    second_point = next(p for s in reopened.targets[0].panels[1].series for p in s.points
                        if p.point_id == "pt-071246e9")
    assert (second_point.y_value, second_point.error) == (-0.15226742802133852, 0.24224045533989447)
    preview = preview_user_sheet(reopened)
    assert preview["rows"][0][:3] == [7, "NF+", 9.488]
    block = preview["blocks"][0]
    sample_cell = block.rows[1][block.fields.index(sample_key)]
    assert sample_cell.text == "7.00"
    assert block.rows[1][block.fields.index("y_value")].value == 7.498294276445671


def test_materialized_table_format_survives_duplicates_and_keeps_raw_condition_pairing(tmp_path):
    headers = [
        ("n", "identifier"), ("样本编号", "identifier"), ("Dose", "identifier"),
        ("A", "value"), ("A-error", "error"),
    ]
    cells = [dict(row=0, col=col, text=title, table_role=role,
                  **({"pair_id": "A", "family": "extra:a"} if col >= 3 else {}))
             for col, (title, role) in enumerate(headers)]
    cells += [dict(row=1, col=col, text=text, **({"decimal_display": True} if col != 1 else {}))
              for col, text in enumerate((4, "007", "0.123440000000012345", 1.2004, -0.0005))]
    cells[-2].update(source_key="same-printed-mean", excel_unit="cm/s", source_unit="cm/s")
    cells[-1].update(source_unit="cm/s")
    selected = ExtractionTarget(kind="table", figure_no="Table 1", table_output={"cells": cells, "header_rows": 1})
    project = WorkbenchProject(targets=[selected])
    single = _saved_cells(export_paper_workbook(project, tmp_path / "single.xlsx"))
    assert single["F5"] == (1.2, "n", '0.00" cm/s"', "1.20 cm/s")
    assert single["G5"] == (-0.001, "n", "0.000", "-0.001")
    assert single["D5"] == ("007", "s", "@", "007")
    assert single["E5"] == (0.123, "n", "0.000", "0.123")
    assert single["C5"] == (4, "n", "0.00", "4.00")

    # An earlier overlapping crop with the same source key gets deduplicated.
    duplicate_cells = deepcopy(cells)
    for cell in duplicate_cells:
        cell.pop("decimal_display", None)
    duplicate = ExtractionTarget(kind="table", figure_no="Table 1",
                                 table_output={"cells": duplicate_cells, "header_rows": 1})
    # A distinct condition rounds to the same visible dose as the selected row.
    other_cells = [dict(c) for c in duplicate_cells if c["col"] != 4]
    other_cells[3].update(text="Gs", pair_id="Gs", family="extra:gs")
    other_cells[-2].update(text="0.123450000000012345", decimal_display=True)
    other_cells[-1].update(text=2.98765, source_key="other-printed-mean")
    other = ExtractionTarget(kind="table", figure_no="Table 2",
                             table_output={"cells": other_cells, "header_rows": 1})
    project.targets = [duplicate, selected, other]
    mixed = _saved_cells(export_paper_workbook(project, tmp_path / "mixed.xlsx"))
    assert mixed["C5"] == single["C5"] and mixed["D5"] == single["D5"]
    assert mixed["E5"] == mixed["E6"] == (0.123, "n", "0.000", "0.123")
    assert mixed["F5"] == (1.2, "n", "0.00", "1.20")
    assert mixed["G5"] == single["G5"]
    assert mixed["H6"][:3] == (2.98765, "n", "General")
    assert "H5" not in mixed and "F6" not in mixed and "F7" not in mixed

    keys = {}
    preview = Workbook()
    try:
        write_paper_sheet(preview, project, decimal_keys=keys)
    finally:
        preview.close()
    assert (5, 3) in keys and (5, 4) not in keys and (5, 8) not in keys
    project.export_overrides["decimal_summary_cells"] = [keys[6, 8]]
    project.targets = [other, duplicate, selected]
    reordered = _saved_cells(export_paper_workbook(project, tmp_path / "reordered.xlsx"))
    assert reordered["H5"] == (2.988, "n", "0.000", "2.988") and "H6" not in reordered
