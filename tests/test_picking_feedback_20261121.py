"""Seven focused regressions from the Martins and Anselmo-Moreira project sessions."""
from copy import deepcopy
from pathlib import Path
from shutil import copyfile
from time import monotonic, sleep

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog, QLineEdit, QMessageBox
import pytest

from tests.test_workbench_recovery_20261121 import qt, window, keystroke
from app.gui.widgets.chart_image_view import ResizableRectItem
from app.workbench.project_store import load_project
from app.workbench.recalc import axis_model_of


ARCHIVE = Path(__file__).resolve().parents[1] / '测试产物/开发回归/20261121_05_连续取点与图面操作/输入'
PAPER3 = '2026-3 Anselmo-Moreira F et al.2026.sfeproj'
PAPER5 = '2026-5 Martins T S et al.2026.sfeproj'


def restore(win, folder, name, *, points=True):
    path = folder / name
    copyfile(ARCHIVE / name, path)
    win.load_project_file(path)
    if points and win.stack.currentWidget() is not win.points_page:
        win._show_points()
    QApplication.processEvents()
    assert win._project_file_path == path
    return path


def measures(panel):
    return {p.point_id: deepcopy(p.to_dict()) for s in panel.series for p in s.points}


class Shows(QObject):
    def __init__(self, widget):
        super().__init__(widget)
        self.count = 0
        self.paints = []
        widget.installEventFilter(self)

    def eventFilter(self, receiver, event):
        if event.type() == QEvent.Show:
            self.count += 1
        elif event.type() == QEvent.Paint:
            self.paints.append(monotonic())
        return False


def test_mouse_and_keyboard_paging_silent(window, tmp_path, qt):
    restore(window, tmp_path, PAPER3)
    QTest.mouseClick(window.flow._labels[0], Qt.LeftButton)
    reader = window.doc_page
    start = reader._current_page
    shows = Shows(window.operation_status.overlay)
    keystroke(window, Qt.Key_Down)
    assert reader._current_page == start + 1
    QTest.mouseClick(reader.btn_prev, Qt.LeftButton)
    qt.processEvents()
    assert reader._current_page == start and shows.count == 0


def test_progress_threshold_and_cleanup(window, qt, tmp_path, monkeypatch):
    status = window._operation_status
    card = window.operation_status.overlay
    shows = Shows(card)
    short = status.begin('短任务')
    qt.processEvents()
    assert not card.isVisible()
    status.finish(short)
    long = status.begin('长任务')
    status.phase(long, '进行中')
    QTest.qWait(1200)
    assert not card.isVisible()
    QTest.qWait(1100)
    assert card.isVisible() and '长任务' in window.operation_status._card_title.text()
    status.finish(long)
    qt.processEvents()
    assert not card.isVisible() and shows.count == 1
    # Exercise the normal synchronous archive-open path with a slow disk boundary.
    from app.gui import workbench_window
    interval = []
    def slow_read(path):
        interval.append(monotonic())
        sleep(2.35)
        project = load_project(path)
        interval.append(monotonic())
        return project
    monkeypatch.setattr(workbench_window, 'load_project', slow_read)
    restore(window, tmp_path, PAPER3)
    assert any(interval[0] + 1.9 <= when < interval[1] for when in shows.paints)
    assert not card.isVisible()


