import csv
import io
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTableWidgetSelectionRange

from app.gui.pages.axis_page import AxisPage
from app.gui.pages.points_page import PointsPage
from app.gui.pages.table_page import TablePage
from app.workbench.engine import WorkbenchEngine
from app.workbench.project_store import load_project, save_project, materialize_project_source


@pytest.fixture
def saved(tmp_path):
    app = QApplication.instance() or QApplication([])
    originals = Path(__file__).resolve().parents[1] / '测试产物/开发回归/20261101_T18/原始工程'
    files = list(originals.glob('*.sfeproj'))
    if not files:
        pytest.skip('需本轮真实工程 1')
    project = load_project(files[0])
    engine = WorkbenchEngine()
    engine.load_document(materialize_project_source(project, tmp_path/'doc'))
    return app, project, engine


def select(table, r1, c1, r2, c2):
    table.setCurrentCell(r1, c1)
    table.clearSelection()
    table.setRangeSelected(QTableWidgetSelectionRange(r1, c1, r2, c2), True)


def key(table, letter):
    QTest.keyClick(table, letter, Qt.ControlModifier)


def test_manual_tick_numbers_single_edit_and_paste_match_after_reopen(tmp_path):
    from PySide6.QtWidgets import QLineEdit
    from app.workbench.models import AxisGroup
    folder = Path(__file__).parents[1] / '测试产物/人工验收/20261119_01_人工编辑联动与单误差/原始副本'
    original = next(folder.rglob('2026-84 *.sfeproj'))
    app = QApplication.instance() or QApplication([])
    for paste in (False, True):
        project = load_project(original)
        target, panel = project.targets[0], project.targets[0].panels[0]
        engine = WorkbenchEngine()
        engine.load_document(materialize_project_source(project, tmp_path / 'source'))
        page = AxisPage(engine)
        page.load_panel(target, panel)
        if not paste:
            y = panel.group('y')
            page.tabs.setCurrentIndex(panel.axis_groups.index(y))
            page.show()
            app.processEvents()
            refs = page._group_widgets[y.group_id]
            table = refs['table']
            r = next(i for i,tick in enumerate(refs['rows']) if float(table.item(i,1).text()) != tick.pixel)
            item, tick = table.item(r,1), refs['rows'][r]
            shown, before = item.text(), tick.pixel
            for typed in (False, True):
                table.setCurrentItem(item)
                table.editItem(item)
                editor = app.focusWidget()
                assert isinstance(editor, QLineEdit)
                if typed:
                    editor.selectAll()
                    QTest.keyClicks(editor, shown)
                QTest.keyClick(editor, Qt.Key_Return)
                app.processEvents()
                assert tick.pixel == (float(shown) if typed else before)
            assert tick.inputs['pixel'] == shown
        bad = ('bad label', '100--', '100;', '12|', '2026-06-10')
        for role, entries in (('x', ('03', '+co2+o3')), ('y', (*bad, '1,000.50', '0', ''))):
            group = panel.group(role)
            table = page._group_widgets[group.group_id]['table']
            tick = next(t for t in group.ticks if t.tick_id == table.item(0,0).data(Qt.UserRole))
            for entry in entries:
                row = next(i for i in range(table.rowCount()) if table.item(i,0).data(Qt.UserRole) == tick.tick_id)
                if paste:
                    page._paste_ticks(group, [(row,2,entry)])
                else:
                    table.item(row,2).setText(entry)
                if entry in bad:
                    assert table.item(row, 2).text() == entry and tick.value is None
                elif role == 'x':
                    assert tick.kind == 'category' and tick.text == entry
                else:
                    assert tick.value == {'':None, '0':0, '1,000.50':1000.5}[entry]
        date_axis = AxisGroup(role='x', manual_model_type='datetime')
        assert page._manual_tick_value(date_axis, '2026-06-10')[0] == 'full-date'
        assert page._manual_tick_value(date_axis, '2026-02-30') is None
        assert page._manual_tick_value(date_axis, '100') is None
        saved = load_project(save_project(project,tmp_path/f'ticks-{paste}.sfeproj'))
        restored = saved.targets[0].panels[0]
        assert restored.group('x').to_dict() == panel.group('x').to_dict()
        assert restored.group('y').to_dict() == panel.group('y').to_dict()
        page.close()


