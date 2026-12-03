from copy import deepcopy
from pathlib import Path
import json
from zipfile import ZipFile

from openpyxl import load_workbook
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.gui.pages.points_page import PointsPage
from app.workbench.engine import WorkbenchEngine
from app.workbench.history import replay_history
from app.workbench.models import WorkbenchProject
from app.workbench.project_store import load_project, materialize_project_source, save_project, save_project_pair


ARCHIVE = Path(__file__).resolve().parents[1] / '测试产物/人工验收/20261120_01_原文行序与单位/原始副本'
ARCHIVE_89 = ARCHIVE.parents[1] / '20261120_03_排序表头分图与图例/原始副本'


def sample(number, seq=None, archive=ARCHIVE):
    path = next(archive.glob(f'2026-{number} *.sfeproj'))
    if seq is None:
        return load_project(path)
    with ZipFile(path) as source:
        manifest = json.loads(source.read('manifest.json'))
        manifest.update(replay_history(manifest['operation_history'], seq))
        manifest.pop('operation_history')
        project = WorkbenchProject.from_dict(manifest)
        project.source_document_bytes = source.read('source.pdf')
    return project


def page_for(project, index, tmp_path):
    engine = WorkbenchEngine()
    engine.load_document(materialize_project_source(project, tmp_path/'source'))
    page = PointsPage(engine)
    page._history_project_provider = lambda: project
    target = project.targets[0]
    page.load_panel(target, target.panels[index])
    return page


def ids(page):
    return [page.table.item(r, 0).data(Qt.UserRole)[1] for r in range(page.table.rowCount())]


def choose_row_action(page, title):
    selected = []
    def choose():
        menu = QApplication.activePopupWidget()
        if menu is None:
            return
        action = next((a for a in menu.actions() if a.text() == title), None)
        if action is None:
            menu.close()
            return
        selected.append(action.text())
        menu.setActiveAction(action)
        QTest.keyClick(menu, Qt.Key_Return)

    point = page.table.visualItemRect(page.table.item(0, 0)).center()
    viewport = page.table.viewport()
    QTimer.singleShot(0, choose)
    QApplication.sendEvent(viewport, QContextMenuEvent(
        QContextMenuEvent.Mouse, point, viewport.mapToGlobal(point)))
    assert selected == [title]


def test_89_final_sort_menus_move_whole_rows_and_report_unchanged_order(tmp_path):
    qt = QApplication.instance() or QApplication([])
    project = sample(89, archive=ARCHIVE_89)
    page = page_for(project, 3, tmp_path)
    page.show()
    qt.processEvents()
    panel = page._panel
    original = deepcopy([s.to_dict() for s in panel.series])
    before = ids(page)
    grouped = [before[i] for i in (0, 2, 4, 1, 3, 5)]
    choose_row_action(page, '自动排序：先 X，再系列')
    assert ids(page) == before
    assert page.edit_hint.isVisible() and '已是所选顺序' in page.edit_hint.text()
    choose_row_action(page, '自动排序：先系列，再 X')
    assert ids(page) == grouped
    assert [s.to_dict() for s in panel.series] == original
    saved, xlsx = save_project_pair(project, tmp_path/'89-order.sfeproj')
    book = load_workbook(xlsx)
    exported_ids = [c.comment.text.split('point_id=')[1].splitlines()[0]
                    for row in book.active for c in row if c.comment and 'point_id=' in c.comment.text]
    book.close()
    assert [pid for pid in exported_ids if pid in before] == grouped
    reopened = load_project(saved)
    page._history_project_provider = lambda: reopened
    page.load_panel(reopened.targets[0], reopened.targets[0].panels[3])
    assert ids(page) == grouped
    choose_row_action(page, '自动排序：先 X，再系列')
    assert ids(page) == before
    assert [s.to_dict() for s in page._panel.series] == original
    page.close()


def test_89_history_173_sort_menus_use_actual_x_with_or_without_treatment(tmp_path):
    qt = QApplication.instance() or QApplication([])
    project = sample(89, 173, archive=ARCHIVE_89)
    target = project.targets[0]
    page = page_for(project, 0, tmp_path)
    page.show()
    qt.processEvents()
    named = ids(page)
    choose_row_action(page, '自动排序：先系列，再 X')
    assert ids(page) == [named[i] for i in (0, 2, 4, 1, 3, 5)]
    choose_row_action(page, '自动排序：先 X，再系列')
    assert ids(page) == named
    page.load_panel(target, target.panels[3])
    unnamed = ids(page)
    original = deepcopy([s.to_dict() for s in page._panel.series])
    choose_row_action(page, '自动排序：先系列，再 X')
    assert ids(page) == unnamed and '当前 6 行均无可区分的 treatment' in page.edit_hint.text()
    choose_row_action(page, '将当前行下移')
    assert ids(page)[:2] == unnamed[1::-1]
    choose_row_action(page, '自动排序：先 X，再系列')
    assert ids(page) == unnamed and [s.to_dict() for s in page._panel.series] == original
    page.close()


