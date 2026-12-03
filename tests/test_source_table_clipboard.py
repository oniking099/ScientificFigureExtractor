import csv
import io

from PySide6.QtCore import QPoint, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QAbstractButton, QApplication, QTableWidgetItem,
                               QTableWidgetSelectionRange)

from app.gui.widgets.source_table_grid import SourceTableGrid


def test_merged_rectangle_keyboard_context_copy_and_expanding_paste():
    app = QApplication.instance() or QApplication([])
    grid = SourceTableGrid(3, 3)
    grid.resize(500, 220)
    grid.hideRow(0)
    grid.setHorizontalHeaderLabels(['甲', '乙', '丙'])
    grid.setSpan(1, 0, 1, 2)
    grid.setItem(1, 0, QTableWidgetItem('含\t引号"'))
    grid.setItem(1, 1, QTableWidgetItem('被合并格覆盖'))
    grid.setItem(1, 2, QTableWidgetItem('0'))
    grid.setItem(2, 1, QTableWidgetItem('01.000'))
    grid.setItem(2, 2, QTableWidgetItem('两\n行'))
    batches = []
    grid.paste_requested.connect(batches.append)
    grid.show()
    app.processEvents()
    try:
        grid.setRangeSelected(QTableWidgetSelectionRange(1, 0, 2, 2), True)
        point = grid.visualRect(grid.model().index(2, 1)).center()
        QTest.mouseClick(grid.viewport(), Qt.RightButton, Qt.NoModifier, point)
        def copy_from_menu():
            menu = app.activePopupWidget()
            action = next(a for a in menu.actions() if a.text().startswith('复制'))
            action.trigger()
            menu.close()
        QTimer.singleShot(0, copy_from_menu)
        app.sendEvent(grid.viewport(), QContextMenuEvent(QContextMenuEvent.Mouse, point,
                                                        grid.viewport().mapToGlobal(point)))
        copied = app.clipboard().text()
        assert list(csv.reader(io.StringIO(copied), delimiter='\t')) == [
            ['含\t引号"', '', '0'], ['', '01.000', '两\n行']]
        QTest.mouseClick(grid.viewport(), Qt.LeftButton, Qt.NoModifier,
                         grid.visualRect(grid.model().index(2, 2)).center())
        QTest.keyClick(grid, Qt.Key_V, Qt.ControlModifier)
        assert batches == [[(2, 2, '含\t引号"'), (2, 3, ''), (2, 4, '0'),
                            (3, 2, ''), (3, 3, '01.000'), (3, 4, '两\n行')]]
        QTest.mouseClick(grid.viewport(), Qt.LeftButton, Qt.NoModifier,
                         grid.visualRect(grid.model().index(1, 0)).center())
        QTest.keyClick(grid, Qt.Key_C, Qt.ControlModifier)
        assert list(csv.reader(io.StringIO(app.clipboard().text()), delimiter='\t')) == [['含\t引号"', '']]
        app.clipboard().setText('甲\t0\t丙')
        QTest.keyClick(grid, Qt.Key_V, Qt.ControlModifier)
        assert batches[-1] == [(1, 0, '甲'), (1, 1, '0'), (1, 2, '丙')]
        grid.clearSelection()
        grid.setRangeSelected(QTableWidgetSelectionRange(1, 2, 2, 2), True)
        app.clipboard().setText('000')
        QTest.keyClick(grid, Qt.Key_V, Qt.ControlModifier)
        assert batches[-1] == [(1, 2, '000'), (2, 2, '000')]
    finally:
        grid.close()


def test_double_click_header_dividers_fit_edited_columns_and_wrapped_rows():
    app = QApplication.instance() or QApplication([])
    grid = SourceTableGrid(4, 3)
    grid.resize(900, 500)
    grid.setHorizontalHeaderLabels(['A', 'B', 'C'])
    grid.horizontalHeader().setSectionsMovable(True)
    grid.setSpan(1, 0, 1, 2)
    grid.setItem(1, 0, QTableWidgetItem('合并'))
    grid.setItem(0, 0, QTableWidgetItem('Data value ABC'))
    grid.show()
    app.processEvents()
    def double_click(header, section, *, edge=True):
        offset = header.sectionSize(section) - 1 if edge else header.sectionSize(section) // 2
        point = header.sectionViewportPosition(section) + offset
        pos = QPoint(point, 8) if header.orientation() == Qt.Horizontal else QPoint(8, point)
        QTest.mouseMove(header.viewport(), pos)
        QTest.mouseDClick(header.viewport(), Qt.LeftButton, Qt.NoModifier, pos)
        QTest.mouseRelease(header.viewport(), Qt.LeftButton, Qt.NoModifier, pos)
        app.processEvents()
    try:
        h, v = grid.horizontalHeader(), grid.verticalHeader()
        rename = []
        h.sectionDoubleClicked.connect(rename.append)
        grid.setColumnWidth(0, 35)
        double_click(h, 0)
        wide = grid.columnWidth(0)
        assert wide > 35 and not rename
        font = grid.font()
        font.setPointSizeF(font.pointSizeF() * 1.5)
        grid.item(0, 0).setFont(font)
        double_click(h, 0)
        assert grid.columnWidth(0) > wide
        grid.item(0, 0).setText('1')
        double_click(h, 0)
        assert grid.columnWidth(0) < wide and not rename
        grid.horizontalHeaderItem(0).setText('Long column heading')
        double_click(h, 0)
        assert grid.columnWidth(0) >= h.sectionSizeHint(0) and not rename
        double_click(h, 0, edge=False)
        assert rename == [0]
        grid.item(1, 0).setText('合并的长标题 ' * 20)
        grid.setColumnWidth(0, 75)
        grid.setColumnWidth(1, 75)
        grid.setRowHeight(1, 22)
        double_click(v, 1)
        tall = grid.rowHeight(1)
        assert tall > 22
        grid.setColumnWidth(1, 350)
        double_click(v, 1)
        assert grid.rowHeight(1) < tall
        grid.item(1, 0).setText('one\ntwo\nthree')
        double_click(v, 1)
        multiline = grid.rowHeight(1)
        grid.item(1, 0).setText('one')
        double_click(v, 1)
        assert grid.rowHeight(1) < multiline
    finally:
        grid.close()


