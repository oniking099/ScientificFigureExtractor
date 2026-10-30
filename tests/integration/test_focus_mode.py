"""【V4 批次7】取点页聚焦↔汇总双视图测试。

用户拍板设计：默认聚焦窄表（系列|X|Y|误差-sd 当前子图）→ 逐子图
"✓ 确认本子图" → 全部确认自动切汇总大表；确认后人工可改（MANUAL_CORRECTED）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


def _make_two_panel_page(qapp):
    """两个子图的取点页（a: 3 点未确认、b: 2 点未确认）。"""
    from app.gui.pages.points_page import PointsPage
    from tests.integration.test_v4_phase1_gui import FakeEngine, make_panel_with_points
    from app.workbench.models import ExtractionTarget, Panel, Series, DataPoint

    page = PointsPage(FakeEngine())
    target = ExtractionTarget(kind="chart")
    panel_a = make_panel_with_points()          # 4 点（含 1 污染点被隔离）
    panel_a.label = "a"
    panel_b = Panel(label="b", bbox_analysis=(0, 0, 400, 300))
    s2 = Series(name="S2")
    s2.points = [DataPoint(pixel_x=100, pixel_y=100),
                 DataPoint(pixel_x=200, pixel_y=150)]
    for p in s2.points:
        p.x_value, p.y_value = p.pixel_x, p.pixel_y
    panel_b.series = [s2]
    target.panels = [panel_a, panel_b]
    page.load_panel(target, panel_a)
    QApplication.processEvents()
    return page, target, panel_a, panel_b


def test_focus_mode_default_and_columns(qapp):
    """默认进聚焦模式：窄表 4 列（系列/X/Y/误差），当前子图全系列。"""
    page, target, pa, pb = _make_two_panel_page(qapp)
    assert page._focus_mode is True, "应默认聚焦模式"
    assert page.table.columnCount() == 4, "聚焦表固定 4 列"
    headers = [page.table.horizontalHeaderItem(i).text()
               for i in range(4)]
    assert headers[0] == "系列"
    # 当前子图 a 的全部点（测试替身不走后处理，4 点全在）
    assert page.table.rowCount() == 4


def test_focus_edit_updates_value(qapp):
    """聚焦表改 Y 值 → point.y_value 变（编辑链走通）。"""
    page, target, pa, pb = _make_two_panel_page(qapp)
    from app.workbench.models import ReviewState
    pt = pa.series[0].points[0]
    row = next(r for r in range(page.table.rowCount())
               if page.table.item(r, 0).data(256)[1] == pt.point_id)
    page.table.item(row, 2).setText("100")
    QApplication.processEvents()
    assert pt.review_state == ReviewState.MANUAL_CORRECTED


def test_confirm_advances_to_next_panel(qapp):
    """确认子图 a → 自动切子图 b（panel_switch 信号）。"""
    from app.gui.pages.points_page import _panel_unconfirmed

    page, target, pa, pb = _make_two_panel_page(qapp)
    switched = []
    page.panel_switch_requested.connect(lambda i: switched.append(i))
    page._confirm()
    QApplication.processEvents()
    assert not _panel_unconfirmed(pa), "子图 a 应全部 CONFIRMED"
    assert switched and switched[0] == 1, f"应切到子图 b（index=1），实际 {switched}"


def test_confirm_last_panel_enters_summary(qapp):
    """确认最后一个子图 → 自动切汇总大表（列数>4）。"""
    page, target, pa, pb = _make_two_panel_page(qapp)
    # 先确认 a（切到 b），再确认 b → 无下一子图 → 进汇总
    page._confirm()
    page.load_panel(target, pb)          # 切到 b
    page._confirm()
    QApplication.processEvents()
    assert page._focus_mode is False, "全部确认后应切汇总大表"
    assert page.table.columnCount() > 4, "汇总表应含因子/误差类型/置信度/状态等全列"
    assert page.btn_confirm.isVisible() is False


def test_mode_toggle_and_back(qapp):
    """手动切换：聚焦→汇总→聚焦，表格列数/按钮文案对应变化。"""
    page, target, pa, pb = _make_two_panel_page(qapp)
    page._toggle_mode()
    assert page._focus_mode is False
    assert page.table.columnCount() > 4
    assert "汇总" not in page.btn_mode_toggle.text()
    page._toggle_mode()
    assert page._focus_mode is True
    assert page.table.columnCount() == 4
