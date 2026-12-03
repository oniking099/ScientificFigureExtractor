"""2026-11-02 四项交互优化的定向检查。

覆盖：图上数值显示开关（取点页/定标页）、X 编辑与刻度编辑行不移位、
"继续取下一组"确认裁剪后的自动定标门控、打包日期自动注入。
"""
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QRectF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QGraphicsTextItem

from app.gui.pages.axis_page import AxisPage
from app.gui.workbench_window import WorkbenchWindow
from app.workbench.engine import WorkbenchEngine
from app.workbench.history import start_history
from app.workbench.models import DataPoint, ExtractionTarget, WorkbenchProject
from app.workbench.recalc import validate_axis_group
from tests.test_v4_review_b07_manual import make_page, panel_with_series


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def scene_texts(page):
    return [it for it in page.image_view.scene().items()
            if isinstance(it, QGraphicsTextItem)]


def test_points_page_label_toggle(qapp):
    panel = panel_with_series()
    page = make_page(panel)
    try:
        assert not page.chk_labels.isChecked() and page.chk_labels.text() == "显示数值"
        assert not scene_texts(page), "默认应隐藏图上数值"
        QTest.mouseClick(page.chk_labels, Qt.LeftButton)
        assert page.chk_labels.isChecked() and page.chk_labels.text() == "隐藏数值"
        texts = scene_texts(page)
        assert texts and all(it.toPlainText() for it in texts), "开启后应显示数值文本"
        QTest.mouseClick(page.chk_labels, Qt.LeftButton)
        assert not page.chk_labels.isChecked() and page.chk_labels.text() == "显示数值"
        assert not scene_texts(page)
    finally:
        page.close()


def test_axis_page_tick_value_toggle(qapp):
    from tests.integration.test_v4_phase1_gui import FakeEngine, make_panel_with_points

    page = AxisPage(FakeEngine())
    panel = make_panel_with_points()
    page.load_panel(ExtractionTarget(kind="chart"), panel)
    QApplication.processEvents()
    assert not page.chk_labels.isChecked() and page.chk_labels.text() == "显示数值"
    assert not scene_texts(page)
    QTest.mouseClick(page.chk_labels, Qt.LeftButton)
    texts = scene_texts(page)
    expected = {str(tk.value) for g in panel.axis_groups
                for tk in g.ticks if tk.pixel is not None}
    assert texts and {it.toPlainText() for it in texts} <= expected, \
        "定标页应显示 tick.value 原样文本"
    QTest.mouseClick(page.chk_labels, Qt.LeftButton)
    assert not scene_texts(page)


def test_x_edit_keeps_row_and_enter_moves_down(qapp):
    panel = panel_with_series()
    page = make_page(panel)
    try:
        before = [page.table.item(r, 1).text() for r in range(page.table.rowCount())]
        ids_before = [page.table.item(r, 0).data(Qt.ItemDataRole.UserRole)
                      for r in range(page.table.rowCount())]
        page.table.setCurrentCell(0, 1)
        page.table.setFocus()
        page.table.editItem(page.table.item(0, 1))
        editor = page.table.indexWidget(page.table.currentIndex())
        editor.selectAll()
        QTest.keyClicks(editor, "400")
        QApplication.processEvents()   # offscreen 下输入需泵事件后才进编辑器
        QTest.keyClick(editor, Qt.Key.Key_Return)
        QApplication.processEvents()
        after = [page.table.item(r, 1).text() for r in range(page.table.rowCount())]
        ids_after = [page.table.item(r, 0).data(Qt.ItemDataRole.UserRole)
                     for r in range(page.table.rowCount())]
        assert float(after[0]) == 400 and after[1:] == before[1:], "行不得移动位置"
        assert ids_after == ids_before, "行身份顺序不得改变"
        assert (page.table.currentRow(), page.table.currentColumn()) == (1, 1), \
            "回车后应跳到下一行同列（Excel 手感）"
    finally:
        page.close()


def test_axis_tick_edit_keeps_row_position(qapp):
    from tests.integration.test_v4_phase1_gui import FakeEngine, make_panel_with_points

    page = AxisPage(FakeEngine())
    panel = make_panel_with_points()
    page.load_panel(ExtractionTarget(kind="chart"), panel)
    QApplication.processEvents()
    group = panel.axis_groups[0]
    table = next(refs["table"] for refs in page._group_widgets.values()
                 if refs["group"] is group)
    ids_before = [table.item(r, 0).data(Qt.ItemDataRole.UserRole)
                  for r in range(table.rowCount())]
    params_before = dict(group.model_params) if group.model_params else None
    table.item(0, 2).setText("50")      # 单格编辑值列，保持数值轴单调（旧行为：手工刻度跳表尾）
    QApplication.processEvents()
    ids_after = [table.item(r, 0).data(Qt.ItemDataRole.UserRole)
                 for r in range(table.rowCount())]
    assert ids_after == ids_before, "刻度编辑后行不得重排"
    assert table.item(0, 2).text() == "50", "编辑值应写入并规范显示"
    # 轴重拟合照常：模型参数已按新值重算且组状态刷新（选值打破等差时
    # 会拟合成分段线性，validate 口径随选值而变，不作为本改动断言）
    assert group.model_params and group.model_params != params_before
    assert next(refs["conf"].text() for refs in page._group_widgets.values()
                if refs["group"] is group), "组状态应刷新"


