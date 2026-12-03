"""Regression cases transcribed from the frozen real papers and the user's saved table edits."""
from copy import deepcopy
from pathlib import Path

import pytest
from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication

from app.gui.pages.table_page import TablePage
from app.io.document import Document
from app.tables.numeric_export import visible_table_value
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import ExtractionTarget
from app.workbench.project_store import load_project, save_project_pair
from app.workbench.session_undo import SessionUndo


FROZEN = (Path(__file__).resolve().parents[1] / '测试产物' / '人工验收' /
          '20261125_02_表格竖排与工程11' / '原始证据')
FLUX = 'umol.m-2.s-1'
NASCIMENTO = [
    ('n(leaves)', 'Treatment', f'A({FLUX})', 'A-error', f'Gsw({FLUX})', 'Gsw-error'),
    (None, 'FA', 3.25, 1.48, 90000, 40000),
    (None, 'FA + O3', 7.64, 3.85, 270000, 260000),
]
MARRA = [
    (14.68, 1.03, .20, .03), (13.08, .75, .14, .01), (12.85, .91, .17, .01),
    (8.05, .22, .07, 0), (7.47, 1.13, .10, .01), (7.92, 1.02, .10, .01),
    (8.62, .32, .09, .01), (6.68, .65, .10, .01), (3.73, .60, .08, .02),
]
NAMAN = [
    (19.2, .13, .48, 0), (24.4, .24, .45, 0), (22.8, 0, .41, 0),
    (22.5, .17, .23, 0), (31.3, .13, .18, 0), (29.2, .03, .13, 0),
    (18.3, .16, .43, .01), (20.1, .11, .39, 0), (14.6, 0, .33, 0),
]


def paper(case):
    return load_project(next((FROZEN / case).glob('*.sfeproj')))


def editor(project, target):
    app = QApplication.instance() or QApplication([])
    widget = TablePage(None, lambda: project)
    widget._test_app = app
    widget.load_target(target)
    return widget


def rows(widget):
    cells = {(c['row'], c['col']): visible_table_value(c) for c in widget.view.table_cells}
    return [tuple(cells.get((r, c)) for c in range(widget.grid.columnCount()))
            for r in range(widget.grid.rowCount())]


def saved_rows(project, dest):
    path, xlsx = save_project_pair(project, dest)
    wb = load_workbook(xlsx)
    try:
        assert wb.sheetnames == ['Sheet1']
        sheet = wb.active
        assert all(c.comment is None for row in sheet for c in row)
        return path, [tuple(row[2:]) for row in list(sheet.values)[3:]]
    finally:
        wb.close()


@pytest.mark.parametrize('index', [0, 1], ids=['wide', 'narrow'])
def test_grouped_treatments_old_and_new_crop(index):
    project = paper('11')
    source = project.targets[index]
    widget = editor(project, source)
    assert rows(widget) == NASCIMENTO
    assert all(cell.get('condition_sources') for cell in widget.view.table_cells
               if cell['row'] and cell['col'] == 1)
    engine = WorkbenchEngine()
    engine.document = Document(Path(project.document_path))
    try:
        fresh = ExtractionTarget(kind='table', bbox_pt=source.bbox_pt, page_no=source.page_no,
                                 figure_no=source.figure_no)
        engine.analyze_target(fresh)
        measured = [cell for cell in fresh.table_cells if cell.get('cell_role') in ('value', 'error')]
        assert len(measured) == 8
        for cell in measured:
            assert cell['source_key'] and cell['source_bbox']
            assert {'visible_pdf_text', 'ocr'} <= {r['source'] for r in cell['source_readings']}
        project.targets = [fresh]
        widget.load_target(fresh)
        assert rows(widget) == NASCIMENTO
    finally:
        engine.document.close()
        widget.close()


def test_overlapping_crops_export_each_physical_measurement_once(tmp_path):
    from app.io.paper_sheet import table_output_conflicts
    project = paper('11')
    path, saved = saved_rows(project, tmp_path / '重复选框.sfeproj')
    assert saved == NASCIMENTO
    reopened = load_project(path)
    assert len(reopened.targets) == 2
    assert saved_rows(reopened, path)[1] == saved
    first, second = reopened.targets
    widget = editor(reopened, first)
    widget.grid.item(1, 2).setText('4.25')
    widget.load_target(second)
    widget.grid.item(1, 2).setText('5.25')
    assert table_output_conflicts(reopened, second)
    _, conflicted = saved_rows(reopened, tmp_path / '重叠人工差异.sfeproj')
    a_values = [row[2] for row in conflicted[1:] if row[2] is not None]
    assert sorted(a_values) == [4.25, 5.25, 7.64]
    widget.close()


