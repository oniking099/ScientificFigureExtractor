"""Work through Qt's editor, clipboard and settings-dialog entry points offscreen."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLineEdit

from app.core.config_manager import ConfigManager
from app.gui.workbench_window import WorkbenchWindow
from app.workbench.history import start_history
from app.workbench.models import ExtractionTarget
from tests.test_v4_review_b07_manual import panel_with_series


@pytest.fixture
def window(tmp_path):
    app = QApplication.instance() or QApplication([])
    config = ConfigManager(Path(__file__).resolve().parents[1] / 'config/default.yaml',
                           tmp_path / 'user.yaml')
    config.save_user_section('llm.enabled', False)
    win = WorkbenchWindow(SimpleNamespace(config=config, compute=None), automation=True)
    target = ExtractionTarget(kind='chart', panels=[panel_with_series()])
    win.project.targets = [target]
    start_history(win.project, 'new_document')
    win._select_panel(target, 0)
    win.show()
    win.activateWindow()
    app.processEvents()
    yield win
    win.hide()
    win.deleteLater()
    app.processEvents()


def undo_key(widget):
    QTest.keyClick(widget, Qt.Key_Z, Qt.ControlModifier)
    QApplication.processEvents()


def edit_cell(table, row, column, text):
    table.setCurrentCell(row, column)
    table.setFocus()
    table.editItem(table.item(row, column))
    editor = table.indexWidget(table.currentIndex())
    assert isinstance(editor, QLineEdit)
    editor.selectAll()
    QTest.keyClicks(editor, text)
    QApplication.processEvents()
    return editor


def test_controls_commit_focused_cell_once_and_keep_previous_step_on_invalid(window):
    assert window.btn_undo.isHidden()
    window._show_points()
    page = window.points_page
    col = page._table_fields.index('y_value')
    table = page.table
    assert window.btn_undo.isVisible() and not window.btn_undo.isEnabled()
    QTest.keyClick(edit_cell(table, 0, col, '210'), Qt.Key_Return)
    QApplication.processEvents()
    assert float(table.item(0, col).text()) == 210
    editor = edit_cell(table, 0, col, 'oops')
    undo_key(editor)
    assert float(table.item(0, col).text()) == 210
    editor = edit_cell(table, 0, col, '230')
    QTest.mouseClick(window.btn_undo, Qt.LeftButton)
    assert float(table.item(0, col).text()) == 210
    undo_key(table)
    assert float(table.item(0, col).text()) == 200
    assert not window.btn_undo.isEnabled()

    point = window._current_panel().series[0].points[0]
    previous = deepcopy(point.to_dict()), deepcopy(window.project.corrections_log)
    table.selectRow(0)

    def accept_point_change():
        dialog = QApplication.activeModalWidget()
        dialog.y_value.setValue(249.5)
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
    QTimer.singleShot(0, accept_point_change)
    page.edit_point_dialog()
    assert point.extra['logged'] and window.project.corrections_log[-1]['corrected'] == 249.5
    QTest.mouseClick(window.btn_undo, Qt.LeftButton)
    assert (point.to_dict(), window.project.corrections_log) == previous


def test_pasted_range_is_one_project_step(window):
    window._show_points()
    page = window.points_page
    panel = window._current_panel()
    original = deepcopy(panel.to_dict())
    col = page._table_fields.index('y_value')
    page.table.setCurrentCell(0, col)
    QApplication.clipboard().setText('211\t1.5\n312\t2')
    QTest.keyClick(page.table, Qt.Key_V, Qt.ControlModifier)
    assert [(s.points[0].y_value, s.points[0].error) for s in panel.series] == [(211, 1.5), (312, 2)]
    QTest.mouseClick(window.btn_undo, Qt.LeftButton)
    assert window._current_panel().to_dict() == original
    assert not window.btn_undo.isEnabled()


def test_settings_draft_cancel_and_saved_pair_undo(window):
    from app.gui.dialogs.llm_settings_dialog import LLMSettingsDialog

    manager = window._ctx.config
    initial = {key: deepcopy(manager.get(key)) for key in ('llm', 'llm_verify')}
    main_key, verify_key = 'unit-main-secret', 'unit-verifier-secret'
    failures = []

    def edit_dialog():
        dialog = QApplication.activeModalWidget()
        try:
            assert isinstance(dialog, LLMSettingsDialog)
            dialog.api_key_edit.setText(main_key)
            QApplication.processEvents()
            dialog.verify_api_key_edit.setText(verify_key)
            QApplication.processEvents()
            QTest.mouseClick(dialog.btn_undo, Qt.LeftButton)
            assert dialog.verify_api_key_edit.text() == initial['llm_verify']['api_key']
            assert dialog.api_key_edit.text() == main_key
            undo_key(dialog.api_key_edit)
            assert dialog.api_key_edit.text() == initial['llm']['api_key']
            dialog.api_key_edit.setText(main_key)
            dialog.verify_api_key_edit.setText(verify_key)
            buttons = dialog.findChild(QDialogButtonBox)
            dialog.verify_enabled_check.setChecked(True)
            buttons.button(QDialogButtonBox.Save).click()
            assert manager.get('llm') == initial['llm'] and dialog.isVisible()
            dialog.verify_model_edit.setText('offline-test')
            buttons.button(QDialogButtonBox.Save).click()
        except BaseException as exc:
            failures.append(exc)
            dialog.reject()

    QTimer.singleShot(0, edit_dialog)
    window.btn_llm.click()
    if failures:
        raise failures[0]
    assert manager.get('llm.api_key') == main_key
    assert manager.get('llm_verify.api_key') == verify_key

    def cancel_draft():
        dialog = QApplication.activeModalWidget()
        dialog.proxy_edit.setText('discard')
        dialog.reject()
    QTimer.singleShot(0, cancel_draft)
    window.btn_llm.click()
    undo_key(window)
    reopened = ConfigManager(manager.default_path, manager.user_path)
    assert {key: reopened.get(key) for key in initial} == initial
    history = json.dumps(window.project.operation_history)
    assert main_key not in history and verify_key not in history