def test_y_header_opens_with_visible_unit(window, tmp_path, qt):
    restore(window, tmp_path, PAPER3)
    page = window.points_page
    window._on_points_panel_switch(1)
    qt.processEvents()
    col = page._table_fields.index('y_value')
    shown = page.table.horizontalHeaderItem(col).text()
    assert '(' in shown and ')' in shown
    saved = deepcopy(page._panel.to_dict())
    captured = []

    def inspect():
        dlg = QApplication.activeModalWidget()
        if isinstance(dlg, QInputDialog):
            captured.append(dlg.findChild(QLineEdit).text())
            dlg.accept()
        elif dlg:
            dlg.reject()

    header = page.table.horizontalHeader()
    page.table.scrollToItem(page.table.item(0, col))
    qt.processEvents()
    QTimer.singleShot(0, inspect)
    pos = QPoint(header.sectionViewportPosition(col) + header.sectionSize(col)//2, header.height()//2)
    QTest.mouseDClick(header.viewport(), Qt.LeftButton, pos=pos)
    qt.processEvents()
    assert captured == [shown] and page._panel.to_dict() == saved


def test_fit_and_manual_zoom_survive_navigation_and_reopen(window, tmp_path, qt):
    path = restore(window, tmp_path, PAPER3)
    page = window.points_page
    view = page.image_view
    window.resize(1900, 1000)
    qt.processEvents()
    width, height = view.image_size()
    expected = min(view.viewport().width()/width, view.viewport().height()/height)
    assert view.current_zoom() == pytest.approx(expected, rel=.045)
    view.zoom_to(view.current_zoom() * 3)
    manual = view.current_zoom()
    window.resize(1390, 770)
    qt.processEvents()
    assert view.current_zoom() == pytest.approx(manual)
    view.centerOn(width * .55, height * .53)
    anchor = view.mapToScene(view.viewport().rect().center())
    orig = window._active_panel_index
    window._on_points_panel_switch(1-orig)
    window._on_points_panel_switch(orig)
    qt.processEvents()
    assert view.current_zoom() == pytest.approx(manual)
    assert (view.mapToScene(view.viewport().rect().center()) - anchor).manhattanLength() <= 4/manual
    assert window._autosave.save()
    window.load_project_file(path)
    qt.processEvents()
    assert view.current_zoom() == pytest.approx(manual)
    assert (view.mapToScene(view.viewport().rect().center()) - anchor).manhattanLength() <= 4/manual


def test_manual_takeover_cancel_clear_and_undo(window, tmp_path, qt):
    restore(window, tmp_path, '工程5_历史第90步.sfeproj')
    page = window.points_page
    before = deepcopy(page._panel.to_dict())
    siblings = {p.panel_id: deepcopy(p.to_dict()) for p in page._target.panels if p is not page._panel}
    assert measures(page._panel) and page._panel.point_table['draft_rows']
    observed = []

    def choose(accept):
        dlg = QApplication.activeModalWidget()
        if isinstance(dlg, QMessageBox):
            observed.append(accept)
            role = QMessageBox.Yes if accept else QMessageBox.Cancel
            button = dlg.button(role)
            if button:
                QTest.mouseClick(button, Qt.LeftButton)
            elif accept:
                next(b for b in dlg.buttons() if dlg.buttonRole(b) in
                     (QMessageBox.AcceptRole, QMessageBox.DestructiveRole, QMessageBox.YesRole)).click()
            else:
                dlg.reject()

    QTimer.singleShot(0, lambda: choose(False))
    QTest.mouseClick(page.chk_manual, Qt.LeftButton)
    qt.processEvents()
    assert observed == [False] and page._panel.to_dict() == before
    QTimer.singleShot(0, lambda: choose(True))
    QTest.mouseClick(page.chk_manual, Qt.LeftButton)
    qt.processEvents()
    assert observed == [False, True] and not measures(page._panel)
    assert not page._panel.point_table.get('draft_rows') and page.table.rowCount() == 0
    assert page.btn_add.isChecked() and page.image_view.viewport().cursor().shape() == Qt.CrossCursor
    assert page._panel.to_dict()['axis_groups'] == before['axis_groups']
    keystroke(window, Qt.Key_Z, Qt.ControlModifier)
    assert window._current_panel().to_dict() == before
    assert {p.panel_id:p.to_dict() for p in window._active_target.panels if p.panel_id in siblings} == siblings


def test_clicks_append_both_coordinates_beyond_historical_drafts(window, tmp_path, qt):
    for seq in (90, 108):
        restore(window, tmp_path, f'工程5_历史第{seq}步.sfeproj')
        page = window.points_page
        panel = page._panel
        assert panel.panel_id == 'pan-03c45ab7'
        orig = measures(panel)
        drafts = deepcopy(panel.point_table['draft_rows'])
        assert len(drafts) == (2 if seq == 90 else 3)
        view = page.image_view
        view.reset_zoom()
        QTest.mouseClick(page.btn_add, Qt.LeftButton)
        # These historical rows have typed X and Y values. Their pending
        # category position does not make the displayed coordinate cells blank.
        page.table.clearSelection()
        ids = []
        for x, y in ((318,349),(528,413),(737,321),(948,327)):
            pos = view.mapFromScene(QPointF(x, y))
            click = view.mapToScene(pos)
            assert view.viewport().rect().contains(pos)
            QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=pos)
            qt.processEvents()
            now = measures(panel)
            fresh = now.keys() - orig.keys() - set(ids)
            assert len(fresh) == 1
            pid = fresh.pop()
            point = now[pid]
            assert (point['pixel_x'], point['pixel_y']) == pytest.approx((click.x(),click.y()))
            assert point['y_value'] == pytest.approx(axis_model_of(panel.group('y')).pixel_to_value(click.y()))
            assert point['x_value'] == len(ids)
            ids.append(pid)
        assert all(now[k] == v for k,v in orig.items()) and panel.point_table['draft_rows'] == drafts
        assert [key[1] for key in page._visible_point_ids()][-4:] == ids
        # Existing-cell correction is a separate, single-use command. It must
        # not reuse the X position of the next click for a Y-only correction.
        chosen = next(key for key in page._visible_point_ids() if key[1] == ids[0])
        page._begin_coordinate_pick(chosen, 'y_value')
        pos = view.mapFromScene(QPointF(740, 410))
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=pos)
        corrected = measures(panel)
        assert corrected.keys() == now.keys()
        assert corrected[ids[0]]['pixel_x'] == now[ids[0]]['pixel_x']
        assert corrected[ids[0]]['pixel_y'] == pytest.approx(view.mapToScene(pos).y())
        assert all(corrected[k] == now[k] for k in now if k != ids[0])
        assert not page.btn_add.isChecked()
        # A directly selected X cell is a value replacement, including a typed
        # category that had no measured X yet. Keep the row's prefilled Y.
        draft_id = next(iter(drafts))
        visual = next(i for i, key in enumerate(page._visible_point_ids()) if key[1] == draft_id)
        item = page.table.item(visual, page._table_fields.index('x_value'))
        page.table.scrollToItem(item)
        QTest.mouseClick(page.table.viewport(), Qt.LeftButton, pos=page.table.visualItemRect(item).center())
        QTest.mouseClick(page.btn_add, Qt.LeftButton)
        pos = view.mapFromScene(QPointF(740, 410))
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=pos)
        new_point = measures(panel)[draft_id]
        assert new_point['x_value'] == 2 and new_point['pixel_x'] == pytest.approx(view.mapToScene(pos).x())
        assert new_point['y_value'] == drafts[draft_id]['point']['y_value']
    source = load_project(ARCHIVE / PAPER5)
    gold = measures(source.targets[0].panels[0])
    restore(window, tmp_path, PAPER5)
    assert len(gold) == 12 and sum(p['error'] is not None for p in gold.values()) == 8
    assert measures(window.points_page._panel) == gold


