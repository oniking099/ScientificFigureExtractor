from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from shutil import copyfile

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication, QMenu, QTableWidgetSelectionRange

from app.workbench.project_store import load_project
from tests.test_workbench_recovery_20261121 import qt, window


EVIDENCE = (Path(__file__).resolve().parents[1] / '测试产物/人工验收'
            / '20261202_01_表格保留小数与工程125纵轴/原始证据')


def open_copy(window, tmp_path):
    path = tmp_path / '125.sfeproj'
    copyfile(next(EVIDENCE.glob('*.sfeproj')), path)
    window.load_project_file(path)
    target = window.project.targets[0]
    window._select_panel(target, 0)
    return path, target.panels[0]


def select(table, row, col):
    table.clearSelection()
    table.setCurrentCell(row, col)
    table.setRangeSelected(QTableWidgetSelectionRange(row, col, row, col), True)


def format_with_menu(table, open_menu, row, col, *, after_sort=False, whole_table=False):
    actions = []
    def choose():
        menu = QApplication.activePopupWidget() or next(
            (w for w in QApplication.topLevelWidgets() if isinstance(w, QMenu) and w.isVisible()), None)
        if menu is None:
            return
        actions.extend(a.text() for a in menu.actions())
        item = next((a for a in menu.actions() if a.text() == '保留小数'), None)
        if item and item.isEnabled():
            item.trigger()
        menu.close()
    if whole_table:
        table.selectAll()
    else:
        select(table, row, col)
    QTimer.singleShot(0, choose)
    open_menu(table.visualItemRect(table.item(row, col)).center())
    assert '保留小数' in actions
    if after_sort:
        assert actions[actions.index('多列排序…') + 1] == '保留小数'


def expected(value):
    text = str(Decimal(str(value)).quantize(Decimal('0.001'), rounding=ROUND_HALF_UP))
    return text[:-1] if text.endswith('0') else text


def test_point_decimal_selection_copies_display_and_keeps_measurements(window, tmp_path):
    path, panel = open_copy(window, tmp_path)
    window._show_points()
    page, table = window.points_page, window.points_page.table
    col = page._table_fields.index('y_value')
    first = page._ordered_rows()[0][1]
    original = deepcopy([s.to_dict() for s in panel.series])
    other = table.item(1, col).data(table.COPY_VALUE)
    select(table, 0, col)
    table.copy_selection()
    assert QApplication.clipboard().text() != expected(first.y_value)
    format_with_menu(table, page._table_content_menu, 0, col, after_sort=True)
    assert table.item(0, col).text() == expected(first.y_value)
    assert table.item(1, col).data(table.COPY_VALUE) == other
    table.copy_selection()
    assert QApplication.clipboard().text() == expected(first.y_value)
    assert [s.to_dict() for s in panel.series] == original
    window.btn_undo.click()
    assert table.item(0, col).data(table.COPY_VALUE) == first.y_value
    window.btn_redo.click()
    window.btn_save.click()
    saved = load_project(path).targets[0].panels[0]
    assert saved.point_table['decimal_display_cells'][first.point_id] == ['y_value']
    assert [s.to_dict() for s in saved.series] == original


def test_tick_decimal_selection_keeps_transform_and_text(window, tmp_path):
    path, panel = open_copy(window, tmp_path)
    window._enter_panel_stage()
    page = window.axis_page
    axis = panel.group('x')
    refs = page._group_widgets[axis.group_id]
    table, rows = refs['table'], refs['rows']
    pixel_col = refs['fields'].index('pixel')
    value_col = refs['fields'].index('value')
    before = deepcopy(axis.to_dict())
    unaffected = table.item(1, pixel_col).data(table.COPY_VALUE)
    format_with_menu(table, lambda pos: page._tick_menu(axis, pos), 0, pixel_col)
    table.copy_selection()
    assert QApplication.clipboard().text() == expected(rows[0].pixel)
    assert table.item(1, pixel_col).data(table.COPY_VALUE) == unaffected
    format_with_menu(table, lambda pos: page._tick_menu(axis, pos), 0, pixel_col, whole_table=True)
    assert table.item(0, value_col).text() == '9.00'
    assert table.item(0, refs['fields'].index('number')).text() == '1'
    assert axis.to_dict() == before
    window.btn_save.click()
    saved = load_project(path).targets[0].panels[0]
    assert saved.group('x').to_dict() == before
    assert set(saved.point_table['decimal_display_cells'][rows[0].tick_id]) == {'pixel', 'value'}


def test_summary_formats_selected_numeric_cell_and_persists_on_apply(window, tmp_path):
    from openpyxl import load_workbook
    from app.gui.dialogs.workbook_preview import WorkbookPreviewDialog

    path, panel = open_copy(window, tmp_path)
    point = panel.series[0].points[0]
    before = point.y_value
    dialog = WorkbookPreviewDialog(window)
    try:
        table = dialog.summary
        assert table.contextMenuPolicy() == Qt.CustomContextMenu
        item = next(table.item(r, c) for r in range(4, table.rowCount()) for c in range(table.columnCount())
                    if table.item(r, c) and table.item(r, c).text().startswith(str(before)[:9]))
        row, col = item.row(), item.column()
        format_with_menu(table, table.customContextMenuRequested.emit, row, col)
        assert table.item(row, col).text() == expected(before)
        table.copy_selection()
        assert QApplication.clipboard().text() == expected(before)
        assert 'decimal_summary_cells' not in window.project.export_overrides
        dialog.undo()
        assert table.item(row, col).text() != expected(before)
        dialog.redo()
        dialog.accept()
        assert len(window.project.export_overrides['decimal_summary_cells']) == 1
        window.btn_save.click()
        with path.with_suffix('.xlsx').open('rb') as data:
            book = load_workbook(data)
            cell = book.active.cell(row + 1, col + 1)
            assert cell.value == float(expected(before)) and cell.number_format == '0.000'
            book.close()
        assert load_project(path).targets[0].panels[0].series[0].points[0].y_value == before
    finally:
        dialog.close()
