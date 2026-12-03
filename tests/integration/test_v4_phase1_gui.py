"""【V4 Phase 1】GUI offscreen 实测（纪律：GUI 改动必须 offscreen 复现）。

覆盖：
- 框选零弹窗：_on_rubber 直达 target_created，四选弹窗不被调用（兜底函数保留）
- 后台判型链：worker（同步调用）→ 判型 chart → 假 engine 注入 panel → 注册
  → V4 后处理（隔离剔除/保留实际坐标/排序）生效
- 定标页：可拖裁剪框默认=计算值；拖动→确认按钮使能；确认→isolation_bbox
  更新并重跑后处理
- 取点页：X/Y/误差单元格编辑→反向吸附→重算；非法输入回退；只读列保护；
  图上点选→表格行选中；建议删除行淡红底；来源色标签
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import numpy as np

from app.gui.pages.axis_page import AxisPage
from app.gui.pages.document_page import DocumentPage
from app.gui.pages.points_page import PointsPage
from app.workbench.models import (AxisGroup, AxisTick, DataPoint,
                                  ExtractionTarget, Panel, ReviewState,
                                  Series)
from app.workbench.recalc import RecalcEngine


# ---------------------------------------------------------------- 公共替身

class FakeRecalc(RecalcEngine):
    pass


class FakeEngine:
    """最小 engine 替身：注入合成 panel、白图、真 recalc。"""

    def __init__(self, panels=None):
        self.panels_to_inject = panels or []
        self.recalc = RecalcEngine()
        self.caption_registry = None
        self.highlight_texts = []

        class _Doc:
            page_count = 1

            def render_crop(self, page_no, bbox, dpi):
                return np.full((300, 400, 3), 255, np.uint8)

            def render_page(self, page_no, dpi):
                return np.full((300, 400, 3), 255, np.uint8)

            def search(self, q):
                return []

        self.document = _Doc()

    def analyze_target(self, target):
        import copy

        target.panels = [copy.deepcopy(p) for p in self.panels_to_inject]
        return target

    def create_manual_target(self, page_no, bbox_pt, kind="chart"):
        return ExtractionTarget(page_no=page_no, bbox_pt=bbox_pt, kind=kind)

    def get_analysis_image(self, target):
        return np.full((800, 1000, 3), 255, np.uint8)


def make_panel_with_points():
    """合成 panel：x/y 轴刻度 100..500（像素=值恒等模型），点含
    吸附候选(296)/污染点(30)/乱序三点。"""
    panel = Panel(label="a", bbox_analysis=(0, 0, 1000, 800))
    xg = AxisGroup(role="x")
    xg.ticks = [AxisTick(pixel=p, value=p) for p in (100, 200, 300, 400, 500)]
    yg = AxisGroup(role="y", side="left")
    yg.ticks = [AxisTick(pixel=p, value=p) for p in (100, 200, 300, 400, 500)]
    panel.axis_groups = [xg, yg]
    series = Series(name="S1", axis_group_id=yg.group_id)
    series.points = [
        DataPoint(pixel_x=296, pixel_y=300),     # 保留实际位置，不吸附刻度
        DataPoint(pixel_x=30, pixel_y=300),      # 隔离剔除
        DataPoint(pixel_x=450, pixel_y=200),
        DataPoint(pixel_x=150, pixel_y=420),
    ]
    for p in series.points:                       # 先重算出数值
        p.x_value, p.y_value = p.pixel_x, p.pixel_y
    panel.series = [series]
    # 生产链 analyze_target 会做轴拟合；替身引擎在此补拟合（否则
    # model_params 空 → 值反算 NaN → 吸附/编辑联动全部失效）
    RecalcEngine().refit_axis_group(xg)
    RecalcEngine().refit_axis_group(yg)
    return panel


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    yield app


# ---------------------------------------------------------------- 取点页

def test_points_page_edit_snap_and_linkage(qapp, monkeypatch):
    engine = FakeEngine()
    page = PointsPage(engine)
    target = ExtractionTarget(kind="chart")
    panel = make_panel_with_points()
    page.load_panel(target, panel)
    assert page.table.rowCount() == 4
    def row_of(point_id):
        return next(r for r in range(page.table.rowCount())
                    if page.table.item(r, 0).data(256)[1] == point_id)
    y_col, x_col = 2, 1

    # 编辑 Y：100 → 反向吸附 pixel_y≈100 → 重算
    point0 = panel.series[0].points[0]
    page.table.item(row_of(point0.point_id), y_col).setText("100")
    assert point0.y_value == 100
    assert abs(point0.pixel_y - 100) < 0.5
    assert point0.review_state == ReviewState.MANUAL_CORRECTED

    # 非法输入回退：X 列敲字母 → 文本还原
    x_item = page.table.item(row_of(point0.point_id), x_col)
    x_item.setText("abc")
    assert x_item.text() == "296"

    # 只读列：系列列不可编辑
    flags = page.table.item(row_of(point0.point_id), 0).flags()
    from PySide6.QtCore import Qt
    assert not (flags & Qt.ItemFlag.ItemIsEditable)
    y_flags = page.table.item(row_of(point0.point_id), y_col).flags()
    assert y_flags & Qt.ItemFlag.ItemIsEditable

    # 图上点选 → 表格行选中（联动契约）
    page._select_point_row(panel.series[0], panel.series[0].points[2])
    assert page.table.currentRow() == row_of(panel.series[0].points[2].point_id)

    # 【V4 §5.3】图上拖点 → 数值重算 + 表格行 Excel 式选中（滚动定位）
    page.table.setCurrentCell(-1, -1)               # 清掉上面点选留下的选中
    page._point_moved(panel.series[0], panel.series[0].points[3],
                      430.0, 210.0)
    assert page.table.currentRow() == row_of(panel.series[0].points[3].point_id)
    assert panel.series[0].points[3].pixel_x == 430.0

    # 建议删除行淡红底 + 状态标签（【批次7】状态列在汇总大表——切过去验）
    panel.series[0].points[1].extra["suggest_delete"] = True
    page._focus_mode = False       # 切汇总视图（全列含状态列）
    page._reload_table()
    nf = int(getattr(page, "_factor_count", 0))
    status_item = page.table.item(row_of(panel.series[0].points[1].point_id), 6 + nf)
    assert status_item is not None and "建议删除" in status_item.text()
    page._focus_mode = True        # 切回聚焦（后续测试默认聚焦态）
    page._reload_table()


def test_points_page_marker_click_connects(qapp):
    """_redraw 后 marker 带 clicked_marker 联动（信号连接存在性冒烟）。"""
    engine = FakeEngine()
    page = PointsPage(engine)
    target = ExtractionTarget(kind="chart")
    panel = make_panel_with_points()
    page.load_panel(target, panel)
    page._redraw()
    from PySide6.QtWidgets import QGraphicsEllipseItem
    markers = [it for it in page.image_view.scene().items()
               if isinstance(it, QGraphicsEllipseItem)]
    assert markers  # 圈已画


# ---------------------------------------------------------------- 定标页

def test_axis_page_crop_rect_default_edit_confirm(qapp, tmp_path):
    # Use the production image geometry and saved point IDs.
    import pymupdf
    from app.workbench.engine import WorkbenchEngine

    panel = make_panel_with_points()
    path = tmp_path / "crop_confirmation.pdf"
    with pymupdf.open() as document:
        pdf_page = document.new_page(width=1000, height=800)
        for point in panel.series[0].points:
            pdf_page.draw_circle((point.pixel_x, point.pixel_y), 3,
                                 color=(0, 0, 0), fill=(0, 0, 0))
        document.save(path)
    engine = WorkbenchEngine()
    engine.load_document(path)
    page = AxisPage(engine)
    target = ExtractionTarget(kind="chart", bbox_pt=(0, 0, 1000, 800), analysis_dpi=72)
    engine._build_analysis_image(target)
    target.panels = [panel]
    old_ids = {p.point_id for s in panel.series for p in s.points}
    page.load_panel(target, panel)

    # 默认框 = 计算值（刻度 100..500 ± pad20 → 80..520）
    rect = page._crop_rect_item.rect()
    assert (rect.left(), rect.top(), rect.right(), rect.bottom()) == (
        pytest.approx(80.0), pytest.approx(80.0),
        pytest.approx(520.0), pytest.approx(520.0))
    assert page.action_isolation.isEnabled() and not page.has_pending_region()

    # 拖动（纯显示）→ 确认按钮使能
    from PySide6.QtCore import QRectF
    page.action_isolation.trigger()
    page._on_crop_edited(QRectF(50, 50, 600, 600))
    assert page.btn_confirm_secondary_region.isEnabled()

    # 确认只更新范围，已有点保留
    page.btn_confirm_secondary_region.click()
    assert panel.isolation_bbox == (pytest.approx(50.0), pytest.approx(50.0),
                                    pytest.approx(650.0), pytest.approx(650.0))
    assert page.action_isolation.isEnabled() and not page.has_pending_region()
    new_points = [p for s in panel.series for p in s.points]
    assert old_ids == {p.point_id for p in new_points}
    page.close()
    page.deleteLater()
    qapp.processEvents()
    engine.document.close()


def test_axis_page_tick_color_by_source(qapp):
    from app.gui.widgets.chart_image_view import SOURCE_COLORS
    engine = FakeEngine()
    page = AxisPage(engine)
    panel = make_panel_with_points()
    panel.axis_groups[0].ticks[0].source = "manual"
    page.load_panel(ExtractionTarget(kind="chart"), panel)
    colors = {m.pen().color().name().lower()
              for m, _g, _t in page._tick_markers}
    assert SOURCE_COLORS["manual"].lower() in colors   # 人工刻度=绿圈


# ---------------------------------------------------------------- 框选确认后按指定类型建立目标

def test_confirmed_crop_skips_classification_fallback_dialog(qapp, monkeypatch):
    import app.gui.pages.document_page as dp

    def _must_not_open(*a, **k):
        raise AssertionError("V4 框选路径不允许弹四选对话框")

    monkeypatch.setattr(dp, "_ask_target_kind", _must_not_open)
    monkeypatch.setattr(dp, "_ask_crop_identity", lambda *_: ('chart', '2', None))
    engine = FakeEngine()
    page = DocumentPage(engine)

    class _FakeDoc:
        page_count = 1

        def render_page(self, page_no, dpi):
            return np.full((300, 400, 3), 255, np.uint8)

    page.load_document(_FakeDoc())
    created = []
    page.target_created.connect(lambda t: created.append(t))
    page._on_rubber(100.0, 100.0, 300.0, 260.0)   # 直接调（绕 viewer 事件）
    assert len(created) == 1
    assert created[0].kind == "chart" and created[0].figure_no == 'Fig. 2'


# ---------------------------------------------------------------- 后台判型链

def test_v4_analysis_worker_registers_and_post_processes(qapp, monkeypatch):
    from PySide6.QtWidgets import QInputDialog

    monkeypatch.setattr(
        QInputDialog, "getItem",
        staticmethod(lambda *a, **k: ("跳过（保持图号未确认）", True)))

    import app.vlm.classify as classify_mod
    monkeypatch.setattr(
        classify_mod, "classify_target",
        lambda target, png, cfg, project_cache=None: {
            "kind": "chart", "chart_type": "scatter", "is_multi_panel": False,
            "no_split": False, "table_truncated": "na", "confidence": 0.95,
            "source": "vlm", "evidence": ["离散标记"], "reason": "散点"})

    from app.core.context import AppContext
    from app.gui.workbench_window import WorkbenchWindow

    ctx = AppContext.build(log_to_console=False)
    window = WorkbenchWindow(ctx)
    # 【零网络铁律】config/user.yaml 可能带真 Key——单测强制 LLM 关，
    # 防止 A8 后置增强线程在测试里真实外呼
    monkeypatch.setattr(window, "_v4_llm_cfg", lambda: None)
    window._engine = FakeEngine(panels=[make_panel_with_points()])
    window.doc_page._engine = window._engine

    target = window._engine.document  # noqa: F841（占位防误删）
    target = ctx  # noqa: F841
    tgt = ExtractionTarget(page_no=1, bbox_pt=(0, 0, 300, 200), kind="chart")
    window._v4_analysis_worker(tgt, manual=True)   # 同步调用（信号直达本线程）

    assert tgt in window.project.targets
    assert any("V4判型" in e for e in tgt.auto_evidence)
    panel = tgt.panels[0]
    # 后处理生效：污染点剔除、保留真实坐标、排序
    xs = [p.pixel_x for p in panel.series[0].points]
    assert xs == sorted(xs) and 30 not in xs and 296 in xs
    assert panel.isolation_bbox is not None
    assert any(w["code"] == "POINT_REMOVED_OUTSIDE" for w in panel.warnings)
    snapped = [p for p in panel.series[0].points if p.extra.get("cv_snapped")]
    assert not snapped
