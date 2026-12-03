from pathlib import Path
from shutil import copyfile

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from tests.test_editable_point_row_order import choose_row_action
from tests.test_point_fill_20261123 import choose, click_graph, rows, snapshot
from tests.test_workbench_recovery_20261121 import keystroke, qt, window


SAMPLES = (Path(__file__).resolve().parents[1]
           / '测试产物/开发回归/20261123_03_人工点图表对应/原始副本')
BLANK = '工程6_第108步_补点前.sfeproj'
PARTIAL = '2026-6 Tarannum, N et al.2026.sfeproj'
EIGHTH = 'pt-300315f5'


def open_page(window, tmp_path, sample):
    path = tmp_path / sample
    copyfile(SAMPLES / sample, path)
    window.load_project_file(path)
    page = window.points_page
    if window.stack.currentWidget() is not page:
        window._show_points()
    QApplication.processEvents()
    assert window._project_file_path == path
    assert page._panel.label == 'b' and page.table.rowCount() == 16
    assert page.table.item(7, 0).data(Qt.UserRole)[1] == EIGHTH
    page.image_view.reset_zoom()
    return page


def guides_at(page, x, y):
    vertical, horizontal = (item.line() for item in page._guide_lines)
    assert (vertical.x1(), vertical.x2(), horizontal.y1(), horizontal.y2()) == pytest.approx((x, x, y, y))
    ring, = page._highlight_rings
    assert ring.scene() is page.image_view.scene() and ring.isVisible()
    assert (ring.scenePos().x(), ring.scenePos().y()) == pytest.approx((x, y))


def click_visible_marker(page, x, y, key, field):
    view = page.image_view
    view.zoom_to(5)
    view.centerOn(x, y)
    QApplication.processEvents()
    click_graph(page, x, y)
    item = page.table.currentItem()
    assert item.isSelected() and item.data(Qt.UserRole)[1] == key
    assert page._table_fields[item.column()] == field
    guides_at(page, x, y)


def pick_eighth(page, field, *, near_right_edge=False):
    before = snapshot(page)
    assert choose(page, 7, field) == EIGHTH
    QTest.mouseClick(page.btn_add, Qt.LeftButton)
    x, y = click_graph(page, 1411 if near_right_edge else 1132, 780)
    point = rows(page)[EIGHTH]
    assert (point.pixel_x, point.pixel_y) == pytest.approx((x, y))
    # The Y axis increases by 100 for every 86 2/3 image pixels upward.
    ordinal, cultivar = (3, 'RAJ-4037') if near_right_edge else (1, 'RAJ-4079')
    assert point.x_value == ordinal and point.y_value == pytest.approx(1579.3269230769229 - y * 15 / 13)
    assert page.table.item(7, page._table_fields.index('x_value')).text() == cultivar
    assert float(page.table.item(7, page._table_fields.index('y_value')).text()) == pytest.approx(point.y_value, abs=.05)
    assert EIGHTH not in page._panel.point_table.get('draft_rows', {})
    assert sum(p.point_id == EIGHTH for s in page._panel.series for p in s.points) == 1
    assert page.table.rowCount() == len(before)
    assert all(p.to_dict() == before[k] for k, p in rows(page).items() if k != EIGHTH)
    QTest.mouseClick(page.btn_add, Qt.LeftButton)
    return x, y


def test_selected_blank_x_creates_visible_xy_point(window, tmp_path):
    page = open_page(window, tmp_path, BLANK)
    assert rows(page)[EIGHTH].x_value is None and rows(page)[EIGHTH].y_value is None
    x, y = pick_eighth(page, 'x_value')
    choose(page, 7, 'x_value')
    guides_at(page, x, y)
    choose(page, 0, 'y_value')
    click_visible_marker(page, x, y, EIGHTH, 'y_value')


