"""数据点核验页（P7，第二十七至三十节）：三联视图 + 双向联动 + 点编辑。

左：原图；中：标注图（点/系列色）；右：数据表。
点表选中 ↔ 图上高亮定位；图上点击（添加模式）→ 经 Axis 换算入表；
拖动点 → 像素更新 → 自动重算数值；双击 → Point Editor。
"""

from __future__ import annotations

from app.gui.command_log import selection_edit

import math
from typing import Optional

from app.workbench.history import project_for, tracked_action, transaction

from PySide6.QtCore import Qt, Signal, QSignalBlocker, QItemSelectionModel, QRectF, QTimer
from PySide6.QtGui import QColor, QKeySequence, QPainterPath, QPen, QShortcut
from app.gui.widgets.panel_selector import PanelSelector
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QSplitter, QAbstractItemView, QInputDialog,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget, QMenu, QMessageBox, QScrollArea,
)

from app.gui.widgets.chart_image_view import (ChartImageView, MovableMarker,
                                              SOURCE_LEGEND_HTML,
                                              point_mod_style)
from app.workbench.engine import WorkbenchEngine
from app.workbench.decimal_display import formatted_point_decimal, is_decimal_cell, mark_decimal_cell, point_decimal_text
from app.workbench.axis_type import AXIS_TYPES, change_axis_type
from app.workbench.point_cells import NUMERIC_FIELDS, forget_input, input_spelling, is_empty_observation, parse_number
from app.workbench.vertical_error import error_location, projected_location, value_direction
from app.workbench.models import AxisGroup, DataPoint, ExtractionTarget, Panel, ReviewState, Series
from app.workbench.recalc import (axis_model_of, calibrated_y_axes, locate_manual_value,
                                  point_calibration_error, recompute_y_error, series_y_group,
                                  set_off_plot, validate_axis_group)
from app.gui.widgets.editable_table import EditableTable, PointSelectionDelegate
from app.gui.widgets.sort_mark_header import SortMarkHeader
from app.gui.dialogs.multi_sort_dialog import MultiSortDialog
from app.workbench.manual_stages import is_manual, set_manual_points
from app.vlm.bar_proposals import (_bar_box, is_bar_panel, near_bar_top, pending_bar_positions,
                                   point_kind, saved_bar_proposals, update_bar_notice)
from app.workbench.collection import has_points, next_click_order, round_x_values
from app.workbench.point_rows import initial_sort, insert_row, remove_slots, sort_rows, sort_rows_by, table_rows
from app.workbench.point_table import (axis_point_headers, description_field, header_y_axes, is_locked_sort_column,
                                       same_y_scale)
from app.workbench.visible_cells import (format_measurement as _fmt, manual_cell_text as _fmt_manual,
                                         point_row_values, point_x_text)
from app.workbench.category_axis import (bind_manual_category, bound_tick, category_ordinal, category_tick_at_pixel,
                                         displayed_x, is_category_axis, x_scalar, year_label, year_ticks)
from app.utils.dates import parse_time

REVIEW_LABELS = {
    ReviewState.AUTO_PASSED: "自动通过",
    ReviewState.PENDING: "待确认",
    ReviewState.FORCED_REVIEW: "强制审核",
    ReviewState.CONFIRMED: "已确认",
    ReviewState.MANUAL_CORRECTED: "人工修正",
}


class _NumberEdit(QLineEdit):
    """Keep keyboard spelling; programmatic assignments use a round-trippable representation."""
    def setValue(self, value):
        self.setText("" if value is None else str(value))


class _ErrorEndpointMarker(MovableMarker):
    """A fixed-screen cap. Its outer tips remain clickable at zero amplitude."""

    def __init__(self, x, y):
        super().__init__(x, y)
        self.setFlag(self.GraphicsItemFlag.ItemIsMovable, False)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.setZValue(19)  # The data point at z=20 keeps its grab area.
        self.setPen(QPen(QColor("#007c83"), 2))
        self.setToolTip("实测误差端点")

    def boundingRect(self):
        return QRectF(-11, -3, 22, 6)

    def shape(self):
        path = QPainterPath()
        path.addRect(self.boundingRect())
        return path

    def paint(self, painter, option, widget=None):
        painter.setPen(self.pen())
        painter.drawLine(-10, 0, 10, 0)

    def mousePressEvent(self, event):
        self._press_screen = event.screenPos()
        event.accept()

    def mouseMoveEvent(self, event):
        event.accept()

    def mouseReleaseEvent(self, event):
        start, self._press_screen = self._press_screen, None
        event.accept()
        if start is not None and (event.screenPos() - start).manhattanLength() < 4:
            self.clicked_marker.emit()


def _dialog_cell_text(panel, field, point, spelling):
    """A year axis prints its label in the X box, exactly as the table does."""
    label = year_label(panel.group("x"), x_scalar(point)) if field == "x_value" and panel else None
    if spelling is None and label is not None:
        return label
    return getattr(point, field) if spelling is None else spelling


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
        self.x_value, self.y_value, self.error = (_NumberEdit() for _ in NUMERIC_FIELDS)
        panel = getattr(parent, "_panel", None)
        for field in NUMERIC_FIELDS:
            spelling = input_spelling(point, field)
            getattr(self, field).setValue(_dialog_cell_text(panel, field, point, spelling))
        self._changed_fields = set()
        self._category_axis = panel.group("x") if panel and is_category_axis(panel.group("x")) else None
        self._category_edit = None
        if self._category_axis:
            label = displayed_x(self._category_axis, point)
            self._category_edit = QLineEdit("" if label is None else str(label))
            self._category_edit.textChanged.connect(lambda _: self._changed_fields.add("x_value"))
        for field in NUMERIC_FIELDS:
            getattr(self, field).textChanged.connect(lambda _, f=field: self._changed_fields.add(f))
        self.error_type = QLineEdit(point.extra.get("error_type", "Unknown"))
        form.addRow("像素 X（只读，图上拖动修改）", self.pixel_x)
        form.addRow("像素 Y（只读）", self.pixel_y)
        form.addRow("类别 X" if self._category_edit else "X 值", self._category_edit or self.x_value)
        form.addRow("Y 值", self.y_value)
        form.addRow("误差", self.error)
        form.addRow("误差类型", self.error_type)
        self.conf = QLabel(f"置信度 {point.confidence:.0%} | 状态 {REVIEW_LABELS.get(point.review_state, point.review_state)}")
        form.addRow("", self.conf)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def reload_after_project_undo(self, window):
        panel = window._current_panel()
        if (window.stack.isHidden() or window.stack.currentWidget() is not self.parentWidget()
                or panel is None or not any(s is self.series for s in panel.series)
                or not any(p is self.point for p in self.series.points)):
            return False
        point = self.point
        self.pixel_x.setValue(point.pixel_x)
        self.pixel_y.setValue(point.pixel_y)
        for field in NUMERIC_FIELDS:
            spelling = input_spelling(point, field)
            getattr(self, field).setValue(_dialog_cell_text(panel, field, point, spelling))
        if self._category_edit is not None:
            label = displayed_x(panel.group("x"), point)
            self._category_edit.setText("" if label is None else str(label))
        self.error_type.setText(point.extra.get('error_type', 'Unknown'))
        self.conf.setText(f"置信度 {point.confidence:.0%} | 状态 {REVIEW_LABELS.get(point.review_state, point.review_state)}")
        self._changed_fields.clear()
        return True

    @tracked_action("point.dialog.edit", "human")
    def apply_to(self, point: DataPoint, series: Series, engine: WorkbenchEngine,
                 panel: Panel, image_size=None, *, target=None) -> None:
        from app.workbench.point_rows import freeze_rows, row_owners
        if not self._changed_fields and self.error_type.text() == point.extra.get("error_type", "Unknown"):
            return
        freeze_rows(panel, keep_pending=True)
        edits = []
        for field in NUMERIC_FIELDS:
            editor = self._category_edit if field == 'x_value' and self._category_edit else getattr(self, field)
            if field not in self._changed_fields:
                continue
            text = editor.text()
            try:
                value = _parse_point_cell(panel, field, text)
                invalid = False
            except ValueError:
                value, invalid = None, True
            edits.append((field, text, value, invalid))
        key = series.series_id, point.point_id
        values = {field: value for field, _, value, _ in edits}
        direction, replace = _input_error_directions(panel, row_owners(panel), {key: values}).get(key, (None, False))
        for field, text, value, invalid in edits:
            _store_numeric_cell(panel, series, point, field, text, value, invalid, image_size,
                                direction, replace and field == 'error')
        if self.error_type.text() != point.extra.get("error_type", "Unknown"):
            point.extra["error_type"] = self.error_type.text()
            point.extra["manual_error_type"] = True
            _mark_manual_fields(point, 'error_type')
        point.review_state = ReviewState.MANUAL_CORRECTED
        point.correction_reason = "Point Editor 人工修正"
        _sync_input_row(panel, series, point, self._changed_fields, target=target)


def _input_error_directions(panel, owners, row_values):
    """Use a unique direction of an actual matching observation, not the destination row's past."""
    if not any('error' in fields for fields in row_values.values()):
        return {}
    def group_key(series, point, fields):
        values = {**point.extra.get("table_values", {}), **fields}
        name = values.get('series', series.name)
        named = name and ('series' in values or sum(s.name == name for s in panel.series) == 1)
        group = ('label', name) if named else ('series', series.series_id)
        factors = tuple(sorted((field, text) for field, text in values.items()
                               if field.startswith(('custom:', 'factor:'))))
        return series.axis_group_id, group, factors

    observed, local = {}, {}
    for key, (series, point) in owners.items():
        if point.extra.get("table_draft"):
            continue
        axis = series_y_group(panel, series)
        direction = value_direction(point, axis_model_of(axis) if axis else None)
        if point.y_value is not None:
            group = group_key(series, point, {})
            observed.setdefault((group, point.y_value, point.error), []).append(direction)
            if direction in (-1, 1):
                local[key] = direction
    selected = {}
    for key, fields in row_values.items():
        if 'error' not in fields:
            continue
        series, point = owners[key]
        y = fields.get('y_value', point.y_value)
        group = group_key(series, point, fields)
        # A row's existing vertical measurement is independent of X and
        # descriptive fields, even when an entire rectangle is pasted.
        relocated = y != point.y_value
        matches = observed.get((group, y, fields['error']), [])
        direction = local.get(key) if not relocated else (matches[0] if len(matches) == 1 else None)
        selected[key] = direction, relocated
    return selected


def _parse_point_cell(panel, field, text):
    if description_field(field):
        return text
    if not text.strip():
        return None
    if field == "x_value":
        axis = panel.group("x")
        if is_category_axis(axis):
            return text
        labels = {t.value for t in axis.ticks if t.text == text and t.value is not None
                  and t.kind in ("month", "category", "full-date", "year")} if axis else set()
        if len(labels) == 1:
            return labels.pop()
        if year_ticks(axis):
            # A year axis stores timestamps; a typed year must not become a number of seconds.
            parsed = parse_time(text)
            if parsed is None:
                try:
                    number = parse_number(text)
                except ValueError:
                    number = None
                if number is not None and float(number).is_integer():
                    parsed = parse_time(str(int(number)))
            if parsed and parsed.kind == "year":
                return parsed.sortable
    value = parse_number(text)
    if field == "error" and value < 0:
        raise ValueError("误差不能为负数")
    return value


def _store_numeric_cell(panel, series, point, field, text, value, invalid, image_size,
                        direction=None, replace_endpoint=False):
    if not replace_endpoint and input_spelling(point, field) == text and invalid == (field in point.extra.get("invalid_cells", {})):
        return False
    from app.workbench.recalc import remember_measurement_review
    remember_measurement_review(point)
    forget_input(point, field)
    if replace_endpoint or invalid or value is None or getattr(point, field) != value:
        if field == 'error':
            _set_manual_error(point, value, direction)
        else:
            if field == 'x_value':
                point.extra.setdefault('original_x_value', point.x_value)
                point.extra.pop('category_binding', None)
                point.extra.pop('x_before_rounding', None)
            elif point.original_y_value is None:
                point.original_y_value = point.y_value
            if isinstance(value, str):
                bind_manual_category(point, panel.group("x"), value)
                if point.extra.get("table_new_blank") and not point.extra.get("category_measured_at"):
                    point.extra["category_needs_pixel"] = True
            else:
                if field == 'x_value':
                    point.extra.pop('category_needs_pixel', None)
                    point.extra.pop('category_measured_at', None)
                setattr(point, field, value)
                point.extra['manual_' + field] = value
                _snap_pixel_to_values(point, series, panel, (field,), image_size)
                if value is None and field == 'y_value' and 'manual_error_value' not in point.extra:
                    point.error = None
        _mark_manual_fields(point, field)
    point.extra.setdefault("input_text", {})[field] = text
    if invalid:
        point.extra.setdefault("invalid_cells", {})[field] = text
    point.review_state = ReviewState.MANUAL_CORRECTED
    point.correction_reason = point.correction_reason or "表格编辑"
    return True


