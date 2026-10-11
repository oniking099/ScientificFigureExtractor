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
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QSplitter, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.gui.widgets.chart_image_view import ChartImageView, MovableMarker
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

    def __init__(self, engine: WorkbenchEngine, parent=None) -> None:
        super().__init__(parent)
        self._engine = engine
        self._target: Optional[ExtractionTarget] = None
        self._panel: Optional[Panel] = None
        self._add_mode = False
        self._loading_panel = False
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
        self.series_filter = QComboBox()
        self.btn_confirm = QPushButton("✓ 确认本 Panel 数据")
        top.addWidget(self.title)
        top.addWidget(self.panel_selector)
        top.addStretch(1)
        top.addWidget(self.series_filter)
        top.addWidget(self.btn_add)
        top.addWidget(self.btn_delete)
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
        self.table.itemSelectionChanged.connect(self._on_table_selection)
        self._highlight_rings = []
        self._guide_lines = []
        self.table.horizontalHeader().setStretchLastSection(True)
        right_layout.addWidget(self.table)
        self.stats_label = QLabel("-")
        right_layout.addWidget(self.stats_label)
        splitter.addWidget(self.image_view)
        splitter.addWidget(right)
        splitter.setSizes([880, 480])
        layout.addWidget(splitter, stretch=1)

        self.btn_add.toggled.connect(self._toggle_add_mode)
        self.image_view.clicked.connect(self._on_image_click)
        self.btn_delete.clicked.connect(self._delete_selected)
        self.btn_confirm.clicked.connect(self._confirm)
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
        self._apply_schema_headers(target)   # 【E5b】列头语义化（X→轴名/Y→指标+单位）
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
        """单图重绘：可拖动点圆 + （可选）Y 值标签。"""
        self.image_view.clear_overlays()
        if self._panel is None:
            return
        show_labels = self.chk_labels.isChecked()
        from PySide6.QtGui import QColor

        for series in self._panel.series:
            color = _series_color(series)
            for point in series.points:
                marker = MovableMarker(point.pixel_x, point.pixel_y, radius=6, color=color)
                marker.moved.connect(
                    lambda nx, ny, s=series, p=point: self._point_moved(s, p, nx, ny))
                self.image_view.scene().addItem(marker)
                if show_labels and point.y_value is not None:
                    text = self.image_view.scene().addText(f"{point.y_value:.2f}")
                    text.setPos(point.pixel_x + 9, point.pixel_y - 14)
                    text.setDefaultTextColor(QColor(color))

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
        self.table.setRowCount(0)
        if self._panel is None:
            return
        selected_series = self.series_filter.currentText()
        index = 0
        low_conf = 0
        for series in self._panel.series:
            if selected_series not in ("全部系列", series.name):
                continue
            for point in series.points:
                row = self.table.rowCount()
                self.table.insertRow(row)
                values = self._row_values(series, point)
                for col, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setData(Qt.ItemDataRole.UserRole, (series.series_id, point.point_id))
                    if point.review_state == ReviewState.FORCED_REVIEW:
                        item.setBackground(Qt.GlobalColor.color1)
                    x_col = 1 + int(getattr(self, "_factor_count", 0))
                    if col == x_col and point.x_value is None:
                        # X 未定标（E5a）：显示引导语而非空白——值空说明
                        # X 轴还没建起刻度模型，不是"数值恰好为空"
                        from PySide6.QtGui import QColor, QFont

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

    def _on_table_selection(self) -> None:
        """表选中（单点/拖选多行）→ 图上高亮环 + 十字深红虚线 + 视图居中第一个（Excel 逻辑）。"""
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        for ring in self._highlight_rings:
            try:
                self.image_view.scene().removeItem(ring)
            except Exception:
                pass
        self._highlight_rings = []
        for line in getattr(self, "_guide_lines", []):
            try:
                self.image_view.scene().removeItem(line)
            except Exception:
                pass
        self._guide_lines = []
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
                            self._guide_lines.append(ln)
                        if first:
                            self.image_view.centerOn(point.pixel_x, point.pixel_y)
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
        """拖动点：更新像素 → 轴换算自动重算（第二十八节）。"""
        point.pixel_x, point.pixel_y = new_x, new_y
        point.source = "manual"
        point.review_state = ReviewState.MANUAL_CORRECTED
        point.correction_reason = point.correction_reason or "marker 人工拖动"
        self._engine.recalc.recompute_panel(self._panel)
        self._reload_table()
        self._redraw()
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

    def _confirm(self) -> None:
        if self._panel is None:
            return
        for series in self._panel.series:
            series.review_state = ReviewState.CONFIRMED
            for point in series.points:
                if point.review_state in (ReviewState.PENDING, ReviewState.FORCED_REVIEW):
                    point.review_state = ReviewState.CONFIRMED
        self._reload_table()
        self.confirmed.emit()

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
