"""The user's workbook is the independent acceptance reference for table extraction."""
from pathlib import Path
from copy import deepcopy

import pytest
from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication

from app.gui.pages.table_page import TablePage
from app.workbench.engine import WorkbenchEngine
from app.workbench.project_store import load_project, materialize_project_source, save_project_pair

EVIDENCE = Path(__file__).resolve().parents[1] / '测试产物/开发回归'


def test_review_pairs_preserves_moved_renamed_and_custom_fields(tmp_path,monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    archive = EVIDENCE.parent/'人工验收/20261119_01_人工编辑联动与单误差/原始副本'
    project = load_project(next(archive.glob('2026-82 *.sfeproj')))
    target = project.targets[1]
    application = QApplication.instance() or QApplication([])
    engine = WorkbenchEngine()
    engine.load_document(materialize_project_source(project,tmp_path/'source'))
    page = TablePage(engine,lambda:project)
    page.load_target(target)
    page.rename_column(5,'我的均值')
    page.grid.item(1,5).setText('14.99')
    page.rename_column(6,'我的 SE')
    page.insert_column(6,'备注')
    page.grid.item(1,6).setText('照原文复核')
    # Move the whole Brinjal FCs metric ahead of the two Radish metrics.
    order = list(range(page.grid.columnCount()))
    page._layout(order[:5]+order[-2:]+order[5:-2], 'table.column.move')
    # Remove the old Brinjal NFCs SE measurement. It must stay absent.
    old_se = next(c['col'] for c in target.table_cells if c.get('pair_id')=='v16' and c.get('table_role')=='value')
    page.delete_column(old_se)
    monkeypatch.setattr(QMessageBox,'question',lambda *a: QMessageBox.StandardButton.Yes)
    page.review_pairs.click()
    headers = sorted((c for c in target.table_cells if c['row']==0),key=lambda c:c['col'])
    names = [c.get('display_title') or c['text'] for c in headers]
    assert names[1:6] == ['Brinjal FCs','Brinjal FCs-error','我的均值','备注','我的 SE']
    assert 'Brinjal NFCs-error' not in names and 'Brinjal NFCs-se' not in names
    assert len(headers)==9  # one extra custom and one deliberately removed SE
    by_cell = {(c['row'],c['col']):c['text'] for c in target.table_cells}
    assert [by_cell[1,c] for c in range(1,6)] == [17.89,.95,14.99,'照原文复核',1.13]
    assert by_cell[2,0].startswith('Stomatal')
    path,xlsx=save_project_pair(project,tmp_path/'preserved.sfeproj')
    assert load_project(path).targets[1].table_cells==target.table_cells
    book=load_workbook(xlsx,read_only=True)
    assert list(next(book.active.iter_rows(min_row=2,max_row=2,values_only=True)))[1:6] == [
        17.89,.95,14.99,'照原文复核',1.13]
    book.close()
    page.close()
    engine.document.close()


def test_split_mean_se_repair_respects_existing_table_selection(tmp_path, monkeypatch):
    from app.tables.numeric_export import numeric_table_view
    from PySide6.QtWidgets import QMessageBox

    archive = EVIDENCE.parent / '人工验收/20261119_01_人工编辑联动与单误差/原始副本'
    project = load_project(next(archive.glob('2026-82 *.sfeproj')))
    source_target = project.targets[1]
    engine = WorkbenchEngine()
    engine.load_document(materialize_project_source(project, tmp_path))
    raw = deepcopy(source_target)
    assert engine._extract_table_cells(raw)
    fresh = numeric_table_view(raw)
    def rows(target):
        return [[c['text'] for c in sorted(target.table_cells, key=lambda item: item['col'])
                 if c['row'] == r] for r in range(1 + max(c['row'] for c in target.table_cells))]
    whole = rows(fresh)
    assert len(whole) == 5 and len(whole[0]) == 9
    assert whole[0][1::2] == ['Radish NFCs', 'Radish FCs', 'Brinjal NFCs', 'Brinjal FCs']
    assert whole[1][1:] == [15.26, 1.13, 18.8, .93, 12.17, 1.18, 17.89, .95]
    assert whole[3][1:] == [.98, .17, 2.16, .20, .96, .001, 1.31, .008]
    from app.tables.numeric_export import repair_selected_pairs
    # A populated historical placeholder survives compaction and must still
    # block pairing when its manually supplied error differs from the source.
    conflict = deepcopy(source_target)
    extra = max(c['col'] for c in conflict.table_cells) + 1
    conflict.table_cells += [dict(row=0, col=extra, text='Radish NFCs-error', table_role='error', pair_id='v6'),
                             dict(row=1, col=extra, text=9.75, manual_edit=True)]
    with pytest.raises(ValueError, match='不一致'):
        repair_selected_pairs(conflict, fresh, source_target.table_cells)
    revised = repair_selected_pairs(source_target, fresh)
    assert [row for row in rows(revised)[1:] if any(v is not None and v != '' for v in row)] == [whole[1], whole[3]]
    assert source_target.table_cells != revised.table_cells
    corrected_value = deepcopy(source_target)
    next(c for c in corrected_value.table_cells if c['row'] == 1 and c['col'] == 5)['text'] = 14.99
    assert rows(repair_selected_pairs(corrected_value, fresh, source_target.table_cells))[1][1] == 14.99
    application = QApplication.instance() or QApplication([])
    page = TablePage(engine, lambda: project)
    page.load_target(source_target)
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Yes)
    page.review_pairs.click()
    assert source_target.table_cells == revised.table_cells
    path, xlsx = save_project_pair(project, tmp_path/'reviewed.sfeproj')
    restored = load_project(path)
    assert not restored.targets[0].panels
    assert restored.targets[1].table_cells == revised.table_cells
    book = load_workbook(xlsx, read_only=True)
    assert [list(row) for row in list(book.active.values)[1:] if any(v is not None for v in row)] == [whole[1], whole[3]]
    book.close()
    page.close()
    engine.document.close()


