"""Bounded, offline developer checks using archived real projects; no desktop automation."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication, QDialog, QMainWindow

from app.gui.pages.axis_page import AxisPage
from app.gui.workbench_window import WorkbenchWindow
from app.workbench.history import replay_history
from app.workbench.models import ReviewState
from app.workbench.project_store import load_project, save_project_pair
from app.workbench.recalc import axis_model_of, validate_axis_group
from tests.test_v4_review_b07_manual import make_page


EVIDENCE = Path(__file__).resolve().parents[1] / '测试产物/开发回归/20261031_T1_R6'


def saved(number):
    return next(EVIDENCE.glob(f'2026-{number} *.sfeproj'))


@pytest.fixture(scope='module')
def qt():
    return QApplication.instance() or QApplication([])


def sheet_rows(path):
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        assert book.sheetnames == ['Sheet1']
        return list(book.active.values)[4:]
    finally:
        book.close()


def records(panel):
    return [p for s in panel.series for p in s.points]


@pytest.mark.parametrize('number,prior_event,per_group', [(8, 19, 6), (9, 37, 9)])
def test_restore_and_compare_earlier_group_to_final_and_xlsx(number, prior_event, per_group):
    path = saved(number)
    hashes = json.loads((EVIDENCE / 'sources.json').read_text(encoding='utf8'))
    assert hashlib.sha256(path.read_bytes()).hexdigest() == hashes[path.name]
    with ZipFile(path) as z:
        raw = json.loads(z.read('manifest.json'))
    before = replay_history(raw['operation_history'], through=prior_event)['targets'][0]['panels'][0]
    assert before == raw['targets'][0]['panels'][0]
    project = load_project(path)
    panels = [p for t in project.targets for p in t.panels]
    assert [len(records(p)) for p in panels] == [per_group, per_group]
    assert len({p.point_id for panel in panels for p in records(panel)}) == 2 * per_group
    rows = sheet_rows(path.with_suffix('.xlsx'))
    assert len(rows) == 2 * per_group
    for k, panel in enumerate(panels):
        values = sorted(r[6 + (2*k if number == 8 else 0)] for r in rows[k*per_group:(k+1)*per_group])
        assert values == pytest.approx(sorted(p.y_value for p in records(panel)))


def test_axis_choice_preserves_ticks_and_other_groups_even_if_incompatible(qt):
    target = load_project(saved(8)).targets[0]
    panel, other = target.panels
    pp = make_page(panel)
    page = AxisPage(pp._engine)
    page.load_panel(target, panel)
    other_state = deepcopy(other.to_dict())
    group = panel.group('x')
    ticks = [(t.tick_id, t.text, t.pixel, t.value) for t in group.ticks]
    page._set_model_type(group, 'category')
    assert group.manual_model_type == 'category' and validate_axis_group(group)[0]
    page._set_model_type(group, 'linear')
    assert group.manual_model_type == 'linear' and validate_axis_group(group)[0]
    assert ticks == [(t.tick_id, t.text, t.pixel, t.value) for t in group.ticks]
    before = deepcopy(panel.to_dict())
    page._set_model_type(group, 'log10')  # the real X scale includes zero
    assert panel.to_dict() == before and other.to_dict() == other_state
    t9 = load_project(saved(9)).targets[0]
    p9 = t9.panels[0]
    page.load_panel(t9, p9)
    before = deepcopy(p9.to_dict())
    page._set_model_type(p9.group('x'), 'linear')  # control/eco2/eo3 are labels
    assert p9.to_dict() == before


def select(page, row, field):
    col = page._table_fields.index(field)
    page.table.setCurrentCell(row, col)
    page._locate_from_table(row, col)


def test_explicit_panel_switch_and_save_keep_distinct_owners(qt, tmp_path):
    project = load_project(saved(8))
    target = project.targets[0]
    first, second = target.panels
    records(second)[0].review_state = ReviewState.PENDING
    page = make_page(first)
    page.load_panel(target, first)
    page._focus_mode = True
    window = QMainWindow()
    window.project, window._active_target = project, target
    window._current_panel = lambda: page._panel
    window.flow = SimpleNamespace(set_step=lambda step: None)
    page.panel_switch_requested.connect(lambda i: page.load_panel(target, target.panels[i]))
    page.confirmed.connect(lambda *args: WorkbenchWindow._points_confirmed(window, *args))
    page._confirm()
    dialog = window.findChild(QDialog)
    assert page._panel is first and dialog._target is target
    assert dialog._panel is first
    page.panel_selector.setCurrentIndex(1)
    assert page._panel is second
    writes = []
    window._panel_jobs = SimpleNamespace(submit=lambda *args: writes.append(args))
    from PySide6.QtWidgets import QPushButton
    next(b for b in dialog.findChildren(QPushButton) if '重新取点' in b.text()).click()
    assert not writes
    fixed = deepcopy(first.to_dict())
    select(page, 0, 'y_value')
    series, dest = page._ordered_rows()[0]
    expected = axis_model_of(second.group('y')).pixel_to_value(615)
    page._begin_coordinate_pick((series.series_id, dest.point_id), 'y_value')
    page._on_image_click(401, 615)
    assert dest.y_value == pytest.approx(expected)
    page.load_panel(target, first)
    assert first.to_dict() == fixed and len(page._visible_point_ids()) == 6
    path, workbook = save_project_pair(project, tmp_path / 'both.sfeproj')
    restored = load_project(path).targets[0]
    assert restored.panels[0].to_dict() == fixed
    assert next(p for p in records(restored.panels[1]) if p.point_id == dest.point_id).y_value == pytest.approx(expected)
    rows = sheet_rows(workbook)
    assert len(rows) == 12
    assert sorted(r[6] for r in rows[:6]) == pytest.approx(sorted(p.y_value for p in records(first)))
    assert sorted(r[8] for r in rows[6:]) == pytest.approx(sorted(p.y_value for p in records(second)))


def test_errors_skip_filled_and_zero_then_only_replace_explicit_cell(qt):
    target = load_project(saved(9)).targets[1]
    page = make_page(target.panels[0])
    page.load_panel(target, target.panels[0])
    pts = [p for s, p in page._ordered_rows()]
    first, hole, filled, hole2 = pts[:4]
    first.error, first.error_lower, first.error_upper = 0, None, None
    for p in (hole, hole2):
        page._clear_point_fields(p, ['error'])
    unchanged = deepcopy(filled.to_dict())
    expected = lambda px, p: abs(axis_model_of(page._panel.group('y')).pixel_to_value(px) - p.y_value)
    page.table.clearSelection()
    page.btn_add_error.setChecked(True)
    page._on_image_click(400, 333)
    page._on_image_click(400, 390)
    assert first.error == 0 and filled.to_dict() == unchanged
    assert (hole.error, hole2.error) == pytest.approx((expected(333,hole), expected(390,hole2)))
    assert all(p.error is not None for p in pts)
    snap = deepcopy(page._panel.to_dict())
    page._on_image_click(400, 491)
    assert page._panel.to_dict() == snap
    select(page, 0, 'error')
    page._on_image_click(400, 496)
    assert first.error == pytest.approx(expected(496,first)) and first.error != 0
    snap = deepcopy(page._panel.to_dict())
    page._on_image_click(401, 497)
    assert page._panel.to_dict() == snap


def test_explicit_coordinate_pick_edits_one_cell_and_add_appends(qt):
    target = load_project(saved(8)).targets[0]
    panel = target.panels[0]
    page = make_page(panel)
    page.load_panel(target, panel)
    pts = [p for _, p in page._ordered_rows()]
    first, hole, _, hole2 = pts[:4]
    px, py = lambda x: axis_model_of(panel.group('x')).pixel_to_value(x), lambda y: axis_model_of(panel.group('y')).pixel_to_value(y)
    page._clear_point_fields(hole, ['x_value'])
    page._clear_point_fields(hole2, ['y_value'])
    page._reload_table()
    saved_y = (hole.pixel_y, hole.y_value, hole.error)
    saved_x = (hole2.pixel_x, hole2.x_value, hole2.error)
    before = deepcopy(first.to_dict())
    owners = {p.point_id: (s.series_id, p.point_id) for s in panel.series for p in s.points}
    page._begin_coordinate_pick(owners[hole.point_id], 'x_value')
    page._on_image_click(470, 480)
    page._begin_coordinate_pick(owners[hole2.point_id], 'y_value')
    page._on_image_click(390, 370)
    assert first.to_dict() == before
    assert hole.x_value == pytest.approx(px(470)) and (hole.pixel_y, hole.y_value, hole.error) == saved_y
    assert hole2.y_value == pytest.approx(py(370)) and (hole2.pixel_x,hole2.x_value,hole2.error) == saved_x
    page._begin_coordinate_pick(owners[first.point_id], 'y_value')
    page._on_image_click(755, 345)
    assert first.y_value == pytest.approx(py(345))
    assert (first.pixel_x, first.x_value, first.error) == (before['pixel_x'], before['x_value'], before['error'])
    before = [deepcopy(p.to_dict()) for p in pts]
    page.btn_add.setChecked(True)
    page._on_image_click(420, 258)
    assert [p.to_dict() for p in pts] == before and len(records(panel)) == len(pts)+1