def test_axis_rectangle_paste_keeps_original_tick_owners(saved, tmp_path):
    app, project, engine = saved
    target = project.targets[0]
    panel, other = target.panels
    stable = other.to_dict()
    page = AxisPage(engine)
    page.load_panel(target, panel)
    axis = panel.group('y')
    table = page._group_widgets[axis.group_id]['table']
    select(table, 0, 1, 1, 2)
    key(table, Qt.Key_C)
    copied = list(csv.reader(io.StringIO(app.clipboard().text()), delimiter='\t'))
    assert len(copied) == 2 and all(len(row) == 2 for row in copied)
    ids = [table.item(i, 0).data(Qt.UserRole) for i in (0, 1)]
    app.clipboard().setText('211.25\t8.5\r\n101.25\t12.5\r\n')
    key(table, Qt.Key_V)
    ticks = {tick.tick_id: (tick.pixel, tick.value) for tick in axis.ticks}
    assert [ticks[i] for i in ids] == [(211.25, 8.5), (101.25, 12.5)]
    assert other.to_dict() == stable
    select(table, 0, 1, 1, 2)
    app.clipboard().setText('98\t13\ninvalid\t12')
    key(table, Qt.Key_V)
    assert any(t.pixel is None and t.inputs.get('pixel') == 'invalid' for t in axis.ticks)
    assert load_project(save_project(project,tmp_path/'axis.sfeproj')).targets[0].panels[0].group('y').to_dict() == axis.to_dict()


def test_inserted_tick_rows_and_columns_keep_literals_and_fit_only_complete_rows(tmp_path, monkeypatch):
    from copy import deepcopy
    from app.workbench.session_undo import SessionUndo
    from app.workbench.smart_calibration import calibration_digest
    app = QApplication.instance() or QApplication([])
    folder = Path(__file__).parents[1] / '测试产物/人工验收/20261120_01_原文行序与单位/原始副本'
    project = load_project(next(folder.glob('2026-88 *.sfeproj')))
    engine = WorkbenchEngine()
    engine.load_document(materialize_project_source(project, tmp_path/'doc'))
    target = project.targets[0]
    panel = target.panels[0]
    page = AxisPage(engine)
    page._history_project_provider = lambda: project
    page.load_panel(target, panel)
    axis = panel.group('y')
    original_fit = deepcopy(axis.model_params)
    first_digest = calibration_digest(panel)
    count = len(axis.ticks)
    table = page._group_widgets[axis.group_id]['table']
    page._insert_tick_row(axis, 1)
    page._insert_tick_column(axis, 1, ' 备注 ')
    fields = page._group_widgets[axis.group_id]['fields']
    custom = fields.index(axis.table_columns[-1]['id'])
    pixel, value = fields.index('pixel'), fields.index('value')
    assert table.horizontalHeaderItem(custom).text() == ' 备注 '
    assert all(table.item(1, col).text() == '' for col in range(table.columnCount()))
    table.item(1, custom).setText('  +co2+o3  ')
    table.item(1, pixel).setText('+00100')
    assert len(axis.ticks) == count and axis.model_params == original_fit
    assert calibration_digest(panel) == first_digest
    table.item(1, value).setText('1e2')
    assert len(axis.ticks) == count + 1
    accepted_digest = calibration_digest(panel)
    with monkeypatch.context() as m:
        m.setattr(engine.recalc, 'refit_axis_group', lambda *_: pytest.fail('raw-only change refit'))
        for field in ['100', '100.0', '100.00', '+100', '00100', ' 1e2 ']:
            page._paste_ticks(axis, [(1, value, field)])
            select(table, 1, value, 1, value)
            key(table, Qt.Key_C)
            assert table.item(1, value).text() == app.clipboard().text() == field
            assert calibration_digest(panel) == accepted_digest
        undo = SessionUndo(project, dict, lambda: None)
        page._paste_ticks(axis, [(1, value, '100.000')])
        undo.undo()
        page.load_panel(project.targets[0], project.targets[0].panels[0])
        assert page._group_widgets[axis.group_id]['table'].item(1, value).text() == ' 1e2 '
    reopened = load_project(save_project(project, tmp_path/'grid.sfeproj'))
    page.load_panel(reopened.targets[0], reopened.targets[0].panels[0])
    table = page._group_widgets[axis.group_id]['table']
    assert [table.item(1, col).text() for col in (pixel, value, custom)] == ['+00100', ' 1e2 ', '  +co2+o3  ']
    assert table.horizontalHeaderItem(custom).text() == ' 备注 '
    page.close()
    engine.document.close()


