"""数据点核验页（P7，第二十七至三十节）：三联视图 + 双向联动 + 点编辑。

左：原图；中：标注图（点/系列色）；右：数据表。
点表选中 ↔ 图上高亮定位；图上点击（添加模式）→ 经 Axis 换算入表；
拖动点 → 像素更新 → 自动重算数值；双击 → Point Editor。
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPen
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QSplitter, QAbstractItemView,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.gui.widgets.chart_image_view import (ChartImageView, MovableMarker,
                                              SOURCE_LEGEND_HTML,
                                              point_mod_style)
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import AxisGroup, DataPoint, ExtractionTarget, Panel, ReviewState, Series

REVIEW_LABELS = {
    ReviewState.AUTO_PASSED: "自动通过",
    ReviewState.PENDING: "待确认",
    ReviewState.FORCED_REVIEW: "强制审核",
    ReviewState.CONFIRMED: "已确认",
    ReviewState.MANUAL_CORRECTED: "人工修正",
}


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
        self.x_value = QDoubleSpinBox(); self.x_value.setDecimals(4); self.x_value.setRange(-10**9, 10**9)
        self.y_value = QDoubleSpinBox(); self.y_value.setDecimals(4); self.y_value.setRange(-10**9, 10**9)
        self.x_value.setValue(point.x_value or 0); self.y_value.setValue(point.y_value or 0)
        self.error = QDoubleSpinBox(); self.error.setDecimals(4); self.error.setRange(-10**9, 10**9)
        self.error.setValue(point.error if point.error is not None else 0)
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

    def apply_to(self, point: DataPoint, series: Series, engine: WorkbenchEngine, panel: Panel) -> None:
        changed = []
        if abs((point.y_value or 0) - self.y_value.value()) > 1e-9:
            point.original_y_value = point.original_y_value if point.original_y_value is not None else point.y_value
            point.y_value = self.y_value.value()
            point.review_state = ReviewState.MANUAL_CORRECTED
            point.correction_reason = "Point Editor 人工修正"
            changed.append("y_value")
        if self.series_name.text().strip() and self.series_name.text() != series.name:
            series.name = self.series_name.text().strip()
            changed.append("series")
        if changed:
            # 【P0-3】值→像素反向吸附（X/Y 同理）：用户改值后先把像素吸到该值
            # 隐含的位置（用本系列自己挂的轴组，多 Y 轴不串组），再统一重算
            # ——否则 recompute 用旧像素把刚输入的值覆盖回去（用户实测"改值
            # 跳变"）。吸附像素越出 panel 范围则不吸附（防点飞出图外丢失）。
            _snap_pixel_to_values(point, series, panel)
            engine.recalc.recompute_panel(panel)


def _snap_pixel_to_values(point: DataPoint, series: Series, panel: Panel) -> None:
    """【P0-3】值→像素反向吸附：用本系列自己挂的轴组（多 Y 轴不串组），
    像素越出 panel 范围则不吸附（防点飞出图外）。"""
    from app.workbench.recalc import axis_model_of

    px1, py1, px2, py2 = panel.bbox_analysis
    x_group = panel.group("x")
    y_group = next(
        (g for g in panel.axis_groups if g.group_id == series.axis_group_id),
        panel.group("y", "left") or panel.group("y"),
    )
    if x_group is not None and x_group.ticks and point.x_value is not None:
        model = axis_model_of(x_group)
        implied = model.value_to_pixel(point.x_value)
        if implied == implied and px1 - 10 <= implied <= px2 + 10 \
                and abs(implied - point.pixel_x) > 0.5:
            point.pixel_x = implied
    if y_group is not None and y_group.ticks and point.y_value is not None:
        model = axis_model_of(y_group)
        implied = model.value_to_pixel(point.y_value)
        if implied == implied and py1 - 10 <= implied <= py2 + 10 \
                and abs(implied - point.pixel_y) > 0.5:
            point.pixel_y = implied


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
        self._loading_panel = False
        self._loading_table = False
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
        self.btn_add = QPushButton("图上添加点（点击 marker 中心）")
        self.btn_add.setCheckable(True)
        self.btn_delete = QPushButton("删除所选点")
        self.btn_vlm = QPushButton("VLM 补点")
        self.btn_vlm.setToolTip(
            "【V4】确定性取点全灭时，VLM 提候选+墨点吸附落地（强制审核，"
            "蓝色标记）；需要 LLM 设置已启用")
        self.series_filter = QComboBox()
        self.btn_confirm = QPushButton("✓ 确认本子图，下一个")
        self.btn_confirm.setToolTip(
            "确认当前子图的数据点（锁定后自动流程不碰，人工仍可改）\n"
            "全部子图确认后自动进入汇总大表")
        self.btn_mode_toggle = QPushButton("📋 查看汇总表")
        self.btn_mode_toggle.setToolTip(
            "聚焦核对 ↔ 汇总大表 两种视图切换（数据同源，随时来回）")
        self.source_legend = QLabel(SOURCE_LEGEND_HTML)
        self.source_legend.setStyleSheet("font-size: 11px;")
        top.addWidget(self.title)
        top.addWidget(self.panel_selector)
        top.addStretch(1)
        top.addWidget(self.source_legend)
        top.addWidget(self.series_filter)
        top.addWidget(self.btn_mode_toggle)
        top.addWidget(self.btn_add)
        top.addWidget(self.btn_delete)
        top.addWidget(self.btn_vlm)
        top.addWidget(self.btn_confirm)
        layout.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.image_view = ChartImageView()          # 单图：原图 + 可拖动点 + 可选标注
        self.chk_labels = QPushButton("显示数值标签")
        self.chk_labels.setCheckable(True)
        self.chk_labels.setChecked(True)
        self.chk_labels.toggled.connect(lambda _c: self._redraw())
        right = QWidget()
        right_layout = QVBoxLayout(right)
        self.table = QTableWidget(0, 7)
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
        self.image_view.clicked.connect(self._on_image_click)
        self.btn_delete.clicked.connect(self._delete_selected)
        self.btn_vlm.clicked.connect(self._on_vlm_propose_clicked)
        self.btn_confirm.clicked.connect(self._confirm)
        self.btn_mode_toggle.clicked.connect(self._toggle_mode)
        self.table.cellClicked.connect(self._locate_from_table)
        self.series_filter.currentTextChanged.connect(lambda _: self._reload_table())

    # ------------------------------------------------------------------ 装载

    def load_panel(self, target: ExtractionTarget, panel: Panel) -> None:
        self._target = target
        self._panel = panel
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
        self.title.setText(f"数据点核验 — Panel {panel.label}")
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
        names = sorted({s.name for s in panel.series}) or ["（无系列）"]
        self.series_filter.blockSignals(True)
        self.series_filter.clear()
        self.series_filter.addItem("全部系列")
        self.series_filter.addItems(names)
        self.series_filter.blockSignals(False)
        self._redraw()
        self._reload_table()
        self._highlight_rings = []
        self._guide_lines = []

    def _redraw(self) -> None:
        """单图重绘：可拖动点圆（【V4】按修改来源着色）+（可选）Y 值标签 +
        点选联动（点击圈→表格行 Excel 式选中）。"""
        self.image_view.clear_overlays()
        if self._panel is None:
            return
        show_labels = self.chk_labels.isChecked()
        from PySide6.QtGui import QColor

        for series in self._panel.series:
            base_color = _series_color(series)
            for point in series.points:
                mod_color, _label = point_mod_style(point)
                color = mod_color or base_color
                marker = MovableMarker(point.pixel_x, point.pixel_y, radius=6, color=color)
                marker.moved.connect(
                    lambda nx, ny, s=series, p=point: self._point_moved(s, p, nx, ny))
                marker.clicked_marker.connect(
                    lambda s=series, p=point: self._select_point_row(s, p))
                # 【用户实测⑤】拖动全程十字线实时跟随（ItemPositionChange 实时发）
                marker.position_changing.connect(
                    lambda x, y, s=series, p=point:
                        self._live_guide_follow(s, p, x, y))
                self.image_view.scene().addItem(marker)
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
        height, width = self.image_view.image_size()
        crosshair = QPen(QColor("#8B0000"), 2, Qt.PenStyle.DashLine)
        vline = self.image_view.scene().addLine(
            QLineF(point.pixel_x, 0, point.pixel_x, height), crosshair)
        hline = self.image_view.scene().addLine(
            QLineF(0, point.pixel_y, width, point.pixel_y), crosshair)
        for ln in (vline, hline):
            ln.setZValue(30)
            ln.setAcceptedMouseButtons(Qt.MouseButton.NoButton)   # 线不挡圈
            self._guide_lines.append(ln)
        ring = MovableMarker(point.pixel_x, point.pixel_y, radius=13,
                             color="#f1c40f")
        from PySide6.QtWidgets import QGraphicsItem as _QGI
        ring.setFlag(_QGI.GraphicsItemFlag.ItemIsMovable, False)
        ring.setAcceptedMouseButtons(Qt.MouseButton.NoButton)   # 不拦鼠标
        ring.setPen(QPen(QColor("#f1c40f"), 3))
        self.image_view.scene().addItem(ring)
        self._highlight_rings = [ring]
        self._guide_pairs[point.point_id] = (vline, hline)
        self._guide_rings[point.point_id] = ring

    def _move_guide_lines(self, x: float, y: float) -> None:
        pair = getattr(self, "_guide_pairs", {}).get(self._guide_point_id)
        ring = getattr(self, "_guide_rings", {}).get(self._guide_point_id)
        if pair:
            height, width = self.image_view.image_size()
            vline, hline = pair
            vline.setLine(x, 0, x, height)
            hline.setLine(0, y, width, y)
        if ring is not None:
            r = ring._radius
            ring.setPos(x - r, y - r)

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
                value_col = 2 + nf                      # Y 数值列
                self.table.setCurrentCell(row, value_col)
                self.table.scrollTo(
                    self.table.model().index(row, value_col),
                    QAbstractItemView.ScrollHint.EnsureVisible)
                return

    # ---------------------------------------------------------------- 【V4】表格单元格编辑

    def _on_table_item_edit(self, item: QTableWidgetItem) -> None:
        """X/Y/误差 数值列编辑：改值 → 反向吸附像素 → 重算 → 图表联动刷新。"""
        if getattr(self, "_loading_table", True) or self._panel is None:
            return
        payload = item.data(Qt.ItemDataRole.UserRole)
        if not payload:
            return
        nf = 0 if self._focus_mode else int(getattr(self, "_factor_count", 0))
        col = item.column()
        x_col, y_col, err_col = 1 + nf, 2 + nf, 3 + nf
        if col not in (x_col, y_col, err_col):
            return
        series_id, point_id = payload
        series = next((s for s in self._panel.series
                       if s.series_id == series_id), None)
        if series is None:
            return
        point = next((p for p in series.points if p.point_id == point_id), None)
        if point is None:
            return
        text = item.text().strip().replace(",", ".")
        try:
            value = float(text)
        except ValueError:
            self._loading_table = True
            item.setText(self._fmt_x_display(point) if col == x_col else
                         (_fmt(point.y_value) if col == y_col else _fmt(point.error)))
            self._loading_table = False
            return
        if col == y_col and point.original_y_value is None:
            point.original_y_value = point.y_value
        if col == x_col:
            point.x_value = value
        elif col == y_col:
            point.y_value = value
        else:
            point.error = value
        point.review_state = ReviewState.MANUAL_CORRECTED
        point.correction_reason = point.correction_reason or "表格编辑"
        _snap_pixel_to_values(point, series, self._panel)   # 值→像素反向吸附
        self._engine.recalc.recompute_panel(self._panel)
        self._redraw()
        self._update_point_row(series, point)   # 定点刷新：表格不重建不跳动
        self.data_changed.emit()

    def _update_point_row(self, series: Series, point: DataPoint) -> None:
        """【用户实测⑥】只刷新该点所在行的数值/状态单元格——不重建表格、
        不清选中、不动滚动位置（全量重建=表格"移动"的根因）。"""
        if self._panel is None:
            return
        if self._focus_mode:
            # 聚焦窄表：固定 4 列（系列0/X1/Y2/误差3），直接重写该行
            vals = [series.name, self._fmt_x_display(point),
                    _fmt(point.y_value), _fmt(point.error)]
            for row in range(self.table.rowCount()):
                item = self.table.item(row, 0)
                payload = item.data(Qt.ItemDataRole.UserRole) if item else None
                if not payload or payload[1] != point.point_id:
                    continue
                self.table.blockSignals(True)
                for col in (1, 2, 3):
                    it = self.table.item(row, col)
                    if it is not None:
                        it.setText(vals[col])
                self.table.blockSignals(False)
                return
            return
        nf = int(getattr(self, "_factor_count", 0))
        vals = self._row_values(series, point)
        mod_color, mod_label = point_mod_style(point)
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            payload = item.data(Qt.ItemDataRole.UserRole) if item else None
            if not payload or payload[1] != point.point_id:
                continue
            self.table.blockSignals(True)
            for col in (1 + nf, 2 + nf, 3 + nf, 6 + nf):
                it = self.table.item(row, col)
                if it is None or col >= len(vals):
                    continue
                text = str(vals[col])
                if col == 6 + nf and mod_color and mod_label:
                    text = f"{vals[col]}｜{mod_label}"
                    it.setForeground(QColor(mod_color))
                it.setText(text)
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
        if x_name:
            headers[1 + self._factor_count] = f"{x_name}{f' ({x_unit})' if x_unit else ''}"
        # 该 panel 挂轴对应指标（Y1/Y2 各自的 metric）
        if schema is not None and self._panel is not None:
            left_metric = next((m for m in schema.metrics
                                if m.get("axis") in ("", "Y(left)", "left", None)), None)
            right_metric = next((m for m in schema.metrics
                                 if m.get("axis") in ("Y(right)", "right")), None)
            series_ids_right = {s.series_id for s in self._panel.series
                                if any(g.side == "right" and g.group_id == s.axis_group_id
                                       for g in self._panel.axis_groups)}
            metric = right_metric if (self._panel.series
                                      and self._panel.series[0].series_id in series_ids_right
                                      and right_metric) else (left_metric or right_metric)
            if metric and metric.get("name"):
                unit = metric.get("unit", "")
                headers[2 + self._factor_count] = f"{metric['name']}{f' ({unit})' if unit else ''}"
                headers[3 + self._factor_count] = f"{metric['name']}-sd"
        self.table.setColumnCount(len(headers))   # 动态列数（因子列变化）
        self.table.setHorizontalHeaderLabels(headers)

    # ------------------------------------------------------------------ 数据表

    def _reload_table(self) -> None:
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

    def _on_vlm_propose_clicked(self) -> None:
        """【Phase 2】手动 VLM 补点：panel 0 点时可用，发信号由主窗后台执行。"""
        if self._panel is not None and self._target is not None:
            self.vlm_propose_requested.emit(self._target, self._panel)

    def _update_vlm_button(self) -> None:
        has_points = bool(self._panel and any(s.points for s in self._panel.series))
        self.btn_vlm.setEnabled(not has_points)

    def _populate_table(self) -> None:
        self.table.setRowCount(0)
        if self._panel is None:
            return
        selected_series = self.series_filter.currentText()
        nf = int(getattr(self, "_factor_count", 0))
        editable_cols = {1 + nf, 2 + nf, 3 + nf}     # X / Y / 误差 可编辑
        status_col = 6 + nf
        index = 0
        low_conf = 0
        for series in self._panel.series:
            if selected_series not in ("全部系列", series.name):
                continue
            for point in series.points:
                row = self.table.rowCount()
                self.table.insertRow(row)
                values = self._row_values(series, point)
                mod_color, mod_label = point_mod_style(point)
                for col, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setData(Qt.ItemDataRole.UserRole, (series.series_id, point.point_id))
                    if col not in editable_cols:
                        # 数值三列外的单元格只读（系列/类型/置信度/状态）
                        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    if point.review_state == ReviewState.FORCED_REVIEW:
                        item.setBackground(Qt.GlobalColor.color1)
                    if mod_color and col == status_col and mod_label:
                        item.setText(f"{value}｜{mod_label}")
                        item.setForeground(QColor(mod_color))
                    if mod_label == "建议删除":
                        # 建议删除整行淡红底（未执行删除，导出仍含）
                        item.setBackground(QColor(252, 228, 228))
                    x_col = 1 + nf
                    if col == x_col and point.x_value is None:
                        # X 未定标（E5a）：显示引导语而非空白——值空说明
                        # X 轴还没建起刻度模型，不是"数值恰好为空"
                        from PySide6.QtGui import QFont

                        item.setForeground(QColor("#b06a00"))
                        font = QFont()
                        font.setItalic(True)
                        item.setFont(font)
                    self.table.setItem(row, col, item)
                if point.review_state == ReviewState.FORCED_REVIEW:
                    low_conf += 1
                index += 1
        self.stats_label.setText(
            f"共 {index} 点 | 强制审核 {low_conf} | "
            f"系列 {len(self._panel.series)} 个")
        self._update_vlm_button()

    def _on_table_selection(self) -> None:
        """表选中（单点/拖选多行）→ 图上高亮环 + 十字深红虚线 + 视图居中第一个（Excel 逻辑）。"""
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        for ring in self._highlight_rings:
            try:
                if ring.scene() is not None:
                    self.image_view.scene().removeItem(ring)
            except Exception:
                pass
        self._highlight_rings = []
        for line in getattr(self, "_guide_lines", []):
            try:
                if line.scene() is not None:
                    self.image_view.scene().removeItem(line)
            except Exception:
                pass
        self._guide_lines = []
        self._guide_pairs = {}
        self._guide_rings = {}
        if not rows or self._panel is None:
            return
        height, width = self.image_view.image_size()
        from PySide6.QtCore import QLineF

        crosshair = QPen(QColor("#8B0000"), 2, Qt.PenStyle.DashLine)  # 深红虚线
        first = True
        for row in rows:
            item = self.table.item(row, 0)
            payload = item.data(Qt.ItemDataRole.UserRole) if item else None
            if not payload:
                continue
            _series_id, point_id = payload
            for series in self._panel.series:
                for point in series.points:
                    if point.point_id == point_id:
                        ring = MovableMarker(point.pixel_x, point.pixel_y, radius=13, color="#f1c40f")
                        from PySide6.QtWidgets import QGraphicsItem as _QGI
                        ring.setFlag(_QGI.GraphicsItemFlag.ItemIsMovable, False)
                        # 高亮环不得拦截鼠标——压在数据点上会抢走按下
                        ring.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
                        ring.setPen(QPen(QColor("#f1c40f"), 3))
                        self.image_view.scene().addItem(ring)
                        self._highlight_rings.append(ring)
                        # 十字深红虚线（与定标页同规格）：竖线过点、横线过点
                        vline = self.image_view.scene().addLine(
                            QLineF(point.pixel_x, 0, point.pixel_x, height), crosshair)
                        hline = self.image_view.scene().addLine(
                            QLineF(0, point.pixel_y, width, point.pixel_y), crosshair)
                        for ln in (vline, hline):
                            ln.setZValue(30)
                            ln.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
                            self._guide_lines.append(ln)
                        self._guide_pairs[point.point_id] = (vline, hline)
                        self._guide_rings[point.point_id] = ring
                        if first:
                            # ensureVisible 而非 centerOn：选中变化不该让视图跳
                            # （centerOn 只在用户明确点表格行时用 _locate_from_table）
                            self.image_view.ensureVisible(
                                point.pixel_x, point.pixel_y, 60, 60)
                            first = False
                        break

    def _locate_from_table(self, row: int, _col: int) -> None:
        item = self.table.item(row, 0)
        payload = item.data(Qt.ItemDataRole.UserRole)
        if not payload:
            return
        series_id, point_id = payload
        for series in self._panel.series:
            for point in series.points:
                if point.point_id == point_id:
                    self.image_view.centerOn(point.pixel_x, point.pixel_y)
                    self._highlight_point(point)
                    return

    def _highlight_point(self, point: DataPoint) -> None:
        ring = MovableMarker(point.pixel_x, point.pixel_y, radius=12, color="#f1c40f")
        from PySide6.QtWidgets import QGraphicsItem as _QGI
        ring.setFlag(_QGI.GraphicsItemFlag.ItemIsMovable, False)
        ring.setPen(QPen(QColor("#f1c40f"), 3))
        self.image_view.scene().addItem(ring)

    # ------------------------------------------------------------------ 点编辑

    def _toggle_add_mode(self, checked: bool) -> None:
        self._add_mode = checked
        self.btn_add.setText("点击图中 marker 中心…" if checked else "图上添加点（点击 marker 中心）")

    def _on_image_click(self, x: float, y: float) -> None:
        if not self._add_mode or self._panel is None:
            # 双击点 → 编辑器
            return
        from app.workbench.models import DataPoint as _DP

        series = self._panel.series[0] if self._panel.series else None
        if series is None:
            series = Series(name="Manual")
            self._panel.series.append(series)
        point = _DP(pixel_x=x, pixel_y=y, confidence=1.0, source="manual",
                    review_state=ReviewState.MANUAL_CORRECTED,
                    correction_reason="图上人工添加")
        series.points.append(point)
        self._engine.recalc.recompute_point(
            point, self._panel.group("x"),
            next((g for g in self._panel.axis_groups if g.group_id == series.axis_group_id),
                 self._panel.group("y")))
        point.original_y_value = point.y_value
        self.btn_add.setChecked(False)
        self._redraw()
        self._reload_table()
        self.data_changed.emit()

    def _point_moved(self, series: Series, point: DataPoint, new_x: float, new_y: float) -> None:
        """拖动点：更新像素 → 轴换算自动重算（第二十八节）+ 行选中联动（§5.3）。"""
        point.pixel_x, point.pixel_y = new_x, new_y
        point.source = "manual"
        point.review_state = ReviewState.MANUAL_CORRECTED
        point.correction_reason = point.correction_reason or "marker 人工拖动"
        self._engine.recalc.recompute_panel(self._panel)
        self._update_point_row(series, point)   # 定点刷新：不重建不跳动
        self._select_point_row(series, point)   # 拖点 → 表格行 Excel 式选中
        self._guide_point_id = point.point_id   # 十字线钉住该点（_redraw 补画）
        self._redraw()                          # 末尾按选中重画十字线（新位置）
        self.data_changed.emit()

    def _delete_selected(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for row in rows:
            item = self.table.item(row, 0)
            payload = item.data(Qt.ItemDataRole.UserRole)
            if not payload:
                continue
            series_id, point_id = payload
            for series in self._panel.series:
                series.points = [p for p in series.points if p.point_id != point_id]
        self._redraw()
        self._reload_table()
        self.data_changed.emit()

    def edit_point_dialog(self) -> None:
        """供主窗口调用的入口：编辑当前选中点。"""
        rows = {i.row() for i in self.table.selectedIndexes()}
        for row in rows:
            payload = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
            for series in self._panel.series:
                for point in series.points:
                    if point.point_id == payload[1]:
                        dialog = PointEditorDialog(point, series, self)
                        if dialog.exec():
                            dialog.apply_to(point, series, self._engine, self._panel)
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
            if f.get("value_source") == "panel_title" and self._panel is not None:
                values.append(getattr(self._panel, "title", ""))
            else:
                values.append(series.name if not series.name.startswith(
                    ("Series", "Unknown", "bar", "scatter")) else "")
        values += [
            self._fmt_x_display(point), _fmt(point.y_value), _fmt(point.error),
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
            self.series_filter.setVisible(False)     # 聚焦=当前子图全系列
        else:
            self.btn_mode_toggle.setText("🔍 逐子图核对")
            self.btn_confirm.setVisible(False)       # 汇总=最终态，无逐图确认

    def _populate_focus_table(self) -> None:
        """聚焦窄表：系列 | X | Y | 误差(-sd)——当前子图全系列全点。

        列号固定（不与因子列混）：0系列只读、1/2/3 X/Y/误差可编辑。
        编辑走同一 _on_table_item_edit（按列号映射固定值）。"""
        self._focus_cols = {"series": 0, "x": 1, "y": 2, "error": 3}
        self.table.setColumnCount(4)
        # 列头语义化（复用 schema/轴标题——读什么是什么）
        x_header, y_header, err_header = "X", "Y", "误差"
        schema = getattr(self._target, "figure_schema", None) if self._target else None
        xg = self._panel.group("x") if self._panel else None
        if xg is not None and xg.label:
            x_header = xg.label.strip()
            if xg.unit:
                x_header += f" ({xg.unit})"
        elif schema is not None and (schema.x_var or {}).get("name"):
            x_header = schema.x_var["name"]
        if schema is not None and self._panel is not None:
            metric = next((m for m in schema.metrics
                           if m.get("axis") in ("", "Y(left)", "left", None)), None)
            if metric and metric.get("name"):
                y_header = metric["name"]
                if metric.get("unit"):
                    y_header += f" ({metric['unit']})"
                err_header = f"{metric['name']}-sd"
        self.table.setHorizontalHeaderLabels(
            ["系列", x_header, y_header, err_header])

        self.table.setRowCount(0)
        if self._panel is None:
            return
        index = 0
        low_conf = 0
        for series in self._panel.series:
            for point in series.points:
                row = self.table.rowCount()
                self.table.insertRow(row)
                from PySide6.QtGui import QColor as _QC
                mod_color, mod_label = point_mod_style(point)
                vals = [
                    series.name,
                    self._fmt_x_display(point),
                    _fmt(point.y_value),
                    _fmt(point.error),
                ]
                for col, value in enumerate(vals):
                    item = QTableWidgetItem(value)
                    item.setData(Qt.ItemDataRole.UserRole,
                                 (series.series_id, point.point_id))
                    if col == 0:
                        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    if mod_color and col == 0 and mod_label:
                        item.setText(f"{value}")
                        item.setForeground(_QC(mod_color))
                    if point.review_state == ReviewState.FORCED_REVIEW:
                        item.setBackground(Qt.GlobalColor.color1)
                        if col == 0:
                            low_conf += 1
                    self.table.setItem(row, col, item)
                index += 1
        self.stats_label.setText(
            f"子图 {self._panel.label or '?'}：{index} 点"
            f"{'｜强制审核 ' + str(low_conf) if low_conf else ''}"
            f"{'｜✅ 已确认' if not _panel_unconfirmed(self._panel) else ''}")
        self._update_vlm_button()

    def _fmt_x_display(self, point: DataPoint) -> str:
        """【P1-6】X 列与定标同类型：month/category/单字母刻度型 X 组显示
        最近刻度的原文（J F M A M…字母/类别词——拟合序数只是内部值）；
        数值型轴仍显示定标数值。定标页 X 列是字母、取点页就不会是数字。"""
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


def _fmt_x(point: DataPoint) -> str:
    """X 列（E5a）：有定标模型 → 定标值；未定标 → 引导语（而非空白）。"""
    if point.x_value is None:
        return "（先到定标页补 X 刻度）"
    return _fmt(point.x_value)


def _series_color(series: Series) -> str:
    palette = ["#e74c3c", "#2980b9", "#27ae60", "#8e44ad", "#f39c12", "#16a085"]
    return palette[hash(series.name) % len(palette)]
