"""数据点核验页（P7，第二十七至三十节）：三联视图 + 双向联动 + 点编辑。

左：原图；中：标注图（点/系列色）；右：数据表。
点表选中 ↔ 图上高亮定位；图上点击（添加模式）→ 经 Axis 换算入表；
拖动点 → 像素更新 → 自动重算数值；双击 → Point Editor。
"""

from __future__ import annotations

import math
from typing import Optional

from app.workbench.history import tracked_action

from PySide6.QtCore import Qt, Signal, QSignalBlocker
from PySide6.QtGui import QColor, QPen, QBrush, QPalette
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QSplitter, QAbstractItemView, QInputDialog,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget, QMenu, QStyledItemDelegate, QStyle,
)

from app.gui.widgets.chart_image_view import (ChartImageView, MovableMarker,
                                              SOURCE_LEGEND_HTML,
                                              point_mod_style)
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import AxisGroup, DataPoint, ExtractionTarget, Panel, ReviewState, Series
from app.gui.widgets.editable_table import EditableTable
from app.workbench.manual_stages import is_manual, set_manual_points

REVIEW_LABELS = {
    ReviewState.AUTO_PASSED: "自动通过",
    ReviewState.PENDING: "待确认",
    ReviewState.FORCED_REVIEW: "强制审核",
    ReviewState.CONFIRMED: "已确认",
    ReviewState.MANUAL_CORRECTED: "人工修正",
}


class PointSelectionDelegate(QStyledItemDelegate):
    """Paint selection above source colors without changing cell data or history."""

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        table = self.parent()
        current = table.currentIndex()
        if not current.isValid() or not table.selectedIndexes():
            return
        active = index == current
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        cross = index.row() == current.row() or index.column() == current.column()
        if active or selected or cross:
            background = "#b71c1c" if active else ("#ef9a9a" if selected else "#ffebee")
            foreground = "#ffffff" if active else "#7f0000"
            option.backgroundBrush = QBrush(QColor(background))
            for role in (QPalette.ColorRole.Highlight, QPalette.ColorRole.Base):
                option.palette.setColor(role, QColor(background))
            for role in (QPalette.ColorRole.Text, QPalette.ColorRole.HighlightedText):
                option.palette.setColor(role, QColor(foreground))
            option.state &= ~QStyle.StateFlag.State_HasFocus

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        table = self.parent()
        if index == table.currentIndex() and table.selectedIndexes():
            painter.save()
            painter.setPen(QPen(QColor("#7f0000"), 2))
            painter.drawRect(option.rect.adjusted(1, 1, -1, -1))
            painter.restore()


class PointEditorDialog(QDialog):
    """双击点的精确编辑（第三十节）。"""

    def __init__(self, point: DataPoint, series: Series, parent=None) -> None:
        super().__init__(parent)
        self.point = point
        self.series = series
        self.setWindowTitle(f"Point Editor — {point.point_id}")
        form = QFormLayout(self)
        self.pixel_x = QDoubleSpinBox(); self.pixel_x.setDecimals(1); self.pixel_x.setRange(-10**6, 10**6)
        self.pixel_y = QDoubleSpinBox(); self.pixel_y.setDecimals(1); self.pixel_y.setRange(-10**6, 10**6)
        self.pixel_x.setValue(point.pixel_x); self.pixel_y.setValue(point.pixel_y)
        self.pixel_x.setEnabled(False); self.pixel_y.setEnabled(False)  # 像素只读（由拖动改）
        self.x_value = QDoubleSpinBox(); self.x_value.setDecimals(12); self.x_value.setRange(-10**9, 10**9)
        self.y_value = QDoubleSpinBox(); self.y_value.setDecimals(12); self.y_value.setRange(-10**9, 10**9)
        self.x_value.setValue(point.x_value or 0); self.y_value.setValue(point.y_value or 0)
        self.error = QDoubleSpinBox(); self.error.setDecimals(12); self.error.setRange(0, 10**9)
        self.error.setValue(point.error if point.error is not None else 0)
        self._changed_fields = set()
        self.x_value.valueChanged.connect(lambda _: self._changed_fields.add("x"))
        self.y_value.valueChanged.connect(lambda _: self._changed_fields.add("y"))
        self.error.valueChanged.connect(lambda _: self._changed_fields.add("error"))
        self.error_type = QLineEdit(point.extra.get("error_type", "Unknown"))
        self.series_name = QLineEdit(series.name)
        form.addRow("像素 X（只读，图上拖动修改）", self.pixel_x)
        form.addRow("像素 Y（只读）", self.pixel_y)
        form.addRow("X 值", self.x_value)
        form.addRow("Y 值", self.y_value)
        form.addRow("误差", self.error)
        form.addRow("误差类型", self.error_type)
        form.addRow("系列", self.series_name)
        conf = QLabel(f"置信度 {point.confidence:.0%} | 状态 {REVIEW_LABELS.get(point.review_state, point.review_state)}")
        form.addRow("", conf)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    @tracked_action("point.dialog.edit", "human")
    def apply_to(self, point: DataPoint, series: Series, engine: WorkbenchEngine, panel: Panel) -> None:
        changed = []
        if "x" in self._changed_fields and point.x_value != self.x_value.value():
            point.extra.setdefault("original_x_value", point.x_value)
            point.x_value = self.x_value.value()
            point.extra["manual_x_value"] = point.x_value
            changed.append("x_value")
        if "y" in self._changed_fields and point.y_value != self.y_value.value():
            point.original_y_value = point.original_y_value if point.original_y_value is not None else point.y_value
            point.y_value = self.y_value.value()
            point.extra["manual_y_value"] = point.y_value
            changed.append("y_value")
        if "error" in self._changed_fields and point.error != self.error.value():
            _set_manual_error(point, self.error.value())
            changed.append("error")
        if self.error_type.text().strip() != point.extra.get("error_type", "Unknown"):
            point.extra["error_type"] = self.error_type.text().strip()
            point.extra["manual_error_type"] = True
            changed.append("error_type")
        if self.series_name.text().strip() and self.series_name.text() != series.name:
            series.name = self.series_name.text().strip()
            changed.append("series")
        if changed:
            _mark_manual_fields(point, *changed)
            point.review_state = ReviewState.MANUAL_CORRECTED
            point.correction_reason = "Point Editor 人工修正"
            if any(field in changed for field in ("x_value", "y_value")):
                _snap_pixel_to_values(point, series, panel)
            engine.recalc.recompute_panel(panel)


def _set_manual_error(point: DataPoint, value: Optional[float]) -> None:
    """显式误差输入替代旧自动端点，避免旧端点在重算时覆盖新值。"""
    if value is not None and (value < 0 or not math.isfinite(value)):
        raise ValueError("误差必须是非负有限数")
    point.extra.setdefault("original_error", {
        "error": point.error, "upper": point.error_upper, "lower": point.error_lower,
        "pixel_upper": point.error_pixel_upper, "pixel_lower": point.error_pixel_lower,
    })
    point.error = point.error_upper = point.error_lower = value
    point.error_pixel_upper = point.error_pixel_lower = None
    point.extra["manual_error_value"] = value
    point.extra.pop("manual_error_endpoint", None)
    _mark_manual_fields(point, "error")


def _snap_pixel_to_values(point: DataPoint, series: Series, panel: Panel) -> None:
    """把显式输入映射到所属轴；超出绘图区时保留数值并标记。"""
    from app.workbench.recalc import axis_model_of, series_y_group, validate_axis_group

    px1, py1, px2, py2 = panel.bbox_analysis
    x_group = panel.group("x")
    y_group = series_y_group(panel, series)
    outside = []
    if (x_group is not None and validate_axis_group(x_group)[0]
            and point.x_value is not None and "manual_x_value" in point.extra):
        model = axis_model_of(x_group)
        implied = model.value_to_pixel(point.x_value)
        if math.isfinite(implied) and px1 - 10 <= implied <= px2 + 10:
            point.pixel_x = implied
        else:
            outside.append("X")
    if (y_group is not None and validate_axis_group(y_group)[0]
            and point.y_value is not None and "manual_y_value" in point.extra):
        model = axis_model_of(y_group)
        implied = model.value_to_pixel(point.y_value)
        if math.isfinite(implied) and py1 - 10 <= implied <= py2 + 10:
            point.pixel_y = implied
        else:
            outside.append("Y")
    if outside:
        point.extra["manual_value_outside_plot"] = outside
    else:
        point.extra.pop("manual_value_outside_plot", None)


