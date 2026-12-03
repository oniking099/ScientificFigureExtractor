"""【V4 批次1】真鼠标事件交互测试（A7 修复的 RED→GREEN 载体）。

直发 QMouseEvent 到 viewport（不依赖窗口管理器，offscreen 可跑）——验证
"用户真鼠标能否选中/拖动图元"。这是直调槽测试（_point_moved/_on_crop_edited）
与 AVL 槽直调都覆盖不到的盲区（2026-10-16 用户实测暴露：图上内容全灭）。

根因背景：ChartImageView 恒处 ScrollHandDrag/RubberBandDrag——视图吞掉
鼠标按下做平移/橡皮筋，图元收不到事件。修复=默认 NoDrag（编辑优先）+
框选模式才 RubberBandDrag + 中键平移。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtWidgets import QApplication


# ---------------------------------------------------------------- 事件注入

def send_mouse(view, event_type, pos, button=Qt.MouseButton.LeftButton):
    """直发 QMouseEvent 到 viewport（真事件路径，非槽直调）。"""
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QMouseEvent

    gp = pos if isinstance(pos, QPoint) else pos.toPoint()
    buttons = (button if event_type in (QEvent.Type.MouseButtonPress,
                                        QEvent.Type.MouseMove)
               else Qt.MouseButton.NoButton)
    ev = QMouseEvent(event_type, QPointF(pos),
                     QPointF(view.viewport().mapToGlobal(gp)),
                     button, buttons, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(view.viewport(), ev)
    QApplication.processEvents()


def to_viewport(view, x: float, y: float) -> QPointF:
    from PySide6.QtCore import QPointF as P

    return view.mapFromScene(P(x, y))


def drag(view, x1, y1, x2, y2, button=Qt.MouseButton.LeftButton, steps=6):
    p1 = to_viewport(view, x1, y1)
    p2 = to_viewport(view, x2, y2)
    send_mouse(view, QEvent.Type.MouseButtonPress, p1, button)
    for i in range(1, steps + 1):
        p = QPointF(p1.x() + (p2.x() - p1.x()) * i / steps,
                    p1.y() + (p2.y() - p1.y()) * i / steps)
        send_mouse(view, QEvent.Type.MouseMove, p, button)
    send_mouse(view, QEvent.Type.MouseButtonRelease, p2, button)


def click(view, x, y, button=Qt.MouseButton.LeftButton):
    p = to_viewport(view, x, y)
    send_mouse(view, QEvent.Type.MouseButtonPress, p, button)
    send_mouse(view, QEvent.Type.MouseButtonRelease, p, button)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


def make_view(qapp):
    from app.gui.widgets.chart_image_view import ChartImageView, MovableMarker

    view = ChartImageView()
    view.resize(640, 480)
    view.set_image(np.full((300, 400, 3), 255, np.uint8))
    view.zoom_to(1.0)          # 1:1——viewport 位移 == 场景位移
    view.show()
    QApplication.processEvents()
    return view


# ---------------------------------------------------------------- 视图级

def test_marker_drag_real_mouse(qapp):
    from app.gui.widgets.chart_image_view import MovableMarker

    view = make_view(qapp)
    marker = MovableMarker(100, 100, radius=7)
    view.scene().addItem(marker)
    drag(view, 100, 100, 140, 100)
    center_x = marker.mapToScene(marker.rect().center()).x()
    assert abs(center_x - 140) < 2, f"真鼠标拖动未生效：圈心仍在 {center_x}"


def test_middle_button_pan_not_move_marker(qapp):
    from app.gui.widgets.chart_image_view import MovableMarker

    view = make_view(qapp)
    marker = MovableMarker(100, 100, radius=7)
    view.scene().addItem(marker)
    drag(view, 100, 100, 140, 100, button=Qt.MouseButton.MiddleButton, steps=3)
    assert abs(marker.mapToScene(marker.rect().center()).x() - 100) < 2, "中键平移不应移动图元"


def test_rubber_mode_still_works(qapp):
    view = make_view(qapp)
    got = []
    view.rubber_selected.connect(lambda *a: got.append(a))
    view.set_rubber_mode(True)
    drag(view, 20, 20, 180, 160)
    assert got, "框选模式 rubber_selected 未发出"
    x1, y1, x2, y2 = got[0]
    assert abs(x2 - x1 - 160) < 6 and abs(y2 - y1 - 140) < 6


def test_click_empty_emits_clicked(qapp):
    view = make_view(qapp)
    got = []
    view.clicked.connect(lambda *a: got.append(a))
    click(view, 300, 200)
    assert got, "空白单击 clicked 未发出（图上添加刻度/添加点依赖此信号）"


# ---------------------------------------------------------------- 页面级（复用 Phase 1 替身）

def _load_points_page(qapp):
    from app.gui.pages.points_page import PointsPage
    from tests.integration.test_v4_phase1_gui import FakeEngine, make_panel_with_points

    page = PointsPage(FakeEngine())
    from app.workbench.models import ExtractionTarget

    panel = make_panel_with_points()
    page.load_panel(ExtractionTarget(kind="chart"), panel)
    QApplication.processEvents()
    return page, panel


def test_points_page_real_mouse_drag_point(qapp):
    from app.gui.widgets.chart_image_view import MovableMarker

    page, panel = _load_points_page(qapp)
    page.resize(900, 640)
    page.image_view.zoom_to(1.0)
    QApplication.processEvents()
    point = panel.series[0].points[3]          # (150, 420)
    markers = [it for it in page.image_view.scene().items()
               if isinstance(it, MovableMarker)]
    assert markers, "场景中没有可拖动点圈"
    drag(page.image_view, point.pixel_x, point.pixel_y,
         point.pixel_x + 30, point.pixel_y)
    assert abs(point.pixel_x - 180) < 3, f"真鼠标拖点未生效：pixel_x={point.pixel_x}"
    assert page.table.currentRow() >= 0, "拖点后表格应选中行"


def test_axis_page_real_mouse_drag_tick(qapp):
    from app.gui.pages.axis_page import AxisPage
    from tests.integration.test_v4_phase1_gui import FakeEngine, make_panel_with_points
    from app.workbench.models import ExtractionTarget

    page = AxisPage(FakeEngine())
    panel = make_panel_with_points()
    page.load_panel(ExtractionTarget(kind="chart"), panel)
    page.resize(1000, 640)
    page.image_view.zoom_to(1.0)
    QApplication.processEvents()
    marker, group, tick = page._tick_markers[0]     # x 组首刻度 pixel=100
    assert group.role == "x"
    old_pixel = tick.pixel
    # X 刻度圈画在 y=图高-8（贴轴位置，_draw_ticks 约定），不在 y=tick.pixel
    img_h = page.image_view.image_size()[1]
    drag(page.image_view, old_pixel, img_h - 8, old_pixel + 30, img_h - 8)
    assert abs(tick.pixel - (old_pixel + 30)) < 3, \
        f"真鼠标拖刻度未生效：{old_pixel} → {tick.pixel}"


def test_axis_page_real_mouse_drag_crop_handle(qapp):
    from app.gui.pages.axis_page import AxisPage
    from tests.integration.test_v4_phase1_gui import FakeEngine, make_panel_with_points
    from app.workbench.models import ExtractionTarget

    page = AxisPage(FakeEngine())
    panel = make_panel_with_points()
    page.load_panel(ExtractionTarget(kind="chart"), panel)
    page.resize(1000, 640)
    page.image_view.zoom_to(1.0)
    QApplication.processEvents()
    assert page.action_isolation.isEnabled() and not page.has_pending_region()
    page.action_isolation.trigger()
    rect = page._crop_rect_item.rect()               # 默认 80..520
    # 拖右下角手柄（se）
    drag(page.image_view, rect.right(), rect.bottom(),
         rect.right() + 40, rect.bottom() + 40)
    new_rect = page._crop_rect_item.rect()
    assert abs(new_rect.right() - (rect.right() + 40)) < 4, \
        f"真鼠标拖裁剪框手柄未生效：right {rect.right()} → {new_rect.right()}"
    assert page.btn_confirm_secondary_region.isEnabled(), "拖动后确认按钮应使能"


def test_left_drag_empty_area_pans(qapp):
    """【用户实测③】左键空白处=移动工作图（点中图元=拖图元）。"""
    from app.gui.widgets.chart_image_view import MovableMarker

    view = make_view(qapp)
    view.zoom_to(2.0)                       # 放大出滚动条（可平移）
    QApplication.processEvents()
    marker = MovableMarker(100, 100, radius=7)
    view.scene().addItem(marker)
    view.horizontalScrollBar().setValue(80)  # 离开左边界（在边缘会被 clamp）
    h0 = view.horizontalScrollBar().value()
    drag(view, 300, 150, 340, 150)          # 空白处左键拖
    assert view.horizontalScrollBar().value() != h0, "左键空白拖动应平移视图"
    assert abs(marker.mapToScene(marker.rect().center()).x() - 100) < 2, "空白拖动不应移动图元"


def test_axis_crop_box_stable_across_table_edit(qapp):
    """【用户实测②】用户调整好的裁剪框，任何表格编辑都不得顶动它。"""
    from app.gui.pages.axis_page import AxisPage
    from tests.integration.test_v4_phase1_gui import FakeEngine, make_panel_with_points
    from app.workbench.models import ExtractionTarget

    page = AxisPage(FakeEngine())
    panel = make_panel_with_points()
    page.load_panel(ExtractionTarget(kind="chart"), panel)
    page.resize(1000, 640)
    page.image_view.zoom_to(1.0)
    QApplication.processEvents()
    page.action_isolation.trigger()
    rect = page._crop_rect_item.rect()               # 默认 80..520
    drag(page.image_view, rect.right(), rect.bottom(),
         rect.right() + 40, rect.bottom() + 40)      # 真鼠标拖 se 手柄（未确认）
    before = page._crop_rect_item.rect()
    assert page.btn_confirm_secondary_region.isEnabled()
    table = next(refs["table"] for refs in page._group_widgets.values()
                 if refs["group"] is panel.axis_groups[0])
    table.item(0, 1).setText("150")                  # 表格改像素→重画链
    QApplication.processEvents()
    after = page._crop_rect_item.rect()
    assert (abs(after.left() - before.left()) < 1
            and abs(after.right() - before.right()) < 1), \
        f"表格编辑把用户裁剪框顶动了：{before.topLeft()}→{after.topLeft()}"


def test_points_guides_selection_click_and_drag(qapp):
    """【用户实测⑤】十字线：表格选中→在；图上单击→在；拖动全程→实时跟随。"""
    page, panel = _load_points_page(qapp)
    page.resize(900, 640)
    page.image_view.zoom_to(1.0)
    QApplication.processEvents()
    series, point = panel.series[0], panel.series[0].points[3]   # (150,420)

    # ① 表格选中 → 十字线在
    page._select_point_row(series, point)
    QApplication.processEvents()
    pair = page._guide_pairs.get(point.point_id)
    assert pair, "表格选中后应有十字线"
    assert abs(pair[0].line().x1() - point.pixel_x) < 1

    # ② 图上单击圈点 → 十字线在（真鼠标路径）
    page.table.clearSelection()
    QApplication.processEvents()
    click(page.image_view, point.pixel_x, point.pixel_y)
    assert page._guide_pairs.get(point.point_id), "图上单击圈点应有十字线"

    # ③ 拖动全程 → 十字线实时跟随（中途检查线位置）
    send_mouse(page.image_view, QEvent.Type.MouseButtonPress,
               to_viewport(page.image_view, point.pixel_x, point.pixel_y))
    mid = QPointF(to_viewport(page.image_view, 165, 420))
    send_mouse(page.image_view, QEvent.Type.MouseMove, mid)
    pair = page._guide_pairs.get(point.point_id)
    assert pair and abs(pair[0].line().x1() - 165) < 2, \
        f"拖动中途十字线未跟随：x1={pair[0].line().x1() if pair else None}"
    end = QPointF(to_viewport(page.image_view, 180, 420))
    send_mouse(page.image_view, QEvent.Type.MouseMove, end)
    send_mouse(page.image_view, QEvent.Type.MouseButtonRelease, end)
    pair = page._guide_pairs.get(point.point_id)
    assert pair and abs(pair[0].line().x1() - 180) < 2, "释放后十字线应在最终位置"
    assert abs(point.pixel_x - 180) < 3


def test_drag_point_keeps_value_column_visible(qapp):
    """【用户三测①】拖点后表格停在 Y 数值列可见（不横滚回最左）。"""
    page, panel = _load_points_page(qapp)
    page.resize(460, 400)          # 窄窗 → 表格必有横向滚动条
    QApplication.processEvents()
    hbar = page.table.horizontalScrollBar()
    if hbar.maximum() == 0:
        pytest.skip("表格列已全可见（无横向滚动）")
    hbar.setValue(hbar.maximum())  # 用户滚到最右看状态列
    QApplication.processEvents()
    point = panel.series[0].points[3]
    drag(page.image_view, point.pixel_x, point.pixel_y,
         point.pixel_x + 25, point.pixel_y)
    nf = int(getattr(page, "_factor_count", 0))
    assert page.table.currentColumn() == 2 + nf, "选中应落在 Y 数值列"
    item = page.table.item(page.table.currentRow(), 2 + nf)
    assert page.table.viewport().rect().intersects(
        page.table.visualItemRect(item)), "拖点后 Y 数值列应可见（不回最左）"


def test_inner_splitter_extremes_stable_values(qapp):
    """【用户三测③】图-表分栏拖到两端：互不重叠（最小宽守住）、此宽彼窄，
    且任何宽度变化数值零变化。"""
    from PySide6.QtWidgets import QSplitter

    page, panel = _load_points_page(qapp)
    page.resize(900, 640)
    QApplication.processEvents()
    sp = next(s for s in page.findChildren(QSplitter) if s.count() == 2)
    before = [(p.pixel_x, p.pixel_y, p.x_value, p.y_value)
              for s2 in panel.series for p in s2.points]
    total = sum(sp.sizes())

    sp.setSizes([1, 10000])        # 拖到极右（表格吃满）
    QApplication.processEvents()
    right = sp.sizes()
    assert min(right) >= 200, f"越过了最小宽（重叠根源）：{right}"
    assert abs(sum(right) - total) <= 6, f"总宽应守恒（此宽彼窄）：{right}"

    sp.setSizes([10000, 1])        # 拖到极左（图吃满）
    QApplication.processEvents()
    left = sp.sizes()
    assert min(left) >= 200, f"越过了最小宽：{left}"

    after = [(p.pixel_x, p.pixel_y, p.x_value, p.y_value)
             for s2 in panel.series for p in s2.points]
    assert after == before, "宽度拖动不得改变任何数值（像素/换算值）"


def test_axis_page_table_pixel_edit_updates_scene(qapp):
    """【用户实测"表格改了图上不联动"】表格像素列编辑 → 刻度圈随 tick.pixel
    重画到新位置（itemChanged 真实链）。"""
    from PySide6.QtWidgets import QTableWidget

    from app.gui.pages.axis_page import AxisPage
    from tests.integration.test_v4_phase1_gui import FakeEngine, make_panel_with_points
    from app.workbench.models import ExtractionTarget

    page = AxisPage(FakeEngine())
    panel = make_panel_with_points()
    page.load_panel(ExtractionTarget(kind="chart"), panel)
    QApplication.processEvents()
    group = panel.axis_groups[0]                    # x 组，首刻度 pixel=100
    # findChildren 顺序不定（实测 Y 表在前）——按 group 身份匹配取表
    table = next(refs["table"] for refs in page._group_widgets.values()
                 if refs["group"] is group)
    old_x = None
    for m, g, t in page._tick_markers:
        if t is group.ticks[0]:
            old_x = m.mapToScene(m.rect().center()).x()
    table.item(0, 1).setText("150")                 # 像素列 100 → 150
    QApplication.processEvents()
    assert group.ticks[0].pixel == 150, "表格像素编辑未写入 tick.pixel"
    new_x = None
    for m, g, t in page._tick_markers:
        if t is group.ticks[0]:
            new_x = m.mapToScene(m.rect().center()).x()
    assert new_x is not None and abs(new_x - old_x - 50) < 3, \
        f"表格改像素后场景刻度圈未联动：{old_x} → {new_x}（应 +50）"
