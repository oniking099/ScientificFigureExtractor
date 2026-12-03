"""Multi-level sorting of the editable point table, checked on the real project 110 copy."""
from copy import deepcopy
from pathlib import Path

import pytest
from openpyxl import load_workbook
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from app.gui.pages.points_page import PointsPage
from app.workbench.engine import WorkbenchEngine
from app.workbench.point_rows import sort_rows, sort_rows_by, table_rows
from app.workbench.point_table import is_locked_sort_column
from app.workbench.project_store import load_project, materialize_project_source, save_project_pair
from app.workbench.session_undo import SessionUndo

ARCHIVE = Path(__file__).resolve().parents[1] / '测试产物/人工验收/20261201_03_取点表多列排序/原始副本'

# Panel (B): series column CFA/O3, nutrient 50/0, X 13/15/17/20, in the order saved in the project.
SAVED = ['pt-80cd1ba5', 'pt-de324a4f', 'pt-24f518fa', 'pt-bb14b627',
         'pt-f3d83102', 'pt-ddf9c1bb', 'pt-8bdee7f0', 'pt-65a6c46a',
         'pt-77a60045', 'pt-fc9e13dd', 'pt-8d209fc6', 'pt-bc4175ac',
         'pt-d5f4e8ee', 'pt-2dffc0d5', 'pt-239de781', 'pt-a259b4c1']
# nutrient ascending, then treatment (series column) descending, then leaf age descending.
BY_LEVELS = [SAVED[i] for i in (15, 14, 13, 12, 7, 6, 5, 4, 11, 10, 9, 8, 3, 2, 1, 0)]
LEVELS = [('nutrient', False), ('series', True), ('x_value', True)]


def project_110():
    path = next(ARCHIVE.glob('2026-110 *.sfeproj'), None)
    if path is None:
        pytest.skip('需要人工验收目录中的工程 110 副本')
    return load_project(path)


def panel_b(project):
    return next(p for t in project.targets for p in t.panels if p.title == '(B)')


def custom(panel, name):
    return next(c['id'] for c in panel.point_table['custom_columns'] if c['name'].strip() == name)


def keys(panel):
    return [(custom(panel, field) if field == 'nutrient' else field, descending) for field, descending in LEVELS]


def ids_of(panel):
    return [p.point_id for _, p in table_rows(panel)]


def rank(text):
    try:
        return 0, float(str(text).strip())
    except ValueError:
        return 1, str(text).casefold()


def test_sort_rows_by_orders_levels_and_keeps_measurements():
    project = project_110()
    target = project.targets[0]
    panel = panel_b(project)
    physical = deepcopy([s.to_dict() for s in panel.series])
    assert ids_of(panel) == SAVED
    assert sort_rows_by(panel, keys(panel), target=target)
    assert ids_of(panel) == BY_LEVELS
    assert panel.point_table['row_sort'] == 'multi'
    assert panel.point_table['row_sort_keys'] == [[field, descending] for field, descending in keys(panel)]
    assert [s.to_dict() for s in panel.series] == physical
    # Reversing the first level swaps the two nutrient blocks; each block keeps its inner order.
    reversed_keys = [(keys(panel)[0][0], True), *keys(panel)[1:]]
    sort_rows_by(panel, reversed_keys, target=target)
    assert ids_of(panel) == BY_LEVELS[8:] + BY_LEVELS[:8]
    # The same levels again change nothing; no level is an error.
    assert not sort_rows_by(panel, reversed_keys, target=target)
    with pytest.raises(ValueError):
        sort_rows_by(panel, [], target=target)
    # The earlier automatic sort still works and drops the recorded levels.
    sort_rows(panel, 'x', target=target)
    assert 'row_sort_keys' not in panel.point_table and panel.point_table['row_sort'] == 'x'
    xs = [p.x_value for _, p in table_rows(panel)]
    assert xs == sorted(xs)


def test_locked_sort_columns_are_measurements_errors_and_sample_counts():
    assert is_locked_sort_column('y_value', 'Asat(umol.m-2.s-1)')
    assert is_locked_sort_column('error', 'Asat-error')
    assert is_locked_sort_column('custom:abc', 'n')
    assert is_locked_sort_column('custom:abc', 'n(leaves)')
    assert not is_locked_sort_column('custom:abc', 'nutrient')
    assert not is_locked_sort_column('series', '系列')
    assert not is_locked_sort_column('x_value', 'Leaf age (DALE)')
    assert not is_locked_sort_column('factor:genotype', 'genotype')


def page_for(project, tmp_path):
    qt = QApplication.instance() or QApplication([])
    engine = WorkbenchEngine()
    engine.load_document(materialize_project_source(project, tmp_path/'source'))
    page = PointsPage(engine)
    page._history_project_provider = lambda: project
    page.load_panel(project.targets[0], panel_b(project))
    page.show()
    qt.processEvents()
    return page


