from copy import deepcopy

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QAbstractItemView, QTableWidgetItem, QTableWidgetSelectionRange

from app.gui.review.review_window import ReviewWindow
from app.gui.widgets.editable_table import EditableTable
from app.review.correction_model import ReviewSession
from app.workbench.project_store import load_project, save_project_pair
from tests.test_table_editing_page import working_table


def double_click_handle(table, bottom, right):
    cell = table.visualRect(table.model().index(bottom, right))
    point = cell.bottomRight() - QPoint(2, 2)
    # Windows delivers the first press/release before the double-click event.
    QTest.mouseClick(table.viewport(), Qt.LeftButton, Qt.NoModifier, point)
    QTest.mouseDClick(table.viewport(), Qt.LeftButton, Qt.NoModifier, point)
    QTest.mouseRelease(table.viewport(), Qt.LeftButton, Qt.NoModifier, point)
    QApplication.processEvents()


def test_single_fill_uses_full_precision_and_last_zero_across_all_columns():
    app = QApplication.instance() or QApplication([])
    grid = EditableTable(8, 4)
    grid.resize(580, 360)
    grid.show()
    try:
        value = QTableWidgetItem('1.23')
        value.setData(grid.COPY_VALUE, 1.234567)
        grid.setItem(0, 2, value)
        locked = QTableWidgetItem('锁定')
        locked.setFlags(locked.flags() & ~Qt.ItemIsEditable)
        grid.setItem(2, 2, locked)
        zero = QTableWidgetItem()
        zero.setData(Qt.EditRole, 0)
        grid.setItem(5, 0, zero)
        grid.setRowHidden(5, True)
        grid.setColumnHidden(0, True)
        grid.setItem(7, 3, QTableWidgetItem('   '))
        grid.setCurrentCell(0, 2)
        app.processEvents()
        grid.setEditTriggers(QAbstractItemView.NoEditTriggers)
        double_click_handle(grid, 0, 2)
        assert grid.item(1, 2) is None
        grid.setEditTriggers(QAbstractItemView.DoubleClicked)
        double_click_handle(grid, 0, 2)
        assert [grid.item(r, 2).text() if grid.item(r, 2) else None for r in range(8)] == [
            '1.23', '1.234567', '锁定', '1.234567', '1.234567', '1.234567', None, None]
    finally:
        grid.close()


def test_real_table_multicolumn_fill_saves_and_undoes_together(working_table, tmp_path):
    page, project, undo = working_table
    grid = page.grid
    before = deepcopy(project.targets[1].table_output)
    grid.setRowHidden(3, True)
    grid.clearSelection()
    grid.setRangeSelected(QTableWidgetSelectionRange(1, 3, 2, 4), True)
    double_click_handle(grid, 2, 4)
    assert [grid.item(3, c).text() for c in (3, 4)] == ['14.68', '1.03']
    assert [grid.item(4, c).text() for c in (3, 4)] == ['13.08', '0.75']
    path, _ = save_project_pair(project, tmp_path/'filled.sfeproj')
    restored = load_project(path)
    page.load_target(restored.targets[1])
    assert grid.item(9, 3).text() == '14.68'
    undo.undo()
    page.load_target(project.targets[1])
    assert grid.item(3, 3).text() == '12.85' and grid.item(4, 4).text() == '0.22'
    assert project.targets[1].table_output == before


def test_review_fill_records_one_reason_and_undoes_all_rows(monkeypatch):
    app = QApplication.instance() or QApplication([])
    requests = []

    def reason(*args):
        requests.append(args)
        return '已核对', True

    monkeypatch.setattr('app.gui.review.review_window.QInputDialog_text', reason)
    session = ReviewSession(records=[{'series': name, 'y_value': i} for i, name in enumerate(('甲', '乙', '丙'))])
    window = ReviewWindow(session)
    window.show()
    try:
        grid = window.table
        col = next(i for i, (key, _) in enumerate(window.columns) if key == 'series')
        grid.setCurrentCell(0, col)
        app.processEvents()
        double_click_handle(grid, 0, col)
        assert [r['series'] for r in session.records] == ['甲', '甲', '甲']
        assert len(requests) == 1 and [c.correction_reason for c in session.corrections] == ['已核对'] * 2
        QTest.keyClick(grid, Qt.Key_Z, Qt.ControlModifier)
        assert [r['series'] for r in session.records] == ['甲', '乙', '丙']
        assert not session.corrections
    finally:
        window.close()
