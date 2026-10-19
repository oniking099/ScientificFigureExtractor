"""【V4 批次3】>1s 操作反馈（§十一-3）：繁忙光标+状态栏"⏳ …"，异常必恢复。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


def make_window(qapp):
    from app.core.context import AppContext
    from app.gui.workbench_window import WorkbenchWindow

    return WorkbenchWindow(AppContext.build(log_to_console=False))


def test_busy_cursor_and_status_and_restore(qapp):
    window = make_window(qapp)
    with window._busy("正在测试反馈"):
        cursor = QApplication.overrideCursor()
        assert cursor is not None and \
            cursor.shape() == Qt.CursorShape.WaitCursor, "应显示繁忙光标"
        assert "正在测试反馈" in window.statusBar().currentMessage()
    assert QApplication.overrideCursor() is None, "退出后必须恢复光标"


def test_busy_restores_cursor_on_exception(qapp):
    window = make_window(qapp)
    with pytest.raises(RuntimeError):
        with window._busy("会炸的操作"):
            raise RuntimeError("boom")
    assert QApplication.overrideCursor() is None, \
        "异常退出也必须恢复光标（否则永久沙漏）"


def test_axis_page_busy(qapp):
    from app.gui.pages.axis_page import AxisPage
    from tests.integration.test_v4_phase1_gui import FakeEngine

    page = AxisPage(FakeEngine())
    with page._busy("页面级操作"):
        assert QApplication.overrideCursor() is not None
    assert QApplication.overrideCursor() is None
