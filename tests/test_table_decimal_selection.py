from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QItemSelectionModel
from PySide6.QtWidgets import QApplication

from app.gui.pages.table_page import TablePage
from app.tables.selected_view import edited_observations
from app.workbench.models import ExtractionTarget, WorkbenchProject
from app.workbench.project_store import load_project, save_project
from app.workbench.session_undo import SessionUndo


def format_selection(page, origin="cells"):
    menu = page.edit_menu(origin, page.grid.currentRow(), page.grid.currentColumn())
    actions = {action.text(): action for action in menu.actions()}
    assert "保留小数" in actions
    assert actions["保留小数"].isEnabled()
    actions["保留小数"].trigger()


def test_project_11_decimal_selection_preserves_source_undo_copy_and_reopen(tmp_path):
    fixture = (Path(__file__).resolve().parents[1] / "测试产物/人工验收" /
               "20261125_02_表格竖排与工程11/原始证据/11")
    project = load_project(next(fixture.glob("*.sfeproj")))
    target = project.targets[0]
    source = deepcopy(target.table_cells)
    app = QApplication.instance() or QApplication([])
    page = TablePage(None, lambda: project)
    page.load_target(target)
    grid = page.grid
    grid.item(1, 2).setText("1.2004")
    grid.item(2, 2).setText("-2.3455")
    grid.setCurrentCell(1, 2, QItemSelectionModel.ClearAndSelect)
    undo = SessionUndo(project, lambda: {"target_id": target.target_id, "stage": "table"}, lambda *_: None)
    try:
        format_selection(page)
        assert grid.item(1, 2).text() == "1.20" and grid.item(2, 2).text() == "-2.3455"
        assert grid.selected_cells() == [(1, 2)]
        grid.copy_selection()
        assert app.clipboard().text() == "1.20"
        obs = next(item for item in edited_observations(target) if item.value == 1.2004)
        assert obs.value_decimal and not obs.error_decimal

        undo.undo()
        page.load_target(project.targets[0])
        assert grid.item(1, 2).text() == "1.2004"
        undo.redo()
        page.load_target(project.targets[0])
        assert grid.item(1, 2).text() == "1.20"

        grid.selectColumn(2)
        format_selection(page, "column")
        assert grid.item(2, 2).text() == "-2.346"
        grid.setCurrentCell(1, 2, QItemSelectionModel.ClearAndSelect)
        app.clipboard().setText("5.12009")
        grid.paste_selection()
        assert grid.item(1, 2).text() == "5.12"
        saved = load_project(save_project(project, tmp_path / "project11.sfeproj"))
        page.load_target(saved.targets[0])
        assert (grid.item(1, 2).text(), grid.item(2, 2).text()) == ("5.12", "-2.346")
        values = [obs.value for obs in edited_observations(saved.targets[0]) if obs.value_decimal]
        assert values == [5.12009, -2.3455]
        assert saved.targets[0].table_cells == source
    finally:
        page.close()
        undo.close()


def test_whole_table_marks_only_quantities_including_condition_only_rows():
    headings = [("n(leaves)", "identifier"), ("Sample ID", "custom"), ("Treatment", "identifier"),
                ("Date", "custom"), ("Dose (mg/L)", "identifier"), ("gs", "value"), ("Gs-error", "error")]
    cells = [dict(row=0, col=col, text=title, table_role=role, row_role="header")
             for col, (title, role) in enumerate(headings)]
    for header in cells[-2:]:
        header["pair_id"] = "gs"
    cells.extend([dict(row=2, col=col, text=value, row_role="observation") for col, value in
                  enumerate([5, "007", 2, "20261202", "4.0004", 1.2345, "0.0005"])])
    cells[-1].update(needs_review=True, raw_text="0.0005")
    cells.extend([dict(row=3, col=0, text=12), dict(row=3, col=4, text=0.1235)])
    target = ExtractionTarget(kind="table", figure_no="Table 1", table_output={"cells": deepcopy(cells)})
    project = WorkbenchProject(targets=[target])
    app = QApplication.instance() or QApplication([])
    page = TablePage(None, lambda: project)
    page.load_target(target)
    try:
        page.grid.selectAll()
        format_selection(page)
        assert [page.grid.item(1, col).text() for col in range(7)] == [
            "5.00", "007", "2", "20261202", "4.00", "1.235", "0.0005"]
        assert page.grid.item(2, 4).text() == "0.124"
        stored = target.table_output["cells"]
        assert {(c["row"], c["col"]) for c in stored if c.get("decimal_display")} == {
            (2, 0), (2, 4), (2, 5), (3, 0), (3, 4)}
        assert [{k: v for k, v in c.items() if k != "decimal_display"} for c in stored] == cells
        measured, condition_only = edited_observations(target)
        assert measured.value == 1.2345 and measured.value_decimal and not measured.error_decimal
        assert measured.n_decimal and measured.condition_decimals == (False, False, False, True)
        assert condition_only.keep_row and condition_only.n_decimal
        assert condition_only.condition_decimals == (False, False, False, True)
    finally:
        page.close()

    # A column typed by the operator can still carry the older "identifier"
    # role even though its actual contents are quantities.
    archive = (Path(__file__).resolve().parents[1] / '测试产物/人工验收'
               / '20261202_01_表格保留小数与工程125纵轴/原始证据/1221保存件')
    project = load_project(next(archive.glob('*.sfeproj')))
    target = next(t for t in project.targets if t.kind == 'table')
    page = TablePage(None, lambda: project)
    page.load_target(target)
    try:
        col = next(c for c in range(page.grid.columnCount()) if page.grid.horizontalHeaderItem(c).text() == 'A-error')
        page.grid.setCurrentCell(2, col, QItemSelectionModel.ClearAndSelect)
        app.clipboard().setText('0.234567')
        page.grid.paste_selection()
        format_selection(page)
        page.grid.copy_selection()
        assert page.grid.item(2, col).text() == app.clipboard().text() == '0.235'
        saved = next(c for c in target.table_output['cells'] if c['row'] == 2 and c['col'] == col)
        assert saved['decimal_display'] and float(saved['input_text']) == .234567
    finally:
        page.close()
