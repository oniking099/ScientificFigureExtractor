import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook

from app.tables.edit_layout import arrange_columns, arrange_rows, compact_table, moved_row_order, sorted_row_order
from app.tables.numeric_export import table_spans
from app.workbench.project_store import load_project, save_project_pair


def saved_tables():
    folder = Path(__file__).resolve().parents[1] / '测试产物/人工验收/20261123_05_表格取数页编辑/原始副本'
    path = next(folder.glob('2026-8 *.sfeproj'), None)
    if path is None:
        pytest.skip('需要人工验收目录中的原始工程 8')
    project = load_project(path)
    # The normal loader can already compact legacy grids. Exercise the domain
    # helpers with the physical cells actually saved in this evidence archive.
    with ZipFile(path) as archive:
        records = json.loads(archive.read('manifest.json'))['targets']
    raw = {t['target_id']: t['table_cells'] for t in records if t['kind'] == 'table'}
    for target in project.targets:
        if target.target_id in raw:
            target.table_cells = raw[target.target_id]
    return project


def index(cells):
    return {(c['row'], c['col']): c for c in cells}


def test_page9_row_edit_keeps_groups_measurement_pairs_and_manual_blanks_on_disk(tmp_path):
    project = saved_tables()
    cleared, original = [t for t in project.targets if t.kind == 'table']
    cleared.table_cells = arrange_rows(cleared.table_cells, [0, 2, 5, None, None], 12)
    assert all(c['text'] is None for c in cleared.table_cells if c['row'])
    for row in (3, 4):
        assert all(c.get('manual_edit') and 'source_row' not in c
                   for c in cleared.table_cells if c['row'] == row)

    # Deleting the first T0 observation retains the time of the two survivors.
    old_layout = [c for c in original.table_cells if c['row'] != 1]
    projected = arrange_rows(old_layout, [0, 3, 2, *range(4, 13)], 12)
    assert index(projected)[1, 0]['text'] == 'T0'
    original.table_cells = arrange_rows(original.table_cells, [0, *range(2, 13)], 12)
    assert index(original.table_cells)[1, 0]['text'] == 'T0'
    order = sorted_row_order(original.table_cells, 4)
    assert order == [0, 8, 7, 4, 5, 3, 6, 2, 1, 9, 10, 11]
    assert sorted_row_order(original.table_cells, 4, descending=True)[1:9] == list(reversed(order[1:9]))
    original.table_cells = arrange_rows(original.table_cells, order, 12)
    cells = index(original.table_cells)
    assert len(cells) == 12 * 12
    assert [cells[r, 0]['text'] for r in range(1, 9)] == ['T2', None, 'T1', None, None, 'T2', 'T0', None]
    assert [cells[r, 4]['source_row'] for r in range(1, 9)] == [9, 8, 5, 6, 4, 7, 3, 2]
    assert (cells[8, 2]['text'], cells[8, 3]['text']) == (0, 0)
    cleared.table_cells, _, _ = compact_table(cleared.table_cells)
    path, workbook = save_project_pair(project, tmp_path / 'row-edits.sfeproj')
    restored = [t for t in load_project(path).targets if t.kind == 'table']
    assert [t.table_cells for t in restored] == [cleared.table_cells, original.table_cells]
    book = load_workbook(workbook)
    try:
        sheet = book.active
        start = next(cell.row for cell in sheet['A'] if cell.value == 'O3×Time')
        assert [sheet.cell(start + 1, c).value for c in (1, 5, 6)] == ['T2', 3.73, .6]
        assert [sheet.cell(start + 8, c).value for c in (3, 4)] == [0, 0]
        assert sheet.cell(start + 9, 1).value == 'ANOVA'
        assert sheet.cell(start + 11, 3).value == '*'
    finally:
        book.close()


def test_page9_column_edit_reanchors_statistics_and_moves_disjoint_rows():
    original = [t for t in saved_tables().targets if t.kind == 'table'][1]
    # Remove PII mean, keep error, insert two user columns, move gs-error to the end.
    order = [0, 1, 3, None, None, 4, 5, 6, 8, 9, 10, 11, 7]
    cells = arrange_columns(original.table_cells, order, 13, {3: '备注', 4: '说明'})
    grid = index(cells)
    assert set(grid) == {(r, c) for r in range(13) for c in range(13)}
    assert [grid[0, c]['text'] for c in (2, 3, 4, 12)] == ['PII-error', '备注', '说明', 'gs-error']
    assert grid[1, 2]['text'] == 0 and grid[10, 2]['text'] == '*'
    assert grid[10, 2]['source_token_ids'] == ['t10_2']
    assert grid[1, 3]['manual_edit'] and 'source_col' not in grid[1, 4]
    spans = set(table_spans(cells))
    assert (0, 0, 1, 2) in spans and (10, 5, 1, 2) in spans
    assert not any(r == 10 and c in (2, 7, 12) for r, c, h, w in spans)
    manually_blanked = [dict(c, manual_edit=True, text=None) if (c['row'], c['col']) == (10, 3)
                        else c for c in original.table_cells]
    assert index(arrange_columns(manually_blanked, order, 13))[10, 2]['text'] is None
    assert moved_row_order(6, [4, 2], 1) == [0, 2, 4, 1, 3, 5]
    assert arrange_columns(cells, [], 13) == []
    assert arrange_rows(cells, [], 13) == []


def test_compact_page9_uses_visible_values_and_can_discard_header_only_columns():
    cleared, populated = [t for t in saved_tables().targets if t.kind == 'table']
    assert compact_table(cleared.table_cells, header_only_counts=False) == ([], [], [])
    _, rows, cols = compact_table(cleared.table_cells, header_only_counts=True)
    assert rows == [0] and cols == list(range(1, 12))
    _, rows, cols = compact_table(populated.table_cells, header_only_counts=False)
    assert rows == list(range(13)) and cols == list(range(12))

    grid = index(cleared.table_cells)
    grid[2, 1]['text'] = 0
    grid[3, 2].update(input_invalid=True, input_text='9?4')
    grid[6, 3]['text'] = '*'
    grid[7, 4]['text'] = '–'
    grid[9, 6].update(pending_identifier_cols=[0], raw_text='1?7', manual_edit=False)
    grid[5, 7]['input_text'] = '  '
    cells, rows, cols = compact_table(list(grid.values()), header_only_counts=False,
                                      keep_rows=[1], keep_cols=[5])
    assert rows == [0, 1, 2, 3, 6, 7, 9] and cols == [1, 2, 3, 4, 5, 6]
    edited = index(cells)
    assert edited[2, 0]['text'] == 0 and edited[3, 1]['input_text'] == '9?4'
    assert edited[4, 2]['text'] == '*' and edited[5, 3]['text'] == '–'
    assert edited[6, 5]['raw_text'] == '1?7' and edited[6, 5]['source_row'] == 9
