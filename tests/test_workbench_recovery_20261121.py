"""Exercise the compact workbench through focused Qt controls on real project copies."""
import os
from copy import deepcopy
from pathlib import Path
from shutil import copy2
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QInputDialog, QLineEdit

from app.core.config_manager import ConfigManager
from app.gui.workbench_window import WorkbenchWindow


ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / '测试产物/开发回归/20261121_04_紧凑界面功能恢复/基准工程'
PAPER2 = '2026-2 Longxin He et al.2025.sfeproj'
PAPER3 = '2026-3 Anselmo-Moreira F et al.2026.sfeproj'


@pytest.fixture(scope='module')
def qt():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(qt, tmp_path):
    config = ConfigManager(ROOT / 'config/default.yaml', tmp_path / 'user.yaml')
    for key in ('llm.enabled', 'llm_verify.enabled', 'v4.enhance', 'v4.bpath'):
        config.set(key, False)
    config.set('tasks.work_root', str(tmp_path))
    win = WorkbenchWindow(SimpleNamespace(config=config, compute=None))
    win.setGeometry(10, 36, 900, 640)
    win.show()
    win.activateWindow()
    qt.processEvents()
    yield win
    win.hide()
    win.project._session_undo.close()
    if win._document is not None:
        win._document.close()
    win.deleteLater()
    qt.processEvents()


def load_copy(win, tmp_path, name):
    source = SAMPLES / name
    if not source.is_file():
        pytest.skip(f'需要真实工程副本 {source}')
    path = tmp_path / name
    copy2(source, path)
    win.load_project_file(path)
    QApplication.processEvents()
    assert win._project_file_path == path


def keystroke(window, key, modifiers=Qt.NoModifier):
    QTest.keyClick(window.windowHandle(), key, modifiers)
    QApplication.processEvents()


def test_document_arrows_follow_reading_focus(window, tmp_path):
    load_copy(window, tmp_path, PAPER2)
    reader = window.doc_page
    QTest.mouseClick(window.flow._labels[0], Qt.LeftButton)
    assert reader.isVisible() and reader._current_page == 4
    keystroke(window, Qt.Key_Down)
    assert (reader._current_page, reader.thumbnails.currentRow()) == (5, 4)
    QTest.mouseClick(reader.viewer.viewport(), Qt.LeftButton,
                     pos=reader.viewer.viewport().rect().center())
    keystroke(window, Qt.Key_Up)
    assert (reader._current_page, reader.page_combo.currentText()) == (4, '4')
    reader.zoom_combo.setFocus()
    keystroke(window, Qt.Key_Down)
    assert reader._current_page == 4 and reader.zoom_combo.currentIndex() == 1
    reader.thumbnails.setFocus()
    keystroke(window, Qt.Key_Down)
    assert reader._current_page == 5
    for index, key in ((0, Qt.Key_Up), (reader.page_combo.count()-1, Qt.Key_Down)):
        reader.page_combo.setCurrentIndex(index)
        reader.viewer.setFocus()
        keystroke(window, key)
        assert reader._current_page == index + 1


def test_same_page_tick_shortcut_and_redo_restore_objects(window, tmp_path):
    load_copy(window, tmp_path, PAPER2)
    page = window.axis_page
    panel = window._current_panel()
    assert panel.label == 'b' and page.isVisible()
    before = deepcopy(panel.group('x').to_dict()['ticks'])
    others = {p.panel_id: deepcopy(p.to_dict()) for p in window._active_target.panels if p is not panel}
    view = page.image_view
    view.reset_zoom()
    x1, y1, x2, y2 = panel.bbox_analysis
    pos = view.mapFromScene(QPointF(x1 + (x2-x1)*0.21, y2 - (y2-y1)*0.07))
    assert view.viewport().rect().contains(pos)
    QTest.mouseClick(page.btn_add_tick, Qt.LeftButton)

    def input_value():
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QInputDialog):
            QTest.keyClicks(dialog.findChild(QLineEdit), '77')
            ok = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok)
            QTest.mouseClick(ok, Qt.LeftButton)
        elif dialog is not None:
            dialog.reject()

    QTimer.singleShot(0, input_value)
    QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=pos)
    QApplication.processEvents()
    added = deepcopy(window._current_panel().group('x').to_dict()['ticks'])
    old_ids = {tick['tick_id'] for tick in before}
    assert [tick['text'] for tick in added if tick['tick_id'] not in old_ids] == ['77']
    assert len(added) == len(before) + 1
    keystroke(window, Qt.Key_Z, Qt.ControlModifier)
    assert window._current_panel().group('x').to_dict()['ticks'] == before
    QTest.mouseClick(window.btn_redo, Qt.LeftButton)
    assert window._current_panel().group('x').to_dict()['ticks'] == added
    assert {p.panel_id: p.to_dict() for p in window._active_target.panels if p.panel_id in others} == others


