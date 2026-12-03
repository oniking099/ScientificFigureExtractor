from copy import deepcopy
from pathlib import Path
from shutil import copyfile

import pytest
from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from app.workbench.project_store import load_project
from app.workbench.recalc import axis_model_of
from tests.test_workbench_recovery_20261121 import qt, window


SOURCE = (Path(__file__).resolve().parents[1] / '测试产物/开发回归/20261123_02_补数据点逐格续填'
          / '原始副本/2026-6 Tarannum, N et al.2026.sfeproj')


@pytest.fixture
def page(window, tmp_path, qt):
    path = tmp_path / SOURCE.name
    copyfile(SOURCE, path)
    window.load_project_file(path)
    qt.processEvents()
    page = window.points_page
    assert page.isVisible() and page.table.rowCount() == 17
    page.image_view.reset_zoom()
    return page


def rows(page):
    return {p.point_id: p for s,p in page._ordered_rows()}


def snapshot(page):
    return {k:deepcopy(p.to_dict()) for k,p in rows(page).items()}


def choose(page, row, field):
    table = page.table
    item = table.item(row, page._table_fields.index(field))
    table.scrollToItem(item)
    QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=table.visualItemRect(item).center())
    return item.data(Qt.UserRole)[1]


def click_graph(page, x, y):
    view = page.image_view
    pos = view.mapFromScene(QPointF(x,y))
    assert view.viewport().rect().contains(pos)
    where = view.mapToScene(pos)
    QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=pos)
    QApplication.processEvents()
    return where.x(), where.y()


def test_no_selection_fills_first_blank_then_appends(page):
    page.table.clearSelection()
    before = snapshot(page)
    hole = list(before)[7]
    assert rows(page)[hole].x_value is None and rows(page)[hole].y_value is None
    QTest.mouseClick(page.btn_add, Qt.LeftButton)
    px, py = click_graph(page, 1128, 840)
    assert list(rows(page)) == list(before)
    q = rows(page)[hole]
    assert (q.pixel_x, q.pixel_y) == pytest.approx((px, py))
    assert q.y_value == pytest.approx(axis_model_of(page._panel.group('y')).pixel_to_value(py))
    assert all(q.to_dict() == before[k] for k,q in rows(page).items() if k != hole)
    px, py = click_graph(page, 1108, 800)
    last = list(rows(page).values())[-1]
    assert last.point_id not in before and (last.pixel_x,last.pixel_y) == pytest.approx((px,py))
    last_id, old_x = last.point_id, last.pixel_x
    choose(page, page.table.rowCount()-1, 'y_value')
    QTest.keyClick(page.table, Qt.Key_Delete)
    page.table.clearSelection()
    _, y = click_graph(page, 1340, 830)
    assert list(rows(page))[-1] == last_id and len(rows(page)) == len(before)+1
    assert (rows(page)[last_id].pixel_x,rows(page)[last_id].pixel_y) == pytest.approx((old_x,y))


def test_selected_y_only_then_lower_holes_and_append(page, window):
    page._insert_table_row(12, 'below')
    before = snapshot(page)
    upper, lower = list(before)[7], list(before)[13]
    selected = choose(page, 9, 'y_value')
    QTest.mouseClick(page.btn_add, Qt.LeftButton)
    _, y = click_graph(page, 1190, 833)
    assert rows(page)[selected].pixel_y == pytest.approx(y)
    assert rows(page)[selected].pixel_x == before[selected]['pixel_x']
    x, y = click_graph(page, 1250, 790)
    assert (rows(page)[lower].pixel_x, rows(page)[lower].pixel_y) == pytest.approx((x, y))
    assert rows(page)[lower].x_value is not None and rows(page)[lower].y_value is not None
    assert len(rows(page)) == len(before)
    assert rows(page)[upper].to_dict() == before[upper]
    px, py = click_graph(page, 1252, 751)
    saved = snapshot(page)
    added = list(saved)[-1]
    assert added not in before and (saved[added]['pixel_x'],saved[added]['pixel_y']) == pytest.approx((px,py))
    assert all(saved[k] == v for k,v in before.items() if k not in (selected,lower))
    assert window._autosave.save()
    stored = load_project(window._project_file_path)
    from app.workbench.point_rows import table_rows
    assert {q.point_id:q.to_dict() for _,q in table_rows(stored.targets[0].panels[0])} == saved


def test_selected_x_continues_only_x_and_can_retarget(page):
    QTest.mouseClick(page.btn_add, Qt.LeftButton)
    selected = choose(page, 2, 'x_value')
    before = snapshot(page)
    hole = list(before)[7]
    x, _ = click_graph(page, 1086, 798)
    assert rows(page)[selected].pixel_x == pytest.approx(x)
    assert rows(page)[selected].pixel_y == before[selected]['pixel_y']
    x, y = click_graph(page, 1234, 823)
    assert (rows(page)[hole].pixel_x, rows(page)[hole].pixel_y) == pytest.approx((x, y))
    assert rows(page)[hole].x_value is not None and rows(page)[hole].y_value is not None
    choose(page, 7, 'y_value')
    _, y = click_graph(page, 1338, 793)
    assert rows(page)[hole].pixel_x == pytest.approx(x) and rows(page)[hole].pixel_y == pytest.approx(y)
    assert all(p.to_dict()==before[k] for k,p in rows(page).items() if k not in (selected,hole))


def test_manual_from_zero_and_noncoordinate_selection(page):
    before = snapshot(page)
    choose(page, 0, 'series')
    QTest.mouseClick(page.btn_add, Qt.LeftButton)
    click_graph(page, 980, 821)
    assert snapshot(page) == before
    QTimer.singleShot(0, lambda: QApplication.activeModalWidget().button(QMessageBox.Yes).click())
    QTest.mouseClick(page.chk_manual, Qt.LeftButton)
    assert page.table.rowCount() == 0 and page.btn_add.isChecked()
    click_graph(page, 950, 832)
    first = choose(page, 0, 'y_value')
    old = rows(page)[first].to_dict()
    click_graph(page, 1070, 789)
    assert page.table.rowCount() == 2 and rows(page)[first].to_dict() == old


def test_error_fills_only_existing_points_and_stops_at_bottom(page):
    # Zero is a recorded error, and must be skipped after the explicit pick.
    page.table.item(15, page._table_fields.index('error')).setText('0')
    assert list(rows(page).values())[15].error == 0
    page.table.clearSelection()
    QTest.mouseClick(page.btn_add_error, Qt.LeftButton)
    before = snapshot(page)
    keys = list(before)
    click_graph(page, 897, 740)
    assert rows(page)[keys[0]].error is not None
    assert rows(page)[keys[1]].to_dict() == before[keys[1]]
    choose(page, 14, 'error')
    _, py = click_graph(page, 1395, 775)
    assert py in (rows(page)[keys[14]].error_pixel_upper, rows(page)[keys[14]].error_pixel_lower)
    _, py = click_graph(page, 1420, 800)
    assert py in (rows(page)[keys[16]].error_pixel_upper, rows(page)[keys[16]].error_pixel_lower)
    assert rows(page)[keys[15]].to_dict() == before[keys[15]]
    filled = snapshot(page)
    click_graph(page, 1400, 777)
    assert snapshot(page) == filled and '补数据点' in page.edit_hint.text()
    assert all(filled[k] == before[k] for k in keys if k not in (keys[0],keys[14],keys[16]))
