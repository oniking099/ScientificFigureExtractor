"""Scientific Excel output, checked against source observations after reopening the XLSX."""
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook

from app.io.exporter import export_paper_workbook
from app.workbench.models import AxisGroup, DataPoint, ExtractionTarget, Panel, Series, WorkbenchProject
from app.workbench.project_store import load_project, save_project_pair


ARCHIVE = (Path(__file__).resolve().parents[1] / "测试产物" / "人工验收" /
           "20261124_04_图表统一保存格式" / "原始副本")
FLUX = "umol.m-2.s-1"
ENGELA = [
    ("Ambient air", "07", 7.90243130270053, .959660678982161, 70334.655035686, 8219.97531962632),
    ("Elevated o3", "07", 4.5845911107908, .933928672819485, 41028.5487708168, 8595.27405659466),
    ("Ambient air", "09", 4.76722451585005, .440265295846523, 83291.0388580492, 6835.91450842344),
    ("Elevated o3", "09", 3.24527947368963, .562575464395245, 54910.3885804917, 8093.93272857392),
]
LABAN = [
    ("NCo376", "Control", (489310, 190660, 136020)),
    ("NCo376", "O₃", (371750, 348000, 175950)),
    ("NCo376", "CO₂", (577880, 280160, 209100)),
    ("NCo376", "O₃ + CO₂", (687630, 142290, 107800)),
    ("N31", "Control", (247780, 138430, 117850)),
    ("N31", "O₃", (247060, 156580, 102880)),
    ("N31", "CO₂", (163500, 98870, 121230)),
    ("N31", "O₃ + CO₂", (186630, 110880, 118780)),
]


def read_sheet(path):
    book = load_workbook(path)
    try:
        assert book.sheetnames == ["Sheet1"]
        sheet = book.active
        assert all(cell.comment is None for row in sheet for cell in row)
        with ZipFile(path) as package:
            assert not any("comment" in part.lower() or part.lower().endswith(".vml") for part in package.namelist())
        assert all(cell.column == 1 and cell.row == 1 or cell.column >= 3 and cell.row >= 4
                   for row in sheet for cell in row if cell.value is not None)
        return sheet["A1"].value, [tuple(row[2:]) for row in list(sheet.values)[3:]]
    finally:
        book.close()


def test_engela_all_values_errors_and_second_save(tmp_path):
    source = ARCHIVE / "2026-1 Engela_STE_2021.sfeproj"
    original = load_project(source)
    path, xlsx = save_project_pair(original, tmp_path / source.name)
    title, rows = read_sheet(xlsx)
    assert title == "A&GS from fig6"
    assert rows[0] == ("n(leaves)", "treatment", "month", f"Asat({FLUX})", "Asat-error", f"Gsw({FLUX})", "Gsw-error")
    assert len(rows[1:]) == 4
    for row, expected in zip(rows[1:], ENGELA):
        assert row[:3] == (3, expected[0], int(expected[1]))
        assert row[3:] == pytest.approx(expected[2:], rel=1e-12)
    book = load_workbook(xlsx)
    try:
        from app.gui.dialogs.workbook_preview import _sheet_text
        for index, expected in enumerate(ENGELA, 5):
            sample, month = book.active[f"C{index}"], book.active[f"E{index}"]
            assert (sample.data_type, sample.number_format) == ("n", "General")
            assert (month.data_type, month.number_format, _sheet_text(month)) == ("n", "00", expected[1])
    finally:
        book.close()
    _, again = save_project_pair(load_project(path), path)
    assert read_sheet(again) == (title, rows)


def test_laban_wide_source_table_all_weeks_and_varieties(tmp_path):
    source = ARCHIVE / "2026-10 Laban TL et al.2026.sfeproj"
    project = load_project(source)
    _, xlsx = save_project_pair(project, tmp_path / source.name)
    title, rows = read_sheet(xlsx)
    assert title == "A&GS from Table3"
    assert rows[0] == ("n(leaves)", "品种", "处理方式", "Week", f"Gs({FLUX})")
    expected = [(None, variety, group, week, number) for variety, group, values in LABAN
                for week, number in zip(("W13", "W21", "W32"), values)]
    from app.tables.selected_view import selected_table_view
    from app.tables.numeric_export import visible_table_value
    grid = selected_table_view(project, project.targets[0]).table_cells
    by_position = {(c["row"], c["col"]): visible_table_value(c) for c in grid}
    assert [tuple(by_position.get((r, c)) for c in range(5)) for r in range(25)] == rows
    assert len(rows[1:]) == len(expected)
    for row, want in zip(rows[1:], expected):
        assert row[:-1] == want[:-1]
        assert row[-1] == pytest.approx(want[-1], rel=1e-12)


def chart(metric, unit, records, number="Fig. 1"):
    axis = AxisGroup(role="y", label=metric, unit=unit)
    points = [DataPoint(y_value=v, error=error, extra={"table_values": {"series": treatment}})
              for treatment, v, error in records]
    series = Series(axis_group_id=axis.group_id, points=points)
    panel = Panel(axis_groups=[axis], series=[series], point_table={"deleted": ["x_value"]})
    return ExtractionTarget(kind="chart", figure_no=number, panels=[panel])


def table(headers, values, number="Table 2"):
    cells = [dict(row=0, col=c, text=title, table_role=role, **meta)
             for c, (title, role, meta) in enumerate(headers)]
    for r, row in enumerate(values, 1):
        cells.extend(dict(row=r, col=c, text=value) for c, value in enumerate(row))
    return ExtractionTarget(kind="table", figure_no=number, table_header_rows=1, table_cells=cells)


