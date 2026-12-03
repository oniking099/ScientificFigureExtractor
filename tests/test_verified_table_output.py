from copy import deepcopy
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from openpyxl import Workbook
from PySide6.QtWidgets import QApplication

from app.gui.pages.table_page import TablePage
from app.io.exporter import build_user_sheet
from app.io.visible_workbook import write_visible_sheet
from app.workbench.models import ExtractionTarget, WorkbenchProject
from app.workbench.project_store import load_project, save_project
from app.workbench.session_undo import SessionUndo


def source_table():
    roles = ['identifier', 'identifier', 'value', 'error']
    titles = ['O3×Time', '', 'gs', 'gs-error']
    headers = [dict(row=0, col=i, text=title, table_role=roles[i], source_col=min(i, 2))
               for i, title in enumerate(titles)]
    headers[0]['colspan'] = 2
    for header in headers[2:]:
        header.update(pair_id='v2', source_unit='mmol.m-2.s-1', statistic_type='SE')
    cells = headers.copy()
    for row, values in enumerate([['T0', 'AA', .0002, .00003],
                                  [None, '1.5×', 0, None], ['ANOVA', 'Time', '**', None]], 1):
        for col, value in enumerate(values):
            cell = dict(row=row, col=col, text=value)
            if row == 3:
                cell['row_role'] = 'statistic'
                if col == 2:
                    cell['colspan'] = 2
            cells.append(cell)
    return ExtractionTarget(kind='table', page_no=9, figure_no='Table 1', table_cells=cells)


def measurement_column(sheet, name):
    return next(c.column for c in sheet[4] if c.value == name or str(c.value).startswith(name + '('))


def test_table_merges_conversion_and_reorder_with_linked_headers(tmp_path):
    app = QApplication.instance() or QApplication([])
    source = source_table()
    project = WorkbenchProject(targets=[source])
    history = SessionUndo(project, dict, lambda: None)
    page = TablePage(None, lambda: project)
    page.load_target(source)
    assert page.grid.columnSpan(0, 0) == page.grid.columnSpan(3, 2) == 2
    assert page.grid.item(0, 2).text() == 'gs(mmol.m-2.s-1)'
    assert page.grid.item(1, 2).text() == '0.0002'
    sheet = build_user_sheet(Workbook(), project)
    assert sheet['A1'].value == 'A&GS from Table1' and sheet['C4'].value == 'n(leaves)'
    col = measurement_column(sheet, 'gs')
    assert (sheet.cell(4,col).value, sheet.cell(4,col+1).value) == ('gs(umol.m-2.s-1)', 'gs-error')
    assert (sheet.cell(5,col).value, sheet.cell(5,col+1).value) == pytest.approx((.2, .03))
    assert (sheet.cell(6,col).value, sheet.cell(6,col+1).value, sheet.max_row) == (0, None, 6)
    page.grid.horizontalHeader().moveSection(3, 0)
    page.rename_column(0, 'Flux-error')
    assert page.grid.item(0, 3).text() == 'Flux(mmol.m-2.s-1)'
    history.undo()
    page.load_target(project.targets[0])
    assert page.grid.item(0, 3).text() == 'gs(mmol.m-2.s-1)'
    history.redo()
    project = load_project(save_project(project, tmp_path / 'edited.sfeproj'))
    page.load_target(project.targets[0])
    assert page.grid.item(0, 0).text() == 'Flux-error'
    page.rename_column(3, 'Pn(mmol.m-2.s-1)')
    assert page.grid.item(0, 0).text() == 'Pn-error'
    page.grid.horizontalHeader().moveSection(0, 3)
    sheet = build_user_sheet(Workbook(), project)
    col = measurement_column(sheet, 'Pn')
    assert (sheet.cell(4,col).value, sheet.cell(4,col+1).value) == ('Pn(umol.m-2.s-1)', 'Pn-error')
    assert (sheet.cell(5,col).value, sheet.cell(5,col+1).value) == pytest.approx((.2, .03))
    page.close()