class PointsPage(QWidget):
    """阶段⑥⑦：取点核验 + 人工修正。"""

    data_changed = Signal()
    confirmed = Signal()
    panel_switch_requested = Signal(int)   # 【方案 3】取点页 panel 下拉切换
    vlm_propose_requested = Signal(object, object)   # 【Phase 2】VLM 补点（target, panel）

    def __init__(self, engine: WorkbenchEngine, parent=None) -> None:
        super().__init__(parent)
        self._engine = engine
        self._target: Optional[ExtractionTarget] = None
        self._panel: Optional[Panel] = None
        self._add_mode = False
        self._error_mode = False
        self._error_target = None
        self._error_selection = None
        self._loading_panel = False
        self._loading_table = False
        self._highlight_rings, self._guide_lines = [], []
        self._guide_pairs, self._guide_rings = {}, {}
        # 【批次7】聚焦核对（默认）↔ 汇总大表 双视图
        self._focus_mode = True
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.title = QLabel("数据点核验")
        self.title.setStyleSheet("font-weight: bold;")
        # 【方案 3】panel 切换下拉（多子图逐个核验，随时来回切）
        self.panel_selector = QComboBox()
        self.panel_selector.setMinimumWidth(120)
        self.panel_selector.currentIndexChanged.connect(
            lambda index: self.panel_switch_requested.emit(index)
            if self._loading_panel is False and index >= 0 else None)
        self.btn_add = QPushButton("补数据点")
        self.btn_add.setToolTip("选择所属系列后，连续点击数据点中心；再次点击按钮关闭。每次新增一行，并按X排序。")
        self.btn_add_error = QPushButton("补误差点")
        self.btn_add_error.setCheckable(True)
        self.btn_add_error.setToolTip("连续点击误差端点，按表格从上到下填写；点击误差单元格可指定起始行。再次点击按钮关闭。")
        self.btn_add.setCheckable(True)
        for button in (self.btn_add, self.btn_add_error):
            button.setStyleSheet("QPushButton:checked { background: #d9ebff; border: 2px solid #2874b8; }")
        self.btn_delete = QPushButton("删除所选点")
        self.btn_vlm = QPushButton("智能补点")
        self.btn_vlm.setToolTip(
            "【V4】确定性取点全灭时，VLM 提候选+墨点吸附落地（强制审核，"
            "蓝色标记）；需要 LLM 设置已启用")
        self.series_filter = QComboBox()
        self.btn_series = QPushButton("系列…")
        series_menu = QMenu(self.btn_series)
        series_menu.addAction("新增系列", self._add_series)
        series_menu.addAction("重命名系列", self._rename_series)
        series_menu.addAction("绑定 Y 轴", self._change_series_axis)
        self.btn_series.setMenu(series_menu)
        self.btn_confirm = QPushButton("确认并下一图")
        self.btn_confirm.setToolTip(
            "确认当前子图的数据点（锁定后自动流程不碰，人工仍可改）\n"
            "全部子图确认后自动进入汇总大表")
        self.btn_mode_toggle = QPushButton("📋 查看汇总表")
        self.btn_mode_toggle.setToolTip(
            "聚焦核对 ↔ 汇总大表 两种视图切换（数据同源，随时来回）")
        self.source_legend = QLabel(SOURCE_LEGEND_HTML, self)
        self.source_legend.setStyleSheet("font-size: 11px;")
        self.source_legend.hide()
        top.addWidget(self.title)
        top.addWidget(self.panel_selector)
        self.chk_manual = QCheckBox("人工取点")
        self.chk_manual.setToolTip("勾选后清空当前子图所有点，保留定标、系列和表头；取消不会恢复已清空的数据。")
        self.chk_manual.toggled.connect(self._set_manual_points)
        top.addWidget(self.chk_manual)
        top.addStretch(1)
        top.addWidget(self.btn_mode_toggle)
        top.addWidget(self.btn_confirm)
        layout.addLayout(top)
        editing = QHBoxLayout()
        for widget in (self.series_filter, self.btn_series, self.btn_add,
                       self.btn_add_error, self.btn_delete):
            editing.addWidget(widget)
        self.btn_more = QPushButton("更多")
        more = QMenu(self.btn_more)
        self.btn_vlm.setParent(self)
        self.btn_vlm.hide()
        ai_action = more.addAction("智能补点", self.btn_vlm.click)
        more.aboutToShow.connect(lambda: ai_action.setEnabled(self.btn_vlm.isEnabled()))
        self.btn_more.setMenu(more)
        self.btn_more.setToolTip(SOURCE_LEGEND_HTML)
        editing.addWidget(self.btn_more)
        editing.addStretch(1)
        layout.addLayout(editing)
        self.edit_hint = QLabel("")
        self.edit_hint.setWordWrap(True)
        layout.addWidget(self.edit_hint)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.image_view = ChartImageView()          # 单图：原图 + 可拖动点 + 可选标注
        self.chk_labels = QPushButton("显示数值标签")
        self.chk_labels.setCheckable(True)
        self.chk_labels.setChecked(True)
        self.chk_labels.toggled.connect(lambda _c: self._redraw())
        right = QWidget()
        right_layout = QVBoxLayout(right)
        self.table = EditableTable(0, 7)
        self.table.clear_requested.connect(self._clear_selected_contents)
        self.table.setItemDelegate(PointSelectionDelegate(self.table))
        self.table.currentCellChanged.connect(lambda *_: self.table.viewport().update())
        self.table.itemSelectionChanged.connect(self.table.viewport().update)
        self.table.setHorizontalHeaderLabels(
            ["系列", "X", "Y", "误差", "误差类型", "置信度", "状态"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectItems)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        # 【V4 联动契约】X/Y/误差 数值列开放编辑（改值→反向吸附像素→重算；
        # 其余列只读）；双击/回车/任意键进入编辑（Excel 手感）
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed)
        self.table.itemSelectionChanged.connect(self._on_table_selection)
        self.table.itemChanged.connect(self._on_table_item_edit)
        self._highlight_rings = []
        self._guide_lines = []
        self._guide_pairs = {}      # point_id → (竖线, 横线)——拖动实时移动用
        self._guide_rings = {}      # point_id → 高亮环
        self._guide_point_id = None
        self.table.horizontalHeader().setStretchLastSection(True)
        header = self.table.horizontalHeader()
        header.setSectionsClickable(True)
        header.setSectionsMovable(True)
        header.sectionMoved.connect(self._table_column_moved)
        header.sectionDoubleClicked.connect(self._rename_table_header)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._table_header_menu)
        header.setToolTip("双击修改列名；右键添加或删除列；拖动表头调整顺序。保存时同步当前子图和 Excel。")
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_content_menu)
        right_layout.addWidget(self.table)
        self.stats_label = QLabel("-")
        right_layout.addWidget(self.stats_label)
        splitter.addWidget(self.image_view)
        splitter.addWidget(right)
        # 【批次1b】工作图优先：图 68% / 表 32%，双不可折叠+最小宽保护
        _w = max(self.width(), 1000)
        splitter.setSizes([int(_w * 0.68), int(_w * 0.32)])
        splitter.setStretchFactor(0, 17)
        splitter.setStretchFactor(1, 8)
        # 【批次1d】最小宽下修（240/200）：360+280 在小窗口与父 splitter
        # 打架会造成视觉重叠；一个宽另一个窄由拖动本身保证
        self.image_view.setMinimumWidth(240)
        right.setMinimumWidth(200)
        splitter.setCollapsible(0, False)
        splitter.setCollapsible(1, False)
        layout.addWidget(splitter, stretch=1)

        self.btn_add.toggled.connect(self._toggle_add_mode)
        self.btn_add.clicked.connect(self._prepare_add_point)
        self.btn_add_error.toggled.connect(self._toggle_error_mode)
        self.table.currentCellChanged.connect(lambda *_: self._on_table_selection())
        self.table.cellDoubleClicked.connect(self._edit_series_cell)
        self.table.setToolTip("双击系列单元格：编辑点、误差类型和系列名；双击数值：直接修改数值。")
        self.image_view.clicked.connect(self._on_image_click)
        self.btn_delete.clicked.connect(self._delete_selected)
        self.btn_vlm.clicked.connect(self._on_vlm_propose_clicked)
        self.btn_confirm.clicked.connect(self._confirm)
        self.btn_mode_toggle.clicked.connect(self._toggle_mode)
        self.table.cellClicked.connect(self._locate_from_table)
        self.series_filter.currentIndexChanged.connect(self._series_filter_changed)

    # ------------------------------------------------------------------ 装载

    def load_panel(self, target: ExtractionTarget, panel: Panel) -> None:
        self.btn_add.setChecked(False)
        self.btn_add_error.setChecked(False)
        self._target = target
        self._panel = panel
        with QSignalBlocker(self.chk_manual):
            self.chk_manual.setChecked(is_manual(target, panel, 'points'))
        # 【方案 3】panel 下拉：多子图常驻切换，单图隐藏
        self._loading_panel = True
        self.panel_selector.blockSignals(True)
        self.panel_selector.clear()
        panels = target.panels if target else []
        if len(panels) > 1:
            self.panel_selector.setVisible(True)
            for p in panels:
                n = sum(len(s.points) for s in p.series)
                self.panel_selector.addItem(f"子图 {p.label}（{n} 点）")
            try:
                self.panel_selector.setCurrentIndex(panels.index(panel))
            except ValueError:
                pass
        else:
            self.panel_selector.setVisible(False)
        self.panel_selector.blockSignals(False)
        self._loading_panel = False
        image = self._engine.get_analysis_image(target)
        self.image_view.set_image(image)
        self.image_view.reset_zoom()
        self.title.setText(f"取点 · 子图 {panel.label}")
        # 【批次7】多子图常带确认状态标（✓=已确认），切子图时保持当前模式
        if len(panels) > 1:
            self.panel_selector.blockSignals(True)
            self.panel_selector.clear()
            for p in panels:
                n = sum(len(s.points) for s in p.series)
                mark = "✓ " if not _panel_unconfirmed(p) else ""
                self.panel_selector.addItem(f"{mark}子图 {p.label}（{n} 点）")
            try:
                self.panel_selector.setCurrentIndex(panels.index(panel))
            except ValueError:
                pass
            self.panel_selector.blockSignals(False)
        if not self._focus_mode:
            self._apply_schema_headers(target)   # 汇总模式才做全列头
        self.series_filter.blockSignals(True)
        self.series_filter.clear()
        self.series_filter.addItem("全部系列")
        for series in sorted(panel.series, key=lambda item: (item.name, item.series_id)):
            self.series_filter.addItem(series.name, series.series_id)
        self.series_filter.blockSignals(False)
        self._redraw()
        self._reload_table()
        self._highlight_rings = []
        self._guide_lines = []

    @tracked_action("points.manual.takeover", "human")
    def _set_manual_points(self, enabled):
        if self._panel is None or self._target is None:
            return
        self.btn_add.setChecked(False)
        self.btn_add_error.setChecked(False)
        set_manual_points(self._target, self._panel, enabled)
        self._redraw()
        self._reload_table()
        self.data_changed.emit()

    def _redraw(self) -> None:
        """单图重绘：可拖动点圆（【V4】按修改来源着色）+（可选）Y 值标签 +
        点选联动（点击圈→表格行 Excel 式选中）。"""
        self.image_view.clear_overlays()
        # Keep QObject/graphics-item wrappers alive throughout mouse gestures.
        self._point_markers = []
        if self._panel is None:
            return
        show_labels = self.chk_labels.isChecked()
        from PySide6.QtGui import QColor

        for series in self._panel.series:
            base_color = _series_color(series)
            for point in series.points:
                mod_color, _label = point_mod_style(point)
                color = mod_color or base_color
                marker = MovableMarker(point.pixel_x, point.pixel_y, radius=3, color=color)
                marker.moved.connect(
                    lambda nx, ny, s=series, p=point: self._point_moved(s, p, nx, ny))
                marker.clicked_marker.connect(
                    lambda s=series, p=point: self._select_point_row(s, p))
                # 【用户实测⑤】拖动全程十字线实时跟随（ItemPositionChange 实时发）
                marker.position_changing.connect(
                    lambda x, y, s=series, p=point:
                        self._live_guide_follow(s, p, x, y))
                self.image_view.scene().addItem(marker)
                self._point_markers.append(marker)
                if show_labels and point.y_value is not None:
                    text = self.image_view.scene().addText(f"{point.y_value:.2f}")
                    text.setPos(point.pixel_x + 9, point.pixel_y - 14)
                    text.setDefaultTextColor(QColor(color))
        # 重画清掉了十字线/高亮环——选中还在就按新数据补回（不跳表格）
        if self.table.selectedIndexes():
            self._on_table_selection()

    def _live_guide_follow(self, series: Series, point: DataPoint,
                           x: float, y: float) -> None:
        """拖动全程：十字线+高亮环实时贴住被拖的点（拖谁跟谁）。

        安全纪律：拖动事件派发中途**禁止增删场景图元**（Qt 未定义行为，
        实测污染拖动基准坐标）——已有线只 setLine/setPos；需要新画时用
        singleShot(0) 推迟到当前派发结束后。选中/居中也推迟到释放后
        （_point_moved），避免 centerOn 中途滚动视图。
        """
        self._guide_point_id = point.point_id
        self._live_x, self._live_y = x, y
        if self._guide_pairs.get(point.point_id) is None:
            if not getattr(self, "_guide_draw_pending", False):
                self._guide_draw_pending = True

                def _draw_after_delivery():
                    self._guide_draw_pending = False
                    self._draw_guides_for(point)
                    self._move_guide_lines(self._live_x, self._live_y)

                from PySide6.QtCore import QTimer
                QTimer.singleShot(0, _draw_after_delivery)
            return
        self._move_guide_lines(x, y)

    def _draw_guides_for(self, point: DataPoint) -> None:
        """为单点画十字线+高亮环（不居中、不动表格）——拖动实时跟随用。"""
        from PySide6.QtCore import QLineF

        for line in getattr(self, "_guide_lines", []):
            try:
                if line.scene() is not None:
                    self.image_view.scene().removeItem(line)
            except Exception:
                pass
        self._guide_lines = []
        self._guide_pairs = {}
        self._guide_rings = {}
        if self._panel is None:
            return
        width, height = self.image_view.image_size()
        crosshair = QPen(QColor("#8B0000"), 2, Qt.PenStyle.DashLine)
        vline = self.image_view.scene().addLine(
            QLineF(point.pixel_x, 0, point.pixel_x, height), crosshair)
        hline = self.image_view.scene().addLine(
            QLineF(0, point.pixel_y, width, point.pixel_y), crosshair)
        for ln in (vline, hline):
            ln.setZValue(30)
            ln.setAcceptedMouseButtons(Qt.MouseButton.NoButton)   # 线不挡圈
            self._guide_lines.append(ln)
        ring = MovableMarker(point.pixel_x, point.pixel_y, radius=4,
                             color="#f1c40f")
        from PySide6.QtWidgets import QGraphicsItem as _QGI
        ring.setFlag(_QGI.GraphicsItemFlag.ItemIsMovable, False)
        ring.setAcceptedMouseButtons(Qt.MouseButton.NoButton)   # 不拦鼠标
        ring.setPen(QPen(QColor("#f1c40f"), 1))
        self.image_view.scene().addItem(ring)
        self._highlight_rings = [ring]
        self._guide_pairs[point.point_id] = (vline, hline)
        self._guide_rings[point.point_id] = ring

    def _move_guide_lines(self, x: float, y: float) -> None:
        pair = getattr(self, "_guide_pairs", {}).get(self._guide_point_id)
        ring = getattr(self, "_guide_rings", {}).get(self._guide_point_id)
        if pair:
            width, height = self.image_view.image_size()
            vline, hline = pair
            vline.setLine(x, 0, x, height)
            hline.setLine(0, y, width, y)
        if ring is not None:
            ring.setPos(x, y)

    def _select_point_row(self, series: Series, point: DataPoint) -> None:
        """【V4 联动契约】图上点选/拖动 → 表格行选中并滚到**数值列可见**。

        【用户三测①】此前 scrollToItem(第 0 列"系列")把表格横滚重置回最左，
        拖完点看不到数值。改为选中并滚动到 Y 数值列（拖完点要看的正是它），
        EnsureVisible 只在必要时滚动。"""
        from PySide6.QtWidgets import QAbstractItemView

        nf = 0 if self._focus_mode else int(getattr(self, "_factor_count", 0))
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            payload = item.data(Qt.ItemDataRole.UserRole) if item else None
            if payload == (series.series_id, point.point_id):
                value_col = (self._table_fields.index("y_value") if "y_value" in self._table_fields
                             else self.table.horizontalHeader().logicalIndex(0))
                self.table.setCurrentCell(row, value_col)
                self.table.scrollTo(
                    self.table.model().index(row, value_col),
                    QAbstractItemView.ScrollHint.EnsureVisible)
                return

    # ---------------------------------------------------------------- 【V4】表格单元格编辑

    @tracked_action("point.edit", "human")
    def _on_table_item_edit(self, item: QTableWidgetItem) -> None:
        """X/Y/误差 数值列编辑：改值 → 反向吸附像素 → 重算 → 图表联动刷新。"""
        if getattr(self, "_loading_table", True) or self._panel is None:
            return
        payload = item.data(Qt.ItemDataRole.UserRole)
        if not payload:
            return
        nf = 0 if self._focus_mode else int(getattr(self, "_factor_count", 0))
        col = item.column()
        field = self._field_at(col)
        if field not in ("x_value", "y_value", "error") and not field.startswith("custom:"):
            return
        series_id, point_id = payload
        series = next((s for s in self._panel.series
                       if s.series_id == series_id), None)
        if series is None:
            return
        point = next((p for p in series.points if p.point_id == point_id), None)
        if point is None:
            return
        if field.startswith("custom:"):
            point.extra.setdefault("table_values", {})[field] = item.text()
            _mark_manual_fields(point, field)
            point.review_state = ReviewState.MANUAL_CORRECTED
            point.correction_reason = point.correction_reason or "表格自定义列编辑"
            self.table.blockSignals(True)
            self._style_cell(item, point, col)
            self.table.blockSignals(False)
            self.data_changed.emit()
            return
        text = item.text().strip().replace(",", ".")
        if not text:
            self._clear_point_fields(point, {field})
            self._redraw()
            self._update_point_row(series, point)
            self.data_changed.emit()
            return
        try:
            value = float(text)
            if not math.isfinite(value) or (field == "error" and value < 0):
                raise ValueError("非有限数或负误差")
        except ValueError:
            self._loading_table = True
            item.setText(self._fmt_x_display(point) if field == "x_value" else
                         (_fmt_manual(point, "y_value") if field == "y_value" else
                          _fmt_manual(point, "error")))
            self._loading_table = False
            return
        if field == "y_value" and point.original_y_value is None:
            point.original_y_value = point.y_value
        if field == "x_value":
            point.extra.setdefault("original_x_value", point.x_value)
            point.x_value = value
            point.extra["manual_x_value"] = value
        elif field == "y_value":
            point.y_value = value
            point.extra["manual_y_value"] = value
        else:
            _set_manual_error(point, value)
        _mark_manual_fields(point, field)
        point.review_state = ReviewState.MANUAL_CORRECTED
        point.correction_reason = point.correction_reason or "表格编辑"
        _snap_pixel_to_values(point, series, self._panel)   # 值→像素反向吸附
        self._engine.recalc.recompute_panel(self._panel)
        if point.extra.get("manual_value_outside_plot"):
            self._page_status("人工数值已保留，但超出当前绘图区；请检查定标或输入")
        self._redraw()
        if field == "x_value":
            self._reload_table()
            self._select_cell(series, point, "x_value")
        else:
            self._update_point_row(series, point)
        self.data_changed.emit()

    def _update_point_row(self, series: Series, point: DataPoint) -> None:
        """【用户实测⑥】只刷新该点所在行的数值/状态单元格——不重建表格、
        不清选中、不动滚动位置（全量重建=表格"移动"的根因）。"""
        if self._panel is None:
            return
        values = self._display_row_values(series, point)
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if not item or item.data(Qt.ItemDataRole.UserRole) != (series.series_id, point.point_id):
                continue
            self.table.blockSignals(True)
            try:
                for col, value in enumerate(values):
                    it = self.table.item(row, col)
                    if it is None:
                        continue
                    it.setText(str(value))
                    self._style_cell(it, point, col)
                    field = self._field_at(col)
                    if field in ("x_value", "y_value"):
                        _set_outside_hint(it, point, "X" if field == "x_value" else "Y")
            finally:
                self.table.blockSignals(False)
            return

    def _apply_schema_headers(self, target: ExtractionTarget) -> None:
        """【E5b】取点表列头语义化：X→x 变量名、Y→指标名+单位、误差→"-sd"。
        名称优先级：LLM schema > 图上实际读到的轴标题（AxisGroup.label，
        读什么是什么）> 通用列头 X/Y——绝不按刻度类型硬编码（"月份/类别"
        枚举在换文献时必然错，用户定稿）。"""
        schema = getattr(target, "figure_schema", None)
        # 【E3↑】treatment 列数按 schema.experiment_factors 动态（用户实测
        # "列被固定"错误）：panel 标题因子（subsp.）+图例系列因子——因子列
        # 在"系列"列后展开；无 schema 因子时保持单列"系列"
        schema = getattr(self._target, "figure_schema", None) if self._target else None
        factors = list((schema.experiment_factors if schema else []) or [])
        self._factor_count = len(factors)
        headers = ["系列"]
        for f in factors:
            headers.append(f.get("name", "treatment"))
        headers += ["X", "Y", "误差", "误差类型", "置信度", "状态"]
        x_name = ""
        x_unit = ""
        if schema is not None:
            x_name = (schema.x_var or {}).get("name", "")
            x_unit = (schema.x_var or {}).get("unit", "")
        if not x_name and self._panel is not None:
            x_group = self._panel.group("x")
            if x_group is not None and x_group.label:
                x_name = x_group.label.strip()
                x_unit = x_group.unit or ""
        if self._panel is not None and schema is not None:
            x_group = self._panel.group("x")
            confirmed = schema.sources.get("semantic_capture", {})
            if x_group is not None and any(
                    r.get("field") in ("axis_label", "axis_unit")
                    and r.get("panel_id") == self._panel.panel_id
                    and r.get("axis_group_id") == x_group.group_id for r in confirmed.values()):
                x_name, x_unit = x_group.label or "X", x_group.unit or ""
        if x_name:
            headers[1 + self._factor_count] = f"{x_name}{f' ({x_unit})' if x_unit else ''}"
        headers[2 + self._factor_count], headers[3 + self._factor_count] = self._local_metric_headers()
        fields = ["series"] + [f"factor:{f.get('name', 'treatment')}" for f in factors]
        fields += ["x_value", "y_value", "error", "error_type", "confidence", "state"]
        self._set_table_columns(list(zip(fields, headers)))

    def _set_table_columns(self, base_columns):
        from app.workbench.point_table import table_layout
        self._base_table_fields = [key for key, _ in base_columns]
        columns = table_layout(base_columns, self._panel.point_table if self._panel else {})
        self._table_fields = [key for key, _ in columns]
        header = self.table.horizontalHeader()
        blocked = header.blockSignals(True)
        self.table.setColumnCount(len(columns))
        for logical in range(len(columns)):
            header.moveSection(header.visualIndex(logical), logical)
        self.table.setHorizontalHeaderLabels([name for _, name in columns])
        for column, (field, _) in enumerate(columns):
            self.table.setColumnHidden(column, field in ("error_type", "confidence", "state"))
        header.blockSignals(blocked)

    @tracked_action("point.table.column.move", "human")
    def _table_column_moved(self, logical, old_visual, new_visual):
        if self._panel is None or getattr(self, "_loading_table", True):
            return
        header = self.table.horizontalHeader()
        order = [self._field_at(header.logicalIndex(i)) for i in range(header.count())]
        previous = self._panel.point_table.get("order", [])
        self._panel.point_table["order"] = order + [f for f in previous if f not in order]
        self.data_changed.emit()

    def _display_row_values(self, series, point):
        values = ([series.name, self._fmt_x_display(point), _fmt_manual(point, "y_value"),
                   _fmt_manual(point, "error")] if self._focus_mode else self._row_values(series, point))
        by_field = dict(zip(self._base_table_fields, values))
        if "state" in by_field:
            _, label = point_mod_style(point)
            if label:
                by_field["state"] += f"｜{label}"
        by_field.update(point.extra.get("table_values", {}))
        return [by_field.get(field, "") for field in self._table_fields]

    def _valid_table_name(self, name, excluding=None):
        name = name.strip()
        if not name:
            self._page_status("列名不能为空")
            return False
        if any(self._field_at(c) != excluding and
               self.table.horizontalHeaderItem(c).text().strip().casefold() == name.casefold()
               for c in range(self.table.columnCount())):
            self._page_status("当前子图已有同名列，请输入不同的列名")
            return False
        return True

    @tracked_action("point.table.header.rename", "human")
    def _rename_table_header(self, column):
        if self._panel is None or not 0 <= column < self.table.columnCount():
            return
        item = self.table.horizontalHeaderItem(column)
        name, ok = QInputDialog.getText(self, "修改列名", "列名：", text=item.text())
        field = self._field_at(column)
        if not ok or not self._valid_table_name(name, excluding=field):
            return
        name = name.strip()
        if name == item.text():
            return
        self._panel.point_table.setdefault("headers", {})[field] = name
        item.setText(name)
        self.table.resizeColumnToContents(column)
        self.data_changed.emit()

    def _table_header_menu(self, position):
        column = self.table.horizontalHeader().logicalIndexAt(position)
        if self._panel is None or (column < 0 and self.table.columnCount()):
            return
        menu = QMenu(self.table)
        left = menu.addAction("在左侧添加列") if column >= 0 else None
        right = menu.addAction("在右侧添加列" if column >= 0 else "添加列")
        remove = menu.addAction("删除列") if column >= 0 else None
        clear = menu.addAction("清空此列内容") if column >= 0 else None
        widget = self.table.horizontalHeader() if column >= 0 else self.table
        action = menu.exec(widget.mapToGlobal(position))
        if action is None:
            return
        if action == clear:
            self.table.selectColumn(column)
            self._clear_selected_contents()
            return
        if action in (left, right):
            self._insert_table_column(column, "left" if action == left else "right")
        elif action == remove:
            self._delete_table_column(column)

    @tracked_action("point.table.column.delete", "human")
    def _delete_table_column(self, column):
        field = self._field_at(column)
        if self._panel is None or not field:
            return
        deleted = self._panel.point_table.setdefault("deleted", [])
        if field not in deleted:
            deleted.append(field)
        self._reload_table()
        self.data_changed.emit()

    @tracked_action("point.table.column.add", "human")
    def _insert_table_column(self, column, side):
        if self._panel is None or (self.table.columnCount() and not 0 <= column < self.table.columnCount()):
            return
        name, ok = QInputDialog.getText(self, "添加列", "新列名：")
        if not ok or not self._valid_table_name(name):
            return
        from uuid import uuid4
        field = "custom:" + uuid4().hex
        self._panel.point_table.setdefault("custom_columns", []).append({
            "id": field, "name": name.strip(), "anchor": self._field_at(column), "side": side})
        header = self.table.horizontalHeader()
        order = [self._field_at(header.logicalIndex(i)) for i in range(header.count())]
        at = header.visualIndex(column) if column >= 0 else len(order)
        order.insert(at + (side == "right" and at < len(order)), field)
        previous = self._panel.point_table.get("order", [])
        self._panel.point_table["order"] = order + [f for f in previous if f not in order]
        self._reload_table()
        self.data_changed.emit()

    def _local_metric_headers(self) -> tuple[str, str]:
        """当前子图绑定轴的原始单位；双轴并列，不借用整图第一个指标。"""
        from app.workbench.metric_units import series_metric
        if self._panel is None:
            return "Y", "误差"
        labels, errors = [], []
        for series in self._panel.series or [None]:
            # 聚焦模式的下拉同时指定人工增点系列，仍展示全子图；汇总模式才筛行。
            selected = None if self._focus_mode else self.series_filter.currentData()
            if selected is not None and series and selected != series.series_id:
                continue
            metric = series_metric(self._target, self._panel, series)
            name = metric["name"] if metric["name"] != "value" else "Y"
            unit = f" ({metric['unit']})" if metric["unit"] else ""
            kinds = {str(p.extra.get("error_type", "")).upper() for p in (series.points if series else [])
                     if p.error is not None or p.error_upper is not None or p.error_lower is not None}
            suffix = {"SE":"se", "SEM":"se", "SD":"sd", "CI":"ci"}.get(next(iter(kinds)), "error") if len(kinds)==1 else "error"
            label, error = name+unit, f"{name}-{suffix}{unit}"
            if label not in labels:
                labels.append(label)
            if error not in errors:
                errors.append(error)
        return " / ".join(labels), " / ".join(errors)

    # ------------------------------------------------------------------ 数据表

    def _reload_table(self, *, defer_selection: bool = False) -> None:
        self._loading_table = True
        try:
            if self._focus_mode:
                self._populate_focus_table()
            else:
                self._apply_schema_headers(self._target
                                           if self._target else None)
                self._populate_table()
            self._refresh_mode_ui()
        finally:
            self._loading_table = False
        if not defer_selection:
            self._on_table_selection()

    def _on_vlm_propose_clicked(self) -> None:
        """【Phase 2】手动 VLM 补点：panel 0 点时可用，发信号由主窗后台执行。"""
        if (self._panel is not None and self._target is not None
                and not is_manual(self._target, self._panel, 'points')):
            self.vlm_propose_requested.emit(self._target, self._panel)

    def _update_vlm_button(self) -> None:
        has_points = bool(self._panel and any(s.points for s in self._panel.series))
        manual = self._panel is not None and self._target is not None and is_manual(self._target, self._panel, 'points')
        self.btn_vlm.setEnabled(not has_points and not manual)

    def _populate_table(self) -> None:
        self._fill_point_rows(focus=False)

    def _ordered_rows(self):
        if self._panel is None:
            return []
        selected = None if self._focus_mode else self.series_filter.currentData()
        rows = [(series, point) for series in self._panel.series
                if selected is None or series.series_id == selected for point in series.points]
        return sorted(rows, key=lambda pair: _x_sort_key(pair[1]))

    def _style_cell(self, item, point, column):
        fields = set(point.extra.get("manual_fields", []))
        fields.update(name for name in ("x_value", "y_value", "error")
                      if f"manual_{name}" in point.extra or (name == "error" and "manual_error_value" in point.extra))
        added = point.extra.get("manual_added", point.source == "manual" and point.correction_reason == "图上人工添加")
        manual = (added or self._field_at(column) in fields
                  or self._field_at(column) in point.extra.get("table_values", {}))
        item.setBackground(QColor("#ffffff" if manual else "#303030"))
        if manual:
            item.setForeground(QColor("#111111"))
        elif item.foreground().style() == Qt.BrushStyle.NoBrush:
            item.setForeground(QColor("#f0f0f0"))
        if self._field_at(column) == "error":
            item.setToolTip("误差幅度 = |误差端点值 − 数据点值|；选中本格后可在图上补误差端点。")

    def _fill_point_rows(self, focus: bool) -> None:
        self.table.setRowCount(0)
        low_conf = 0
        for row, (series, point) in enumerate(self._ordered_rows()):
            self.table.insertRow(row)
            vals = self._display_row_values(series, point)
            mod_color, mod_label = point_mod_style(point)
            for col, value in enumerate(vals):
                item = QTableWidgetItem(str(value))
                item.setData(Qt.ItemDataRole.UserRole, (series.series_id, point.point_id))
                if self._field_at(col) not in ("x_value", "y_value", "error") and not self._field_at(col).startswith("custom:"):
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if mod_color and self._field_at(col) == ("series" if focus else "state"):
                    item.setForeground(QColor(mod_color))
                self._style_cell(item, point, col)
                self.table.setItem(row, col, item)
                if self._field_at(col) in ("x_value", "y_value"):
                    _set_outside_hint(item, point, "X" if self._field_at(col) == "x_value" else "Y")
            low_conf += point.review_state == ReviewState.FORCED_REVIEW
        count = self.table.rowCount()
        self.table.resizeColumnsToContents()
        self.stats_label.setText(
            f"子图 {self._panel.label if self._panel else '?'}：{count} 点"
            f"{'｜强制审核 ' + str(low_conf) if low_conf else ''}"
            f"{'｜✅ 已确认' if self._panel and not _panel_unconfirmed(self._panel) else ''}")
        self._update_vlm_button()

    def _on_table_selection(self) -> None:
        if self._loading_table:
            return
        selected = self._selected_error()
        if self._error_mode and selected is not None and selected != self._error_selection:
            self._error_target = selected
            self._show_error_cursor()
        self._error_selection = selected
        for item in self._highlight_rings + self._guide_lines:
            try:
                if item.scene() is not None:
                    self.image_view.scene().removeItem(item)
            except RuntimeError:
                pass
        self._highlight_rings, self._guide_lines = [], []
        self._guide_pairs, self._guide_rings = {}, {}
        if self._panel is None:
            return
        current = self.table.currentItem()
        for row in sorted({i.row() for i in self.table.selectedIndexes()}):
            item = self.table.item(row, 0)
            payload = item.data(Qt.ItemDataRole.UserRole) if item else None
            if not payload:
                continue
            series = next((s for s in self._panel.series if s.series_id == payload[0]), None)
            point = next((p for p in series.points if p.point_id == payload[1]), None) if series else None
            if point is None:
                continue
            cols = {i.column() for i in self.table.selectedIndexes() if i.row() == row}
            column = current.column() if current and current.row() == row else min(cols)
            is_error = self._field_at(column) == "error"
            locations = self._error_locations(series, point) if is_error else [(point.pixel_x, point.pixel_y)]
            for x, y in locations:
                self._draw_selection_anchor(point, x, y, is_error)

    def _error_locations(self, series: Series, point: DataPoint):
        endpoint = point.extra.get("manual_error_endpoint")
        if endpoint:
            return [(endpoint["x"], endpoint["y"])]
        ys = [v for v in (point.error_pixel_upper, point.error_pixel_lower) if v is not None and math.isfinite(v)]
        if not ys and point.error is not None and point.y_value is not None:
            from app.workbench.recalc import axis_model_of
            group = self._y_group(series)
            if group is not None and len(group.ticks) >= 2:
                model = axis_model_of(group)
                for value in (point.y_value + point.error, point.y_value - point.error):
                    try:
                        pixel = model.value_to_pixel(value)
                        if math.isfinite(pixel):
                            ys.append(pixel)
                    except (ValueError, ArithmeticError):
                        pass
        return [(point.pixel_x, y) for y in dict.fromkeys(ys)]

    def _draw_selection_anchor(self, point, x: float, y: float, is_error: bool) -> None:
        from PySide6.QtCore import QLineF
        from PySide6.QtWidgets import QGraphicsItem
        width, height = self.image_view.image_size()
        ring = MovableMarker(x, y, radius=4, color="#f1c40f")
        ring.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, False)
        ring.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        ring.setPen(QPen(QColor("#f1c40f"), 1))
        self.image_view.scene().addItem(ring)
        self._highlight_rings.append(ring)
        pen = QPen(QColor("#8B0000"), 2, Qt.PenStyle.DashLine)
        vertical = self.image_view.scene().addLine(QLineF(x, 0, x, height), pen)
        horizontal = self.image_view.scene().addLine(QLineF(0, y, width, y), pen)
        for line in (vertical, horizontal):
            line.setZValue(30)
            line.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            self._guide_lines.append(line)
        if not is_error:
            self._guide_pairs[point.point_id] = (vertical, horizontal)
            self._guide_rings[point.point_id] = ring

    def _select_cell(self, series, point, field):
        if field not in self._table_fields:
            return
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == (series.series_id, point.point_id):
                col = next(c for c in range(self.table.columnCount()) if self._field_at(c) == field)
                self.table.setCurrentCell(row, col)
                self._on_table_selection()
                return

    def _locate_from_table(self, row: int, col: int) -> None:
        item = self.table.item(row, 0)
        payload = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not payload or self._panel is None:
            return
        if self._error_mode and self._field_at(col) == "error":
            self._error_target = payload
            self._show_error_cursor()
        for series in self._panel.series:
            for point in series.points:
                if point.point_id == payload[1]:
                    locations = self._error_locations(series, point) if self._field_at(col) == "error" else [(point.pixel_x, point.pixel_y)]
                    if locations:
                        self.image_view.centerOn(*locations[0])
                    self._on_table_selection()
                    return

    def _highlight_point(self, point: DataPoint) -> None:
        ring = MovableMarker(point.pixel_x, point.pixel_y, radius=4, color="#f1c40f")
        from PySide6.QtWidgets import QGraphicsItem as _QGI
        ring.setFlag(_QGI.GraphicsItemFlag.ItemIsMovable, False)
        ring.setPen(QPen(QColor("#f1c40f"), 1))
        self.image_view.scene().addItem(ring)

    # ------------------------------------------------------------------ 点编辑

    def _refresh_series_filter(self, selected_id=None):
        self.series_filter.blockSignals(True)
        self.series_filter.clear()
        self.series_filter.addItem("全部系列")
        for series in sorted(self._panel.series, key=lambda s: (s.name, s.series_id)):
            self.series_filter.addItem(series.name, series.series_id)
        index = self.series_filter.findData(selected_id)
        self.series_filter.setCurrentIndex(max(0, index))
        self.series_filter.blockSignals(False)
        self._series_filter_changed()

    def _series_filter_changed(self, *_):
        self._reload_table()
        if self._error_mode:
            rows = self._visible_point_ids()
            self._error_target = rows[0] if rows else None
            self._show_error_cursor()

    def _choose_series(self):
        if self._panel is None or not self._panel.series:
            self.edit_hint.setText("请先新增系列。")
            return None
        selected_id = self.series_filter.currentData()
        selected = next((s for s in self._panel.series if s.series_id == selected_id), None)
        if selected or len(self._panel.series) == 1:
            return selected or self._panel.series[0]
        choices = [f"{i + 1}. {s.name}" for i, s in enumerate(self._panel.series)]
        choice, ok = QInputDialog.getItem(self, "系列", "选择系列", choices, 0, False)
        return self._panel.series[choices.index(choice)] if ok else None

    def _choose_y_axis(self, current_id=None):
        groups = [g for g in self._panel.axis_groups if g.role == "y"]
        if not groups:
            self.edit_hint.setText("请先到定标页新增 Y 轴并完成定标。")
            return None
        if len(groups) == 1:
            return groups[0]
        choices = [f"{i + 1}. {g.side} Y — {g.label or '未命名'}"
                   for i, g in enumerate(groups)]
        current = next((i for i, g in enumerate(groups) if g.group_id == current_id), 0)
        choice, ok = QInputDialog.getItem(self, "系列所属 Y 轴", "选择 Y 轴", choices, current, False)
        return groups[choices.index(choice)] if ok else None

    @tracked_action("series.add", "human")
    def _add_series(self):
        if self._panel is None:
            return
        name, ok = QInputDialog.getText(self, "新增系列", "系列名称")
        if not ok or not name.strip():
            return
        group = self._choose_y_axis()
        if group is None:
            return
        series = Series(name=name.strip(), axis_group_id=group.group_id,
                        review_state=ReviewState.MANUAL_CORRECTED)
        self._panel.series.append(series)
        self._refresh_series_filter(series.series_id)
        self.edit_hint.setText(f"已新增 {series.name}，绑定 {group.side} Y；可开启“补数据点”连续取点。")
        self.data_changed.emit()

    @tracked_action("series.rename", "human")
    def _rename_series(self):
        series = self._choose_series()
        if series is None:
            return
        name, ok = QInputDialog.getText(self, "重命名系列", "系列名称", text=series.name)
        if ok and name.strip():
            series.name = name.strip()
            series.review_state = ReviewState.MANUAL_CORRECTED
            self._refresh_series_filter(series.series_id)
            self._redraw()
            self.data_changed.emit()

    @tracked_action("series.axis.change", "human")
    def _change_series_axis(self):
        series = self._choose_series()
        if series is None:
            return
        group = self._choose_y_axis(series.axis_group_id)
        if group is None:
            return
        from app.workbench.recalc import validate_axis_group
        valid, reason = validate_axis_group(group)
        if not valid:
            self.edit_hint.setText(f"请先完成所选 Y 轴定标：{reason}")
            return
        series.axis_group_id = group.group_id
        series.review_state = ReviewState.MANUAL_CORRECTED
        self._engine.recalc.recompute_series(self._panel, series)
        self._refresh_series_filter(series.series_id)
        self._redraw()
        self.edit_hint.setText(f"{series.name} 已绑定 {group.side} Y；仅重算此系列，保留手填数值。")
        self.data_changed.emit()

    def _toggle_add_mode(self, checked: bool) -> None:
        self._add_mode = checked
        if checked:
            self.btn_add_error.setChecked(False)
            self.edit_hint.setText("连续补点中，再点按钮结束。")
        elif not self._error_mode:
            self.edit_hint.clear()
        self.btn_add.setText("补点中 · 结束" if checked else "补数据点")
        self.image_view.set_click_mode(self._add_mode or self._error_mode)

    def _prepare_add_point(self, checked: bool) -> None:
        if not checked or self._panel is None:
            return
        if len(self._panel.series) <= 1 or self.series_filter.currentData() is not None:
            return
        # Resolve ownership at the button, rather than silently rejecting a later image click.
        choices = [f"{i + 1}. {series.name}" for i, series in enumerate(self._panel.series)]
        choice, ok = QInputDialog.getItem(self, "补数据点", "请选择新点所属系列", choices, 0, False)
        if not ok:
            self.btn_add.setChecked(False)
            return
        series = self._panel.series[choices.index(choice)]
        self.series_filter.setCurrentIndex(self.series_filter.findData(series.series_id))

    def _field_at(self, column: int) -> str:
        fields = getattr(self, "_table_fields", [])
        return fields[column] if 0 <= column < len(fields) else ""

    def _selected_error(self):
        items = self.table.selectedIndexes()
        if len(items) != 1 or self._field_at(items[0].column()) != "error":
            return None
        item = self.table.item(items[0].row(), 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _toggle_error_mode(self, checked: bool) -> None:
        self._error_mode = checked
        self._error_selection = self._selected_error()
        rows = self._visible_point_ids()
        self._error_target = (self._error_selection or (rows[0] if rows else None)) if checked else None
        if checked and self._error_target is None:
            self.btn_add_error.setChecked(False)
            self.edit_hint.setText("表格中还没有数据点，请先补数据点，再补误差。")
            return
        if checked:
            self.btn_add.setChecked(False)
            self._show_error_cursor()
        elif not self._add_mode:
            self.edit_hint.clear()
        self.btn_add_error.setText("补误差中 · 结束" if checked else "补误差点")
        self.image_view.set_click_mode(self._add_mode or self._error_mode)

    def _visible_point_ids(self):
        return [self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
                for row in range(self.table.rowCount()) if self.table.item(row, 0)]

    def _show_error_cursor(self):
        rows = self._visible_point_ids()
        if self._error_target in rows:
            row = rows.index(self._error_target)
            self.edit_hint.setText(f"正在填写第 {row + 1} 行；点误差格可指定位置，再点按钮结束。")
        else:
            self.edit_hint.setText("已到表尾；点误差格继续修改，或再点按钮结束。")

    def _inside_image(self, x: float, y: float) -> bool:
        width, height = self.image_view.image_size()
        return math.isfinite(x) and math.isfinite(y) and 0 <= x < width and 0 <= y < height

    def _on_image_click(self, x: float, y: float) -> None:
        if self._panel is None or not self._inside_image(x, y):
            self.edit_hint.setText("请点击图像范围内的数据点或误差端点。")
            return
        if self._error_mode:
            self._pick_error_endpoint(x, y)
        elif self._add_mode:
            self._add_data_point(x, y)

    def _y_group(self, series):
        groups = [g for g in self._panel.axis_groups if g.role == "y"]
        if series.axis_group_id:
            return next((g for g in groups if g.group_id == series.axis_group_id), None)
        return groups[0] if len(groups) == 1 else None

    @tracked_action("point.error.pick", "human")
    def _pick_error_endpoint(self, x: float, y: float) -> None:
        from app.workbench.recalc import axis_model_of
        if self._error_target is None:
            self._show_error_cursor()
            return
        sid, pid = self._error_target
        series = next((s for s in self._panel.series if s.series_id == sid), None)
        point = next((p for p in series.points if p.point_id == pid), None) if series else None
        if point is None:
            return
        group = self._y_group(series)
        if group is None or len(group.ticks) < 2 or point.y_value is None or not math.isfinite(point.y_value):
            self.edit_hint.setText("该点尚无有效Y定标，请先补齐定标，再补误差。")
            return
        try:
            model = axis_model_of(group)
            coefficients = [(model.a, model.b)]
            if model.broken and model.segments:
                segments = [seg for seg in model.segments if seg[0] <= y <= seg[1]]
                if not segments:
                    raise ValueError("端点位于断轴区间外")
                coefficients = [seg[2:] for seg in segments]
            if (len({t.pixel for t in group.ticks}) < 2
                    or any(not math.isfinite(a) or a == 0 or not math.isfinite(b)
                           for a, b in coefficients)):
                raise ValueError("Y定标不可逆")
            endpoint = float(model.pixel_to_value(y))
            if not math.isfinite(endpoint) or not math.isfinite(abs(endpoint - point.y_value)):
                raise ValueError("端点数值超出范围")
        except (ArithmeticError, ValueError):
            self.edit_hint.setText("误差端点无法可靠换算，请检查并修正Y定标；原误差已保留。")
            return
        point.extra.setdefault("original_error", {
            "error":point.error, "upper":point.error_upper, "lower":point.error_lower,
            "pixel_upper":point.error_pixel_upper, "pixel_lower":point.error_pixel_lower})
        point.extra.pop("manual_error_value", None)
        point.extra["manual_error_endpoint"] = {"x":float(x), "y":float(y)}
        point.error_upper = point.error_lower = None
        point.error_pixel_upper = y if y <= point.pixel_y else None
        point.error_pixel_lower = y if y > point.pixel_y else None
        _mark_manual_fields(point, "error")
        point.review_state = ReviewState.MANUAL_CORRECTED
        point.correction_reason = point.correction_reason or "图上人工补误差端点"
        point.error = abs(float(endpoint) - point.y_value)
        if y <= point.pixel_y:
            point.error_upper = point.error
        else:
            point.error_lower = point.error
        self._update_point_row(series, point)
        self._select_cell(series, point, "error")
        self._on_table_selection()
        rows = self._visible_point_ids()
        index = rows.index((sid, pid)) if (sid, pid) in rows else len(rows)
        self._error_target = rows[index + 1] if index + 1 < len(rows) else None
        self._show_error_cursor()
        self.data_changed.emit()

    @tracked_action("point.add", "human")
    def _add_data_point(self, x: float, y: float) -> None:
        if not self._add_mode or self._panel is None:
            # 双击点 → 编辑器
            return
        from app.workbench.models import DataPoint as _DP

        selected_series_id = self.series_filter.currentData()
        if len(self._panel.series) > 1 and selected_series_id is None:
            self._page_status("请先在系列下拉框中选择补点所属系列")
            return
        series = next((s for s in self._panel.series
                       if s.series_id == selected_series_id), None)
        if series is None and len(self._panel.series) == 1:
            series = self._panel.series[0]
        new_series = series is None
        if new_series:
            series = Series(name="Manual")
        x_group, y_group = self._panel.group("x"), self._y_group(series)
        point = _DP(pixel_x=x, pixel_y=y, confidence=1.0, source="manual",
                    review_state=ReviewState.MANUAL_CORRECTED,
                    correction_reason="图上人工添加")
        point.extra["manual_added"] = True
        self._engine.recalc.recompute_point(point, x_group, y_group)
        # 人工位置始终保留；无有效定标的维度由重算器留空，不能用旧参数伪造数值。
        for field in ("x_value", "y_value"):
            value = getattr(point, field)
            if value is not None and not math.isfinite(value):
                setattr(point, field, None)
        if y_group is not None:
            series.axis_group_id = y_group.group_id
        series.points.append(point)
        series.review_state = ReviewState.MANUAL_CORRECTED
        if new_series:
            self._panel.series.append(series)
            self._refresh_series_filter(series.series_id)
        point.original_y_value = point.y_value
        series.points.sort(key=_x_sort_key)
        self._redraw()
        self._reload_table()
        self._select_cell(series, point, "y_value")
        pending = "位置已保存，空白数值待定标；" if point.extra.get("calibration_pending") else ""
        self.edit_hint.setText(f"{pending}连续补点中：{series.name}；再点按钮结束。")
        self.data_changed.emit()

    @tracked_action("point.move", "human")
    def _point_moved(self, series: Series, point: DataPoint, new_x: float, new_y: float) -> None:
        """拖动点：更新像素 → 轴换算自动重算（第二十八节）+ 行选中联动（§5.3）。"""
        _mark_manual_fields(point, "x_value", "y_value")
        point.extra.setdefault("manual_added", point.source == "manual" and point.correction_reason == "图上人工添加")
        point.pixel_x, point.pixel_y = new_x, new_y
        point.extra.pop("manual_x_value", None)
        point.extra.pop("manual_y_value", None)
        point.extra.pop("manual_value_outside_plot", None)
        point.source = "manual"
        point.review_state = ReviewState.MANUAL_CORRECTED
        point.correction_reason = point.correction_reason or "marker 人工拖动"
        self._engine.recalc.recompute_panel(self._panel)
        self._reload_table()   # X位置改变后重排，下一步按point_id恢复选中
        self._select_point_row(series, point)   # 拖点 → 表格行 Excel 式选中
        self._guide_point_id = point.point_id   # 十字线钉住该点（_redraw 补画）
        self._redraw()                          # 末尾按选中重画十字线（新位置）
        self.data_changed.emit()

    @tracked_action("point.delete", "human")
    def _delete_selected(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for row in rows:
            item = self.table.item(row, 0)
            payload = item.data(Qt.ItemDataRole.UserRole)
            if not payload:
                continue
            series_id, point_id = payload
            for series in self._panel.series:
                if series.series_id == series_id:
                    series.points = [p for p in series.points if p.point_id != point_id]
                    series.review_state = ReviewState.MANUAL_CORRECTED
        self._redraw()
        self._reload_table()
        self.data_changed.emit()

    def _table_content_menu(self, position):
        if not self.table.columnCount():
            self._table_header_menu(position)
            return
        menu = QMenu(self.table)
        clear = menu.addAction("清空所选内容")
        clear.setEnabled(bool(self.table.selectedIndexes()))
        if menu.exec(self.table.viewport().mapToGlobal(position)) == clear:
            self._clear_selected_contents()

    def _clear_point_fields(self, point, fields):
        for field in fields:
            if field in ("x_value", "y_value"):
                point.extra.setdefault("original_" + field, getattr(point, field))
                setattr(point, field, None)
                point.extra["manual_" + field] = None
            elif field == "error":
                _set_manual_error(point, None)
            else:
                point.extra.setdefault("table_values", {})[field] = ""
                self._panel.point_table.setdefault("cleared_fields", [])
                if field not in self._panel.point_table["cleared_fields"]:
                    self._panel.point_table["cleared_fields"].append(field)
        _mark_manual_fields(point, *fields)
        point.review_state = ReviewState.MANUAL_CORRECTED
        point.correction_reason = point.correction_reason or "人工清空单元格"

    @tracked_action("point.cells.clear", "human")
    def _clear_selected_contents(self):
        if self._panel is None:
            return
        indexes = self.table.selectedIndexes()
        selected = {}
        for index in indexes:
            item = self.table.item(index.row(), index.column())
            if item is not None and item.data(Qt.UserRole):
                selected.setdefault(item.data(Qt.UserRole), set()).add(self._field_at(index.column()))
        if not selected:
            return
        visible_columns = sum(not self.table.isColumnHidden(c) for c in range(self.table.columnCount()))
        visible_rows = sum(not self.table.isRowHidden(r) for r in range(self.table.rowCount()))
        all_selected = (len(indexes) == visible_rows*visible_columns
                        and (visible_columns > 1 or self.table.select_all_requested))
        for series in self._panel.series:
            if all_selected:
                series.points = [p for p in series.points if (series.series_id, p.point_id) not in selected]
                series.review_state = ReviewState.MANUAL_CORRECTED
            else:
                for point in series.points:
                    fields = selected.get((series.series_id, point.point_id))
                    if fields:
                        self._clear_point_fields(point, fields)
        self._redraw()
        self._reload_table()
        self.data_changed.emit()

    def _edit_series_cell(self, row: int, column: int) -> None:
        if self._field_at(column) == "series":
            self.table.clearSelection()
            self.table.selectRow(row)
            self.edit_point_dialog()

    def edit_point_dialog(self) -> None:
        """供主窗口调用的入口：编辑当前选中点。"""
        rows = {i.row() for i in self.table.selectedIndexes()}
        for row in rows:
            payload = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
            for series in self._panel.series:
                for point in series.points:
                    if point.point_id == payload[1]:
                        dialog = PointEditorDialog(point, series, self)
                        dialog._history_project_provider = getattr(self, "_history_project_provider", lambda: None)
                        if dialog.exec():
                            dialog.apply_to(point, series, self._engine, self._panel)
                            if point.extra.get("manual_value_outside_plot"):
                                self._page_status("人工数值已保留，但超出当前绘图区；请检查定标或输入")
                            for index in range(self.series_filter.count()):
                                if self.series_filter.itemData(index) == series.series_id:
                                    self.series_filter.setItemText(index, series.name)
                            self._reload_table()
                            self._redraw()
                            self.data_changed.emit()
                        return

    def _row_values(self, series: Series, point: DataPoint) -> list:
        """行值：系列 + treatment 因子列（panel 标题因子 + 图例系列因子）
        + X/Y/误差/类型/置信度/状态——列序与 _apply_schema_headers 对齐。"""
        schema = getattr(self._target, "figure_schema", None) if self._target else None
        factors = list((schema.experiment_factors if schema else []) or [])
        values = [series.name]
        for f in factors:
            from app.workbench.figure_schema import bound_factor_value
            bound, value = bound_factor_value(f, self._panel.panel_id if self._panel else "", series.series_id)
            if bound:
                values.append(value)
                continue
            if f.get("value_source") == "panel_title" and self._panel is not None:
                values.append(getattr(self._panel, "title", ""))
            else:
                values.append(series.name if not series.name.startswith(
                    ("Series", "Unknown", "bar", "scatter")) else "")
        values += [
            self._fmt_x_display(point), _fmt_manual(point, "y_value"),
            _fmt_manual(point, "error"),
            point.extra.get("error_type", "Unknown"),
            f"{point.confidence:.0%}",
            REVIEW_LABELS.get(point.review_state, point.review_state),
        ]
        return values

    def _page_status(self, message: str, ms: int = 6000) -> None:
        """取点页无父窗时静默；有则走主窗状态栏。"""
        win = self.window()
        status_bar = getattr(win, "statusBar", None)
        if callable(status_bar):
            status_bar().showMessage(message, ms)

    @tracked_action("points.confirm", "human")
    def _confirm(self) -> None:
        if self._panel is None:
            return
        for series in self._panel.series:
            series.review_state = ReviewState.CONFIRMED
            for point in series.points:
                if point.review_state in (ReviewState.PENDING, ReviewState.FORCED_REVIEW):
                    point.review_state = ReviewState.CONFIRMED
        # 【批次7】确认后自动流转：下一未确认子图 → 无则进汇总大表
        if self._focus_mode and self._target is not None:
            panels = self._target.panels
            idx = panels.index(self._panel) if self._panel in panels else -1
            nxt = next((i for i, p in enumerate(panels)
                        if i != idx and _panel_unconfirmed(p)), None)
            if nxt is not None:
                self._page_status(
                    f"子图 {self._panel.label or '?'} 已确认——切到下一个待确认子图")
                self.panel_switch_requested.emit(nxt)
            else:
                self._page_status("✅ 全部子图已确认——已切到汇总大表")
                self._focus_mode = False
                self._reload_table()
        self._reload_table()
        self.confirmed.emit()

    # ------------------------------------------------ 【批次7】聚焦 ↔ 汇总双视图

    def _toggle_mode(self) -> None:
        self._focus_mode = not self._focus_mode
        self._reload_table()

    def _refresh_mode_ui(self) -> None:
        """按模式刷新按钮文案/可见性（每次表格重建后调用）。"""
        if self._focus_mode:
            self.btn_mode_toggle.setText("📋 查看汇总表")
            self.btn_confirm.setVisible(True)
            self.series_filter.setVisible(bool(self._panel and len(self._panel.series) > 1))
        else:
            self.btn_mode_toggle.setText("🔍 逐子图核对")
            self.btn_confirm.setVisible(False)       # 汇总=最终态，无逐图确认
            self.series_filter.setVisible(True)

    def _populate_focus_table(self) -> None:
        schema = getattr(self._target, "figure_schema", None) if self._target else None
        xg = self._panel.group("x") if self._panel else None
        x_header = "X"
        if xg is not None and xg.label:
            x_header = xg.label.strip() + (f" ({xg.unit})" if xg.unit else "")
        elif schema is not None and (schema.x_var or {}).get("name"):
            x_header = schema.x_var["name"]
        y_header, err_header = self._local_metric_headers()
        self._set_table_columns(list(zip(
            ["series", "x_value", "y_value", "error"],
            ["系列", x_header, y_header, err_header])))
        self._fill_point_rows(focus=True)

    def _fmt_x_display(self, point: DataPoint) -> str:
        """【P1-6】X 列与定标同类型：month/category/单字母刻度型 X 组显示
        最近刻度的原文（J F M A M…字母/类别词——拟合序数只是内部值）；
        数值型轴仍显示定标数值。定标页 X 列是字母、取点页就不会是数字。"""
        if "manual_x_value" in point.extra:
            return _fmt_manual(point, "x_value")
        if point.x_value is None:
            return "（先到定标页补 X 刻度）"
        xg = self._panel.group("x") if self._panel else None
        if xg is not None and xg.ticks:
            kinds = {(t.kind or "") for t in xg.ticks}
            letters = any(len((t.text or "").strip()) == 1
                          and (t.text or "").strip().isalpha() for t in xg.ticks)
            if kinds & {"month", "category", "full-date"} or letters:
                best = min(xg.ticks, key=lambda t: abs(t.pixel - point.pixel_x))
                txt = (best.text or "").strip()
                if txt:
                    return txt
        return _fmt(point.x_value)


def _mark_manual_fields(point: DataPoint, *fields: str) -> None:
    point.extra["manual_fields"] = sorted(set(point.extra.get("manual_fields", [])) | set(fields))

def _x_sort_key(point: DataPoint):
    if point.x_value is not None and math.isfinite(point.x_value):
        return (0, point.x_value, point.pixel_x)
    return (1, point.pixel_x, point.pixel_y)


def _panel_unconfirmed(panel) -> bool:
    """【批次7】子图是否还有未确认的点（确认流转判定）。"""
    from app.workbench.models import ReviewState as _RS
    return any(p.review_state not in (_RS.CONFIRMED, _RS.MANUAL_CORRECTED)
               for s in panel.series for p in s.points)


def _fmt(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value)


def _fmt_manual(point: DataPoint, field: str) -> str:
    value = getattr(point, field)
    if f"manual_{field}" in point.extra and value is not None:
        return str(value)
    return _fmt(value)


def _set_outside_hint(item: QTableWidgetItem, point: DataPoint, axis: str) -> None:
    if axis in point.extra.get("manual_value_outside_plot", []):
        item.setToolTip("⚠ 人工输入值超出当前绘图区；数值已保留，图中 marker 仍在原位")
    else:
        item.setToolTip("")


def _fmt_x(point: DataPoint) -> str:
    """X 列（E5a）：有定标模型 → 定标值；未定标 → 引导语（而非空白）。"""
    if point.x_value is None:
        return "（先到定标页补 X 刻度）"
    return _fmt(point.x_value)


def _series_color(series: Series) -> str:
    palette = ["#e74c3c", "#2980b9", "#27ae60", "#8e44ad", "#f39c12", "#16a085"]
    return palette[hash(series.name) % len(palette)]