@pytest.fixture
def actual():
    files = list((EVIDENCE / '20261031_T1_R12').glob('2026-8 *.sfeproj'))
    ref = EVIDENCE / '20261031_T1_R12/test.xlsx'
    if not files or not ref.is_file():
        pytest.skip('Archived project 8 and the manual reference are required')
    book = load_workbook(ref, read_only=True)
    expected = list(book.active.values)
    book.close()
    # The printed values and identifiers stay authoritative. Paired errors now have a visible heading.
    assert expected[0] == ('O3×Time', None, 'PII', None)
    expected[0] = (*expected[0][:3], 'PII-error')
    project = load_project(files[0])
    return project, project.targets[-1], expected


def test_full_project_starts_with_manual_grid_and_preserves_chart(actual, tmp_path):
    project, target, expected = actual
    before = deepcopy([t.to_dict() for t in project.targets])
    path, xlsx = save_project_pair(project, tmp_path/'完整工程.sfeproj')
    assert [t.to_dict() for t in load_project(path).targets] == before
    book = load_workbook(xlsx)
    sheet = book.active
    assert list(sheet.iter_rows(min_row=1,max_row=10,max_col=4,values_only=True)) == expected
    assert sheet.sheet_format.defaultColWidth == 9 and sheet.row_dimensions[1].height == 13.5
    for r, row in enumerate(expected, 1):
        for c, v in enumerate(row, 1):
            if isinstance(v, (int,float)):
                assert sheet.cell(r,c).data_type == 'n'
    assert (sheet['E1'].value, sheet['F1'].value) == ('Asat(umol.m-2.s-1)', 'Asat-error')
    assert (sheet['G1'].value, sheet['H1'].value) == ('gs(umol.m-2.s-1)', 'gs-error')
    assert sheet['A12'].value == 'O3×Time' and sheet['C12'].value == 'PII'
    assert sheet['A23'].value.startswith('Asat')  # other saved table crops
    assert any('Fig4' in str(v) for row in sheet.values for v in row)
    book.close()


def test_keep_measurement_from_page_matches_reference_then_edit_and_reopen(actual, tmp_path):
    _app = QApplication.instance() or QApplication([])
    project, target, expected = actual
    engine = WorkbenchEngine()
    engine.load_document(materialize_project_source(project, tmp_path))
    page = TablePage(engine, lambda: project)
    page.load_target(target)
    def cells():
        return [[page.grid.item(r,c).text() if page.grid.item(r,c) else ''
                 for c in range(4)] for r in range(page.grid.rowCount())]
    shown = [[str(v) if v is not None else '' for v in row] for row in expected]
    assert cells() == shown
    page.reread()
    engine.document.close()
    assert cells() == shown
    page.grid.selectColumn(2)
    page.keep_columns()
    assert page.grid.columnCount() == 4 and cells() == shown
    page.grid.item(4,2).setText('0.45')
    path, _ = save_project_pair(project, tmp_path/'选列.sfeproj')
    project = load_project(path)
    page.load_target(project.targets[-1])
    shown[4][2] = '0.45'
    assert cells() == shown and page.grid.columnCount() == 4
    project.targets = [page.target]  # exactly this selection is the complete workbook now
    _, xlsx = save_project_pair(project, tmp_path/'单表.sfeproj')
    book = load_workbook(xlsx)
    expected[4] = (*expected[4][:2], .45, expected[4][3])
    assert list(book.active.values) == expected
    book.close()