def _empty_edited_row(target, panel, series, point):
    if not is_empty_observation(point):
        return False
    from app.workbench.figure_schema import point_table_factors
    from app.workbench.point_table import has_retained_point_cells
    factors = point_table_factors(getattr(target, 'figure_schema', None), panel)
    return not has_retained_point_cells(panel, series, point, factors)


def _sync_input_row(panel, series, point, fields, *, target=None):
    from app.workbench.point_rows import sync_edited_row
    was_draft = bool(point.extra.get('table_draft'))
    missing = any(field in fields and getattr(point, field) is None for field in ('x_value', 'y_value'))
    if ('category_binding' in point.extra and (not was_draft or point.extra.get('category_measured_at'))
            and 'x_value' not in point.extra.get('invalid_cells', {})):
        # An explicitly typed, as-yet unpositioned category does not erase a
        # measured object's independent physical X. A new blank has no such X.
        missing = 'y_value' in fields and point.y_value is None
    known_x = point.x_value is not None or (
        point.extra.get('category_binding') and point.extra.get('category_measured_at'))
    ready = (was_draft and known_x and point.y_value is not None
             and not point.extra.get('category_needs_pixel')
             and not point.extra.get('manual_value_outside_plot'))
    empty = _empty_edited_row(target, panel, series, point)
    sync_edited_row(panel, series, point, empty=empty, draft=missing, ready=ready)
    return was_draft or empty or missing


def _set_manual_error(point: DataPoint, value: Optional[float], direction=None) -> None:
    """显式误差输入替代旧自动端点，避免旧端点在重算时覆盖新值。"""
    if value is not None and (value < 0 or not math.isfinite(value)):
        raise ValueError("误差必须是非负有限数")
    point.extra.setdefault("original_error", {
        "error": point.error, "upper": point.error_upper, "lower": point.error_lower,
        "pixel_upper": point.error_pixel_upper, "pixel_lower": point.error_pixel_lower,
    })
    from app.workbench.vertical_error import clear_active
    clear_active(point)
    forget_input(point, "error")
    point.extra.pop("error_projection_direction", None)
    if value is not None and direction in (-1, 1):
        point.extra["error_projection_direction"] = direction
    point.error = value
    point.extra["manual_error_value"] = value
    point.extra.pop("manual_error_endpoint", None)
    _mark_manual_fields(point, "error")


def _has_off_plot_value(point: DataPoint) -> bool:
    return (bool(point.extra.get("table_draft")) or is_empty_observation(point)
            or any(k in point.extra.get("invalid_cells", {}) for k in ("x_value", "y_value"))
            or any(point.extra.get(f"manual_{axis.lower()}_value") is not None
                   for axis in point.extra.get("manual_value_outside_plot", [])))


def _snap_pixel_to_values(point: DataPoint, series: Series, panel: Panel, fields, image_size) -> None:
    """只移动人工编辑的维度。保留图外数值，但不能在旧像素上画圈或量误差。"""
    bounds = panel.plot_bbox_analysis or panel.bbox_analysis
    if bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
        bounds = (0, 0, *image_size) if image_size else None
    for axis in ("x", "y"):
        field = f"{axis}_value"
        if field not in fields:
            continue
        group = panel.group("x") if axis == "x" else series_y_group(panel, series)
        model = axis_model_of(group) if group and validate_axis_group(group)[0] else None
        before = getattr(point, "pixel_" + axis)
        if not point.extra.get("table_new_blank"):
            point.extra.setdefault("original_pixel_" + axis, before)
        locate_manual_value(point, axis, model, bounds)
        if axis == "y":
            recompute_y_error(point, model)