def start_y_edit(win, text):
    page = win.points_page
    table = page.table
    item = table.item(0, page._table_fields.index('y_value'))
    table.scrollToItem(item)
    pos = table.visualItemRect(item).center()
    QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=pos)
    QTest.mouseDClick(table.viewport(), Qt.LeftButton, pos=pos)
    QApplication.processEvents()
    editor = table.indexWidget(table.currentIndex())
    assert isinstance(editor, QLineEdit)
    QTest.keyClick(editor, Qt.Key_A, Qt.ControlModifier)
    QTest.keyClicks(editor, text)
    return editor


def test_point_cell_undo_after_enter(window, tmp_path):
    load_copy(window, tmp_path, PAPER3)
    before = deepcopy(window._current_panel().to_dict()['series'])
    start_y_edit(window, '0.0345')
    keystroke(window, Qt.Key_Return)
    edited = deepcopy(window._current_panel().to_dict()['series'])
    assert before != edited
    keystroke(window, Qt.Key_Z, Qt.ControlModifier)
    assert window._current_panel().to_dict()['series'] == before
    QTest.mouseClick(window.btn_redo, Qt.LeftButton)
    assert window._current_panel().to_dict()['series'] == edited


def test_point_cell_undo_while_typing(window, tmp_path):
    load_copy(window, tmp_path, PAPER3)
    before = deepcopy(window._current_panel().to_dict()['series'])
    editor = start_y_edit(window, '0.0355')
    assert QApplication.focusWidget() is editor and editor.text() == '0.0355'
    keystroke(window, Qt.Key_Z, Qt.ControlModifier)
    assert window._current_panel().to_dict()['series'] == before
    assert window.btn_redo.isEnabled() and not window.btn_undo.isEnabled()
    QTest.mouseClick(window.btn_redo, Qt.LeftButton)
    page = window.points_page
    assert float(page.table.item(0, page._table_fields.index('y_value')).text()) == 0.0355


def assert_card_centered(window):
    card = window.operation_status.overlay
    assert card.isVisible()
    offset = card.mapToGlobal(card.rect().center()) - window.frameGeometry().center()
    assert max(abs(offset.x()), abs(offset.y())) <= 1, offset


def test_exclusive_wait_stays_centered_until_cancel(window):
    status = window._operation_status
    token = status.begin('智能定标')
    cancelled = []
    status.set_cancel(token, lambda: cancelled.append(token))
    status.phase(token, '核对当前子图')
    window.resize(1020, 560)
    QTest.qWait(2100)
    assert_card_centered(window)
    view = window.operation_status
    assert '智能定标' in view._card_title.text() and '核对当前子图' in view._card_phase.text()
    assert '已等待' in view._card_elapsed.text()
    QTest.mouseClick(view.cancel_button, Qt.LeftButton)
    assert cancelled == [token] and not view.overlay.isVisible()


def test_background_wait_stays_centered_and_click_through(window):
    status = window._operation_status
    token = status.begin('后台语义核对', exclusive=False)
    window.move(75, 63)
    window.resize(980, 600)
    QTest.qWait(2100)
    assert_card_centered(window)
    view = window.operation_status
    assert view.overlay.testAttribute(Qt.WA_TransparentForMouseEvents)
    assert '后台语义核对' in view._card_title.text() and not view.cancel_button.isVisible()
    status.finish(token)
    assert not view.overlay.isVisible()


def test_business_dialog_center_uses_workbench_not_child(window, qt):
    dialog = QInputDialog(window.doc_page.viewer)
    dialog.setLabelText('请输入刻度名称')
    dialog.move(3, 4)  # a remembered position, away from the workbench center
    try:
        dialog.show()
        qt.processEvents()
        offset = dialog.frameGeometry().center() - window.frameGeometry().center()
        assert max(abs(offset.x()), abs(offset.y())) <= 1, offset
    finally:
        dialog.reject()