def test_88_group_sort_and_alternating_sort_move_whole_rows_only(tmp_path):
    qt = QApplication.instance() or QApplication([])
    project = sample(88, 96)
    page = page_for(project, 1, tmp_path)
    before = ids(page)
    original = deepcopy([s.to_dict() for s in page._panel.series])
    page._sort_table_points('series')
    assert ids(page) == [before[i] for i in (3, 0, 1, 2, 4, 5, 6, 7)]
    page._sort_table_points('x')
    expected = [before[i] for i in (3, 4, 0, 5, 1, 6, 2, 7)]
    assert ids(page) == expected
    assert [s.to_dict() for s in page._panel.series] == original
    saved, xlsx = save_project_pair(project, tmp_path/'88-order.sfeproj')
    restored = load_project(saved)
    page.load_panel(restored.targets[0], restored.targets[0].panels[1])
    assert ids(page) == expected
    book = load_workbook(xlsx)
    workbook_ids = [c.comment.text.split('point_id=')[1].splitlines()[0]
                    for row in book.active for c in row if c.comment and 'point_id=' in c.comment.text]
    book.close()
    assert [i for i in workbook_ids if i in expected] == expected
    page.close()


def test_88_ten_observations_and_unidentified_series(tmp_path):
    qt = QApplication.instance() or QApplication([])
    project = sample(88)
    page = page_for(project, 2, tmp_path)
    for panel in project.targets[0].panels[2:4]:
        page.load_panel(project.targets[0], panel)
        before = ids(page)
        assert len(before) == 10
        page._sort_table_points('series')
        assert ids(page) == before
        page._sort_table_points('x')
        assert ids(page) == [before[i] for i in (0,5,1,6,2,7,3,8,4,9)]
    old = sample(88, 69)
    page.load_panel(old.targets[0], old.targets[0].panels[1])
    before = ids(page)
    page._sort_table_points('series')
    assert ids(page) == before and '系列' in page.edit_hint.text()
    # Giving two unbound series the same circle colour still cannot distinguish treatments.
    for series in page._panel.series:
        for point in series.points:
            point.extra.update(marker_shape='circle', marker_color=[0, 0, 0])
    page._sort_table_points('series')
    assert ids(page) == before and '系列' in page.edit_hint.text()
    # The first confirmation of an acquisition with known treatments uses the
    # same ordering without a context-menu action; another confirmation must
    # preserve a subsequent manual move.
    first = sample(88, 96)
    group = first.targets[0].panels[1]
    group.point_table['pending_first_sort'] = True
    page._history_project_provider = lambda: first
    page.load_panel(first.targets[0], group)
    before = ids(page)
    page._confirm()
    assert ids(page) == [before[i] for i in (3,0,1,2,4,5,6,7)]
    page._move_table_row(1,-1)
    manual = ids(page)
    page._confirm()
    assert ids(page) == manual
    page.close()


def test_inserted_rows_keep_their_place_without_creating_measurements(tmp_path):
    qt = QApplication.instance() or QApplication([])
    project = sample(85)
    page = page_for(project, 0, tmp_path)
    before = ids(page)
    physical = deepcopy([s.to_dict() for s in page._panel.series])
    page.show()
    qt.processEvents()
    def choose_insert():
        menu = QApplication.activePopupWidget()
        action = next(a for a in menu.actions() if a.text() == '在上方插入行')
        menu.setActiveAction(action)
        QTest.keyClick(menu, Qt.Key_Return)
    QTimer.singleShot(0, choose_insert)
    page.table.customContextMenuRequested.emit(page.table.visualItemRect(page.table.item(2, 1)).center())
    assert page.table.rowCount() == len(before) + 1
    assert ids(page)[:2] + ids(page)[3:] == before
    assert all(page.table.item(2,c).text() == '' for c in range(page.table.columnCount()))
    assert [s.to_dict() for s in page._panel.series] == physical
    hole = ids(page)[2]
    page._move_table_row(2, 1)
    assert ids(page)[3] == hole and [s.to_dict() for s in page._panel.series] == physical
    saved, xlsx = save_project_pair(project,tmp_path/'85-blank.sfeproj')
    restored = load_project(saved)
    page.load_panel(restored.targets[0], restored.targets[0].panels[0])
    assert ids(page)[3] == hole
    book = load_workbook(xlsx)
    assert all(hole not in c.comment.text for row in book.active for c in row if c.comment)
    book.close()
    page.close()

    # The pre-fix saved event retains an old physical pixel on its cleared row.
    from app.workbench.point_rows import table_rows
    legacy = sample(85, 99)
    ghost = 'pt-7dcd0b56'
    frame = next(p for t in legacy.targets for p in t.panels
                 if any(q.point_id == ghost for s in p.series for q in s.points))
    old_table_ids = [q.point_id for _, q in table_rows(frame)]
    archived = save_project(legacy, tmp_path/'legacy_85.sfeproj')
    reopened = load_project(archived)
    frame = next(p for t in reopened.targets for p in t.panels if p.panel_id == frame.panel_id)
    assert old_table_ids == [q.point_id for _, q in table_rows(frame)]
    assert not any(q.point_id == ghost for s in frame.series for q in s.points)
    assert frame.point_table['draft_rows'][ghost]['point']['extra']['table_draft']
    assert sum(e['action'] == 'point.table.empty_rows.recover'
               for e in reopened.operation_history['events']) == 1