def ids(page):
    return [page.table.item(r, 0).data(Qt.UserRole)[1] for r in range(page.table.rowCount())]


def column(page, field):
    return next(c for c in range(page.table.columnCount()) if page._field_at(c) == field)


def marks(page):
    return page.table.horizontalHeader().marks


def test_dialog_sort_marks_saves_reopens_and_exports(tmp_path):
    project = project_110()
    page = page_for(project, tmp_path)
    target, panel = page._target, page._panel
    physical = deepcopy([s.to_dict() for s in panel.series])
    undo = SessionUndo(project, lambda: {'target_id': target.target_id, 'stage': 'points'}, lambda *_: None)
    assert ids(page) == SAVED
    page._sort_dialog()
    window = page._sort_window
    window.set_levels(keys(panel))
    window.apply()
    assert ids(page) == BY_LEVELS
    assert marks(page) == {column(page, keys(panel)[0][0]): (1, False), column(page, 'series'): (2, True),
                           column(page, 'x_value'): (3, True)}
    assert '已按' in page.edit_hint.text() and 'Ctrl+Z' in page.edit_hint.text()
    assert [s.to_dict() for s in panel.series] == physical
    qt = QApplication.instance()
    qt.processEvents()
    assert window.isVisible()
    # Independent check: every neighbouring pair follows the first level where they differ.
    columns = [column(page, field) for field, _ in keys(panel)]
    shown = [[page.table.item(r, c).text() for c in columns] for r in range(page.table.rowCount())]
    for upper, lower in zip(shown, shown[1:]):
        for (_, descending), above, below in zip(keys(panel), upper, lower):
            if above != below:
                assert (rank(below) > rank(above)) is (not descending)
                break
    # The workbook pairs rows of several panels that share the same conditions and keeps the
    # first panel's order, so the first panel must carry the same levels for Excel to follow.
    first = target.panels[0]
    sort_rows_by(first, [(custom(first, 'nutrient'), False), ('series', True), ('x_value', True)], target=target)
    saved, xlsx = save_project_pair(project, tmp_path/'110-sort.sfeproj')
    restored = load_project(saved)
    page.load_panel(restored.targets[0], panel_b(restored))
    assert ids(page) == BY_LEVELS and marks(page)
    book = load_workbook(xlsx)
    sheet = book.active
    heading = next(row for row in sheet.iter_rows() if any(c.value == 'Leaf age (DALE)' for c in row))
    names = {str(c.value).strip(): c.column for c in heading if c.value is not None}
    rows = [tuple(sheet.cell(r, names[name]).value for name in ('nutrient', 'treatment', 'Leaf age (DALE)'))
            for r in range(heading[0].row + 1, sheet.max_row + 1)]
    book.close()
    block = [(treatment, age) for treatment in ('O3', 'CFA') for age in (20, 17, 15, 13)]
    assert [row for row in rows if row[2] is not None] == [(0, *row) for row in block] + [(50, *row) for row in block]
    undo.undo()
    page.load_panel(target, panel)
    assert ids(page) == SAVED and marks(page) == {}
    page.close()
    undo.close()


def test_dialog_offers_only_sortable_columns_and_edits_clear_marks(tmp_path):
    project = project_110()
    page = page_for(project, tmp_path)
    panel = page._panel
    nutrient, n = custom(panel, 'nutrient'), custom(panel, 'n')
    sortable, excluded = page._sort_columns()
    assert [field for field, _ in sortable] == [nutrient, 'series', 'x_value']
    assert excluded == [page.table.horizontalHeaderItem(column(page, n)).text(),
                        page.table.horizontalHeaderItem(column(page, 'y_value')).text(),
                        page.table.horizontalHeaderItem(column(page, 'error')).text()]
    page._sort_dialog()
    window = page._sort_window
    offered = window.offered()
    assert 'nutrient' in offered and 'n' not in offered
    window.set_levels([(nutrient, False), ('x_value', False)])
    window.apply()
    assert marks(page) == {column(page, nutrient): (1, False), column(page, 'x_value'): (2, False)}
    # Editing one cell keeps the current order and drops the recorded levels.
    order = ids(page)
    page.table.item(0, column(page, nutrient)).setText('25')
    qt = QApplication.instance()
    qt.processEvents()
    assert ids(page) == order and marks(page) == {}
    assert 'row_sort_keys' not in panel.point_table and panel.point_table['row_sort'] == 'manual'
    # A new multi-level sort is recorded again; moving a row by hand clears it once more.
    window.set_levels([(nutrient, True), ('x_value', False)])
    window.apply()
    assert marks(page) and ids(page) != order
    page._move_table_row(0, 1)
    assert marks(page) == {} and 'row_sort_keys' not in panel.point_table
    page.close()