def test_points_rectangle_updates_correct_points_and_roundtrips(saved, tmp_path):
    app, project, engine = saved
    target = project.targets[0]
    panel, other = target.panels
    stable = other.to_dict()
    page = PointsPage(engine)
    page.load_panel(target, panel)
    table = page.table
    col = page._table_fields.index('x_value')
    points = {p.point_id: p for s in panel.series for p in s.points}
    ids = [table.item(row, col).data(Qt.UserRole)[1] for row in (0,1)]
    select(table, 0, col, 1, col+2)
    key(table, Qt.Key_C)
    copied = list(csv.reader(io.StringIO(app.clipboard().text()),delimiter='\t'))
    assert [float(r[1]) for r in copied] == [points[i].y_value for i in ids]
    select(table, 0, col, 0, col)
    app.clipboard().setText('9\t6.5\t0\r\n7\t4.5\t0.75')
    key(table, Qt.Key_V)
    assert [(points[i].x_value,points[i].y_value,points[i].error) for i in ids] == [(9,6.5,0),(7,4.5,.75)]
    assert other.to_dict() == stable
    assert load_project(save_project(project,tmp_path/'points.sfeproj')).targets[0].panels[0].to_dict() == panel.to_dict()


def test_measurement_table_excel_blank_zero_and_invalid_rectangle(tmp_path):
    app = QApplication.instance() or QApplication([])
    folder = Path(__file__).resolve().parents[1] / '测试产物/开发回归/20261031_T1_R12'
    files = list(folder.glob('2026-8 *.sfeproj'))
    if not files:
        pytest.skip('需归档工程 8 的原文表格')
    project = load_project(files[0])
    target = project.targets[-1]
    page = TablePage(WorkbenchEngine(), lambda: project)
    page.load_target(target)
    grid = page.grid
    col = next(c['col'] for c in page.view.table_cells if c.get('table_role') == 'value')
    select(grid, 1, col, 1, col)
    app.clipboard().setText('1.25\t0\r\n2.5\t\r\n')
    key(grid, Qt.Key_V)
    def values():
        cells = {(c['row'],c['col']): c['text'] for c in target.table_cells}
        return [[cells[r,c] for c in (col,col+1)] for r in (1,2)]
    assert values() == [[1.25,0],[2.5,None]]
    select(grid, 1, col, 2, col+1)
    app.clipboard().setText('3\t1\n4\tinvalid')
    key(grid, Qt.Key_V)
    assert values() == [[3,1],[4,None]]
    assert grid.item(2, col+1).text() == 'invalid' and grid.item(2, col+1).toolTip()
    project = load_project(save_project(project, tmp_path/'草稿.sfeproj'))
    target = project.targets[-1]
    page.load_target(target)
    assert grid.item(2, col+1).text() == 'invalid' and grid.item(2, col+1).toolTip()
    select(grid, 1, col, 2, col+1)
    app.clipboard().setText('7.000')
    key(grid, Qt.Key_V)
    assert values() == [[7,7],[7,7]]
    page.load_target(target)
    select(grid, 1, col, 2, col+1)
    key(grid, Qt.Key_C)
    assert app.clipboard().text() == '7.000\t7.000\r\n7.000\t7.000'
    from openpyxl import Workbook
    from app.io.exporter import build_user_sheet
    from app.workbench.models import WorkbenchProject
    sheet = build_user_sheet(Workbook(), WorkbenchProject(targets=[target]))
    assert sheet.cell(2, col+1).value == 7 and sheet.cell(2, col+1).data_type == 'n'
    # The source-table editor adds the required data rows without touching the hidden header.
    height = grid.rowCount()
    select(grid, height-1, col, height-1, col)
    heading = grid.item(0, col).text()
    app.clipboard().setText('200\n300')
    key(grid, Qt.Key_V)
    assert grid.rowCount() == height+1 and grid.item(0, col).text() == heading
    assert grid.item(height-1, col).text() == '200' and grid.item(height, col).text() == '300'


def test_copy_uses_visible_column_order_and_excel_quoted_text():
    from PySide6.QtWidgets import QTableWidgetItem
    from app.gui.widgets.editable_table import EditableTable
    app = QApplication.instance() or QApplication([])
    grid = EditableTable(2,3)
    for r,values in enumerate([['first\tfield','hidden','one\ntwo'],['end','hidden','"quoted"']]):
        for c,value in enumerate(values):
            grid.setItem(r,c,QTableWidgetItem(value))
    grid.hideColumn(1)
    grid.horizontalHeader().moveSection(2,0)
    grid.selectAll()
    key(grid, Qt.Key_C)
    expected = [['one\ntwo','first\tfield'],['"quoted"','end']]
    assert list(csv.reader(io.StringIO(app.clipboard().text()),delimiter='\t')) == expected
    changes = []
    grid.paste_requested.connect(changes.extend)
    key(grid, Qt.Key_V)
    assert changes == [(0,2,'one\ntwo'),(0,0,'first\tfield'),(1,2,'"quoted"'),(1,0,'end')]