def test_crosshair_over_frame_and_after_pan(window, tmp_path, qt):
    restore(window, tmp_path, PAPER5)
    page = window.points_page
    view = page.image_view
    view.reset_zoom()
    rect = ResizableRectItem(QRectF(300, 350, 150, 90), lambda *_: None)
    view.scene().addItem(rect)
    QTest.mouseClick(page.btn_add, Qt.LeftButton)
    pos = view.mapFromScene(QPointF(300,350))
    QTest.mouseMove(view.viewport(), pos)
    qt.processEvents()
    assert view.viewport().cursor().shape() == Qt.CrossCursor
    QTest.mousePress(view.viewport(), Qt.MiddleButton, pos=pos)
    QTest.mouseRelease(view.viewport(), Qt.MiddleButton, pos=pos)
    assert view.viewport().cursor().shape() == Qt.CrossCursor
    QTest.mouseClick(page.btn_add_error, Qt.LeftButton)
    QTest.mouseMove(view.viewport(), view.mapFromScene(QPointF(450,440)))
    assert view.viewport().cursor().shape() == Qt.CrossCursor
    QTest.mouseClick(window.flow._labels[1], Qt.LeftButton)
    axis = window.axis_page
    assert axis.isVisible()
    QTest.mouseClick(axis.btn_add_tick, Qt.LeftButton)
    assert axis.image_view.viewport().cursor().shape() == Qt.CrossCursor
    window._on_axis_panel_switch(1)
    assert not measures(axis._panel) and not axis.chk_manual.isChecked()
    QTest.mouseClick(axis.chk_manual, Qt.LeftButton)
    assert axis.btn_add_tick.isChecked() and axis._pending_click
    assert axis.image_view.viewport().cursor().shape() == Qt.CrossCursor