def _collection_window(qapp, tmp_path):
    panel = panel_with_series()
    project = WorkbenchProject(targets=[ExtractionTarget(kind='chart', panels=[panel])])
    start_history(project, 'test_start')
    config = SimpleNamespace(get={'llm.enabled': False}.get,
                             resolve_path=lambda p: tmp_path / 'work')
    win = WorkbenchWindow(SimpleNamespace(config=config, compute=None))
    win.project = project
    win._active_target = project.targets[0]
    target = project.targets[0]
    target._analysis_image = np.zeros((800, 1000, 3), np.uint8)
    win._enter_panel_stage()
    return win, target


def test_collection_crop_confirm_calibrate_gates(qapp, tmp_path, monkeypatch):
    """正常触发 / 恢复分叉带点 / 删单轴分叉 / 人工接管 四种门控。"""
    from app.workbench.manual_stages import set_manual_calibration

    win, target = _collection_window(qapp, tmp_path)
    try:
        axis = win.axis_page
        calls = []
        # panel_analysis_requested 在 WorkbenchWindow 构造时已绑定到
        # _calibrate_new_panel（真实方法 → submit），只拦 submit 即可
        monkeypatch.setattr(win._panel_jobs, 'submit',
                            lambda *a, **k: calls.append((a[2].panel_id, a[4])) or True)
        base = target.panels[0]

        # ① 正常："继续取下一组"→ 框范围→确认 → 等待定标
        axis.load_panel(target, base)
        axis.start_new_collection()
        first = target.panels[-1]
        assert first.collection.get('needs_region') and not any(
            s.points for s in first.series)
        axis.btn_confirm_crop.click()
        axis._on_crop_edited(QRectF(100, 100, 500, 450))
        axis.btn_confirm_crop.click()
        QApplication.processEvents()
        assert not calls, "确认范围后等待用户选择定标"

        # ② 恢复分叉（带已取点）：不得触发
        axis.load_panel(target, first)
        axis.start_new_collection()
        second = target.panels[-1]
        second.series[0].points.append(DataPoint(pixel_x=300, pixel_y=300))
        calls.clear()
        axis.btn_confirm_crop.click()
        axis._on_crop_edited(QRectF(100, 100, 500, 450))
        axis.btn_confirm_crop.click()
        QApplication.processEvents()
        assert not any(p == second.panel_id and op == 'calibrate'
                       for p, op in calls), "带已取点的组分叉不得自动定标"
        assert second.series[0].points, "已取点必须保留"

        # ③ 删单轴分叉（保留一侧轴）：不得触发——从带完整 Y 轴的 base 分叉
        axis.load_panel(target, base)
        axis.start_new_collection(clear_roles=('x',))
        third = target.panels[-1]
        assert third.collection.get('copied_axes'), "前置：单轴保留分叉"
        calls.clear()
        axis.btn_confirm_crop.click()
        axis._on_crop_edited(QRectF(100, 100, 500, 450))
        axis.btn_confirm_crop.click()
        QApplication.processEvents()
        assert not any(p == third.panel_id and op == 'calibrate'
                       for p, op in calls), "保留轴的分叉不得自动定标"
        assert all(g.ticks for g in third.axis_groups if g.role == 'y'), \
            "保留轴刻度必须仍在"

        # ④ 人工接管定标：不得触发
        axis.load_panel(target, third)
        axis.start_new_collection()
        fourth = target.panels[-1]
        set_manual_calibration(target, fourth, True)
        axis.load_panel(target, fourth)
        calls.clear()
        axis.btn_confirm_crop.click()
        axis._on_crop_edited(QRectF(100, 100, 500, 450))
        axis.btn_confirm_crop.click()
        QApplication.processEvents()
        assert not any(p == fourth.panel_id and op == 'calibrate'
                       for p, op in calls), "人工定标接管后不得自动定标"
    finally:
        win.deleteLater()


def test_update_build_date(tmp_path, monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
    import build_exe
    fake_app = tmp_path / "app"
    fake_app.mkdir()
    init = fake_app / "__init__.py"
    init.write_text('APP_VERSION = "V4"\nAPP_BUILD_DATE = "2026-10-19"\n',
                    encoding="utf-8")
    monkeypatch.setattr(build_exe, "ROOT", tmp_path)
    assert build_exe.update_build_date(today=date(2026, 11, 2)) is True
    assert 'APP_BUILD_DATE = "2026-11-02"' in init.read_text(encoding="utf-8")
    mtime_first = init.stat().st_mtime_ns
    assert build_exe.update_build_date(today=date(2026, 11, 2)) is False, "同日重打不得重写"
    assert init.stat().st_mtime_ns == mtime_first