def test_selected_blank_y_keeps_point_identity_through_sort(window, tmp_path):
    page = open_page(window, tmp_path, BLANK)
    assert rows(page)[EIGHTH].x_value is None and rows(page)[EIGHTH].y_value is None
    x, y = pick_eighth(page, 'y_value', near_right_edge=True)
    choose(page, 7, 'y_value')
    guides_at(page, x, y)
    page.table.scrollToItem(page.table.item(0, 0))
    choose_row_action(page, '自动排序：先 X，再系列')
    assert page.table.item(14, 0).data(Qt.UserRole)[1] == EIGHTH
    for row in (0, page.table.rowCount() - 1):
        key = choose(page, row, 'y_value')
        point = rows(page)[key]
        guides_at(page, point.pixel_x, point.pixel_y)
        page.table.clearSelection()
        click_visible_marker(page, point.pixel_x, point.pixel_y, key, 'y_value')
    click_visible_marker(page, x, y, EIGHTH, 'y_value')


def test_repick_legacy_y_draft_undo_redo_save_and_reopen(window, tmp_path):
    page = open_page(window, tmp_path, PARTIAL)
    before = snapshot(page)
    assert before[EIGHTH]['x_value'] is None and before[EIGHTH]['y_value'] == pytest.approx(672.9894864750637)
    assert not any(p.point_id == EIGHTH for s in page._panel.series for p in s.points)
    x, y = pick_eighth(page, 'y_value')
    after = snapshot(page)
    # An unresolved categorical X must not turn a measured row back into a draft.
    choose(page, 7, 'x_value')
    QTest.mouseClick(page.btn_add, Qt.LeftButton)
    page.image_view.zoom_to(8)
    page.image_view.centerOn(866, 800)
    click_graph(page, 866, 800)
    assert snapshot(page) == after and EIGHTH not in page._panel.point_table.get('draft_rows', {})
    QTest.mouseClick(page.btn_add, Qt.LeftButton)
    keystroke(window, Qt.Key_Z, Qt.ControlModifier)
    assert snapshot(page) == before
    QTest.mouseClick(window.btn_redo, Qt.LeftButton)
    assert snapshot(page) == after
    assert window._save_project()
    window.load_project_file(tmp_path / PARTIAL)
    QApplication.processEvents()
    assert snapshot(page) == after
    choose(page, 0, 'y_value')
    click_visible_marker(page, x, y, EIGHTH, 'y_value')
    QTest.mouseClick(page.btn_confirm, Qt.LeftButton)
    QApplication.processEvents()
    assert window._save_project()
    from openpyxl import load_workbook
    book = load_workbook((tmp_path / PARTIAL).with_suffix('.xlsx'))
    try:
        linked = [c for row in book.active for c in row if c.comment and
                  'point_id=' + EIGHTH in c.comment.text]
        assert len(linked) == 1
        assert linked[0].value == pytest.approx(after[EIGHTH]['y_value'] * 1000)
    finally:
        book.close()


def test_automatic_and_manual_error_markers_select_owning_error_cells(window, tmp_path):
    page = open_page(window, tmp_path, PARTIAL)
    before = snapshot(page)
    auto = before['pt-83400463']
    assert auto['pixel_y'] == 863 and auto['error_pixel_upper'] == 859
    choose(page, 0, 'y_value')
    # At the normal fit scale a short error can overlap its own point.
    # The exposed end of the cap must remain selectable without zooming.
    view = page.image_view
    cap_tip = view.mapFromScene(QPointF(953.5, 859)) + QPoint(9, 0)
    QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=cap_tip)
    assert page.table.currentItem().data(Qt.UserRole)[1] == 'pt-83400463'
    assert page._table_fields[page.table.currentColumn()] == 'error'
    click_visible_marker(page, 953.5, 859, 'pt-83400463', 'error')
    assert snapshot(page) == before
    page.image_view.reset_zoom()
    key = choose(page, 0, 'error')
    QTest.mouseClick(page.btn_add_error, Qt.LeftButton)
    x, y = click_graph(page, 912, 735)
    point = rows(page)[key]
    assert point.extra['manual_error_endpoint'] == pytest.approx({'x': x, 'y': y})
    assert point.error == pytest.approx(abs(y - point.pixel_y) * 15 / 13)
    guides_at(page, point.pixel_x, y)
    QTest.mouseClick(page.btn_add_error, Qt.LeftButton)
    choose(page, 2, 'error')
    click_visible_marker(page, point.pixel_x, y, key, 'error')
    assert all(p.to_dict() == before[k] for k, p in rows(page).items() if k != key)
