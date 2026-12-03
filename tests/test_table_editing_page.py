from copy import deepcopy
from pathlib import Path

import pytest
from openpyxl import load_workbook
from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QTableWidgetSelectionRange

from app.gui.pages.table_page import TablePage
from app.workbench.project_store import load_project, save_project_pair
from app.workbench.session_undo import SessionUndo


@pytest.fixture
def working_table():
    folder = Path(__file__).resolve().parents[1]/'测试产物/人工验收/20261123_05_表格取数页编辑/原始副本'
    project = load_project(next(folder.glob('2026-8 *.sfeproj')))
    app = QApplication.instance() or QApplication([])
    page = TablePage(None, lambda: project)
    selected = project.targets[1]
    page.load_target(selected)
    undo = SessionUndo(project, lambda: {'target_id': selected.target_id, 'stage':'table'}, lambda *_: None)
    page.resize(1050, 620)
    page.show()
    app.processEvents()
    try:
        yield page, project, undo
    finally:
        page.close()
        undo.close()


def test_real_table_menu_deletes_physical_rows_and_columns_and_reopens(working_table, tmp_path):
    page, project, undo = working_table
    grid = page.grid
    other = deepcopy(project.targets[0].to_dict())
    assert '保留选中列' not in [b.text() for b in page.findChildren(QPushButton)]
    grid.selectAll()
    page.load_target(project.targets[0])
    QTest.keyClick(grid, Qt.Key.Key_Delete)
    assert project.targets[0].to_dict() == other
    page.load_target(project.targets[1])
    assert (grid.rowCount(), grid.columnCount()) == (13, 12)
    grid.selectRow(2)
    QTest.keyClick(grid, Qt.Key.Key_Delete)
    assert (grid.rowCount(), grid.columnCount()) == (12, 12)
    assert grid.item(2,1).text() == '2.0×' and grid.item(2,4).text() == '12.85'
    grid.selectColumn(9)
    whitespace_menu = page.edit_menu('column', -1, -1)
    assert all('删除' not in a.text() for a in whitespace_menu.actions())
    QTest.keyClick(grid, Qt.Key.Key_Delete)
    assert (grid.rowCount(), grid.columnCount()) == (12, 11)
    assert grid.item(0,9).text() == 'Fv/Fm'
    menu = page.edit_menu('cells', 2, 2)
    actions = {a.text(): a for a in menu.actions()}
    actions['在上方插入行'].trigger()
    assert (grid.rowCount(), grid.columnCount()) == (13,11) and grid.item(3,4).text() == '12.85'
    grid.setCurrentCell(2,4)
    grid.item(2,4).setText('9.75')
    assert grid.item(2,4).background().color().name() == '#ffffff'
    path, excel = save_project_pair(project, tmp_path/'rows.sfeproj')
    restored = load_project(path)
    page.load_target(restored.targets[1])
    assert grid.item(2,4).background().color().name() == '#ffffff'
    assert grid.item(2,4).text() == '9.75' and project.targets[0].to_dict() == other
    book = load_workbook(excel)
    assert book.active['E3'].value == 9.75 and book.active['J1'].value == 'Fv/Fm'
    book.close()


def test_real_table_bulk_paste_expands_undoes_and_all_delete_leaves_empty(working_table):
    page, project, undo = working_table
    grid = page.grid
    other = deepcopy(project.targets[0].to_dict())
    original = deepcopy(project.targets[1].table_cells)
    grid.setCurrentCell(0, 2)
    QApplication.clipboard().setText('A\tB')
    QTest.keyClick(grid, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    assert project.targets[1].table_cells == original and '粘贴未应用' in page.hint.text()
    # Bottom-right statistic spans columns 10/11. Paste a third column beyond it.
    grid.setCurrentCell(12, 10, QItemSelectionModel.ClearAndSelect)
    QApplication.clipboard().setText('*\t0\t5\r\n0.72\t0.01\t3.50')
    QTest.keyClick(grid, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    assert (grid.rowCount(), grid.columnCount()) == (14, 13)
    assert grid.item(13, 12).text() == '3.50' and grid.item(13,12).background().color().name() == '#ffffff'
    undo.undo()
    page.load_target(project.targets[1])
    assert project.targets[1].table_cells == original
    grid.setRangeSelected(QTableWidgetSelectionRange(1, 4, 2, 5), True)
    QTest.keyClick(grid, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert QApplication.clipboard().text().splitlines() == ['14.68\t1.03','13.08\t0.75']
    QTest.keyClick(grid, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClick(grid, Qt.Key.Key_Delete)
    assert (grid.rowCount(), grid.columnCount()) == (0,0)
    assert not project.targets[1].table_cells and project.targets[0].to_dict() == other
    undo.undo()
    page.load_target(project.targets[1])
    assert project.targets[1].table_cells == original


def test_real_table_can_type_into_empty_draft_and_drops_unused_dimensions(working_table):
    page, project, undo = working_table
    grid = page.grid
    page.load_target(project.targets[0])
    assert (grid.rowCount(), grid.columnCount()) == (0, 0)
    page.insert_rows(0)
    assert (grid.rowCount(), grid.columnCount()) == (2, 1)
    grid.item(1, 0).setText('0')
    assert grid.item(1, 0).text() == '0'
    grid.selectAll()
    QTest.keyClick(grid, Qt.Key.Key_Delete)
    QApplication.clipboard().setText('0')
    QTest.keyClick(grid, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    assert grid.item(1, 0).text() == '0' and grid.item(1,0).background().color().name() == '#ffffff'
    page.insert_column(1, '临时标题')
    assert grid.columnCount() == 2
    grid.setCurrentCell(1, 0, QItemSelectionModel.ClearAndSelect)
    QApplication.processEvents()
    assert grid.columnCount() == 1 and grid.item(1, 0).text() == '0'
    grid.item(1, 0).setText('')
    assert (grid.rowCount(), grid.columnCount()) == (0, 0)
    undo.undo()
    page.load_target(project.targets[0])
    assert grid.item(1, 0).text() == '0'