def test_numeric_conditions_and_literal_sample_codes(tmp_path):
    target = table([
        ("n", "identifier", {}), ("样品编号", "identifier", {}), ("暴露浓度", "identifier", {}),
        ("treatment", "identifier", {}), ("gs", "value", {"pair_id": "g"}),
        ("gs-error", "error", {"pair_id": "g"}),
    ], [("1", "001", "1.25", "=Ambient", 1.0, 0),
        ("7–9", "12345678901234567", "-2", "O₃", 1.125, None),
        ("3", "004", "0", "1", 0, 0)])
    path = export_paper_workbook(WorkbenchProject(targets=[target]), tmp_path / "types.xlsx")
    _, rows = read_sheet(path)
    assert rows[1] == (1, "001", 1.25, "=Ambient", 1, 0)
    assert rows[2] == ("7–9", "12345678901234567", -2, "O₃", 1.125, None)
    assert rows[3] == (3, "004", 0, 1, 0, 0)
    book = load_workbook(path)
    try:
        sheet = book.active
        assert [c.data_type for c in sheet[5][2:]] == ["n", "s", "n", "s", "n", "n"]
        assert sheet["G5"].number_format == sheet["C5"].number_format == "General"
        assert sheet["D5"].number_format == "@"
    finally:
        book.close()
    with ZipFile(path) as package:
        xml = ElementTree.fromstring(package.read("xl/worksheets/sheet1.xml"))
        ignored = xml.findall(".//{*}ignoredError")
        refs = {ref for node in ignored if node.get("numberStoredAsText") == "1"
                for ref in node.get("sqref").split()}
        assert refs in ({"D5:D7"}, {"D5", "D6", "D7"})
        assert xml.find(".//{*}c[@r='G5']/{*}v").text == "1"


def test_mixed_sources_match_conditions_not_positions(tmp_path):
    figure = chart("A", FLUX, [("Air", 12, None), ("Ozone", 9, None), ("Only A", 8, 1)])
    figure.caption = "Measurements on leaves (n = 3 plots per treatment)."
    panel = figure.panels[0]
    panel.point_table["custom_columns"] = [{"id": "custom:err", "name": "A-error"}]
    panel.series[0].points[0].extra["table_values"]["custom:err"] = 0
    tab = table([("treatments", "identifier", {}), ("gs", "value", {"source_unit": "mmol/m2/s"})],
                [("Ozone", .2), ("Only gs", .3), ("Air", .4)])
    paper = WorkbenchProject(targets=[figure, tab, ExtractionTarget(kind="chart", figure_no="Fig. 99")])
    title, rows = read_sheet(export_paper_workbook(paper, tmp_path / "mixed.xlsx"))
    assert title == "A&GS from fig1 and Table2"
    assert rows[0] == ("n(leaves)", "treatment", f"A({FLUX})", "A-error", f"Gs({FLUX})")
    assert [r[:4] for r in rows[1:]] == [(None, "Air", 12, 0), (None, "Ozone", 9, None),
                                           (None, "Only A", 8, 1), (None, "Only gs", None, None)]
    assert rows[3][-1] is None
    assert [rows[i][-1] for i in (1, 2, 4)] == pytest.approx([400, 200, 300])


def test_duplicate_keys_and_mixed_units_preserve_each_numeric_value(tmp_path):
    fields = [("treatment", "identifier", {}), ("n", "identifier", {}), ("A", "value", {"source_unit": FLUX})]
    first = table(fields, [("repeated", 3, 1), ("repeated", 3, 2), ("conflict", 2, 3)])
    fields[-1] = ("gs", "value", {"source_unit": "cm/s"})
    second = table(fields, [("repeated", 3, .1), ("conflict", 4, .4)], number="Table 3")
    third = chart("gs", FLUX, [("other", 4, 0)], number="Fig. S1")
    path = export_paper_workbook(WorkbenchProject(targets=[first, second, third]), tmp_path / "units.xlsx")
    title, rows = read_sheet(path)
    assert title == "A&GS from Table2 and Table3 and figS1"
    assert len(rows) == 7 and rows[0][:3] == ("n(leaves)", "treatment", f"A({FLUX})")
    assert [r[:3] for r in rows[1:4]] == [(3, "repeated", 1), (3, "repeated", 2), (2, "conflict", 3)]
    assert [r[3:] for r in rows[4:]] == [(.1, None), (.4, None), (4, 0)]
    book = load_workbook(path)
    try:
        assert "cm/s" in book.active["F8"].number_format
        assert FLUX in book.active["F10"].number_format
    finally:
        book.close()


def test_wide_table_expands_each_group_before_the_next_group(tmp_path):
    first = {"pair_id": "week1", "source_unit": "mmol/m2/s"}
    second = {"pair_id": "week2", "source_unit": "mmol/m2/s"}
    wide = table([
        ("treatment", "identifier", {}), ("treatment", "identifier", {}),
        ("gs (W13)", "value", first), ("gs (W13)-sd", "error", first),
        ("gs (W21)", "value", second), ("gs (W21)-se", "error", second),
    ], [("N1", "Control", .4, 0, .25, .1), ("N2", "O₃", .3, None, .15, .05)])
    title, rows = read_sheet(export_paper_workbook(WorkbenchProject(targets=[wide]), tmp_path / "weeks.xlsx"))
    assert title == "A&GS from Table2"
    assert rows[0] == ("n(leaves)", "treatment", "treatment", "Week", f"Gs({FLUX})", "Gs-error")
    assert rows[1:] == [(None, "N1", "Control", "W13", 400, 0),
                        (None, "N1", "Control", "W21", 250, 100),
                        (None, "N2", "O₃", "W13", 300, None),
                        (None, "N2", "O₃", "W21", 150, 50)]