def test_unresolved_cells_export_as_displayed_while_review_evidence_survives():
    app = QApplication.instance() or QApplication([])
    source = source_table()
    for cell in source.table_cells:
        if cell['row'] == 1 and cell['col'] in (2, 3):
            cell.update(text=None, raw_text='1.2 × 10⁻³ᵃ ± ?', input_text='?', input_invalid=True)
    project = WorkbenchProject(targets=[source])
    page = TablePage(None, lambda: project)
    page.load_target(source)
    sheet = write_visible_sheet(Workbook(), project)
    col = measurement_column(sheet, 'gs')
    assert (sheet.cell(5,col).value, sheet.cell(5,col+1).value) == ('?', '?')
    page.grid.item(1, 2).setText('1.2 × 10⁻³ᵃ')
    assert page.grid.item(1, 2).text() == '0.0012'
    sheet = write_visible_sheet(Workbook(), project)
    assert sheet.cell(5,col).value == pytest.approx(1.2) and sheet.cell(5,col+1).value == '?'
    page.grid.item(1, 3).setText('0')
    page.grid.item(3, 2).setText('ns')
    page.load_target(source)
    sheet = write_visible_sheet(Workbook(), project)
    assert sheet.cell(5,col).value == pytest.approx(1.2)
    assert sheet.cell(5,col+1).value == 0 and sheet.max_row == 6
    assert page.grid.item(3,2).text() == 'ns'
    assert next(c for c in source.table_cells if c['row'] == 1 and c['col'] == 2)['raw_text'].endswith('± ?')

    # A read number and its uncertain treatment are independent. Hiding the
    # original identifier cannot release it or overwrite it with the raw ± text.
    source = source_table()
    project = WorkbenchProject(targets=[source])
    for cell in source.table_cells:
        r, c = cell['row'], cell['col']
        if r in (1, 2):
            cell.update(source_row=r, source_identifiers=['TO', 'AA' if r == 1 else '1.5×'],
                        identifier_source_rows={'0': 1, '1': r})
            if c >= 2:
                cell['pending_identifier_cols'] = [0, 1] if r == 1 else [0]
                cell['raw_text'] = 'numeric source with ±'
            elif r == 1:
                cell.update(raw_text='TO' if c == 0 else 'AA', input_invalid=True, text=None)
    evidence = deepcopy(source)
    page.load_target(source)
    assert page.grid.item(1, 2).text() == '0.0002' and '标识' in page.grid.item(2, 2).toolTip()
    page.delete_column(0)
    page.delete_column(0)
    unresolved = write_visible_sheet(Workbook(), project)
    numeric = unresolved.cell(5, measurement_column(unresolved, 'gs'))
    assert numeric.value == pytest.approx(.2)
    assert numeric.comment is None
    assert any(c.get('pending_identifier_cols') for c in source.table_cells)
    source = deepcopy(evidence)
    project = WorkbenchProject(targets=[source])
    page.load_target(source)
    page.grid.item(1, 0).setText('T0')
    body = {(c['row'],c['col']):c for c in source.table_cells}
    assert body[1,2]['pending_identifier_cols'] == [1]
    assert 'pending_identifier_cols' not in body[2,2]
    assert body[2,2]['manual_identifiers']['0'] == dict(value='T0', source_row=1)
    assert body[2,2]['source_identifiers'][0] == 'TO' and body[2,2]['text'] == 0
    assert body[3,2].get('manual_identifiers') is None
    page.grid.item(1, 1).setText('AA control')
    page.load_target(source)
    sheet = write_visible_sheet(Workbook(), project)
    assert (sheet['D5'].value, sheet['E5'].value) == ('T0','AA control')
    col = measurement_column(sheet, 'gs')
    assert sheet.cell(5,col).value == pytest.approx(.2) and sheet.cell(6,col).value == 0

    # Exercise stale-source protection at the named workbench data-step boundary.
    from app.core.task_feedback import task_feedback
    phases = []
    @contextmanager
    def busy(message):
        phases.append(message)
        def perform(work, *args):
            phases.append('data_step')
            return work(*args)
        with task_feedback(lambda: None, perform):
            yield
    def stale_read(candidate):
        source.bbox_pt = (1, 2, 11, 22)
        candidate.table_cells = [dict(row=0,col=0,text='stale')]
        return 1
    page._busy = busy
    page.engine = SimpleNamespace(document=SimpleNamespace(page_count=9), _extract_table_cells=stale_read)
    saved = deepcopy(source.table_cells)
    page.reread()
    assert phases == ['正在重新读取框内表格', 'data_step']
    assert '已改变' in page.hint.text() and source.table_cells == saved
    page.close()