def test_header_gestures_corner_and_cell_selection_keep_distinct_delete_intent():
    app = QApplication.instance() or QApplication([])
    grid = SourceTableGrid(5, 4)
    grid.resize(600, 250)
    grid.hideRow(0)
    grid.setHorizontalHeaderLabels(['A', 'B', 'C', 'D'])
    grid.setItem(1, 1, QTableWidgetItem('正文'))
    grid.horizontalHeader().setSectionsMovable(True)
    grid.show()
    app.processEvents()
    def click_header(header, section, modifiers=Qt.NoModifier):
        mid = header.sectionViewportPosition(section) + header.sectionSize(section) // 2
        point = QPoint(mid, 8) if header.orientation() == Qt.Horizontal else QPoint(8, mid)
        QTest.mouseClick(header.viewport(), Qt.LeftButton, modifiers, point)
    requests = []
    grid.clear_requested.connect(lambda: requests.append(grid.selection_axis()))
    try:
        cols = grid.horizontalHeader()
        click_header(cols, 1)
        assert grid.selection_axis() == 'column' and grid.selected_columns() == [1]
        QTest.keyClick(grid, Qt.Key_C, Qt.ControlModifier)
        assert list(csv.reader(io.StringIO(app.clipboard().text()), delimiter='\t')) == [
            ['B'], ['正文'], [''], [''], ['']]
        click_header(cols, 3, Qt.ControlModifier)
        assert grid.selected_columns() == [1, 3]
        QTest.keyClick(grid, Qt.Key_Delete)
        rows = grid.verticalHeader()
        click_header(rows, 2)
        click_header(rows, 4, Qt.ShiftModifier)
        assert grid.selected_rows() == [2, 3, 4]
        QTest.keyClick(grid, Qt.Key_Delete)
        corner = grid.findChild(QAbstractButton, 'qt_tableview_cornerbutton')
        QTest.mouseClick(corner, Qt.LeftButton)
        QTest.keyClick(grid, Qt.Key_Delete)
        QTest.mouseClick(grid.viewport(), Qt.LeftButton, Qt.NoModifier,
                         grid.visualRect(grid.model().index(1, 0)).center())
        QTest.mouseClick(grid.viewport(), Qt.LeftButton, Qt.ShiftModifier,
                         grid.visualRect(grid.model().index(4, 3)).center())
        QTest.keyClick(grid, Qt.Key_Delete)
        assert requests == ['column', 'row', 'all', 'cells']
        QTest.mouseClick(grid.viewport(), Qt.LeftButton, Qt.NoModifier,
                         grid.visualRect(grid.model().index(1, 0)).center())
        click_header(cols, 2, Qt.ControlModifier)
        assert grid.selected_columns() == [2]  # Retained individual cells cannot delete an extra column.
        grid.selectRow(3)
        assert (grid.selection_axis(), grid.selected_rows()) == ('row', [3])
        grid.selectColumn(2)
        assert (grid.selection_axis(), grid.selected_columns()) == ('column', [2])
        QTest.keyClick(grid, Qt.Key_A, Qt.ControlModifier)
        assert grid.selection_axis() == 'all' and grid.has_full_selection()
        with QSignalBlocker(grid):
            grid.setColumnCount(0)
            grid.clear()
            grid.setColumnCount(3)
            grid.setSpan(1, 0, 1, 2)
        assert not grid.has_full_selection()
        grid.reset_selection_intent()
        assert grid.selection_axis() == 'cells' and not grid.select_all_requested
        grid.setRangeSelected(QTableWidgetSelectionRange(1, 0, 4, 2), True)
        assert grid.has_full_selection()
        grid.setRangeSelected(QTableWidgetSelectionRange(1, 1, 1, 1), False)
        assert not grid.has_full_selection()
    finally:
        grid.close()