@pytest.mark.parametrize('case', ['08_旧版', '08_新版'])
def test_selected_marra_table_has_two_distinct_condition_columns(case):
    project = paper(case)
    selected = next(t for t in project.targets if t.kind == 'table' and t.table_cells)
    widget = editor(project, selected)
    data = rows(widget)
    assert data[0][1] != data[0][2]
    assert [r[1:3] for r in data[1:]] == [(t, tr) for t in ('T0','T1','T2')
                                           for tr in ('AA','1.5×','2.0×')]
    assert [r[3:] for r in data[1:]] == MARRA
    for target in project.targets:
        if target.kind == 'table' and not target.table_cells:
            widget.load_target(target)
            assert rows(widget) == []
    widget.close()


def test_naman_transposes_nine_conditions_with_manual_labels_and_zeros():
    project = paper('09')
    widget = editor(project, next(t for t in project.targets if t.kind == 'table'))
    data = rows(widget)
    assert [r[1:3] for r in data[1:]] == [(tr, day) for tr in ('contorl','eco2','eo3')
                                           for day in ('60 DAS','70 DAS','80 DAS')]
    assert [r[3:] for r in data[1:]] == NAMAN
    widget.close()


def test_tiwari_se_and_length_per_second_keep_their_four_conditions():
    project = paper('82')
    widget = editor(project, next(t for t in project.targets if t.kind == 'table'))
    data = rows(widget)
    assert len(data) == 5 and 'cm' in data[0][-2]
    expected = [('Radish','NFCs',15.26,1.13,.98,.17), ('Radish','FCs',18.8,.93,2.16,.2),
                ('Brinjal','NFCs',12.17,1.18,.96,.001), ('Brinjal','FCs',17.89,.95,1.31,.008)]
    for row, (plant, treatment, *measurements) in zip(data[1:], expected):
        assert plant.casefold() in ' '.join(str(v) for v in row[:-4]).casefold()
        assert treatment in row[:-4]
        assert row[-4:] == pytest.approx(measurements)
    widget.close()


def test_user_selects_chlorophyll_on_the_original_naman_rows(tmp_path):
    from app.tables.paper_observations import available_table_metrics
    from app.tables.selected_view import select_table_metrics
    project = paper('09')
    target = next(t for t in project.targets if t.kind == 'table')
    assert 'Chl' in available_table_metrics(project, target)
    select_table_metrics(project, target, ['A','gs','Chl'])
    widget = editor(project, target)
    data = rows(widget)
    assert len(data) == 10 and data[0][-1] == 'Chl-error'
    assert data[1][1:] == ('contorl','60 DAS',19.2,.13,.48,0,34.2,.15)
    path, saved = saved_rows(project, tmp_path / '人工选留.sfeproj')
    assert 'Chl-error' in saved[0] and any(34.2 in row and .15 in row for row in saved[1:])
    restored = load_project(path)
    widget.load_target(next(t for t in restored.targets if t.kind == 'table'))
    assert rows(widget) == data
    widget.close()


def test_edit_undo_save_reopen_in_display_units_and_isolate_current_crop(tmp_path):
    project = paper('11')
    target, neighbour = project.targets
    raw = deepcopy(target.table_cells)
    widget = editor(project, target)
    undo = SessionUndo(project, lambda: {'target_id': target.target_id, 'stage':'table'}, lambda *_: None)
    try:
        widget.grid.item(1,4).setText('91000')
        assert rows(widget)[1][4] == 91000
        assert undo.undo() is not None
        widget.load_target(target)
        assert rows(widget) == NASCIMENTO
        assert undo.redo() is not None
        widget.load_target(neighbour)
        assert rows(widget) == NASCIMENTO
        path, saved = saved_rows(project, tmp_path / '人工编辑.sfeproj')
        assert len(saved) == 3 and saved[1][4:] == (91000,40000)
        restored = load_project(path)
        assert restored.targets[0].table_cells == raw
        widget.load_target(restored.targets[0])
        assert rows(widget)[1][4] == 91000
        assert saved_rows(restored, path)[1] == saved
    finally:
        undo.close()
        widget.close()