class PointsPage(QWidget):
    """阶段⑥⑦：取点核验 + 人工修正。"""

    data_changed = Signal()
    x_model_changed = Signal(object, object)
    confirmed = Signal(object, object)  # target and panel that were confirmed
    panel_switch_requested = Signal(int)   # 【方案 3】取点页 panel 下拉切换
    panel_delete_requested = Signal(object, object)
    vlm_propose_requested = Signal(object, object)   # 【Phase 2】VLM 补点（target, panel）
    reextract_requested = Signal(object, object)
    legend_units_requested = Signal(object)
    legend_units_review_requested = Signal(object)

    def __init__(self, engine: WorkbenchEngine, parent=None) -> None:
        super().__init__(parent)
        self._engine = engine
        self._target: Optional[ExtractionTarget] = None
        self._panel: Optional[Panel] = None
        self._add_mode = False
        self._manual_append = False
        self._fill_after = None
        self._coordinate_target = None
        self._error_mode = False
        self._error_target = None
        self._feedback_selection = False
        self._loading_table = False
        self._entry_rows = set()
        self._entry_fields = set()
        self._highlight_rings, self._guide_lines = [], []
        self._guide_pairs, self._guide_rings = {}, {}
        # 【批次7】聚焦核对（默认）↔ 汇总大表 双视图
        self._focus_mode = True
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setSpacing(6)
        toolbar = QWidget()
        top = QHBoxLayout(toolbar)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(4)
        self.title = QLabel("数据点核验")
        self.title.setStyleSheet("font-weight: bold;")
        self.title.setToolTip(SOURCE_LEGEND_HTML)
        self.panel_selector = PanelSelector(top)
        self.panel_selector.setMinimumWidth(180)
        self.panel_selector.setMaximumWidth(245)
        self.panel_selector.selected.connect(self.panel_switch_requested)
        self.btn_add = QPushButton("补数据点")
        self.btn_add.setToolTip("未选格时从上往下补空的 X/Y；选中一个坐标格时先改该格，再向下补同列空格。没有空格才新增。")
        self.btn_add_error = QPushButton("补误差点")
        self.btn_add_error.setCheckable(True)
        self.btn_add_error.setToolTip("未选格时从上往下补已有点的空误差；选中误差格时先改该格，再向下跳过已有误差（包括 0）。")
        self.btn_add.setCheckable(True)
        self.btn_delete = QPushButton("删除所选点")
        self.btn_delete.setCheckable(True)
        self.btn_delete.setToolTip("在图上单击删除一个点，或拖框删除框内的点。再次点按钮或按 Esc 结束。")
        self.btn_vlm = QPushButton("智能补点")
        self.btn_vlm.setToolTip("柱图按原图柱体补充缺点；只有模型定位的柱顶可逐个核对。")
        self.input_y_axis = QComboBox()
        self.input_y_axis.setToolTip("双 Y 轴时，选择新增点使用的定标。修改已有格沿用原轴。")
        self.input_y_axis.hide()
        self.btn_confirm = QPushButton("确认当前子图")
        self.btn_confirm.setToolTip(
            "确认当前子图的数据点（锁定后自动流程不碰，人工仍可改）\n"
            "全部子图确认后显示当前子图的完整列；保存会汇总所有图表")
        self.btn_mode_toggle = QPushButton("当前子图明细")
        self.btn_mode_toggle.setToolTip(
            "切换当前子图的核对列和完整列；可用子图下拉框回看其他组")
        self.source_legend = QLabel(SOURCE_LEGEND_HTML, self)
        self.source_legend.setStyleSheet("font-size: 11px;")
        self.source_legend.hide()
        self.chk_manual = QCheckBox("人工取点")
        self.chk_manual.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.chk_manual.setToolTip("开始连续取点。当前子图有数据时，确认后清空点、误差及草稿行；可撤回这次清空。")
        self.chk_manual.toggled.connect(self._set_manual_points)
        top.addWidget(self.chk_manual)
        top.addWidget(self.input_y_axis)
        self.btn_delete_panel = QPushButton("删除当前子图…")
        self.btn_delete_panel.clicked.connect(
            lambda: self.panel_delete_requested.emit(self._target, self._panel))
        self.btn_reextract = QPushButton("按当前定标重新取点")
        self.btn_reextract.clicked.connect(
            lambda: self.reextract_requested.emit(self._target, self._panel))
        # 图上数值默认隐藏；按钮文字=下一步动作（显示中→'隐藏数值'）
        self.chk_labels = QPushButton("显示数值")
        self.chk_labels.setCheckable(True)
        self.chk_labels.setChecked(False)
        self.chk_labels.toggled.connect(self._toggle_point_labels)
        for widget in (self.btn_add, self.btn_add_error, self.btn_confirm, self.btn_delete,
                       self.btn_mode_toggle, self.btn_vlm, self.btn_delete_panel,
                       self.btn_reextract, self.chk_labels):
            widget.setMinimumHeight(32)
            top.addWidget(widget)
        top.addStretch(1)

        # 窄窗口或双 Y 轴时保持按钮同排，仅在需要横向滚动时为滚动条留高度。
        tools = QScrollArea()
        tools.setFrameShape(QScrollArea.Shape.NoFrame)
        tools.setWidgetResizable(True)
        tools.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        tools.setWidget(toolbar)
        scrollbar = tools.horizontalScrollBar()

        def fit_toolbar_height():
            extra = scrollbar.sizeHint().height() if scrollbar.maximum() else 0
            tools.setFixedHeight(toolbar.sizeHint().height() + extra)

        scrollbar.rangeChanged.connect(fit_toolbar_height)
        fit_toolbar_height()
        layout.addWidget(tools)
        self.edit_hint = QLabel("")
        self.edit_hint.setWordWrap(True)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.image_view = ChartImageView()          # 单图：原图 + 可拖动点 + 可选标注
        image_panel = QWidget()
        image_layout = QVBoxLayout(image_panel)
        image_layout.setContentsMargins(0, 0, 0, 0)
        image_layout.setSpacing(4)
        image_layout.addWidget(self.title)
        image_layout.addWidget(self.image_view, 1)
        self.bar_review_toggle = QPushButton()
        self.bar_review_toggle.setCheckable(True)
        self.bar_review_toggle.toggled.connect(self._show_bar_review)
        self.bar_review_toggle.hide()
        image_layout.addWidget(self.bar_review_toggle)
        self.bar_review = QWidget()
        review_layout = QHBoxLayout(self.bar_review)
        review_layout.setContentsMargins(0, 0, 0, 0)
        self.bar_candidates = QComboBox()
        self.bar_candidates.setToolTip("原图上的橙框标出当前待核对的柱顶候选")
        self.bar_candidates.currentIndexChanged.connect(self._redraw)
        self.bar_accept = QPushButton("确认此位置")
        self.bar_accept.clicked.connect(lambda: self._review_bar_location('confirmed'))
        self.bar_repick = QPushButton("在原图重选")
        self.bar_repick.setCheckable(True)
        self.bar_repick.toggled.connect(self._toggle_bar_repick)
        skip = QPushButton("忽略此候选")
        skip.clicked.connect(lambda: self._review_bar_location('ignored'))
        for widget in (self.bar_candidates, self.bar_accept, self.bar_repick, skip):
            review_layout.addWidget(widget)
        review_layout.addStretch(1)
        self.bar_review.hide()
        image_layout.addWidget(self.bar_review)
        image_layout.addWidget(self.edit_hint)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(4)
        self.table = EditableTable(0, 7, fill_writer=self._fill_point_cells)
        self.table.paste_requested.connect(self._paste_point_cells)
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
        self.table.itemSelectionChanged.connect(self._new_table_selection)
        self.table.itemSelectionChanged.connect(self._on_table_selection)
        self.table.itemChanged.connect(self._on_table_item_edit)
        self._highlight_rings = []
        self._guide_lines = []
        self._guide_pairs = {}      # point_id → (竖线, 横线)——拖动实时移动用
        self._guide_rings = {}      # point_id → 高亮环
        self._guide_point_id = None
        self.table.setHorizontalHeader(SortMarkHeader(Qt.Orientation.Horizontal, self.table))
        self.table.set_structure_delete_handler(self._delete_table_selection)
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
        self._sort_window = None
        # In-place cell edits rebuild one row only; the header marks follow the recorded levels.
        self.data_changed.connect(self._show_sort_marks)
        right_layout.addWidget(self.table)
        self.stats_label = QLabel("-")
        right_layout.addWidget(self.stats_label)
        splitter.addWidget(image_panel)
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
        self.btn_add_error.toggled.connect(self._toggle_error_mode)
        self.table.currentCellChanged.connect(lambda *_: self._on_table_selection())
        self.table.setToolTip("双击单元格直接修改这一行；右键可精确编辑点与误差类型。")
        self.image_view.clicked.connect(self._on_image_click)
        self.btn_delete.toggled.connect(self._toggle_delete_mode)
        self.image_view.delete_clicked.connect(self._delete_at)
        self.image_view.delete_region_selected.connect(self._delete_in_region)
        self._delete_escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._delete_escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._delete_escape.activated.connect(self.cancel_delete_mode)
        self._delete_escape.setEnabled(False)
        self.btn_vlm.clicked.connect(self._on_vlm_propose_clicked)
        self.btn_confirm.clicked.connect(self._confirm)
        self.btn_mode_toggle.clicked.connect(self._toggle_mode)
        self.table.cellClicked.connect(self._locate_from_table)

    # ------------------------------------------------------------------ 装载

    from app.gui.operation_status import overlay_operation_lock as _overlay_operation_lock

    @_overlay_operation_lock
    def load_panel(self, target: ExtractionTarget, panel: Panel) -> None:
        self.cancel_delete_mode()
        self.bar_repick.setChecked(False)
        self.btn_add.setChecked(False)
        self.btn_add_error.setChecked(False)
        if panel is not self._panel:
            self.finish_blank_edits()
            self._close_sort_dialog()
        self._target = target
        self._panel = panel
        with QSignalBlocker(self.chk_manual):
            self.chk_manual.setChecked(is_manual(target, panel, 'points'))
        self.panel_selector.load(target, panel, _panel_unconfirmed)
        image = self._engine.get_analysis_image(target)
        self.image_view.set_image(image, key=f"points/{target.target_id}/{panel.panel_id}")
        self._proposal_box = None
        if image is not None:
            from app.vlm.propose import PanelCrop
            crop = PanelCrop(panel, image.shape)
            self._proposal_box = [crop.x1, crop.y1, crop.x2, crop.y2]
        self._load_bar_candidates(reset=True)
        self.title.setText(f"取点 · 子图 {panel.label}")
        self.calibration_pending = is_manual(target, panel, 'calibration') and bool(point_calibration_error(panel))
        if self.calibration_pending:
            self.title.setText(f"取点 · 子图 {panel.label}（只读，完成当前子图定标后可编辑）")
        if not self._focus_mode:
            self._apply_schema_headers(target)   # 汇总模式才做全列头
        self.input_y_axis.clear()
        ys = self._input_y_axes()
        if len(ys) > 1:
            self.input_y_axis.addItem("新增点使用的 Y 轴…", None)
            for group in ys:
                side = "右" if group.side == "right" else "左"
                self.input_y_axis.addItem(f"{side} Y · {group.label or '未命名'}", group.group_id)
        self.input_y_axis.setVisible(len(ys) > 1)
        self._redraw()
        self._reload_table()

    def _set_manual_points(self, enabled):
        target, panel = self._target, self._panel
        if panel is None or target is None or enabled == is_manual(target, panel, 'points'):
            return
        if enabled and (has_points(panel) or panel.point_table.get('draft_rows')):
            answer = QMessageBox.question(
                self, "开始人工取点",
                f"清空当前子图 {panel.label} 的全部数据点、误差和草稿行，并开始连续取点？"
                "\n定标、系列、表头和自定义列将保留。可用 Ctrl+Z 撤回清空。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if self._target is not target or self._panel is not panel:
                return
            if answer != QMessageBox.StandardButton.Yes:
                from app.gui.command_log import logger
                logger.info('points.manual.takeover cancelled target=%s panel=%s',target.target_id,panel.panel_id)
                with QSignalBlocker(self.chk_manual):
                    self.chk_manual.setChecked(False)
                return
        self._apply_manual_points(enabled)

    @tracked_action("points.manual.takeover", "human")
    def _apply_manual_points(self, enabled):
        self.cancel_delete_mode()
        self.btn_add.setChecked(False)
        self.btn_add_error.setChecked(False)
        set_manual_points(self._target, self._panel, enabled)
        self.panel_selector.load(self._target, self._panel, _panel_unconfirmed)
        self._redraw()
        self._reload_table()
        self.btn_add.setChecked(enabled)
        self._manual_append = enabled
        if enabled:
            self.edit_hint.setText("人工从零取点：每点一次在表末增加一个完整数据点。")
        self.data_changed.emit()

    def _toggle_point_labels(self, checked: bool) -> None:
        self.chk_labels.setText("隐藏数值" if checked else "显示数值")
        self._redraw()

    def _redraw(self) -> None:
        """单图重绘：可拖动点圆（【V4】按修改来源着色）+（可选）Y 值标签 +
        点选联动（点击圈→表格行 Excel 式选中）。"""
        self.image_view.clear_overlays()
        # Keep QObject/graphics-item wrappers alive throughout mouse gestures.
        self._point_markers = []
        self._error_markers = {}
        self._highlight_rings, self._guide_lines = [], []
        self._guide_pairs, self._guide_rings = {}, {}
        self._guide_point_id = None
        if self._panel is None:
            return
        candidate = self.bar_candidates.currentData()
        if candidate and self.bar_review_toggle.isChecked():
            _, x, y = candidate
            size = max(2, .012 * min(self.image_view.sceneRect().width(), self.image_view.sceneRect().height()))
            ring = self.image_view.add_rect(x-size, y-size, x+size, y+size, color="#e67e22", dashed=True)
            ring.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        show_labels = self.chk_labels.isChecked()
        from PySide6.QtGui import QColor

        if len(self._target.panels) > 1 and not self._panel.collection.get('needs_region'):
            box = self._panel.isolation_bbox or self._panel.bbox_analysis
            self.image_view.add_rect(*box, color="#1565c0", dashed=True)

        for series in self._panel.series:
            base_color = _series_color(series)
            for point in series.points:
                if _has_off_plot_value(point):
                    continue
                mod_color, _label = point_mod_style(point)
                color = mod_color or base_color
                marker = MovableMarker(point.pixel_x, point.pixel_y, radius=3, color=color)
                marker.setData(0, (series.series_id, point.point_id))
                marker.moved.connect(
                    lambda nx, ny, s=series, p=point: self._point_moved(s, p, nx, ny, defer_redraw=True))
                marker.clicked_marker.connect(
                    lambda s=series, p=point: self._select_point_row(s, p))
                # 【用户实测⑤】拖动全程十字线实时跟随（ItemPositionChange 实时发）
                marker.position_changing.connect(
                    lambda x, y, s=series, p=point:
                        self._live_guide_follow(s, p, x, y))
                self.image_view.scene().addItem(marker)
                self._point_markers.append(marker)
                self._refresh_error_marker(series, point)
                if show_labels and point.y_value is not None:
                    text = self.image_view.scene().addText(f"{point.y_value:.2f}")
                    text.setPos(point.pixel_x + 9, point.pixel_y - 14)
                    text.setDefaultTextColor(QColor(color))
                    # 不拦鼠标：同 475 行高亮环先例，z=0 本就在圈(z=20)之下
                    text.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        # 重画清掉了十字线/高亮环——选中还在就按新数据补回（不跳表格）
        if self.table.selectedIndexes():
            self._on_table_selection()

    def _refresh_error_marker(self, series, point):
        key = (series.series_id, point.point_id)
        locations = self._error_locations(series, point) if error_location(point) is not None else []
        if not locations:
            marker = self._error_markers.pop(key, None)
            if marker is not None:
                self.image_view.scene().removeItem(marker)
            return
        x, y = locations[0]
        marker = self._error_markers.get(key)
        if marker is None:
            marker = _ErrorEndpointMarker(x, y)
            marker.setData(0, key)
            marker.setData(1, "error")
            marker.clicked_marker.connect(lambda: self._select_cell(series, point, "error"))
            self.image_view.scene().addItem(marker)
            self._error_markers[key] = marker
        marker.setPos(x, y)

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
                    if self._guide_point_id != point.point_id:
                        return
                    self._draw_guides_for(point)
                    self._move_guide_lines(self._live_x, self._live_y)

                QTimer.singleShot(0, self, _draw_after_delivery)
            return
        self._move_guide_lines(x, y)

    def _draw_guides_for(self, point: DataPoint) -> None:
        """为单点画十字线+高亮环（不居中、不动表格）——拖动实时跟随用。"""
        self._clear_selection_anchors()
        if self._panel is not None:
            self._draw_selection_anchor(point, point.pixel_x, point.pixel_y, False)

    def _move_guide_lines(self, x: float, y: float) -> None:
        pair = getattr(self, "_guide_pairs", {}).get(self._guide_point_id)
        ring = getattr(self, "_guide_rings", {}).get(self._guide_point_id)
        if pair:
            vline, hline = pair
            vline.setLine(self.image_view.guide_segment("x", x))
            hline.setLine(self.image_view.guide_segment("y", y))
        if ring is not None:
            ring.setPos(x, y)

    def _select_point_row(self, series: Series, point: DataPoint) -> bool:
        """【V4 联动契约】图上点选/拖动 → 表格行选中并滚到**数值列可见**。

        【用户三测①】此前 scrollToItem(第 0 列"系列")把表格横滚重置回最左，
        拖完点看不到数值。改为选中并滚动到 Y 数值列（拖完点要看的正是它），
        EnsureVisible 只在必要时滚动。"""
        from PySide6.QtWidgets import QAbstractItemView

        header = self.table.horizontalHeader()
        visible = [header.logicalIndex(i) for i in range(header.count())
                   if not header.isSectionHidden(header.logicalIndex(i))]
        if not visible:
            return False
        value_col = next((c for c in visible if self._field_at(c) == "y_value"), visible[0])
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            payload = item.data(Qt.ItemDataRole.UserRole) if item else None
            if payload == (series.series_id, point.point_id):
                self.table.setCurrentCell(row, value_col, QItemSelectionModel.SelectionFlag.ClearAndSelect)
                self._feedback_selection = True
                self._on_table_selection(data_point=True)
                self.table.scrollTo(
                    self.table.model().index(row, value_col),
                    QAbstractItemView.ScrollHint.EnsureVisible)
                return True
        return False

    def locate_problem_point(self, series: Series, point: DataPoint) -> str:
        self.btn_add.setChecked(False)
        self.btn_add_error.setChecked(False)
        with QSignalBlocker(self.table):
            self.table.clearSelection()
            selected = self._select_point_row(series, point)
        self._on_table_selection(data_point=True)
        self.table.viewport().update()
        if _has_off_plot_value(point):
            return ("已定位该点的表格行。" if selected else "当前没有可显示的点单元格。") + "该点的人工值超出绘图区。"
        if not selected:
            self._draw_selection_anchor(point, point.pixel_x, point.pixel_y, False)
        self.image_view.centerOn(point.pixel_x, point.pixel_y)
        return "已定位问题点及其表格行。" if selected else "已在图上标出问题点，当前没有可显示的点单元格。"

    # ---------------------------------------------------------------- 【V4】表格单元格编辑

    def _on_table_item_edit(self, item: QTableWidgetItem) -> None:
        # Populating a cell also emits itemChanged. Only user edits need a history snapshot.
        if self._loading_table or self._panel is None:
            return
        with transaction(project_for(self), "point.edit", "human",
                         {"target_id": self._target.target_id, "panel_id": self._panel.panel_id}):
            self._edit_point_cells([(item.row(), item.column(), item.text())], single=True)

    def _point_cell_value(self, field, text):
        return _parse_point_cell(self._panel, field, text)

    def _write_description(self, point, field, text):
        _mark_manual_fields(point, field)
        if field == "series":
            self._panel.point_table.setdefault("headers", {}).setdefault("series", "系列")
        if field.startswith("factor:"):
            edited = self._panel.point_table.setdefault("edited_factors", [])
            if field not in edited:
                edited.append(field)
        point.extra.setdefault("table_values", {})[field] = text
        point.review_state = ReviewState.MANUAL_CORRECTED
        point.correction_reason = point.correction_reason or "表格自定义列编辑"

    @tracked_action("point.cells.paste", "human")
    def _paste_point_cells(self, cells):
        if self._panel is not None:
            self._edit_point_cells(cells, single=False)

    @tracked_action("point.cells.fill", "human")
    def _fill_point_cells(self, cells):
        if self._panel is not None:
            self._edit_point_cells(cells, single=False)

    def _edit_point_cells(self, cells, *, single):
        from app.workbench.point_rows import freeze_rows, row_owners
        owners = row_owners(self._panel)
        changes = []
        row_values = {}
        for row, col, text in cells:
            item = self.table.item(row,col)
            key = item.data(Qt.UserRole) if item is not None else None
            field = self._field_at(col)
            if not key or (field not in ("x_value","y_value","error") and not description_field(field)):
                continue
            series, point = owners[tuple(key)]
            invalid = False
            try:
                value = self._point_cell_value(field, text)
            except ValueError:
                value, invalid = None, True
                self._page_status(f"第 {row+1} 行“{self.table.horizontalHeaderItem(col).text()}”保留原文，数值待修正。")
            changes.append((series, point, field, text, value, invalid))
            row_values.setdefault(tuple(key), {})[field] = value
        if not changes:
            return
        freeze_rows(self._panel, keep_pending=single)
        directions = _input_error_directions(self._panel, owners, row_values)
        draft_changed = False
        modified = False
        # Snapshot the entire block before any coordinate or endpoint changes.
        # Write supplied errors last, after both coordinates have been located.
        for series, point, field, text, value, invalid in sorted(changes, key=lambda change: change[2] == "error"):
            if description_field(field):
                if point.extra.get("table_values", {}).get(field) == text:
                    continue
                self._write_description(point, field, text)
            else:
                direction, replace = directions.get((series.series_id, point.point_id), (None, False))
                if not _store_numeric_cell(self._panel, series, point, field, text, value, invalid,
                                           self.image_view.image_size(), direction, replace and field == 'error'):
                    continue
            modified = True
        if not modified:
            return
        for key, fields in row_values.items():
            series, point = owners[key]
            draft_changed |= _sync_input_row(self._panel, series, point, fields, target=self._target)
        if any(not text.strip() for _, _, _, text, _, _ in changes):
            self._compact_blanks()
            self._redraw()
            self._reload_table()
            self.data_changed.emit()
            return
        if any(point.extra.get("manual_value_outside_plot") for _,point,*_ in changes):
            self._page_status(_OFF_IMAGE_HINT)
        if single and description_field(field) and not draft_changed:
            self._update_point_row(series, point)
            self.data_changed.emit()
            return
        self._redraw()
        if single and not draft_changed:
            series, point, field, text, value, invalid = changes[0]
            if field == "x_value" and value is not None:
                # 【用户实测·表格不跳行】X 编辑后只就地刷新该行（不按新
                # pixel_x 重排——全量重建=该行跳到表尾的根因）；保留
                # _select_cell 维持补点覆盖目标语义（_feedback_selection）
                self._update_point_row(series, point)
                self._select_cell(series, point, field)
            else:
                self._update_point_row(series, point)
        else:
            self._reload_table(defer_selection=True)
            selected = {(p.point_id, f) for _,p,f,*_ in changes}
            first = True
            with QSignalBlocker(self.table):
                for row in range(self.table.rowCount()):
                    point_id = self.table.item(row,0).data(Qt.UserRole)[1]
                    for col, field in enumerate(self._table_fields):
                        if (point_id,field) in selected:
                            if first:
                                self.table.setCurrentCell(row,col)
                                first = False
                            self.table.item(row,col).setSelected(True)
            self._feedback_selection = True
            self._on_table_selection()
        self.data_changed.emit()

    def _copy_value(self, field, point, displayed):
        if is_decimal_cell(self._panel, point.point_id, field):
            return displayed
        if input_spelling(point, field) is not None:
            return displayed
        if field not in ("x_value", "y_value", "error") or field in point.extra.get("table_values", {}):
            return None
        value = getattr(point, field)
        if field == "x_value" and displayed != _fmt_manual(point, field):
            if "category_binding" in point.extra or value is not None:
                return displayed if displayed != "类别待核" else ""
        if value is None:
            return ""
        return value

    def _update_point_row(self, series: Series, point: DataPoint) -> None:
        """【用户实测⑥】只刷新该点所在行的数值/状态单元格——不重建表格、
        不清选中、不动滚动位置（全量重建=表格"移动"的根因）。"""
        if self._panel is None:
            return
        values = self._display_row_values(series, point)
        from app.workbench.printed_conditions import cell_evidence
        hints = cell_evidence(self._target,self._panel,series,point)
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
                    it.setData(EditableTable.COPY_VALUE, self._copy_value(field, point, value))
                    if field in ("x_value", "y_value"):
                        _set_outside_hint(it, point, "X" if field == "x_value" else "Y")
                    if field in hints:
                        it.setToolTip("\n".join(filter(None,(it.toolTip(),hints[field]))))
                    elif description_field(field) and not point.extra.get('invalid_cells',{}).get(field):
                        it.setToolTip('')
            finally:
                self.table.blockSignals(False)
            return

    def _apply_schema_headers(self, target: ExtractionTarget) -> None:
        """取点表和工作簿使用当前轴的名称与单位，最后叠加人工列名。"""
        schema = getattr(target, "figure_schema", None)
        # 【E3↑】treatment 列数按 schema.experiment_factors 动态（用户实测
        # "列被固定"错误）：panel 标题因子（subsp.）+图例系列因子——因子列
        # 在"系列"列后展开；无 schema 因子时保持单列"系列"
        from app.workbench.figure_schema import point_table_factors
        factors = point_table_factors(schema, self._panel)
        self._table_factors = factors
        self._factor_count = len(factors)
        from app.workbench.point_table import point_base_columns
        self._set_table_columns(point_base_columns(target, self._panel, focus=False))

    def _set_table_columns(self, base_columns):
        from app.workbench.point_table import point_display_columns
        self._base_table_fields = [key for key, _ in base_columns]
        columns = point_display_columns(base_columns, self._panel, self._target,
                                        keep_fields=getattr(self, '_entry_fields', ()))
        self._table_fields = [key for key, _ in columns]
        header = self.table.horizontalHeader()
        blocked = header.blockSignals(True)
        self.table.setColumnCount(len(columns))
        for logical in range(len(columns)):
            header.moveSection(header.visualIndex(logical), logical)
        self.table.setHorizontalHeaderLabels([name for _, name in columns])
        settings = self._panel.point_table if self._panel else {}
        manual = set(settings.get("manual_headers", ()))
        for field, name in settings.get("headers", {}).items():
            if field != "series" or name not in ("series", "系列", "treatment"):
                manual.add(field)
        if "y_value" in manual:
            manual.add("error")
        for column, (field, _) in enumerate(columns):
            item = self.table.horizontalHeaderItem(column)
            is_manual = field in manual or field.startswith("custom:")
            item.setData(Qt.ItemDataRole.BackgroundRole, QColor("#ffffff") if is_manual else None)
            item.setData(Qt.ItemDataRole.ForegroundRole, QColor("#202020") if is_manual else None)
            if field in ('y_value', 'error') and self._panel:
                axes = [g for g in self._panel.axis_groups if g.role == 'y']
                if len(axes) > 1:
                    from app.workbench.metric_units import series_metric
                    lines = []
                    for series in self._panel.series:
                        axis = series_y_group(self._panel, series)
                        if axis and series.points:
                            metric = series_metric(self._target, self._panel, series)
                            lines.append(f"{'右' if axis.side=='right' else '左'} Y · {metric['name']} ({metric['unit'] or '单位待确认'})")
                    legacy = settings.get('headers', {}).get('y_value')
                    if legacy and not settings.get('header_unit_axis'):
                        lines.append(f'原有公共表头：{legacy}。单位须按具体轴核对。')
                    item.setToolTip('\n'.join(dict.fromkeys(lines)))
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
        by_field = point_row_values(self._panel, series, point, () if self._focus_mode else self._table_factors)
        if not self._focus_mode and not point.extra.get("table_draft"):
            _, label = point_mod_style(point)
            state = REVIEW_LABELS.get(point.review_state, point.review_state)
            by_field.setdefault("state", f"{state}｜{label}" if label else state)
            by_field.setdefault("confidence", f"{point.confidence:.0%}")
            by_field.setdefault("error_type", point.extra.get("error_type", "Unknown"))
        values = [by_field.get(field, "") for field in self._table_fields]
        marked = self._panel.point_table.get('decimal_display_cells', {}).get(point.point_id, ())
        for col, field in enumerate(self._table_fields):
            if field in marked:
                header = self.table.horizontalHeaderItem(col)
                text = formatted_point_decimal(self._panel, point, field, values[col], header.text() if header else '')
                if text is not None:
                    values[col] = text
        return values

    @tracked_action('table.decimals', 'human')
    def _format_selected_decimals(self):
        if self._panel is None:
            return
        table = self.table
        points = {p.point_id: p for _, p in self._ordered_rows()}
        with QSignalBlocker(table):
            for index in table.selectedIndexes():
                row, col = index.row(), index.column()
                key = index.data(Qt.UserRole)
                if not key or table.isRowHidden(row) or table.isColumnHidden(col):
                    continue
                point = points.get(key[1])
                if point is None:
                    continue
                field = self._field_at(col)
                item = table.item(row, col)
                header = table.horizontalHeaderItem(col)
                text = point_decimal_text(self._panel, point, field, item.text(), header.text() if header else '')
                if text is not None:
                    mark_decimal_cell(self._panel, point.point_id, field)
                    item.setText(text)
                    item.setData(table.COPY_VALUE, text)

    def _valid_table_name(self, name):
        if not name.strip():
            self._page_status("列名不能为空")
            return False
        return True

    def _rename_table_header(self, column):
        panel = self._panel
        if panel is None or not 0 <= column < self.table.columnCount():
            return
        item = self.table.horizontalHeaderItem(column)
        field = self._field_at(column)
        initial = item.text()
        y_axis = None
        # 没有刻度也没有名称的 Y 轴不参与命名；刻度、名称、单位完全相同的 Y 轴视为同一根；
        # 只有一根轴绑定了数据点时归属唯一——这三种情况都不再询问所属轴。
        axes = header_y_axes(panel)
        twins = len(axes) > 1 and all(same_y_scale(axes[0], g) for g in axes[1:])
        used = [g for g in axes if any(s.axis_group_id == g.group_id and s.points for s in panel.series)]
        named = used or axes or [g for g in panel.axis_groups if g.role == 'y']
        if field == "y_value":
            if len(axes) > 1 and not twins and len(used) != 1:
                titles = [f"{'右' if g.side=='right' else '左'} Y · {g.label or '未命名'} · {g.group_id}"
                          for g in axes]
                selection, accepted = QInputDialog.getItem(
                    self, '参数表头所属轴', '仅修改所选轴绑定的系列', titles, 0, False)
                if not accepted or self._panel is not panel:
                    return
                y_axis = axes[titles.index(selection)]
                initial, _ = axis_point_headers(self._target, self._panel, y_axis)
            elif named:
                y_axis = named[0]
                if len(axes) > 1:
                    initial, _ = axis_point_headers(self._target, self._panel, y_axis)
        name, ok = QInputDialog.getText(self, "修改列名", "列名：", text=initial)
        if ok and field in ("y_value", "error"):
            # "Amol" / "A mol" 是 "A(mol.m-2.s-1)" 的简写；X 列与自定义列不补单位。
            from app.workbench.metric_units import complete_metric_heading
            name = complete_metric_heading(name)
        if not ok or self._panel is not panel or not self._valid_table_name(name):
            return
        if name == initial and not twins and (field == "y_value" or field in panel.point_table.get("manual_headers", ())):
            return
        self._apply_table_header_name(field, name, y_axis, field == "y_value" and len(axes) > 1)
        if field == 'y_value' and y_axis is not None and y_axis.model_type == 'category':
            from app.workbench.saved_quantitative_y import recover_unit_axis
            changed = sum(recover_unit_axis(self._engine, project_for(self), self._target, panel, axis)
                          for axis in (axes if twins else [y_axis]))
            if changed:
                self._reload_table()
                self.data_changed.emit()
                self._page_status('已按输入的单位和原图刻度重算 Y 值及误差，可撤回。')

    @tracked_action("point.table.header.rename", "human")
    def _apply_table_header_name(self, field, name, y_axis, axis_specific):
        settings = self._panel.point_table
        named = [y_axis] if y_axis is not None else []
        if axis_specific:
            # 刻度、名称、单位完全相同的 Y 轴是同一根轴，列名和单位记录同时写给它。
            named += [g for g in self._panel.axis_groups
                      if g.role == 'y' and g is not y_axis and same_y_scale(y_axis, g)]
        if field == 'y_value' and y_axis is not None:
            from app.workbench.metric_units import series_metric, split_metric_label, normalize_flux_heading
            from app.workbench.point_table import bare_metric_name, scoped_point_settings
            for group in named:
                if bare_metric_name(name):
                    previous = scoped_point_settings(self._panel, group.group_id).get('headers', {}).get('y_value', '')
                    if split_metric_label(previous)[1] or split_metric_label(normalize_flux_heading(previous))[1]:
                        unit = series_metric(self._target, self._panel, axis=group)['unit']
                        if unit:
                            settings.setdefault('header_source_units', {})[group.group_id] = unit
                else:
                    settings.get('header_source_units', {}).pop(group.group_id, None)
        settings["manual_headers"] = sorted(set(settings.get("manual_headers", ())) | {field})
        headers = settings.setdefault("headers", {})
        if axis_specific:
            for group in named:
                settings.setdefault("axis_y_headers", {})[group.group_id] = name
        else:
            headers[field] = name
            # 只剩一根可命名的轴时，旧的“按轴命名”记录不再盖过这个公共列名。
            stale = settings.get("axis_y_headers") if y_axis is not None else None
            if stale:
                stale.pop(y_axis.group_id, None)
                if not stale:
                    settings.pop("axis_y_headers", None)
        if field == "y_value" and not axis_specific:
            headers.pop("error", None)
            settings.pop("custom_error_for_metric", None)
            if y_axis is not None:
                settings["header_unit_axis"] = y_axis.group_id
        elif field == "error":
            settings["custom_error_for_metric"] = headers.get("y_value", self._local_metric_headers()[0])
        self._reload_table()
        self.data_changed.emit()
        if field == "y_value":
            from app.workbench.metric_units import unresolved_flux_heading
            if unresolved_flux_heading(name):
                self._page_status(f"Y 列单位待核对：{name}。已保留原文，导出暂不换算。")

    def _table_header_menu(self, position):
        column = self.table.horizontalHeader().logicalIndexAt(position)
        if self._panel is None or (column < 0 and self.table.columnCount()):
            return
        menu = QMenu(self.table)
        left = menu.addAction("在左侧添加列") if column >= 0 else None
        right = menu.addAction("在右侧添加列" if column >= 0 else "添加列")
        first_row = menu.addAction("插入行…") if not self.table.columnCount() else None
        remove = menu.addAction("删除列") if column >= 0 else None
        clear = menu.addAction("清空此列内容") if column >= 0 else None
        rounding = menu.addAction("规整 X（四舍五入到整数）") if self._field_at(column) == 'x_value' else None
        multi = menu.addAction("多列排序…") if self.table.columnCount() else None
        if multi is not None:
            self.table.add_decimal_action(menu, self._format_selected_decimals)
        widget = self.table.horizontalHeader() if column >= 0 else self.table
        action = menu.exec(widget.mapToGlobal(position))
        if action is None:
            return
        if action is multi:
            self._sort_dialog()
            return
        if action == first_row:
            self._insert_table_row(self.table.rowCount(), 'below')
            return
        if action == rounding:
            self._round_x_column()
            return
        if action == clear:
            self.table.selectColumn(column)
            self._clear_selected_contents()
            return
        if action in (left, right):
            self._insert_table_column(column, "left" if action == left else "right")
        elif action == remove:
            self._delete_table_column(column)

    @tracked_action('point.x.round', 'human')
    def _round_x_column(self):
        if self._panel is None:
            return
        try:
            count = round_x_values(self._panel)
        except ValueError as exc:
            self.edit_hint.setText(str(exc))
            return
        self._reload_table()
        self.edit_hint.setText(f'已规整当前组 {count} 个 X 值；原取点位置保留。')
        self.data_changed.emit()

    @tracked_action("point.table.column.delete", "human")
    def _delete_table_column(self, column):
        self._delete_point_columns([column])

    @selection_edit("point.table.selection.delete")
    def _delete_table_selection(self, kind, indices):
        if self._panel is None:
            return
        if kind == 'column':
            self._delete_point_columns(indices)
            return
        rows = self._ordered_rows()
        keys = {(rows[i][0].series_id, rows[i][1].point_id) for i in indices if 0 <= i < len(rows)}
        if keys:
            self._remove_point_keys(keys)

    def _delete_point_columns(self, columns):
        if self._panel is None:
            return
        from app.workbench.point_rows import delete_point_fields
        delete_point_fields(self._panel, {self._field_at(col) for col in columns if self._field_at(col)},
                            target=self._target, keep_ids=self._entry_rows)
        self._redraw()
        self._reload_table()
        self.data_changed.emit()

    @tracked_action("point.table.column.add", "human")
    def _insert_table_column(self, column, side):
        if self._panel is None or (self.table.columnCount() and not 0 <= column < self.table.columnCount()):
            return
        names = {self.table.horizontalHeaderItem(c).text() for c in range(self.table.columnCount())}
        suggestion = "系列"
        number = 0
        while suggestion in names:
            number += 1
            suggestion = f"系列{number}"
        name, ok = QInputDialog.getText(self, "添加列", "新列名：", text=suggestion)
        if not ok or not self._valid_table_name(name):
            return
        from uuid import uuid4
        field = "custom:" + uuid4().hex
        self._panel.point_table.setdefault("custom_columns", []).append({
            "id": field, "name": name, "anchor": self._field_at(column), "side": side})
        header = self.table.horizontalHeader()
        order = [self._field_at(header.logicalIndex(i)) for i in range(header.count())]
        at = header.visualIndex(column) if column >= 0 else len(order)
        order.insert(at + (side == "right" and at < len(order)), field)
        previous = self._panel.point_table.get("order", [])
        self._panel.point_table["order"] = order + [f for f in previous if f not in order]
        self._entry_fields.add(field)
        self._reload_table()
        self.data_changed.emit()

    def _local_metric_headers(self) -> tuple[str, str]:
        """当前子图绑定轴的原始单位；双轴并列，不借用整图第一个指标。"""
        if self._panel is None:
            return "Y", "误差"
        axes = header_y_axes(self._panel)
        headings = [axis_point_headers(self._target, self._panel, axis) for axis in axes or [None]]
        labels, errors = zip(*headings)
        return " / ".join(dict.fromkeys(labels)), " / ".join(dict.fromkeys(errors))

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
        # 切换明细会重建表格，不能在后台任务或待定标期间解除主窗的操作锁。
        if self.btn_vlm in getattr(self.window(), '_operation_disabled', {}):
            return
        has_points = bool(self._panel and any(s.points for s in self._panel.series))
        manual = self._panel is not None and self._target is not None and is_manual(self._target, self._panel, 'points')
        bar = is_bar_panel(self._target, self._panel)
        self.btn_vlm.setEnabled(self._panel is not None and (bar or not has_points) and not manual)

    def _load_bar_candidates(self, *, reset=False):
        box = getattr(self, '_proposal_box', None)
        warning = saved_bar_proposals(self._panel, box) if self._panel and box else None
        pending = pending_bar_positions(warning)
        with QSignalBlocker(self.bar_candidates):
            self.bar_candidates.clear()
            for candidate in pending:
                self.bar_candidates.addItem(f"待核柱顶 {candidate[0]}（剩 {len(pending)}）", candidate)
        self.bar_review_toggle.setVisible(bool(pending))
        self.bar_review_toggle.setText(f"核对模型柱顶建议（剩 {len(pending)} 个，未入表）")
        if reset or not pending:
            with QSignalBlocker(self.bar_review_toggle):
                self.bar_review_toggle.setChecked(bool(pending) and not has_points(self._panel))
        self.bar_review.setVisible(self.bar_review_toggle.isChecked())

    def _show_bar_review(self, opened):
        self.bar_review.setVisible(opened)
        if not opened:
            self.bar_repick.setChecked(False)
        self._redraw()

    def _toggle_bar_repick(self, checked):
        if checked:
            self.cancel_delete_mode()
            self.btn_add.setChecked(False)
            self.btn_add_error.setChecked(False)
            self.edit_hint.setText("核对橙框候选后，点击原图中真实柱顶的位置。")
        self.image_view.set_click_mode(checked or self._add_mode or self._error_mode)

    @tracked_action("point.bar_candidate.review", "human")
    def _review_bar_location(self, decision, position=None):
        selected = self.bar_candidates.currentData()
        if not selected or self._panel is None:
            return
        warning = saved_bar_proposals(self._panel, self._proposal_box)
        if not warning or tuple(selected) not in pending_bar_positions(warning):
            return
        number, x, y = selected
        result = dict(source=decision)
        if decision != 'ignored':
            x, y = position if position is not None else (x, y)
            bounds = (self._panel.bbox_analysis, self._panel.isolation_bbox,
                      self._panel.plot_bbox_analysis, warning['crop_bbox'])
            if not self._inside_image(x, y) or any(
                    not (box[0] <= x <= box[2] and box[1] <= y <= box[3]) for box in bounds if box):
                self.edit_hint.setText('该位置在本组取点范围外，请在裁剪框与绘图区内重选真实柱顶。')
                return
            existing = []
            for series in self._panel.series:
                for p in series.points:
                    kind = point_kind(series, p)
                    if kind == 'other':
                        continue
                    box = _bar_box(p, self._target)
                    near = near_bar_top(p, box, x, y) if box else abs(p.pixel_x-x) <= .5 and abs(p.pixel_y-y) <= .5
                    if near and kind == 'unknown':
                        self.edit_hint.setText('该处已有类型待核的点，请先核对原行，或重选柱顶位置。')
                        return
                    if near:
                        existing.append(p)
            if len(existing) > 1:
                self.edit_hint.setText('该位置对应多个已有点，请核对原图和数据表。')
                return
            point = existing[0] if existing else self._add_data_point(x, y, bar_review=True)
            if point is None:
                return
            result.update(point_id=point.point_id, pixel=[x, y])
        warning.setdefault('resolved', {})[str(number)] = result
        remaining = update_bar_notice(warning)
        self.bar_repick.setChecked(False)
        self._load_bar_candidates()
        self._redraw()
        self.edit_hint.setText(f'已处理候选 {number}，还有 {remaining} 个柱顶候选待核对。')
        self.data_changed.emit()

    def _populate_table(self) -> None:
        self._fill_point_rows(focus=False)

    def _ordered_rows(self):
        if self._panel is None:
            return []
        from app.workbench.point_table import visible_point_rows
        return visible_point_rows(self._target, self._panel, focus=self._focus_mode,
                                  fields=self._table_fields, keep_ids=getattr(self, '_entry_rows', ()))

    def _style_cell(self, item, point, column):
        fields = set(point.extra.get("manual_fields", []))
        fields.update(point.extra.get("input_text", {}))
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
            hint = point.extra.get("error_review_reason", "误差幅度 = |误差端点值 − 数据点值|。选中本格后可在图上补误差端点。")
            if "manual_error_value" in point.extra and point.error is not None:
                hint = "按当前 Y 与误差幅度推算一个端点；可在原图手动指定实际端点。"
            prior = getattr(point, "_historical_error", None)
            if prior:
                hint += f"\n历史对照：上端像素 {prior['upper']}，下端像素 {prior['lower']}，旧幅度 {prior['value']}。"
            item.setToolTip(hint)
        if self._field_at(column) in point.extra.get("invalid_cells", {}):
            item.setToolTip("人工输入已保留。该数值待修正，暂不参与计算。")

    def _fill_point_rows(self, focus: bool) -> None:
        from app.workbench.printed_conditions import cell_evidence
        self.table.setRowCount(0)
        low_conf = 0
        count = 0
        for row, (series, point) in enumerate(self._ordered_rows()):
            self.table.insertRow(row)
            draft = point.extra.get('table_draft', False)
            vals = self._display_row_values(series, point)
            hints = cell_evidence(self._target,self._panel,series,point)
            if not draft:
                count += 1
            mod_color, mod_label = point_mod_style(point)
            for col, value in enumerate(vals):
                item = QTableWidgetItem(str(value))
                item.setData(Qt.ItemDataRole.UserRole, (series.series_id, point.point_id))
                item.setData(EditableTable.COPY_VALUE, value if draft else self._copy_value(self._field_at(col), point, value))
                if self._field_at(col) not in ("x_value", "y_value", "error") and not description_field(self._field_at(col)):
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if mod_color and self._field_at(col) == ("series" if focus else "state"):
                    item.setForeground(QColor(mod_color))
                self._style_cell(item, point, col)
                self.table.setItem(row, col, item)
                if self._field_at(col) in ("x_value", "y_value"):
                    _set_outside_hint(item, point, "X" if self._field_at(col) == "x_value" else "Y")
                if self._field_at(col) in hints:
                    item.setToolTip("\n".join(filter(None,(item.toolTip(),hints[self._field_at(col)]))))
            low_conf += not draft and point.review_state == ReviewState.FORCED_REVIEW
        self.table.resizeColumnsToContents()
        self._show_sort_marks()
        self.stats_label.setText(
            f"子图 {self._panel.label if self._panel else '?'}：{count} 点"
            f"{'｜强制审核 ' + str(low_conf) if low_conf else ''}"
            f"{'｜✅ 已确认' if count and not _panel_unconfirmed(self._panel) else ''}")
        if self._panel and self._panel.point_table.get('sort_notice'):
            self.edit_hint.setText(self._panel.point_table['sort_notice'])
        self._update_vlm_button()

    def _clear_selection_anchors(self):
        for item in self._highlight_rings + self._guide_lines:
            try:
                if item.scene() is not None:
                    self.image_view.scene().removeItem(item)
            except RuntimeError:
                pass
        self._highlight_rings, self._guide_lines = [], []
        self._guide_pairs, self._guide_rings = {}, {}

    def _on_table_selection(self, *, data_point=False) -> None:
        if self._loading_table:
            return
        if self._error_mode:
            self._show_error_cursor()
        self._guide_point_id = None
        self._clear_selection_anchors()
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
            if point is None or _has_off_plot_value(point):
                continue
            cols = {i.column() for i in self.table.selectedIndexes() if i.row() == row}
            column = current.column() if current and current.row() == row else min(cols)
            is_error = not data_point and self._field_at(column) == "error"
            locations = self._error_locations(series, point) if is_error else [(point.pixel_x, point.pixel_y)]
            for x, y in locations:
                self._draw_selection_anchor(point, x, y, is_error)

    def _error_locations(self, series: Series, point: DataPoint):
        if _has_off_plot_value(point):
            return []
        location = error_location(point)
        if location is not None:
            # Keep the observed click in the evidence; draw its Y on this row's current X.
            return [(point.pixel_x, location[1])] if math.isfinite(location[1]) else []
        if ("manual_error_value" not in point.extra and any(value is not None for value in
                (point.error_pixel_upper, point.error_pixel_lower, point.error_upper, point.error_lower))):
            # A legacy pair without one active end cannot determine a cap.
            return []
        if point.error is not None and self is not None and series is not None:
            group = self._y_group(series)
            model = axis_model_of(group) if group and validate_axis_group(group)[0] else None
            location = projected_location(point, model)
        return [location] if location is not None else []

    def _draw_selection_anchor(self, point, x: float, y: float, is_error: bool) -> None:
        from PySide6.QtWidgets import QGraphicsItem
        ring = MovableMarker(x, y, radius=4, color="#f1c40f")
        ring.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, False)
        ring.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        if is_error and error_location(point) is None:
            ring.setBrush(Qt.BrushStyle.NoBrush)
            ring.setPen(QPen(QColor("#f1c40f"), 1, Qt.PenStyle.DashLine))
        else:
            ring.setPen(QPen(QColor("#f1c40f"), 1))
        self.image_view.scene().addItem(ring)
        self._highlight_rings.append(ring)
        vertical = self.image_view.add_axis_guide("x", x)
        horizontal = self.image_view.add_axis_guide("y", y)
        self._guide_lines.extend((vertical, horizontal))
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
                self.table.setCurrentCell(row, col, QItemSelectionModel.SelectionFlag.ClearAndSelect)
                self._feedback_selection = True
                self._on_table_selection()
                return

    def _locate_from_table(self, row: int, col: int) -> None:
        # Clicking the very same highlighted cell is still an explicit selection.
        self._feedback_selection = False
        item = self.table.item(row, 0)
        payload = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not payload or self._panel is None:
            return
        if self._error_mode and self._field_at(col) == "error":
            self._error_target = payload
            self._show_error_cursor()
        for series in self._panel.series:
            if series.series_id != payload[0]:
                continue
            for point in series.points:
                if point.point_id == payload[1] and not _has_off_plot_value(point):
                    locations = self._error_locations(series, point) if self._field_at(col) == "error" else [(point.pixel_x, point.pixel_y)]
                    if locations:
                        self.image_view.centerOn(*locations[0])
                    self._on_table_selection()
                    return

        if payload[1] in self._panel.point_table.get('draft_rows', {}):
            self.edit_hint.setText("此行还没有可定位的完整图点。选中 X 或 Y 格，启用“补数据点”，再点击原图上的点中心。")

    def _highlight_point(self, point: DataPoint) -> None:
        ring = MovableMarker(point.pixel_x, point.pixel_y, radius=4, color="#f1c40f")
        from PySide6.QtWidgets import QGraphicsItem as _QGI
        ring.setFlag(_QGI.GraphicsItemFlag.ItemIsMovable, False)
        ring.setPen(QPen(QColor("#f1c40f"), 1))
        self.image_view.scene().addItem(ring)

    # ------------------------------------------------------------------ 点编辑

    def _toggle_add_mode(self, checked: bool) -> None:
        self._add_mode = checked
        self._manual_append = False
        self._fill_after = None
        self._coordinate_target = None
        if checked:
            self.bar_repick.setChecked(False)
            self.cancel_delete_mode()
            self.btn_add_error.setChecked(False)
            self.edit_hint.setText("补点中：选中 X/Y 格先改该格，再向下补同列空格；未选格从表顶补空，补完才新增。")
        elif not self._error_mode:
            self.edit_hint.clear()
        self.btn_add.setText("补点中 · 结束" if checked else "补数据点")
        self.image_view.set_click_mode(self._add_mode or self._error_mode)

    def _field_at(self, column: int) -> str:
        fields = getattr(self, "_table_fields", [])
        return fields[column] if 0 <= column < len(fields) else ""

    def _new_table_selection(self):
        self._feedback_selection = False
        if not self._loading_table and not self.table.selectedIndexes():
            self._fill_after = None

    def _input_cell(self):
        items = self.table.selectedIndexes()
        if self._feedback_selection or not items:
            return None
        if len(items) != 1:
            return None, ''  # ambiguous selection never authorizes a write
        index = items[0]
        item = self.table.item(index.row(), index.column())
        return (item.data(Qt.UserRole), self._field_at(index.column())) if item else (None, '')

    def _visible_records(self):
        if self._panel is None:
            return
        records = {(s.series_id, p.point_id): (s, p) for s in self._panel.series for p in s.points}
        for key in self._visible_point_ids():
            if key in records:
                yield records[key]

    def _next_fill(self, fields, *, eligible=None):
        """Return the row key and empty fields in visible order, or the end of the scan."""
        chosen = self._input_cell()
        if chosen is not None:
            key, field = chosen
            if key and field in fields:
                return key, (field,), field
            return None, (), None  # Invalid explicit selection; never authorize an append.
        start = 0
        column = None
        ids = self._visible_point_ids()
        if self._fill_after is not None:
            key, column = self._fill_after
            if key not in ids or column not in fields:
                return None, (), None
            start = ids.index(key) + 1
            fields = (column,)
        deleted = self._panel.point_table.get('deleted', ())
        columns = [(f, self._table_fields.index(f) if f in self._table_fields else None)
                   for f in fields if f not in deleted]
        for row in range(start, len(ids)):
            if eligible is not None and ids[row] not in eligible:
                continue
            blanks = tuple(f for f, col in columns if col is None or not self.table.item(row, col).text().strip())
            if blanks:
                return ids[row], blanks, column
        return None, None, column

    def _supplement_coordinates(self, x, y):
        key, fields, column = self._next_fill(('x_value', 'y_value'))
        if fields is None:
            self._add_data_point(x, y)
        elif key is None:
            self.edit_hint.setText("请选择单个 X 或 Y 格，或取消选择后从表顶补空。")
        elif self._fill_coordinates(key, fields, x, y):
            self._fill_after = (key, column) if column else None
            self.edit_hint.setText("已填写坐标；继续点图会跳过已有值，补完空格后新增。")

    def _begin_coordinate_pick(self, key, field):
        """Arm one image click for the cell explicitly chosen in the context menu."""
        if self._panel is None or field not in ('x_value', 'y_value') or not key:
            return
        self.btn_add.setChecked(True)
        self._coordinate_target = (self._panel.panel_id, tuple(key), field)
        axis = 'X' if field == 'x_value' else 'Y'
        self.btn_add.setText(f"修正 {axis} 中 · 取消")
        if key[1] in self._panel.point_table.get('draft_rows', {}):
            self.edit_hint.setText("请点击原图上的数据点中心，为此行补齐点位。")
        else:
            self.edit_hint.setText(f"请点图中位置，只修正指定单元格的 {axis}。")

    def _next_error(self):
        measured = {(s.series_id, p.point_id):p for s,p in self._visible_records() if p.y_value is not None}
        chosen = self._input_cell()
        empty = {key for key,p in measured.items() if all(getattr(p, f) is None for f in
                 ('error', 'error_lower', 'error_upper', 'error_pixel_lower', 'error_pixel_upper'))}
        if chosen:
            if 'error' not in self._table_fields and chosen[0] in empty:
                return chosen[0]
            return chosen[0] if chosen[1] == 'error' and chosen[0] in measured else None
        if 'error' not in self._table_fields:
            return next((key for key in self._visible_point_ids() if key in empty), None)
        key, _, _ = self._next_fill(('error',), eligible=empty)
        return key

    def _toggle_error_mode(self, checked: bool) -> None:
        self._error_mode = checked
        self._fill_after = None
        if checked:
            self.bar_repick.setChecked(False)
            self.cancel_delete_mode()
        rows = self._visible_point_ids()
        self._error_target = self._next_error() if checked else None
        if checked and not rows:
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
        self._error_target = self._next_error()
        rows = self._visible_point_ids()
        if self._error_target in rows:
            row = rows.index(self._error_target)
            self.edit_hint.setText(f"正在填写第 {row + 1} 行误差；点误差格可重新指定起点。")
        else:
            if self._input_cell():
                self.edit_hint.setText("请选择已有数据点的一个误差格，或取消选区后按顺序补空。")
            else:
                self.edit_hint.setText("没有可续填的空误差格。如需新增观测，请先用“补数据点”添加数据点。")

    def _inside_image(self, x: float, y: float) -> bool:
        width, height = self.image_view.image_size()
        return math.isfinite(x) and math.isfinite(y) and 0 <= x < width and 0 <= y < height

    def _on_image_click(self, x: float, y: float) -> None:
        if self._panel is None or not self._inside_image(x, y):
            self.edit_hint.setText("请点击图像范围内的数据点或误差端点。")
            return
        if self.bar_repick.isChecked():
            self._review_bar_location('corrected', (x, y))
        elif self._error_mode:
            self._pick_error_endpoint(x, y)
        elif self._add_mode:
            panel = self._panel
            if not panel.collection.get('needs_region'):
                for box in (panel.isolation_bbox, panel.plot_bbox_analysis, panel.bbox_analysis):
                    if box and len(box) == 4 and box[0] < box[2] and box[1] < box[3]:
                        if not (box[0] <= x <= box[2] and box[1] <= y <= box[3]):
                            self.edit_hint.setText(f"请在当前子图 {panel.label} 的取点范围内点击。")
                            return
                        break
            if self._coordinate_target is not None:
                self._pick_coordinate_cell(x, y)
            elif self._manual_append:
                self._add_data_point(x, y)
            else:
                self._supplement_coordinates(x, y)

    def _y_group(self, series):
        groups = [g for g in self._panel.axis_groups if g.role == "y"]
        if series.axis_group_id:
            return next((g for g in groups if g.group_id == series.axis_group_id), None)
        return groups[0] if len(groups) == 1 else None

    def _input_y_axes(self):
        # Prefer calibrated axes for new measurements. Pixel-only drafts can
        # still be collected in the existing workflow when none are calibrated.
        return calibrated_y_axes(self._panel) or [g for g in self._panel.axis_groups if g.role == 'y']

    @tracked_action("point.error.pick", "human")
    def _pick_error_endpoint(self, x: float, y: float) -> None:
        from app.workbench.recalc import axis_model_of
        continue_below = self._input_cell() is not None or self._fill_after is not None
        self._error_target = self._next_error()
        if self._error_target is None:
            self._show_error_cursor()
            return
        sid, pid = self._error_target
        series = next((s for s in self._panel.series if s.series_id == sid), None)
        point = next((p for p in series.points if p.point_id == pid), None) if series else None
        if point is None:
            return
        group = self._y_group(series)
        if ("Y" in point.extra.get("manual_value_outside_plot", [])
                and point.extra.get("manual_y_value") is not None):
            self.edit_hint.setText("当前 Y 值无法在绘图区定位。请先修正 Y 值，再补误差端点。")
            return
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
        from app.workbench.vertical_error import set_manual_endpoint
        forget_input(point, "error")
        set_manual_endpoint(point, x, y)
        _mark_manual_fields(point, "error")
        point.review_state = ReviewState.MANUAL_CORRECTED
        point.correction_reason = point.correction_reason or "图上人工补误差端点"
        recompute_y_error(point, model)
        if 'error' in self._panel.point_table.get('deleted', ()):
            self._panel.point_table['deleted'].remove('error')
        if 'error' in self._table_fields:
            self._update_point_row(series, point)
        else:
            self._reload_table()
        self._refresh_error_marker(series, point)
        self._select_cell(series, point, "error")
        self._fill_after = ((sid, pid), 'error') if continue_below else None
        self._on_table_selection()
        self._show_error_cursor()
        self.data_changed.emit()

    @tracked_action("point.add", "human")
    def _add_data_point(self, x: float, y: float, *, bar_review=False):
        if (not self._add_mode and not bar_review) or self._panel is None:
            # 双击点 → 编辑器
            return
        axes = self._input_y_axes()
        y_group = axes[0] if len(axes) == 1 else next(
            (g for g in axes if g.group_id == self.input_y_axis.currentData()), None)
        if len(axes) > 1 and y_group is None:
            self._page_status("当前子图有两条 Y 轴，请指定新增点使用的 Y 轴。")
            return
        x_group = self._panel.group("x")
        for label, group, pixel in (("X", x_group, x), ("Y", y_group, y)):
            if group and group.model_params.get("broken") and validate_axis_group(group)[0]:
                if not any(lo <= pixel <= hi for lo, hi, *_ in axis_model_of(group).segments):
                    self.edit_hint.setText(f"{label} 位于断轴有效分段之外，请在有定标的区间内取点。")
                    return
        eligible = [s for s in self._panel.series if self._y_group(s) is y_group
                    and s.series_id not in self._target.confirmed_excluded_series_ids]
        if bar_review:
            eligible = [s for s in eligible if s.marker_shape == 'bar']
        series = eligible[0] if len(eligible) == 1 else next((s for s in eligible if not s.name), None)
        new_series = series is None
        if new_series:
            series = Series(name="", axis_group_id=y_group.group_id if y_group else "",
                            marker_shape='bar' if bar_review else '')
        point = DataPoint(pixel_x=x, pixel_y=y, confidence=1.0, source="manual",
                          review_state=ReviewState.MANUAL_CORRECTED,
                          correction_reason="图上人工添加")
        point.extra["manual_added"] = True
        if bar_review:
            point.extra.update(layer='bar', confirmed_bar_top=True)
        point.extra['click_order'] = next_click_order(self._panel)
        self._engine.bind_clicked_bar_treatment(self._target,self._panel,point)
        self._engine.recalc.recompute_point(point, x_group, y_group)
        # 人工位置始终保留；无有效定标的维度由重算器留空，不能用旧参数伪造数值。
        for field in ("x_value", "y_value"):
            value = getattr(point, field)
            if value is not None and not math.isfinite(value):
                setattr(point, field, None)
        if y_group is not None:
            series.axis_group_id = y_group.group_id
        # Include every pre-existing slot, even on older projects with an
        # incomplete saved row order. The new measured row follows all drafts.
        settings = self._panel.point_table
        if 'deleted' in settings:
            settings['deleted'] = [field for field in settings['deleted']
                                   if field not in ('x_value','y_value') or getattr(point, field) is None]
        if 'row_order' not in settings and settings.get('row_sort') != 'manual':
            settings['pending_first_sort'] = True
        settings['row_order'] = [p.point_id for _, p in self._ordered_rows()] + [point.point_id]
        series.points.append(point)
        self._panel.collection.pop("points_user_emptied", None)
        series.review_state = ReviewState.MANUAL_CORRECTED
        if new_series:
            self._panel.series.append(series)
        point.original_y_value = point.y_value
        self._redraw()
        self._reload_table()
        self._select_cell(series, point, "y_value")
        pending = "位置已保存，空白数值待定标；" if point.extra.get("calibration_pending") else ""
        self.edit_hint.setText(f"{pending}连续补点中：当前子图 {self._panel.label}；再点按钮结束。")
        self.data_changed.emit()
        return point

    def _pick_coordinate_cell(self, x, y):
        panel_id, key, field = self._coordinate_target
        if panel_id != self._panel.panel_id or field not in self._table_fields:
            self.btn_add.setChecked(False)
            self.edit_hint.setText("指定单元格已不存在，请重新选择。")
            return
        if self._fill_coordinates(key, (field,), x, y, locate_typed_category=True):
            self.btn_add.setChecked(False)
            self.edit_hint.setText('已修正指定坐标。')

    @tracked_action("point.edit", "human")
    def _fill_coordinates(self, key, fields, x, y, *, locate_typed_category=False):
        from app.workbench.point_rows import freeze_rows, row_owners
        selected = row_owners(self._panel).get(key)
        if selected is None:
            self.edit_hint.setText("目标行已不存在，请重新选格。")
            return False
        series, point = selected
        was_draft = bool(point.extra.get('table_draft'))
        feedback_field = fields[-1]
        new_observation = was_draft and not point.extra.get('draft_from_observation')
        locate_label = locate_typed_category
        if was_draft:
            # A row without a measured center cannot be placed using only one
            # coordinate. Complete it from this click, keeping independent
            # values the user explicitly entered in the other cell.
            requested = set(fields)
            for coordinate in ('x_value', 'y_value'):
                if coordinate in requested:
                    continue
                typed = point.extra.get('input_text', {}).get(coordinate, '').strip()
                if coordinate == 'x_value' and point.extra.get('category_needs_pixel'):
                    requested.add(coordinate)
                    locate_label = True
                elif (getattr(point, coordinate) is None or
                      (new_observation and not typed and point.extra.get('manual_' + coordinate) is None)):
                    if typed:
                        self.edit_hint.setText('另一坐标格有待核对的输入，请先核对该格后补点。')
                        return False
                    requested.add(coordinate)
            fields = tuple(f for f in ('x_value', 'y_value') if f in requested)
        updates = []
        for field in fields:
            group, pixel = (self._panel.group('x'), x) if field == 'x_value' else (self._y_group(series), y)
            if group is None or not validate_axis_group(group)[0]:
                self.edit_hint.setText('所选坐标尚未有效定标，原单元格已保留。')
                return False
            if field == 'x_value' and is_category_axis(group):
                measured_tick = category_tick_at_pixel(group, pixel)
                placing_label = locate_label and point.extra.get('category_needs_pixel')
                if not placing_label and measured_tick is None:
                    self.edit_hint.setText("该位置无法唯一对应 X 类别，请对准观测中心再点。原行已保留。")
                    return False
                if placing_label and not locate_typed_category and (
                        measured_tick is None or measured_tick is not bound_tick(group, point)):
                    self.edit_hint.setText("图上位置与该行已有 X 类别无法对应。请核对原图，或选中 X 格重新指定。")
                    return False
            model = axis_model_of(group)
            try:
                if model.broken and not any(a <= pixel <= b for a, b, *_ in model.segments):
                    raise ValueError("此位置位于断轴区间外")
                value = float(model.pixel_to_value(pixel))
                if not math.isfinite(value):
                    raise ValueError("此位置不能换算为有限数值")
            except (ArithmeticError, ValueError):
                self.edit_hint.setText('此位置无法按当前定标换算，原单元格已保留。')
                return False
            updates.append((field, group, pixel, value, model))
        if not was_draft and 'row_order' not in self._panel.point_table:
            freeze_rows(self._panel, keep_pending=True)
        for field, group, pixel, value, model in updates:
            point.extra.setdefault('original_' + field, getattr(point, field))
            setattr(point, 'pixel_x' if field == 'x_value' else 'pixel_y', pixel)
            point.extra.pop('manual_' + field, None)
            needs_pixel = field == 'x_value' and point.extra.pop('category_needs_pixel', False)
            placing_category = needs_pixel and locate_label
            if not placing_category:
                forget_input(point, field)
            setattr(point, field, value)
            set_off_plot(point, "X" if field == "x_value" else "Y", False)
            if field == "y_value":
                recompute_y_error(point, model)
            else:
                if placing_category:
                    point.extra['category_measured_at'] = True
                else:
                    point.extra.pop("category_binding", None)
                    point.extra.pop("category_measured_at", None)
                point.extra.pop("bar_group_x_pixel", None)
                point.extra.pop("x_before_rounding", None)
                if is_category_axis(group):
                    point.x_value = category_ordinal(group, point)
        if was_draft:
            has_x = point.x_value is not None or (
                point.extra.get('category_binding') and point.extra.get('category_measured_at'))
            if not has_x or point.y_value is None or point.extra.get('manual_value_outside_plot'):
                self.edit_hint.setText('此处无法确定完整 X/Y，请核对类别刻度与定标后再点，原行已保留。')
                return False
            if 'row_order' not in self._panel.point_table:
                freeze_rows(self._panel, keep_pending=True)
            if new_observation:
                point.extra['manual_added'] = True
                point.extra.setdefault('click_order', next_click_order(self._panel))
                point.correction_reason = '图上人工补点'
                point.original_y_value = point.y_value
        _mark_manual_fields(point, *fields)
        point.review_state = ReviewState.MANUAL_CORRECTED
        _sync_input_row(self._panel, series, point, fields, target=self._target)
        if was_draft and not point.extra.get('table_draft'):
            self._engine.bind_clicked_bar_treatment(self._target,self._panel,point)
        self._redraw()
        self._reload_table()
        self._select_cell(series, point, feedback_field)
        self.data_changed.emit()
        return True

    @tracked_action("point.move", "human")
    def _point_moved(self, series: Series, point: DataPoint, new_x: float, new_y: float,
                     *, defer_redraw=False) -> None:
        """拖动点：更新像素 → 轴换算自动重算（第二十八节）+ 行选中联动（§5.3）。"""
        if (self._panel is None or not any(s is series for s in self._panel.series)
                or not any(p is point for p in series.points)):
            return
        roles = [role for role,old,new in (("X",point.pixel_x,new_x),("Y",point.pixel_y,new_y)) if old != new]
        if not roles:
            return
        _mark_manual_fields(point, *(role.lower()+"_value" for role in roles))
        point.extra.setdefault("manual_added", point.source == "manual" and point.correction_reason == "图上人工添加")
        previous_x = point.pixel_x
        point.pixel_x, point.pixel_y = new_x, new_y
        if previous_x != new_x:
            point.extra.pop("category_binding", None)
            point.extra.pop("bar_group_x_pixel", None)
            point.extra.pop("x_before_rounding", None)
        for role in roles:
            point.extra.pop("manual_"+role.lower()+"_value", None)
            forget_input(point, role.lower() + "_value")
            set_off_plot(point, role, False)
        point.source = "manual"
        point.review_state = ReviewState.MANUAL_CORRECTED
        point.correction_reason = point.correction_reason or "marker 人工拖动"
        self._engine.recalc.recompute_point(point, self._panel.group("x"), series_y_group(self._panel, series),
                                            roles=roles)
        self._reload_table()   # X位置改变后重排，下一步按point_id恢复选中
        self._select_point_row(series, point)   # 拖点 → 表格行 Excel 式选中
        if defer_redraw:
            # Commit the move now. Replace the emitting marker after its release returns.
            QTimer.singleShot(0, self, self._redraw)
        else:
            self._redraw()
        self.data_changed.emit()

    def _toggle_delete_mode(self, checked: bool) -> None:
        if checked:
            self.bar_repick.setChecked(False)
            self.btn_add.setChecked(False)
            self.btn_add_error.setChecked(False)
            self.edit_hint.setText("图上单击删一个点，拖框删框内的点。可连续操作，按 Esc 结束。")
        else:
            self.edit_hint.clear()
        self.btn_delete.setText("删除中 · 结束" if checked else "删除所选点")
        self._delete_escape.setEnabled(checked)
        self.image_view.set_delete_mode(checked)

    def cancel_delete_mode(self) -> None:
        self.btn_delete.setChecked(False)

    def _delete_at(self, position) -> None:
        view = self.image_view
        # items() applies each marker's fixed screen hit shape and returns topmost first.
        hits = [item for item in view.items(position)
                if isinstance(item, MovableMarker) and item.data(0) and item.data(1) != "error"]
        if hits:
            def distance_squared(item):
                center = view.viewportTransform().map(item.scenePos())
                return (center.x() - position.x()) ** 2 + (center.y() - position.y()) ** 2
            self._delete_points({min(hits, key=distance_squared).data(0)})

    def _delete_in_region(self, region) -> None:
        keys = {marker.data(0) for marker in self._point_markers
                if region.left() <= marker.x() <= region.right()
                and region.top() <= marker.y() <= region.bottom()}
        if keys:
            self._delete_points(keys)

    def _delete_selected(self) -> None:
        keys = {index.data(Qt.ItemDataRole.UserRole) for index in self.table.selectedIndexes()}
        if keys:
            self._delete_points(keys)

    @tracked_action("point.delete", "human")
    def _delete_points(self, keys) -> None:
        self._remove_point_keys(keys)

    def _remove_point_keys(self, keys) -> None:
        if self._panel is None:
            return
        changed = remove_slots(self._panel, {key[1] for key in keys if key})
        for series in self._panel.series:
            remaining = [p for p in series.points if (series.series_id, p.point_id) not in keys]
            if len(remaining) != len(series.points):
                series.points[:] = remaining
                series.review_state = ReviewState.MANUAL_CORRECTED
                changed = True
        if not changed:
            return
        if not has_points(self._panel):
            self._panel.collection["points_user_emptied"] = True
        self._redraw()
        self._reload_table()
        self.data_changed.emit()

    @tracked_action("axis.model.edit", "human")
    def _set_x_model_type(self, target, panel, group, model_type):
        if (self._target is not target or self._panel is not panel or
                not any(p is panel for p in target.panels) or panel.group('x') is not group):
            return
        project = project_for(self)
        if project is not None and not any(t is target for t in project.targets):
            return
        try:
            if not change_axis_type(panel, group, model_type, self._engine.recalc):
                return
        except ValueError as exc:
            self._page_status(f'未切换 X 轴坐标类型：{exc}')
            return
        self._reload_table()
        self._redraw()
        self.x_model_changed.emit(target, panel)
        self._page_status(f'本子图 X 轴已切换为 {model_type}，已按本轴更新 X。')

    def _table_content_menu(self, position):
        if not self.table.columnCount():
            self._table_header_menu(position)
            return
        menu = QMenu(self.table)
        target, panel = self._target, self._panel
        x_group = panel.group('x') if panel else None
        types = menu.addMenu("修改 X 轴坐标类型")
        types.setEnabled(x_group is not None)
        if x_group is not None:
            for model_type in AXIS_TYPES:
                choice = types.addAction(model_type)
                choice.setCheckable(True)
                choice.setChecked(model_type == (x_group.manual_model_type or x_group.model_type))
                choice.triggered.connect(lambda checked=False, m=model_type:
                                         self._set_x_model_type(target, panel, x_group, m))
        index = self.table.indexAt(position)
        if index.isValid() and not self.table.selectionModel().isSelected(index):
            self.table.setCurrentIndex(index)
        row = index.row() if index.isValid() else self.table.rowCount()
        col = index.column()
        field = self._field_at(col)
        if index.isValid() and field in ('x_value', 'y_value'):
            key = index.data(Qt.ItemDataRole.UserRole)
            axis = 'X' if field == 'x_value' else 'Y'
            menu.addAction(f"从图中修正此格 {axis} 坐标",
                           lambda: self._begin_coordinate_pick(key, field))
        for side, title in (('above', '在上方插入行'), ('below', '在下方插入行')):
            menu.addAction(title, lambda checked=False, s=side: self._insert_table_row(row, s))
        if col >= 0:
            for side, title in (('left', '在左侧添加列'), ('right', '在右侧添加列')):
                menu.addAction(title, lambda checked=False, s=side: self._insert_table_column(col, s))
        menu.addAction('自动排序：先系列，再 X', lambda: self._sort_table_points('series'))
        menu.addAction('自动排序：先 X，再系列', lambda: self._sort_table_points('x'))
        menu.addAction('多列排序…', self._sort_dialog)
        self.table.add_decimal_action(menu, self._format_selected_decimals)
        if col >= 0 and description_field(self._field_at(col)):
            field = self._field_at(col)
            menu.addAction('以此列作为系列排序', lambda: self._sort_table_points('series', field))
        if index.isValid():
            up = menu.addAction('将当前行上移', lambda: self._move_table_row(row, -1))
            down = menu.addAction('将当前行下移', lambda: self._move_table_row(row, 1))
            up.setEnabled(row > 0)
            down.setEnabled(row + 1 < self.table.rowCount())
        menu.addSeparator()
        self.table.add_clipboard_actions(menu)
        edit = menu.addAction("编辑所选点…")
        edit.setEnabled(len({i.row() for i in self.table.selectedIndexes()}) == 1)
        groups = [g for g in self._panel.axis_groups if g.role == "y"] if self._panel else []
        selected_ids = {item.data(Qt.UserRole)[0] for item in self.table.selectedItems() if item.data(Qt.UserRole)}
        needs_binding = groups and any(s.series_id in selected_ids and self._y_group(s) is None
                                       for s in self._panel.series)
        if selected_ids and groups and (len(groups) > 1 or needs_binding):
            axes = menu.addMenu(f"将所选 {len(selected_ids)} 个系列绑定到 Y 轴")
            for group in groups:
                side = "右" if group.side == "right" else "左"
                action = axes.addAction(f"{side}轴 · {group.label or group.group_id}")
                action.triggered.connect(lambda checked=False,g=group: self._rebind_series(selected_ids,g))
        delete = menu.addAction("删除所选点")
        delete.setEnabled(bool(self.table.selectedIndexes()))
        clear = menu.addAction("清空所选内容")
        clear.setEnabled(bool(self.table.selectedIndexes()))
        action = menu.exec(self.table.viewport().mapToGlobal(position))
        if action == edit:
            self.edit_point_dialog()
        elif action == delete:
            self._delete_selected()
        elif action == clear:
            self._clear_selected_contents()

    @tracked_action('point.table.row.insert', 'human')
    def _insert_table_row(self, row, side):
        if self._panel is None:
            return
        rows = self._ordered_rows()
        owner = rows[row][0] if 0 <= row < len(rows) else self._new_row_owner()
        if owner is None:
            return
        at = min(len(rows), max(0, row + (side == 'below')))
        point_id = insert_row(self._panel, at, owner)
        self._entry_rows.add(point_id)
        self._entry_fields.update(('x_value', 'y_value'))
        self._reload_table()
        self.data_changed.emit()

    def _new_row_owner(self):
        groups = self._input_y_axes()
        axis_id = self.input_y_axis.currentData() if len(groups) > 1 else (groups[0].group_id if groups else '')
        if len(groups) > 1 and not axis_id:
            self.edit_hint.setText('请先指定新行使用的 Y 轴。')
            return None
        return next((s for s in self._panel.series if s.axis_group_id == axis_id),
                    Series(name='', axis_group_id=axis_id))

    def _compact_blanks(self):
        from app.workbench.point_rows import compact_custom_columns, compact_point_drafts
        compact_point_drafts(self._panel, target=self._target, keep_ids=self._entry_rows)
        compact_custom_columns(self._panel, target=self._target, keep_fields=self._entry_fields,
                               keep_ids=self._entry_rows)

    def finish_blank_edits(self):
        if self._panel is None or not (self._entry_rows or self._entry_fields):
            return
        self._entry_rows.clear()
        self._entry_fields.clear()
        self._compact_blanks()
        self._reload_table()

    @tracked_action('point.table.rows.sort', 'human')
    def _sort_table_points(self, mode, group_field=None):
        if self._panel is None:
            return
        try:
            changed = sort_rows(self._panel, mode, group_field=group_field, target=self._target)
        except ValueError as exc:
            self.edit_hint.setText(str(exc))
            return
        self._reload_table()
        order = '先 X，再系列' if mode == 'x' else '先系列，再 X'
        result = '已重新排列整行' if changed else '已是所选顺序'
        self.edit_hint.setText(f'{order}，{result}。')
        self.data_changed.emit()

    def _sort_columns(self):
        """Visible sortable columns as (field, heading) in screen order, then the headings that ride along."""
        sortable, excluded = [], []
        for column in range(self.table.columnCount()):
            if self.table.isColumnHidden(column):
                continue
            field = self._field_at(column)
            item = self.table.horizontalHeaderItem(column)
            heading = item.text() if item is not None else ''
            if is_locked_sort_column(field, heading):
                excluded.append(heading)
            else:
                sortable.append((field, heading))
        return sortable, excluded

    def _sort_marks(self):
        """{logical column: (level, descending)} for the levels recorded on this panel."""
        marks = {}
        recorded = self._panel.point_table.get('row_sort_keys') if self._panel else None
        for level, (field, descending) in enumerate(recorded or (), 1):
            for column in range(self.table.columnCount()):
                if self._field_at(column) == field and not self.table.isColumnHidden(column):
                    marks[column] = (level, bool(descending))
        return marks

    def _show_sort_marks(self):
        """Paint the recorded levels and keep the heading text clear of them."""
        sortable, _ = self._sort_columns()
        if getattr(self, '_sort_window', None) is not None and self._sort_window.columns != sortable:
            self._close_sort_dialog()
        header = self.table.horizontalHeader()
        marks = self._sort_marks()
        header.set_marks(marks)
        for column in marks:
            # Widening only: a full reload has just fitted the column, an in-place edit has not.
            self.table.setColumnWidth(column, max(self.table.columnWidth(column),
                                                  header.sectionSizeHint(column) + header.MARK_WIDTH))

    def _close_sort_dialog(self):
        if getattr(self, '_sort_window', None) is not None:
            self._sort_window.close()
            self._sort_window = None

    def _sort_dialog(self):
        if self._panel is None:
            return
        sortable, excluded = self._sort_columns()
        if not sortable:
            self.edit_hint.setText('当前表格没有可排序的列：数值、误差和 n 列随整行移动，不参与排序。')
            return
        known = {field for field, _ in sortable}
        current = [tuple(entry) for entry in self._panel.point_table.get('row_sort_keys', ()) if entry[0] in known]
        # Without recorded levels, the selected columns become the first levels.
        preselect = [self._field_at(index.column()) for index in self.table.selectedIndexes()
                     if self._field_at(index.column()) in known] if not current else []
        self._close_sort_dialog()
        dialog = MultiSortDialog(self, sortable, excluded, current, preselect)
        dialog.apply_requested.connect(self._sort_table_points_by)
        self._sort_window = dialog
        dialog.show()

    @tracked_action('point.table.rows.sort', 'human')
    def _sort_table_points_by(self, keys):
        if self._panel is None:
            return
        try:
            changed = sort_rows_by(self._panel, keys, target=self._target)
        except ValueError as exc:
            self.edit_hint.setText(str(exc))
            return
        self._reload_table()
        names = dict(self._sort_columns()[0])
        described = '、'.join(f"{names.get(field, field)}{'▼' if descending else '▲'}{level}"
                             for level, (field, descending) in enumerate(keys, 1))
        self.edit_hint.setText(f'已按 {described} 排列整行，可按 Ctrl+Z 撤回。' if changed
                               else f'已是 {described} 的顺序。')
        self.data_changed.emit()

    @tracked_action('point.table.row.move', 'human')
    def _move_table_row(self, row, step):
        from app.workbench.point_rows import freeze_rows
        target = row + step
        if self._panel is None or not 0 <= target < self.table.rowCount():
            return
        freeze_rows(self._panel)
        order = self._panel.point_table['row_order']
        order[row], order[target] = order[target], order[row]
        self._reload_table()
        self.table.setCurrentCell(target, 0)
        self.data_changed.emit()

    @tracked_action("series.axis.rebind", "human")
    def _rebind_series(self, series_ids, group):
        if self._panel is None or not any(g is group and g.role == "y" for g in self._panel.axis_groups):
            return
        for series in self._panel.series:
            if series.series_id in series_ids and series.axis_group_id != group.group_id:
                series.axis_group_id = group.group_id
                self._engine.recalc.recompute_series(self._panel,series)
        self._reload_table()
        self._redraw()
        self.data_changed.emit()

    def _clear_point_fields(self, point, fields):
        for field in fields:
            forget_input(point, field)
            if field in ("x_value", "y_value"):
                point.extra.setdefault("original_" + field, getattr(point, field))
                setattr(point, field, None)
                point.extra["manual_" + field] = None
                set_off_plot(point, "X" if field == "x_value" else "Y", False)
                if field == "x_value":
                    point.extra.pop("category_binding", None)
                    point.extra.pop("x_before_rounding", None)
                elif "manual_error_value" not in point.extra:
                    point.error = point.error_upper = point.error_lower = None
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

    @selection_edit("point.cells.clear")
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
        from app.workbench.point_rows import freeze_rows, row_owners, sync_edited_row
        freeze_rows(self._panel)
        owners = row_owners(self._panel)
        for key, fields in selected.items():
            if key not in owners:
                continue
            series, point = owners[key]
            editable = {f for f in fields if f in NUMERIC_FIELDS or description_field(f)}
            self._clear_point_fields(point, editable)
            sync_edited_row(self._panel, series, point,
                            empty=_empty_edited_row(self._target, self._panel, series, point),
                            draft=bool(editable & {"x_value", "y_value"}))
        self._compact_blanks()
        self._redraw()
        self._reload_table()
        self.data_changed.emit()

    def edit_point_dialog(self) -> None:
        """Edit the current record, including a partly filled row slot."""
        from app.workbench.point_rows import row_owners
        rows = {i.row() for i in self.table.selectedIndexes()}
        for row in sorted(rows):
            item = self.table.item(row, 0)
            key = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            record = row_owners(self._panel).get(tuple(key)) if key else None
            if record is None:
                continue
            series, point = record
            dialog = PointEditorDialog(point, series, self)
            dialog._history_project_provider = getattr(self, "_history_project_provider", lambda: None)
            if dialog.exec():
                details = {"target_id": self._target.target_id, "panel_id": self._panel.panel_id,
                           "series_id": series.series_id, "point_id": point.point_id}
                with transaction(project_for(self), "point.dialog.edit", details=details):
                    dialog.apply_to(point, series, self._engine, self._panel, self.image_view.image_size(), target=self._target)
                    if point.extra.get("manual_value_outside_plot"):
                        self._page_status(_OFF_IMAGE_HINT)
                    self._reload_table()
                    self._redraw()
                    self.data_changed.emit()
            return

    def _page_status(self, message: str, ms: int = 6000) -> None:
        """取点页无父窗时静默；有则走主窗状态栏。"""
        win = self.window()
        status_bar = getattr(win, "statusBar", None)
        if callable(status_bar):
            status_bar().showMessage(message, ms)

    @tracked_action("points.confirm", "human")
    def _confirm(self) -> None:
        if self._target is None or self._panel is None:
            return
        target, confirmed_panel = self._target, self._panel
        initial_sort(confirmed_panel, target=target)
        for series in self._panel.series:
            series.review_state = ReviewState.CONFIRMED
            for point in series.points:
                point.extra["confirmed_in_panel"] = confirmed_panel.panel_id
                if point.review_state in (ReviewState.PENDING, ReviewState.FORCED_REVIEW,
                                          ReviewState.AUTO_PASSED):
                    point.review_state = ReviewState.CONFIRMED
        self.panel_selector.load(target, confirmed_panel, _panel_unconfirmed)
        # Keep the existing columns and view while refreshing rows and review states.
        self._loading_table = True
        try:
            self._fill_point_rows(focus=self._focus_mode)
        finally:
            self._loading_table = False
        self._on_table_selection()
        self.confirmed.emit(target, confirmed_panel)

    # ------------------------------------------------ 【批次7】聚焦 ↔ 汇总双视图

    def _toggle_mode(self) -> None:
        self._focus_mode = not self._focus_mode
        self._reload_table()

    def _refresh_mode_ui(self) -> None:
        """按模式刷新按钮文案/可见性（每次表格重建后调用）。"""
        if self._focus_mode:
            self.btn_mode_toggle.setText("当前子图明细")
            self.btn_confirm.setVisible(True)
        else:
            self.btn_mode_toggle.setText("逐子图核对")
            self.btn_confirm.setVisible(False)       # 汇总=最终态，无逐图确认

    def _populate_focus_table(self) -> None:
        from app.workbench.point_table import point_base_columns
        self._set_table_columns(point_base_columns(self._target, self._panel, focus=True))
        self._fill_point_rows(focus=True)

    def _fmt_x_display(self, point: DataPoint) -> str:
        return point_x_text(self._panel, point)


def _mark_manual_fields(point: DataPoint, *fields: str) -> None:
    from app.workbench.recalc import remember_measurement_review
    remember_measurement_review(point)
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


_OFF_IMAGE_HINT = "人工数值已保留。该值超出当前图像或无法按当前定标定位，图内不显示该点。"


def _set_outside_hint(item: QTableWidgetItem, point: DataPoint, axis: str) -> None:
    if axis.lower() + "_value" in point.extra.get("invalid_cells", {}):
        item.setToolTip("人工输入已保留。该数值待修正，暂不参与计算。")
    elif axis == 'X' and point.extra.get('category_needs_pixel'):
        item.setToolTip("新行已保留类别原文。请选中此格，在图上补该观测的实际位置。")
    elif (axis in point.extra.get("manual_value_outside_plot", [])
            and point.extra.get(f"manual_{axis.lower()}_value") is not None):
        item.setToolTip(_OFF_IMAGE_HINT)
    elif axis == "X" and point.extra.get("category_binding") and point.x_value is None:
        item.setToolTip("已保留人工类别原文及实测位置。请核对该类别对应的 X 刻度。")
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
