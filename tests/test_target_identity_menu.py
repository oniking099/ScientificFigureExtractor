from copy import deepcopy
from pathlib import Path
from shutil import copy2

import pytest
from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QLineEdit, QMenu, QPushButton

from app.workbench.models import WorkbenchProject
from app.workbench.project_store import load_project
from test_project_history_gui import make_window


@pytest.fixture
def session(tmp_path):
    archive = Path(__file__).resolve().parents[1] / '测试产物/开发回归/20261101_T22/原始工程'
    original = next(archive.glob('*.sfeproj'), None)
    if original is None:
        pytest.skip('需要归档的真实工程 8')
    path = tmp_path / original.name
    copy2(original, path)
    app = QApplication.instance() or QApplication([])
    window = make_window(WorkbenchProject(), tmp_path)
    window.show()
    window.load_project_file(path)
    assert window._project_file_path == path
    app.processEvents()
    yield window, path
    window.hide()
    window.deleteLater()


def leave_number_blank(target):
    target.figure_no = ''
    if target.figure_schema:
        target.figure_schema.figure_no = ''


def identity_dialog(window):
    return next(d for d in window.findChildren(QDialog) if d.isVisible() and '号确认' in d.windowTitle())


def button(dialog, text):
    return next(b for b in dialog.findChildren(QPushButton) if b.text() == text)


def right_click_target(window, row, name):
    listing = window.target_list
    window._goto_step(1)
    QApplication.processEvents()
    pos = listing.visualItemRect(listing.item(row)).center()
    QTest.mouseClick(listing.viewport(), Qt.RightButton, pos=pos)
    clicked = []
    def choose():
        menu = QApplication.activePopupWidget()
        if isinstance(menu, QMenu):
            action = menu.actions()[0]
            clicked.append(action.text())
            QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(action).center())
    QTimer.singleShot(30, choose)
    event = QContextMenuEvent(QContextMenuEvent.Mouse, pos, listing.viewport().mapToGlobal(pos))
    QApplication.sendEvent(listing.viewport(), event)
    assert clicked == [name]
    return identity_dialog(window)


def test_skip_then_fill_specific_chart_without_switching_work_item(session):
    window, path = session
    table, chart = window.project.targets
    leave_number_blank(chart)
    window._open_work_item(table.target_id, '')
    window._refresh_target_list()
    before = deepcopy([t.to_dict() for t in window.project.targets])
    window._ask_figure_identity(chart)
    dialog = identity_dialog(window)
    assert not button(dialog, '确认').isEnabled()
    button(dialog, '跳过').click()
    assert '右键' in window.statusBar().currentMessage()
    assert [t.to_dict() for t in window.project.targets] == before
    assert window._save_project()
    window.load_project_file(path)
    table, chart = window.project.targets
    assert chart.figure_no == '' and window.table_page.target is table
    before = deepcopy([t.to_dict() for t in window.project.targets])
    window._engine.caption_registry = None
    dialog = right_click_target(window, 1, '补填图号…')
    assert window._active_target is table and window.doc_page.isVisible()
    assert window.target_list.currentRow() == 0
    dialog.findChild(QLineEdit).setText('  Fig. 4  ')
    button(dialog, '确认').click()
    before[1]['figure_no'] = 'Fig. 4'
    if chart.figure_schema:
        before[1]['figure_schema']['figure_no'] = 'Fig. 4'
        before[1]['figure_schema']['sources']['figure_no'] = 'human'
    assert [t.to_dict() for t in window.project.targets] == before
    assert '图 4' in window.target_list.item(1).text() and window.target_list.currentRow() == 0
    assert '图 4' in window.table_page.panel_selector.itemText(1)
    assert window._save_project() and path.with_suffix('.xlsx').is_file()
    assert [t.to_dict() for t in load_project(path).targets] == before


def test_registry_choice_cancel_and_stale_dialog(session):
    window, _ = session
    table, chart = window.project.targets
    leave_number_blank(table)
    window._open_work_item(table.target_id, '')
    window._refresh_target_list()
    before = deepcopy(chart.to_dict())
    dialog = right_click_target(window, 0, '补填表号…')
    combo = dialog.findChild(QComboBox)
    assert combo.count() >= 2 and 'Table' not in combo.itemText(1)
    combo.setCurrentIndex(1)
    expected = combo.currentText().split('（')[0]
    button(dialog, '确认').click()
    assert table.figure_no == 'Table ' + expected and '表 ' + expected in window.table_page.title.text()
    assert '表 ' + expected in window.table_page.panel_selector.currentText()
    assert chart.to_dict() == before
    leave_number_blank(chart)
    before = deepcopy(chart.to_dict())
    dialog = right_click_target(window, 1, '补填图号…')
    dialog.findChild(QLineEdit).setText('Fig. S2')
    button(dialog, '取消').click()
    assert chart.to_dict() == before
    dialog = right_click_target(window, 1, '补填图号…')
    dialog.findChild(QLineEdit).setText('Fig. S2')
    window.project.targets.remove(chart)
    history = deepcopy(window.project.operation_history)
    button(dialog, '确认').click()
    assert chart.to_dict() == before and window.project.operation_history == history
