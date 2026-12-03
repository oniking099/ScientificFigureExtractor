"""XY 轴定标页（P6，第十至十四节）：机器先定标 → 用户可视化确认/修改。

左：目标高质量图像（缩放/平移；点击添加 Tick、拖动 Tick 圆点）
右：轴组面板（X / Y1 / Y2 tab）——Tick 表（像素/值可编辑）、添加/删除、
    坐标类型下拉、置信度、确认按钮。任何修改 → 立即重拟合 + 全量重算。
"""

from __future__ import annotations

from copy import deepcopy
from typing import Optional
from uuid import uuid4

from app.workbench.history import tracked_action, transaction, project_for
from app.workbench.caption_registry import display_identity
from app.workbench.calibration_adoption import needs_point_region

from PySide6.QtCore import Qt, SIGNAL, Signal, QSignalBlocker, QRectF
from PySide6.QtGui import QAction, QColor, QPainter, QPixmap
from app.gui.widgets.panel_selector import PanelSelector
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QPushButton,
    QSplitter, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget, QMenu, QMessageBox, QToolButton,
    QGridLayout, QSizePolicy, QDialog, QDialogButtonBox, QInputDialog, QApplication,
)

from app.gui.widgets.chart_image_view import (ChartImageView, FittedPixmapLabel,
                                               SOURCE_LEGEND_HTML,
                                               tick_mod_style)
from app.workbench.engine import WorkbenchEngine
from app.workbench.decimal_display import decimal_text, is_decimal_cell, mark_decimal_cell, numeric_condition_text
from app.workbench.models import AxisGroup, AxisTick, ExtractionTarget, Panel, ReviewState
from app.workbench.recalc import axis_model_of, point_calibration_error, series_y_group, validate_axis_group
from app.workbench.axis_type import AXIS_TYPES, change_axis_type, manual_tick_value, promote_text_x_axis
from app.gui.widgets.editable_table import EditableTable, PointSelectionDelegate
from app.gui.widgets.fill_handle_table import FillHandleTable
from app.workbench.manual_stages import (axis_slot, clear_axis, ensure_axes, is_manual,
                                         remove_panel_axis, set_manual_calibration)
from app.workbench.collection import (begin_collection, has_collected_points,
    next_click_order, ordered_ticks, prepare_tick_axis)

TICK_COLORS = {"x": "#2980b9", "left": "#c0392b", "right": "#8e44ad"}
TICK_HEADERS = ["序号", "像素", "值", "来源", "删除"]
TICK_FIELDS = ("number", "pixel", "value", "source", "remove")


class AxisPage(QWidget):
    """阶段④：XY 定标确认/修正。"""

    recalculated = Signal()          # 任何重拟合/重算完成后发出（刷新下游）
    confirmed = Signal()
    view_existing_requested = Signal()
    panel_switch_requested = Signal(int)   # 【方案 3】定标页 panel 下拉切换
    panel_analysis_requested = Signal(object, object)
    model_calibration_requested = Signal(object, object, object)
    layout_requested = Signal(object, object)
    smart_calibration_requested = Signal(object, object)
    region_edit_started = Signal(object, object)
    panel_reframe_requested = Signal()
    panel_reframe_finished = Signal(bool)
    collection_region_committed = Signal(int)
    panel_ownership_requested = Signal()

    def __init__(self, engine: WorkbenchEngine, parent=None, *, delete_panel=None) -> None:
        super().__init__(parent)
        self._engine = engine
        self._delete_panel = delete_panel
        self._target: Optional[ExtractionTarget] = None
        self._panel: Optional[Panel] = None
        self._pending_click: Optional[str] = None   # 待加 tick 的轴组 id
        self._pending_panel = False
        self._collection_origin = None
        self._new_panel_rect = None
        self._region_editing = False
        self._pending_crop_rect = None
        self._reframe = None
        self._guide_lines = []
        self._blank_rows = {}
        self._blank_columns = {}
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.title = QLabel("XY 轴定标")
        self.title.setStyleSheet("font-weight: bold;")
        self.title.setWordWrap(True)
        self.panel_selector = PanelSelector(top)
        self.panel_selector.setMinimumWidth(180)
        self.panel_selector.setMaximumWidth(245)
        self.panel_selector.selected.connect(self.panel_switch_requested)
        self.btn_panel = QPushButton("子图管理…")
        panel_menu = QMenu(self.btn_panel)
        panel_menu.addAction("改名…", self._rename_manual_panel)
        panel_menu.addAction("按原图核对子图归属", self.panel_ownership_requested.emit)
        self.btn_delete_panel = panel_menu.addAction("删除当前子图…", self._delete_manual_panel)
        self.btn_panel.setMenu(panel_menu)
        self.btn_new_panel = QPushButton('框选子图')
        self.btn_new_panel.clicked.connect(self._start_manual_panel)
        self.btn_axis = QPushButton("更多")
        axis_menu = QMenu(self.btn_axis)
        axis_menu.addAction("添加缺失轴…", self._add_axis)
        axis_menu.addAction("清空当前轴定标", self._delete_axis)
        axis_menu.addAction("删除当前坐标轴", lambda: self._remove_axis(self.tabs.currentIndex()))
        axis_menu.addAction("开始新一组定标", self.select_new_collection_region)
        self.action_isolation = QAction('仅调整取点区域', self)
        self.action_isolation.triggered.connect(self._begin_isolation_edit)
        self.action_pdf_categories = axis_menu.addAction("核对 PDF 类别刻度…", self._review_pdf_categories)
        self.action_pdf_categories.setVisible(False)
        self.btn_ocr = QPushButton('自动识别刻度（空组）')
        self.btn_ocr.clicked.connect(self._request_ocr_calibration)
        self.action_ocr = self.btn_ocr
        self.btn_reference_x = QAction('引用共享 X 刻度…', self)
        self.btn_reference_x.triggered.connect(self._reference_x)
        self.action_smart_projection = axis_menu.addAction('查看智能定标复核图…', self._show_smart_projection)
        self.action_smart_projection.setVisible(False)
        self.btn_recompute = axis_menu.addAction('重新计算全部数据', self._recompute_all)
        self.btn_recompute.setVisible(False)
        self.btn_axis.setMenu(axis_menu)
        self.btn_add_tick = QPushButton("添加刻度")
        self.btn_add_tick.setToolTip("先选择右侧 X/Y 轴标签，再连续点击图中刻度并填值；切换标签可换轴，再次点击按钮或按 Esc 结束")
        self.btn_add_tick.setCheckable(True)
        self.btn_confirm = QPushButton("确认定标并取点")
        self.btn_view_existing = QPushButton('查看已有点和问题')
        self.btn_view_existing.clicked.connect(lambda: self.view_existing_requested.emit() if self.allow_scope_change() else None)
        self.btn_confirm_crop = QPushButton("确认取点范围")
        self.btn_confirm_crop.setCheckable(True)
        self.btn_confirm_crop.setStyleSheet("QPushButton:checked { background: #ffda9b; color: #402900; border: 2px solid #ba6300; }")
        self.btn_confirm_crop.setEnabled(False)
        self.btn_confirm_crop.setToolTip("在整张图中重新框选当前子图，或拖动橙色手柄微调。再次点击保存。")
        self.btn_confirm_secondary_region = QPushButton()
        self.btn_confirm_secondary_region.hide()
        self.btn_confirm_secondary_region.clicked.connect(self._confirm_secondary_region)
        self.btn_cancel_crop = QPushButton('取消调整')
        self.btn_cancel_crop.setEnabled(False)
        self.btn_cancel_crop.clicked.connect(self._cancel_region_edit)
        self.region_status = QLabel('取点范围：已确认')
        self.region_status.setWordWrap(True)
        self.region_status.setStyleSheet('font-size: 12px; color: palette(mid);')
        self.source_legend = QLabel(SOURCE_LEGEND_HTML, self)
        self.source_legend.setStyleSheet("font-size: 11px;")
        self.source_legend.hide()
        self.title.setToolTip(SOURCE_LEGEND_HTML)
        top.addWidget(self.btn_new_panel)
        self.btn_layout = QPushButton('识别并选择子图')
        self.btn_layout.hide()
        top.addWidget(self.btn_confirm_crop)
        top.addWidget(self.btn_confirm_secondary_region)
        top.addWidget(self.btn_cancel_crop)
        top.addWidget(self.btn_panel)
        top.addSpacing(12)
        self.chk_manual = QPushButton("人工定标")
        self.chk_manual.setCheckable(True)
        self.chk_manual.setToolTip("开启后清空本组 X/Y 定标；已有人工或确认点时保留旧组并另起新组。继续校正智能定标结果时保留候选刻度。关闭不会恢复已清空刻度，可用撤回恢复；取点方式单独选择。")
        self.chk_manual.toggled.connect(self._set_manual_calibration)
        # 图上刻度数值默认隐藏；按钮文字=下一步动作（显示中→'隐藏数值'）
        self.chk_labels = QPushButton("显示数值")
        self.chk_labels.setCheckable(True)
        self.chk_labels.setChecked(False)
        self.chk_labels.toggled.connect(self._toggle_tick_labels)
        self._hidden_controls = QWidget(self)
        self._hidden_controls.hide()
        for hidden in (self.chk_labels, self.btn_view_existing, self.btn_ocr):
            hidden.setParent(self._hidden_controls)
        self.action_labels = axis_menu.addAction('显示数值')
        self.action_labels.setCheckable(True)
        self.action_labels.toggled.connect(self.chk_labels.setChecked)
        self.chk_labels.toggled.connect(self.action_labels.setChecked)
        self.chk_labels.toggled.connect(lambda checked: self.action_labels.setText('隐藏数值' if checked else '显示数值'))
        layout.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        image_panel = QWidget()
        image_layout = QVBoxLayout(image_panel)
        image_layout.setContentsMargins(0, 0, 0, 0)
        image_layout.addWidget(self.title)
        image_layout.addWidget(self.region_status)
        self.image_view = ChartImageView()
        image_layout.addWidget(self.image_view, 1)
        splitter.addWidget(image_panel)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(4)
        self.axis_tools = QWidget()
        axis_actions = QHBoxLayout(self.axis_tools)
        axis_actions.setContentsMargins(0, 0, 0, 0)
        axis_actions.setSpacing(6)
        self.model_scope = QComboBox()
        self.model_scope.addItems(['当前轴：X', '本子图全部轴'])
        self.model_scope.setCurrentIndex(1)
        self.model_scope.currentIndexChanged.connect(self._refresh_model_scope)
        self.model_scope.hide()
        self.btn_model_calibrate = QPushButton()
        self.btn_model_calibrate.setText('智能定标')
        self.btn_model_calibrate.clicked.connect(self._request_smart_calibration)
        self.btn_model_calibrate.setToolTip('仅为当前子图生成智能定标候选；采用前保留旧结果，其他子图不变。不自动取点，可撤回或重做。')
        self.btn_model_calibrate.setMinimumHeight(self.btn_axis.sizeHint().height())
        self.btn_model_calibrate.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        axis_actions.addWidget(self.btn_model_calibrate)
        axis_actions.addWidget(self.chk_manual)
        axis_actions.addWidget(self.btn_add_tick)
        for button in (self.btn_model_calibrate, self.chk_manual, self.btn_add_tick):
            button.setMinimumWidth(96)
            button.setMinimumHeight(32)
        top.addWidget(self.axis_tools)
        top.addSpacing(12)
        top.addWidget(self.btn_axis)
        top.addStretch(1)
        self.btn_ocr.hide()
        self.btn_cancel_crop.hide()
        self.model_calibration_status = QLabel()
        self.model_calibration_status.setWordWrap(True)
        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.tabCloseRequested.connect(self._remove_axis)
        self.tabs.currentChanged.connect(self._axis_tab_changed)
        self._group_widgets: dict[str, dict] = {}
        right_layout.addWidget(self.tabs, 1)
        right_layout.addWidget(self.model_calibration_status)
        self.model_config_status = QLabel()
        self.model_config_status.setWordWrap(True)
        right_layout.addWidget(self.model_config_status)
        self.operation_status = QLabel()
        self.operation_status.setWordWrap(True)
        right_layout.addWidget(self.operation_status)
        self.retained_group_status = QLabel('原混合组及其数据仍保留并参与导出；请在子图管理中核对重复组，程序不会自动删除。')
        self.retained_group_status.setWordWrap(True)
        self.retained_group_status.hide()
        right_layout.addWidget(self.retained_group_status)

        self.conf_label = QLabel("-")
        self.conf_label.setWordWrap(True)
        right_layout.addWidget(self.conf_label)
        right_layout.addWidget(self.btn_confirm, alignment=Qt.AlignmentFlag.AlignRight)
        self.btn_confirm.setMinimumHeight(35)
        self.btn_confirm.setMinimumWidth(158)

        splitter.addWidget(right)
        # 【批次1b】工作图优先：图 68% / 表 32%，双不可折叠+最小宽保护
        _w = max(self.width(), 1000)
        splitter.setSizes([int(_w * 0.70), int(_w * 0.30)])
        splitter.setStretchFactor(0, 7)
        splitter.setStretchFactor(1, 3)
        # 【批次1d】最小宽下修（240/200）：360+280 在小窗口与父 splitter
        # 打架会造成视觉重叠；一个宽另一个窄由拖动本身保证
        self.image_view.setMinimumWidth(240)
        right.setMinimumWidth(200)
        splitter.setCollapsible(0, False)
        splitter.setCollapsible(1, False)
        layout.addWidget(splitter, stretch=1)

        self.btn_add_tick.toggled.connect(self._toggle_add_tick)
        self.image_view.clicked.connect(self._on_image_click)
        self.image_view.rubber_selected.connect(self._on_manual_panel_selected)
        from PySide6.QtGui import QShortcut, QKeySequence
        self._cancel_panel_shortcut = QShortcut(QKeySequence("Esc"), self)
        self._cancel_panel_shortcut.activated.connect(self._cancel_region_edit)
        self._cancel_panel_shortcut.activated.connect(lambda: self.btn_add_tick.setChecked(False))
        self.btn_confirm.clicked.connect(self.confirm_all)
        self.btn_confirm_crop.clicked.connect(self._confirm_crop_rect)

    def _on_tick_selection(self, group: AxisGroup) -> None:
        """选中刻度 → 图上画对应深红虚线（X 刻度=竖直线，Y 刻度=水平线）；
        取消选中 → 消失。多选支持（Excel 拖选）。"""
        refs = self._group_widgets.get(group.group_id)
        if refs is None or self._panel is None:
            return
        table: QTableWidget = refs["table"]
        rows = sorted({index.row() for index in table.selectedIndexes()})
        self._clear_guide_lines()
        for row in rows:
            if row >= len(refs["rows"]):
                continue
            tick = refs["rows"][row]
            if tick.pixel is None or tick.value is None or tick in group.draft_ticks:
                continue
            self._guide_lines.append(self.image_view.add_axis_guide(group.role, tick.pixel))

    def _center_tick(self, group, row):
        refs = self._group_widgets.get(group.group_id)
        if refs and 0 <= row < len(refs['rows']):
            tick = refs['rows'][row]
            for marker, owner, displayed in self._tick_markers:
                if owner is group and displayed is tick:
                    self.image_view.centerOn(marker.scenePos())
                    return

    def _clear_guide_lines(self) -> None:
        for line in getattr(self, "_guide_lines", []):
            try:
                self.image_view.scene().removeItem(line)
            except Exception:
                pass
        self._guide_lines = []

    # ------------------------------------------------------------------ 装载

    from app.gui.operation_status import overlay_operation_lock as _overlay_operation_lock

    @_overlay_operation_lock
    def load_panel(self, target: ExtractionTarget, panel: Panel, *, restore_snapshot=False) -> None:
        same_panel = self._panel is panel and self._target is target
        if not same_panel:
            self.finish_blank_edits()
        if not same_panel or restore_snapshot:
            self._reframe = None
            self._region_editing = False
            self._pending_panel = False
            self._leave_collection_draft()
            self._new_panel_rect = None
            self._pending_crop_rect = None
        self._target = target
        self._panel = panel
        self.retained_group_status.setVisible(any(p.panel_id == panel.collection.get('origin_panel_id') for p in target.panels))
        if not restore_snapshot:
            ensure_axes(panel)
        with QSignalBlocker(self.chk_manual):
            self.chk_manual.setChecked(is_manual(target, panel, 'calibration'))
        self._pending_click = None
        self.image_view.set_click_mode(False)
        self.image_view.set_rubber_mode(self.is_panel_reframing() or
                                        (self._pending_panel and self._new_panel_rect is None))
        self.btn_add_tick.setChecked(False)
        self.btn_add_tick.setText("添加刻度")
        self.btn_panel.setVisible(True)
        self.panel_selector.load(target, panel)
        image = self._engine.get_analysis_image(target)
        self._crop_rect_item = None
        self.image_view.set_image(image, key=f"axis/{target.target_id}/{panel.panel_id}")
        self.title.setText(
            f"XY 轴定标 — {target.caption[:40] or target.target_id} / Panel {panel.label}"
        )
        self._build_tabs()
        self._draw_ticks()
        self.refresh_model_calibration_status()
        self._refresh_region_controls()

    def refresh_model_calibration_status(self):
        from app.vlm.model_calibration import configuration_error
        from app.gui.panel_jobs import latest_model_status
        provider = getattr(self._engine, '_llm_config_provider', None)
        reason = configuration_error(provider() if provider else {})
        self.model_config_status.setText(reason)
        self.model_config_status.setVisible(bool(reason))
        from app.workbench.calibration_adoption import smart_status_message
        message = smart_status_message(self._panel) if self._panel else ''
        self.model_calibration_status.setText(message)
        self.btn_model_calibrate.setEnabled(not reason and self._panel is not None)
        self._refresh_model_scope()

    def _refresh_model_scope(self, *_):
        if not hasattr(self, 'tabs'):
            return
        index = self.tabs.currentIndex()
        groups = self._panel.axis_groups if self._panel else []
        name = (groups[index].role.upper() + ('（右）' if groups[index].side == 'right' else '')
                if 0 <= index < len(groups) else '未选择')
        self.model_scope.setItemText(0, '当前轴：' + name)
        self.btn_model_calibrate.setText('智能定标')

    def _request_smart_calibration(self):
        if self._target is None or self._panel is None or not self.allow_scope_change():
            return
        scope = tuple(self._panel.bbox_analysis)
        self.smart_calibration_requested.emit(self._target, scope)

    def _show_smart_projection(self):
        from app.workbench.smart_calibration import smart_state, calibration_digest, review_scope_text
        from app.vlm.calibration_context import SmartImageContext
        from app.vlm.calibration_review import smart_projection
        if self._panel is None:
            return
        state = smart_state(self._panel)
        if state.get('status') == 'failed':
            self._show_failed_smart_projection(state)
            return
        if state.get('status') not in ('reviewed', 'confirmed', 'human_edited'):
            self._page_status('当前子图尚无完成的智能定标复核图。')
            return
        if state.get('candidate_digest') != calibration_digest(self._panel):
            self._page_status('当前定标已经修改；旧模型复核不再代表当前结果，请按原人工流程核对。')
            return
        context = SmartImageContext(self._target, self._engine)
        overlay, _ = smart_projection(self._panel, context)
        dialog = QDialog(self)
        dialog.setWindowTitle(f'子图 {self._panel.label} · 智能定标反投影')
        layout = QVBoxLayout(dialog)
        explanation = QLabel(review_scope_text(self._panel) +
                             '\n只显示本次通过复核的轴。请对照原图核对红十字和刻度，可滚轮放大。')
        explanation.setTextFormat(Qt.TextFormat.PlainText)
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        view = ChartImageView(view_states=self.image_view.view_states)
        key = f"projection/{self._target.target_id}/{self._panel.panel_id}/{state['candidate_digest']}"
        view.set_image(overlay, key=key)
        layout.addWidget(view, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.resize(1000, 740)
        dialog.exec()

    def _show_failed_smart_projection(self, state):
        import hashlib
        import cv2
        import numpy as np
        from app.workbench.smart_calibration import failed_evidence_image
        from app.workbench.calibration_adoption import smart_status_message

        panel = self._panel
        failure = state.get('failure', {})
        roles = failure.get('images', {}).get('roles', [])
        if not roles:
            self._page_status('本次没有可查看的实发复核图。')
            return
        original = self._engine.get_analysis_image(self._target)
        if original is None:
            self._page_status('当前原图无法读取，无法核实争议图来源。')
            return
        image_id = hashlib.sha256(original.tobytes()).hexdigest()
        dialog = QDialog(self)
        dialog.setWindowTitle(f'子图 {panel.label} · 智能定标争议证据')
        layout = QVBoxLayout(dialog)
        status = QLabel(smart_status_message(panel))
        status.setWordWrap(True)
        layout.addWidget(status)
        choices = QComboBox()
        titles = dict(source_original='来源轴原图', source_text='来源文字',
                      current_original='当前轴原图', current_text='当前轴文字',
                      reference='实发反投影对照', overview='完整原图')
        for i, role in enumerate(roles, 1):
            choices.addItem(titles.get(role, f'实发图 {i}'))
        if 'reference' in roles:
            choices.setCurrentIndex(roles.index('reference'))
        layout.addWidget(choices)
        view = ChartImageView(view_states=self.image_view.view_states)
        layout.addWidget(view, 1)

        def show_image(index):
            try:
                data = failed_evidence_image(panel, image_id, index)
                decoded = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
                if decoded is None:
                    raise ValueError('实发复核图无法解码。')
            except ValueError as exc:
                view.set_image(None)
                status.setText(str(exc))
                self._page_status(str(exc))
                return
            digest = failure["images"]["sha256"][index]
            view.set_image(decoded, key=f"evidence/{self._target.target_id}/{panel.panel_id}/{digest}")
            status.setText(smart_status_message(panel))

        choices.currentIndexChanged.connect(show_image)
        show_image(choices.currentIndex())
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.resize(1000, 740)
        dialog.exec()

    def _request_model_calibration(self, *, all_axes=None):
        if self._panel is None or self._target is None:
            return
        from app.workbench.history import checkpoint
        import uuid
        project=project_for(self)
        if project is not None:
            checkpoint(project,'model.calibration.preflight','algorithm',{
                'task_id':uuid.uuid4().hex,'target_id':self._target.target_id,'panel_id':self._panel.panel_id,
                'request_sent':False,'pending_range':self.has_pending_region()},force=True)
            project._model_audit_dirty=True
        if self.has_pending_region() or self._panel.collection.get('needs_region'):
            self.model_calibration_status.setText('请先确认当前子图范围，再重新定标。')
            return
        groups = self._panel.axis_groups
        from app.vlm.model_calibration import scope_error
        try:
            reason = scope_error(self._target, self._panel, self._engine, project_for(self))
        except Exception:
            reason = '无法核对原图范围，请重新打开工程中的原文。'
        if reason:
            from app.vlm.calibration_layout import geometry_layout
            layout = geometry_layout(self._target, self._engine)
            if len(layout['panels']) < 2 or not self.receive_layout(self._target, self._panel, layout):
                self.model_calibration_status.setText(reason + ' 可使用“识别并选择子图”，或手动声明单图范围。')
                return
            groups = self._panel.axis_groups
        if all_axes is None:
            all_axes = self.model_scope.currentIndex() == 1
        index = self.tabs.currentIndex()
        selected = groups if all_axes else ([groups[index]] if 0 <= index < len(groups) else [])
        if not selected:
            self.model_calibration_status.setText('请先通过“增删坐标轴…”添加并选择需要定标的轴。')
            return
        self.btn_add_tick.setChecked(False)
        self.model_calibration_requested.emit(self._target, self._panel, [g.group_id for g in selected])

    def _request_layout(self):
        if not self.allow_scope_change() or self._panel is None:
            return
        self.layout_requested.emit(self._target, self._panel)

    def receive_layout(self, target, panel, layout):
        from copy import deepcopy
        from app.vlm.calibration_layout import preferred_candidate, adopt_structure
        if self._target is not target or self._panel is not panel or not self.allow_scope_change(): return False
        before = deepcopy(target.to_dict())
        chosen = self._choose_structure_candidate(layout, preferred_candidate(layout, panel.isolation_bbox))
        if not chosen: return False
        if self._target is not target or target.to_dict() != before:
            self.model_calibration_status.setText('选择期间图表已改变，请重新识别。'); return False
        self._begin_region_edit()
        try:
            with transaction(project_for(self), 'calibration.structure.select', 'human', {'target_id':target.target_id}):
                selected = adopt_structure(target, panel, layout, chosen, self._engine)
        except ValueError as exc:
            self.model_calibration_status.setText(str(exc)); return False
        self.load_panel(target, selected)
        self.panel_switch_requested.emit(target.panels.index(selected))
        self.model_calibration_status.setText('已选择独立子图，尚未定标或取点。请核对轴配置、共享来源后定标。')
        return True

    def _choose_structure_candidate(self, layout, preferred):
        dialog = QDialog(self); dialog.setWindowTitle('选择独立坐标系（原组数据保留）')
        content = QVBoxLayout(dialog)
        hint = QLabel('以下为结构候选。请对照原图确认所选子图及轴侧；共享关系仍须在定标时核对。')
        hint.setWordWrap(True); content.addWidget(hint)
        preview = ChartImageView(view_states=self.image_view.view_states)
        preview.set_image(self._engine.get_analysis_image(self._target),
                          key=f"structure/{self._target.target_id}/{self._panel.panel_id}")
        content.addWidget(preview, 1)
        choices = QComboBox(); choices.addItem('请选择坐标系', None)
        for row in layout['panels']: choices.addItem(row['label'], row['id'])
        content.addWidget(choices)
        detail = QLabel(); detail.setWordWrap(True); content.addWidget(detail)
        def show_choice():
            preview.clear_overlays()
            labels = {r['id']:r['label'] for r in layout['panels']}
            for row in layout['panels']:
                preview.add_rect(*row['bbox'],color='#c0392b' if row['id']==choices.currentData() else '#2980b9')
                if row['id']==choices.currentData():
                    axes='、'.join(a['role'].upper()+' '+{'bottom':'下','top':'上','left':'左','right':'右'}[a['side']] for a in row['axes'])
                    shared='、'.join(labels.get(s['source_id'],'未明确') for s in row.get('shared',[]))
                    detail.setText(f'轴：{axes}\n共享 X 候选：{shared or "未明确"}\n图例来源：{labels.get(row.get("legend_source"),"未明确")}\n'+'；'.join(row.get('uncertainties',[])))
        choices.currentIndexChanged.connect(show_choice); choices.setCurrentIndex(max(0,choices.findData(preferred))); show_choice()
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(lambda:dialog.accept() if choices.currentData() else None)
        buttons.rejected.connect(dialog.reject); content.addWidget(buttons)
        dialog.resize(900,700)
        return choices.currentData() if dialog.exec()==QDialog.DialogCode.Accepted else None

    def _request_ocr_calibration(self):
        if not self.allow_scope_change() or self._panel is None:
            return
        panel = self._panel
        if (panel.collection.get('needs_region') or any(s.points for s in panel.series)
                or any(g.ticks for g in panel.axis_groups)):
            self._page_status('自动识别仅用于没有刻度和数据点的空组；已有定标可继续人工编辑，重做请点击智能定标。')
            return
        self._page_status('正在自动识别当前空组刻度；不会取点。')
        self.panel_analysis_requested.emit(self._target, panel)

    def _review_calibration_candidates(self):
        if not self.allow_scope_change() or self._panel is None:return
        from copy import deepcopy
        from app.vlm.model_calibration import source_candidate,reuse_candidate
        from app.workbench.history import _merge_revision
        from PySide6.QtWidgets import QPlainTextEdit
        project,target,panel=project_for(self),self._target,self._panel
        records=[source_candidate(target,panel,self._engine)]+deepcopy(panel.collection.get('calibration_candidates_v1',[]))
        for event in (project.operation_history or {}).get('events',[]) if project else []:
            d=event.get('details',{})
            if (event.get('action')=='model.calibration.attempt' and d.get('panel_id')==panel.panel_id
                    and d.get('status') in ('completed','review_required') and d.get('candidate_source')):
                records.append(deepcopy(d['candidate_source']))
        dialog=QDialog(self);dialog.setWindowTitle('核对定标候选（取消即继续当前结果）');layout=QVBoxLayout(dialog)
        combo=QComboBox()
        names={'current':'当前有效结果','before_model':'模型重做前的结果','previous':'此前采用的结果','model_candidate':'模型候选'}
        for i,record in enumerate(records):combo.addItem(f'{i+1}. '+names.get(record['source'],'已有候选'))
        layout.addWidget(combo)
        preview = ChartImageView(view_states=self.image_view.view_states)
        preview.set_image(self._engine.get_analysis_image(target),
                          key=f"calibration-candidates/{target.target_id}/{panel.panel_id}")
        layout.addWidget(preview, 1)
        description=QPlainTextEdit();description.setReadOnly(True);description.setMaximumHeight(170);layout.addWidget(description)
        units=FillHandleTable(0,4);units.setHorizontalHeaderLabels(['轴','物理量原文','单位原文（无单位可留空）','已核对'])
        units.setMaximumHeight(130);layout.addWidget(units)
        check=QCheckBox('已对照原图核对刻度文字与位置、轴侧、共享来源及倍率；明确采用所选候选')
        layout.addWidget(check)
        note=QLabel('人工采用不代表模型复核成功。只更新所选轴；不清点、不切换取点方式、不自动取点。')
        note.setWordWrap(True);layout.addWidget(note)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Apply|QDialogButtonBox.StandardButton.Cancel)
        apply=buttons.button(QDialogButtonBox.StandardButton.Apply);apply.setEnabled(False)
        def enable():apply.setEnabled(check.isChecked() and all(units.item(i,3) is not None and units.item(i,3).checkState()==Qt.CheckState.Checked for i in range(units.rowCount())))
        def show():
            check.setChecked(False);preview.clear_overlays();preview.add_rect(*panel.bbox_analysis)
            record=records[combo.currentIndex()];axes=record['axes'];units.setRowCount(len(axes));texts=[]
            review=record.get('review',{})
            texts.append('复核：'+('自动各项完成，仍须原图核对' if review.get('status')=='complete' else '已有结果或自动复核未完成；本次采用依据为人工核对'))
            for i,g in enumerate(axes):
                name=g['role'].upper()+'（'+{'left':'左','right':'右','top':'上','bottom':'下'}[g['side']]+'）'
                item=QTableWidgetItem(name);item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable);units.setItem(i,0,item)
                units.setItem(i,1,QTableWidgetItem(g.get('label','')));units.setItem(i,2,QTableWidgetItem(g.get('unit','')))
                verified=QTableWidgetItem();verified.setFlags(Qt.ItemFlag.ItemIsEnabled|Qt.ItemFlag.ItemIsUserCheckable)
                verified.setCheckState(Qt.CheckState.Unchecked);units.setItem(i,3,verified)
                evidence=g.get('calibration_evidence',{});observed=evidence.get('unit_observation',{})
                texts.append(f'{name} · {g["model_type"]} · 倍率原文：{evidence.get("scale_note") or "未报告倍率"}')
                if observed:texts.append('单位观察：'+str(observed.get('text') or observed.get('reason') or observed.get('status'))+'；物理量观察：'+str(observed.get('metric_text') or '未读到'))
                if any(s.get('kind')=='shared' for s in evidence.get('sources',[])):texts.append('使用共享文字：请核对整图来源；位置仍为当前图刻度。')
                for tick in g.get('ticks',[]):
                    texts.append(f'  原文 {tick.get("text","")} → 解析值 {tick.get("value")}，像素 {tick.get("pixel")}')
                    if tick.get('pixel') is not None:preview.add_axis_guide(g['role'],tick['pixel'])
            description.setPlainText('\n'.join(texts));enable()
        combo.currentIndexChanged.connect(show);check.toggled.connect(enable);units.itemChanged.connect(lambda *_:enable())
        buttons.button(QDialogButtonBox.StandardButton.Apply).clicked.connect(dialog.accept);buttons.rejected.connect(dialog.reject);layout.addWidget(buttons)
        before=deepcopy(target.to_dict());show();dialog.resize(1000,850)
        if dialog.exec()!=QDialog.DialogCode.Accepted:return
        if self._target is not target or self._panel is not panel or project_for(self) is not project or target.to_dict()!=before:
            self.model_calibration_status.setText('核对期间工程已改变，请重新打开候选。');return
        record=deepcopy(records[combo.currentIndex()])
        for i,axis in enumerate(record['axes']):
            axis['label']=units.item(i,1).text().strip();axis['unit']=units.item(i,2).text().strip()
        try:revision=reuse_candidate(target,panel,self._engine,record)
        except ValueError as exc:self.model_calibration_status.setText(str(exc));return
        self._begin_region_edit()
        adopted_ids={g['group_id'] for g in record['axes']}
        with transaction(project,'calibration.source.adopt','human',{'target_id':target.target_id,'panel_id':panel.panel_id}):
            _merge_revision(panel,revision)
            from app.workbench.metric_units import set_manual_axis_unit
            for group in panel.axis_groups:
                if group.group_id in adopted_ids:
                    set_manual_axis_unit(target,panel,group,group.unit)
        self.recalculated.emit();self.load_panel(target,panel)
        self.model_calibration_status.setText('已按人工核对采用候选，点位与取点方式保留；未自动取点，可一次撤回。')

    def _choose_calibration_source(self):
        """Resolve a reference ambiguity without replacing ticks or starting a model."""
        from copy import deepcopy
        from app.vlm.calibration_context import CalibrationContext
        from app.gui.widgets.chart_image_view import ndarray_to_pixmap
        target,panel=self._target,self._panel
        if target is None or panel is None or not self.allow_scope_change():
            return
        index=self.tabs.currentIndex()
        if not 0<=index<len(panel.axis_groups):return
        group=panel.axis_groups[index]
        before=deepcopy(panel.to_dict())
        try:
            context=CalibrationContext(target,panel,group,self._engine)
        except ValueError as exc:
            self._page_status(str(exc));return
        sources=[s for s in context.sources if s['kind']=='shared']
        dialog=QDialog(self);dialog.setWindowTitle('指定 '+group.role.upper()+' 的共享来源')
        layout=QVBoxLayout(dialog)
        from app.workbench.smart_calibration import smart_state
        label=QLabel('核对红框中的标签是否供当前轴使用。保存选择只记录待采用来源，并使旧模型复核失效；现有刻度和点位保留。'
                     if smart_state(panel) else '核对红框中的标签是否供当前轴使用。保存选择只记录来源；随后点击“模型重新定标”。')
        label.setWordWrap(True);layout.addWidget(label)
        combo=QComboBox();combo.addItem('自动判断（取消指定）',None)
        selected=panel.collection.get('calibration_source_overrides',{}).get(group.group_id)
        for i,s in enumerate(sources,1):
            combo.addItem(f'来源 {i}：'+('本选图内' if s['origin_in_analysis']==[0,0] else '原文同页')+f'，{len(s["pairs"])} 个对应位置',s['id'])
            if selected==s['id']:combo.setCurrentIndex(i)
        layout.addWidget(combo)
        preview = FittedPixmapLabel()
        preview.setWordWrap(True)
        layout.addWidget(preview, 1)
        dialog.resize(850, 650)
        if not sources:
            label.setText('没有找到位置对应明确的共享来源。可通过“添加刻度”补充控制点。')
        def show_source():
            import cv2
            sid=combo.currentData()
            if not sid:
                preview.setText('自动判断仍需共享关系证据；存在多个来源时不会任意选择。');return
            image=context._source_images[sid].copy()
            for c in context.candidates:
                if c['source_id']==sid:
                    x1,y1,x2,y2=map(int,c['label_bbox']);cv2.rectangle(image,(x1,y1),(x2,y2),(0,0,255),2)
            pixmap=ndarray_to_pixmap(image)
            preview.setPixmap(pixmap)
        combo.currentIndexChanged.connect(show_source);show_source()
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Save|QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept);buttons.rejected.connect(dialog.reject);layout.addWidget(buttons)
        try:
            if not dialog.exec():return
            if self._target is not target or self._panel is not panel or panel.to_dict()!=before:
                self._page_status('选择期间数据已改变，请重新选择来源。');return
            self._apply_calibration_source(group.group_id,combo.currentData())
        finally:
            dialog.deleteLater()

    @tracked_action('axis.shared_source.choose','human')
    def _apply_calibration_source(self,group_id,source_id):
        choices=self._panel.collection.get('calibration_source_overrides',{})
        if choices.get(group_id)==source_id:return
        self.region_edit_started.emit(self._target,self._panel)
        choices=self._panel.collection.setdefault('calibration_source_overrides',{})
        if source_id:choices[group_id]=source_id
        else:choices.pop(group_id,None)
        if not choices:self._panel.collection.pop('calibration_source_overrides',None)
        from app.workbench.calibration_adoption import record_smart_source_choice, smart_status_message
        smart_choice = record_smart_source_choice(self._panel, group_id, source_id)
        self.recalculated.emit()
        if smart_choice:
            self.refresh_model_calibration_status()
            self._page_status(smart_status_message(self._panel))
        else:
            self._page_status('共享来源已指定，请点击“模型重新定标”；现有刻度和点位保留。' if source_id else '已恢复自动判断共享来源；现有刻度和点位保留。')

    def _reference_x(self):
        from copy import deepcopy
        from app.gui.dialogs.reference_x_dialog import ReferenceXDialog
        target, panel, document = self._target, self._panel, self._engine.document
        if panel is None or target is None or document is None or target.transform is None:
            self._page_status("请选定原文中的图和当前子图，再引用 X 刻度。")
            return
        if self.has_pending_region() or panel.collection.get("needs_region"):
            self._page_status("请先确认当前子图的绘图范围，再选择参考刻度。")
            return
        before = deepcopy((panel.to_dict(), target.transform))
        dialog = ReferenceXDialog(self._engine, target, panel, AXIS_TYPES, self)
        try:
            if not dialog.exec():
                return
            if (self._target is not target or self._panel is not panel or self._engine.document is not document
                    or not any(p is panel for p in target.panels) or (panel.to_dict(), target.transform) != before):
                self._page_status("选择期间子图已发生变化，请重新打开参考刻度。")
                return
            self._apply_reference_x(dialog.candidate, dialog.decimal_cells)
        finally:
            dialog.deleteLater()

    @tracked_action("axis.x.reference", "human")
    def _apply_reference_x(self, axis, decimals=()):
        from app.workbench.reference_axis import apply_reference_x
        try:
            apply_reference_x(self._panel, axis)
        except (ValueError, ArithmeticError) as exc:
            self._page_status(f"未应用参考刻度：{exc}")
            return
        for tick_id, field in decimals:
            mark_decimal_cell(self._panel, tick_id, field)
        self._pending_click = None
        self.btn_add_tick.setChecked(False)
        self._build_tabs()
        self.tabs.setCurrentIndex(self._panel.axis_groups.index(axis))
        self._draw_ticks()
        self.recalculated.emit()
        self._page_status(f"已用 {len(axis.ticks)} 个原文参考刻度更新当前子图的 X 定标。")

    def _start_manual_panel(self) -> None:
        self._start_box_selection(new_collection=False)

    def is_panel_reframing(self) -> bool:
        return self._reframe is not None

    def _panel_reframe_owner(self):
        target, panel = self._target, self._panel
        project = project_for(self)
        if (target is None or panel is None or target.kind != 'chart'
                or not any(p is panel for p in target.panels)
                or (project is not None and not any(t is target for t in project.targets))
                or not self.image_view.has_image()):
            return None
        from app.workbench.panel_reframe import panel_reframe_owner
        return panel_reframe_owner(project, target, panel, self.image_view.image_size())

    def _secondary_region_draft(self):
        if self._pending_panel:
            kind = 'collection' if self._collection_origin is not None else 'panel'
            rect = self._new_panel_rect
        elif self._pending_crop_rect is not None:
            kind = 'isolation'
            rect = self._pending_crop_rect
        else:
            return None
        return dict(kind=kind, rect=list(rect.getCoords()) if rect is not None else None,
                    editing=self._region_editing)

    def _clear_secondary_region(self):
        self._leave_collection_draft()
        self._pending_panel = False
        self._new_panel_rect = None
        self._pending_crop_rect = None
        self._region_editing = False

    def _restore_secondary_region(self, draft):
        if not isinstance(draft, dict):
            return
        kind, coords = draft.get('kind'), draft.get('rect')
        rect = None
        if coords is not None:
            try:
                left, top, right, bottom = self._engine._manual_panel_bounds(self._target, coords)
            except ValueError:
                return
            rect = QRectF(left, top, right - left, bottom - top)
        if kind in ('collection', 'panel'):
            self._pending_panel = True
            self._new_panel_rect = rect
            if kind == 'collection':
                self._collection_origin = (self._collection_region_owner(), self._panel._extract_revision)
            self.image_view.set_rubber_mode(rect is None)
        elif kind == 'isolation' and rect is not None:
            self._pending_crop_rect = rect
            self._region_editing = draft.get('editing') is True

    def begin_panel_reframe(self) -> bool:
        if self.is_panel_reframing():
            return True
        focused = QApplication.focusWidget()
        if focused is not None and self.tabs.isAncestorOf(focused):
            focused.clearFocus()  # Commit a typed cell through its own delegate and history action.
        owner = self._panel_reframe_owner()
        if owner is None:
            self._page_status('请先选中一个有原图的子图。')
            return False
        left, top, right, bottom = self._panel.bbox_analysis
        frame = QRectF(left, top, right - left, bottom - top).intersected(self.image_view.sceneRect())
        if frame.isEmpty():
            frame = self.image_view.sceneRect()
        self._reframe = dict(owner=owner, rect=list(frame.getCoords()), edited=False,
                             suspended=self._secondary_region_draft(), view_before=self.image_view.view_state())
        self._clear_secondary_region()
        self._crop_rect_item = None
        self._begin_region_edit()
        self.btn_add_tick.setChecked(False)
        self.image_view.set_click_mode(False)
        self.image_view.set_rubber_mode(True)
        self.image_view.reset_zoom()
        self._draw_ticks()
        self._refresh_region_controls()
        self.image_view.setFocus(Qt.OtherFocusReason)
        return True

    def panel_reframe_draft(self):
        if not self.is_panel_reframing():
            return None
        draft = deepcopy(self._reframe)
        # A save may run between press and release, including on a resize handle.
        if self._crop_rect_item is None:
            return draft
        rect = self.image_view.rubber_scene_rect()
        if rect is None:
            rect = self._crop_rect_item.rect()
        rect = rect.intersected(self.image_view.sceneRect())
        if not rect.isEmpty() and list(rect.getCoords()) != draft['rect']:
            draft.update(rect=list(rect.getCoords()), edited=True)
        return draft

    def restore_panel_reframe_draft(self, draft) -> bool:
        if (not isinstance(draft, dict) or not draft.get('owner')
                or draft['owner'] != self._panel_reframe_owner()):
            return False
        try:
            bounds = self._engine._manual_panel_bounds(self._target, draft.get('rect'))
        except ValueError:
            return False
        if not self.begin_panel_reframe():
            return False
        self._reframe.update(rect=list(bounds), edited=draft.get('edited') is True,
                             suspended=deepcopy(draft.get('suspended')))
        if isinstance(draft.get('view_before'), dict):
            self._reframe['view_before'] = deepcopy(draft['view_before'])
        self._draw_ticks()
        self._refresh_region_controls()
        return True

    def _finish_panel_reframe(self, committed):
        draft, self._reframe = self._reframe, None
        self.image_view.set_rubber_mode(False)
        if not committed and draft['owner'] == self._panel_reframe_owner():
            self._restore_secondary_region(draft.get('suspended'))
        self._draw_ticks()
        self._refresh_region_controls()
        self.image_view.restore_view(draft.get('view_before'))
        self.panel_reframe_finished.emit(committed)

    def _confirm_panel_reframe(self):
        draft = self.panel_reframe_draft()
        if draft['owner'] != self._panel_reframe_owner():
            self._page_status('原子图或图像范围已改变，请重新选择子图。')
            self._finish_panel_reframe(False)
            return
        if not draft['edited']:
            self._finish_panel_reframe(False)
            return
        owner = draft['owner']
        details = dict(target_id=owner['target_id'], panel_id=owner['panel_id'], bounds=draft['rect'])
        with transaction(project_for(self), 'panel.reframe', 'human', details):
            try:
                changed = self._engine.reframe_panel(self._target, self._panel, draft['rect'])
            except ValueError as exc:
                self.region_status.setText(f'范围未保存：{exc}')
                return
        if changed:
            self._page_status('当前子图的新范围已保存，已有刻度和数据已保留。')
            self.refresh_model_calibration_status()
        self._finish_panel_reframe(changed)

    def select_new_collection_region(self) -> None:
        if self._collection_origin is None:
            self._start_box_selection(new_collection=True)

    def _leave_collection_draft(self):
        if self._collection_origin is not None:
            self._collection_origin = None
            self.tabs.setEnabled(True)

    def _collection_region_owner(self):
        from app.workbench.panel_reframe import region_owner
        return region_owner(self._target, self._panel, self.image_view.image_size())

    def collection_region_draft(self):
        if self._collection_origin is None:
            return None
        rect = self._new_panel_rect
        return dict(owner=self._collection_origin[0], rect=list(rect.getCoords()) if rect is not None else None)

    def restore_collection_region(self, draft):
        if not isinstance(draft, dict) or draft.get('owner') != self._collection_region_owner():
            self._page_status('原采集组或图像范围已改变，请重新框选新一组。')
            return
        self.select_new_collection_region()
        coords = draft.get('rect')
        if isinstance(coords, list) and len(coords) == 4:
            self._on_manual_panel_selected(*coords)

    def _start_box_selection(self, *, new_collection):
        if self._target is None or self._panel is None:
            return
        if not self.allow_scope_change():
            return
        self._begin_region_edit()
        if new_collection:
            self._collection_origin = (self._collection_region_owner(), self._panel._extract_revision)
            self.tabs.setEnabled(False)
        self.btn_add_tick.setChecked(False)
        self.image_view.set_click_mode(False)
        self._pending_panel = True
        self._new_panel_rect = None
        self.image_view.clear_overlays()
        self._crop_rect_item = None
        self._tick_markers = []
        self._guide_lines = []
        self.image_view.set_rubber_mode(True)
        self._refresh_region_controls()
        if new_collection:
            self.region_status.setText('新一组定标：请直接拖框选择范围，包含轴和刻度文字，确认后建立新组。')
        else:
            self.region_status.setText('子图范围：请框选一个完整子图，包含该图的轴和刻度文字；共享 X 标签可在框外。')

    def _on_manual_panel_selected(self, x1, y1, x2, y2) -> None:
        if self.is_panel_reframing():
            rect = QRectF(x1, y1, x2-x1, y2-y1).normalized().intersected(self.image_view.sceneRect())
            if not rect.isEmpty():
                self._on_crop_edited(rect)
            return
        if not self._pending_panel or self._target is None:
            return
        try:
            self._engine._manual_panel_bounds(self._target, (x1, y1, x2, y2))
        except ValueError as exc:
            self.region_status.setText(str(exc))
            return
        self._new_panel_rect = QRectF(x1, y1, x2-x1, y2-y1)
        self.image_view.set_rubber_mode(False)
        self._draw_ticks()
        self._refresh_region_controls()

    def _begin_region_edit(self):
        if self._target is not None and self._panel is not None:
            self._panel._extract_revision = getattr(self._panel, '_extract_revision', 0) + 1
            self.region_edit_started.emit(self._target, self._panel)

    def has_pending_region(self):
        return self.is_panel_reframing() or self._pending_panel or self._pending_crop_rect is not None

    def allow_scope_change(self):
        if not self.has_pending_region():
            return True
        self.region_status.setText('范围尚未确认：请先确认范围或取消调整，再切换子图或继续操作。')
        if self._target is not None:
            self.panel_selector.load(self._target, self._panel)
        return False

    def _cancel_region_edit(self):
        if self.is_panel_reframing():
            self._finish_panel_reframe(False)
            return
        self._clear_secondary_region()
        self.image_view.set_rubber_mode(False)
        self._draw_ticks()
        self._refresh_region_controls()

    @_overlay_operation_lock
    def _refresh_region_controls(self):
        panel = self._panel
        reframing = self.is_panel_reframing()
        editing = self.has_pending_region()
        self.btn_confirm_crop.setChecked(reframing)
        self.btn_confirm_crop.setEnabled(self._panel_reframe_owner() is not None)
        self.btn_confirm_secondary_region.setVisible(editing and not reframing)
        self.btn_confirm_secondary_region.setEnabled(not self._pending_panel or self._new_panel_rect is not None)
        self.btn_confirm_secondary_region.setText(
            '确认新一组范围' if self._collection_origin is not None else
            '确认新增子图' if self._pending_panel else '确认取点区域')
        self.action_isolation.setEnabled(panel is not None and self.image_view.has_image()
                                         and not reframing and not self._pending_panel and not self._region_editing)
        self.btn_add_tick.setEnabled(not editing)
        self.btn_cancel_crop.setEnabled(editing)
        self.btn_cancel_crop.setVisible(editing)
        self.tabs.setEnabled(not reframing and self._collection_origin is None)
        if panel is None:
            return
        needs_range = needs_point_region(panel, self._target)
        pending = bool(panel.collection.get('range_reextract_pending'))
        self._refresh_continue_action()
        if reframing:
            message = '在整张图中拖出当前子图的新范围，包含轴和刻度文字。橙色手柄可微调，再点“确认取点范围”保存。'
        elif self._pending_panel:
            message = self.btn_confirm_secondary_region.text() + '前可框选范围或微调橙色手柄。'
        elif self._pending_crop_rect is not None:
            message = ('蓝框标出当前定标对象。在蓝框内调整橙框，点击“确认取点区域”保存。' if self._region_editing else
                       '已恢复取点区域草稿。点击“确认取点区域”保存，或点击“取消调整”放弃草稿。')
        elif pending:
            message = '已保存范围。完成定标后可按新范围取点。'
        elif needs_range:
            message = '可直接按有效的 X/Y 定标进入取点页。需要限定自动搜索区域时，点击“确认取点范围”。'
        else:
            message = '当前子图范围已确认。'
        self.region_status.setText(message)
        self.action_ocr.setEnabled(not needs_range and not self._pending_panel and not reframing and not any(s.points for s in panel.series)
                                  and not any(g.ticks for g in panel.axis_groups))
        self.region_status.setVisible(needs_range or editing or pending)
        self.title.setToolTip(self.region_status.text() + '\n' + SOURCE_LEGEND_HTML)

    def _refresh_continue_action(self):
        panel = self._panel
        if panel is None:
            self.btn_confirm.setEnabled(False)
            return
        pending = bool(panel.collection.get('range_reextract_pending'))
        if is_manual(self._target, panel, 'points') or panel.collection.get('points_user_emptied'):
            text = '进入取点页'
        elif any(s.points for s in panel.series):
            text = '按新范围重新取点' if pending else '查看取点结果'
        else:
            text = '确认定标并取点'
        self.btn_confirm.setText('使用已保存的定标进入取点' if self.has_pending_region() else text)
        reason = point_calibration_error(panel)
        if reason:
            self.btn_confirm.setText('请先完成定标')
        self.btn_view_existing.setVisible(any(s.points for s in panel.series))
        self.btn_view_existing.setEnabled(not self.has_pending_region())
        self.btn_confirm.setEnabled(not reason)
        self.conf_label.setText('待定标：' + reason if reason else 'X/Y 定标有效。')

    @tracked_action("panel.label.edit", "human")
    def _rename_manual_panel(self) -> None:
        if not self.allow_scope_change():
            return
        if self._target is None:
            return
        from PySide6.QtWidgets import QInputDialog
        label, ok = QInputDialog.getText(self, "子图改名", "子图名称：", text=self._panel.label)
        if ok and label.strip():
            self._panel.label = label.strip()
            self.load_panel(self._target, self._panel)
            self.recalculated.emit()

    def _delete_manual_panel(self) -> None:
        target, panel = self._target, self._panel
        if target is None or not any(p is panel for p in target.panels):
            return
        if self._delete_panel is not None:
            self._delete_panel(target, panel)
        elif self.allow_scope_change() and self.confirm_panel_deletion(target, panel):
            self._remove_current_panel(target, panel)

    def confirm_panel_deletion(self, target, panel, *, removes_target=False) -> bool:
        from copy import deepcopy
        from app.workbench.reference_axis import plot_box

        # A worker may finish while the confirmation dialog runs its event loop.
        before = deepcopy(panel.to_dict())
        index = target.panels.index(panel)
        x1, y1, x2, y2 = plot_box(panel)
        view = self.image_view
        rect = QRectF(x1, y1, x2 - x1, y2 - y1)
        self._clear_guide_lines()
        outline = view.add_rect(x1, y1, x2, y2, color="#c00000")
        pen = outline.pen()
        pen.setCosmetic(True)
        outline.setPen(pen)
        outline.setZValue(31)
        preview = [outline]
        count = sum(len(series.points) for series in panel.series)
        for group in panel.axis_groups:
            for tick in group.ticks:
                if tick.pixel is not None:
                    preview.append(view.add_axis_guide(group.role, tick.pixel, bounds=rect))
        try:
            box = QMessageBox(self)
            box.setWindowTitle("删除当前子图")
            box.setText(f"确认删除第 {target.page_no} 页 {display_identity(target)} 的子图 "
                        f"{index + 1}/{len(target.panels)}（{panel.label}）？")
            ticks = sum(len(group.ticks) for group in panel.axis_groups)
            scope = "当前是最后一个子图，所属框选目标也会移除。" if removes_target else ""
            box.setInformativeText(f"红框标出当前子图，红线标出其已有定标。将移除该子图的 {ticks} 个刻度和 {count} 个数据点。{scope}可撤回。")
            confirm = box.addButton("确认删除", QMessageBox.ButtonRole.DestructiveRole)
            cancel = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(cancel)
            box.setEscapeButton(cancel)
            # The fixed-size confirmation places its image beside its text.
            # Reserve the real text/button space on this screen before rendering.
            box.ensurePolished()
            available = box.screen().availableGeometry().size()
            chrome = box.layout().sizeHint()
            remaining = available - chrome
            # Qt wraps the message on smaller screens. Keep room for its image
            # when the unwrapped size hint exceeds the screen width.
            remaining.setWidth(max(available.width() // 2, remaining.width()))
            remaining.setHeight(max(available.height() // 2, remaining.height()))
            room = view.viewport().size().boundedTo(remaining)
            if not room.isEmpty():
                size = view.sceneRect().size().toSize().scaled(room, Qt.KeepAspectRatio)
                ratio = box.devicePixelRatioF()
                pixmap = QPixmap(size * ratio)
                pixmap.setDevicePixelRatio(ratio)
                pixmap.fill(Qt.white)
                with QPainter(pixmap) as painter:
                    view.scene().render(painter, QRectF(0, 0, size.width(), size.height()),
                                        view.sceneRect())
                box.setIconPixmap(pixmap)
            box.exec()
            accepted = box.clickedButton() is confirm
        finally:
            live_items = set(view.scene().items())
            for item in preview:
                if item in live_items:
                    view.scene().removeItem(item)
            if self._panel is panel and 0 <= self.tabs.currentIndex() < len(panel.axis_groups):
                self._on_tick_selection(panel.axis_groups[self.tabs.currentIndex()])
        if not accepted:
            return False
        if (self._target is not target or self._panel is not panel
                or not any(p is panel for p in target.panels) or panel.to_dict() != before):
            self._page_status("确认期间子图已变化，请重新核对后删除。")
            return False
        return True

    @tracked_action("panel.manual.delete", "human")
    def _remove_current_panel(self, target, panel):
        index = target.panels.index(panel)
        target.remove_panel(panel)
        index = min(index, len(target.panels) - 1)
        if index >= 0:
            self.load_panel(target, target.panels[index], restore_snapshot=True)
        else:
            self._panel = None
            self.btn_add_tick.setChecked(False)
            self.tabs.clear()
            self._group_widgets.clear()
            self.image_view.clear_overlays()
            self.panel_selector.load(target)
        self.panel_switch_requested.emit(index)
        self.recalculated.emit()

    @tracked_action("axis.add", "human")
    def _add_axis(self) -> None:
        panel = self._panel
        if panel is None or not self.allow_scope_change():
            return
        choices = [("X 轴", "x", "bottom"), ("Y1（左）", "y", "left"), ("Y2（右）", "y", "right")]
        choices = [(name, role, side) for name, role, side in choices
                   if self._panel.group(role, side if role == "y" else None) is None]
        if not choices:
            self._page_status("X、左 Y、右 Y 轴已存在，请在对应标签页编辑")
            return
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getItem(self, "添加坐标轴", "轴：", [c[0] for c in choices], 0, False)
        if not ok or self._panel is not panel or not self.allow_scope_change():
            return
        _, role, side = next(c for c in choices if c[0] == name)
        if panel.group(role, side if role == "y" else None) is not None:
            return
        group = AxisGroup(role=role, side=side, manual_model_type="linear")
        removed = self._panel.collection.get('removed_axis_slots', {})
        previous_id = removed.pop(axis_slot(role, side), None)
        if previous_id:
            group.group_id = previous_id
            group.calibration_cleared = True
        if not removed:
            self._panel.collection.pop('removed_axis_slots', None)
        self._panel.axis_groups.append(group)
        self._build_tabs()
        self.tabs.setCurrentIndex(len(self._panel.axis_groups) - 1)
        self._draw_ticks()
        self.recalculated.emit()

    @tracked_action("axis.remove", "human")
    def _remove_axis(self, index):
        panel = self._panel
        if panel is None or not 0 <= index < len(panel.axis_groups) or not self.allow_scope_change():
            return
        group = panel.axis_groups[index]
        name = self.tabs.tabText(index)
        selected = self.tabs.currentIndex()
        remove_panel_axis(panel, group)
        self._blank_rows.pop(group.group_id, None)
        self._blank_columns.pop(group.group_id, None)
        self._build_tabs()
        self.tabs.setCurrentIndex(min(selected - (index < selected), self.tabs.count() - 1))
        self._draw_ticks()
        self.recalculated.emit()
        self._page_status(f'已删除 {name}。原有点已保留，可用 Ctrl+Z 撤回。')

    @tracked_action("axis.delete", "human")
    def _delete_axis(self) -> None:
        if not self.allow_scope_change():
            return
        index = self.tabs.currentIndex()
        if self._panel is None or not 0 <= index < len(self._panel.axis_groups):
            return
        group = self._panel.axis_groups[index]
        clear_axis(group)
        self._panel.points_need_reextract = True
        self._recompute_points_only(group)
        self._populate_tables(group)
        self._draw_ticks()
        self.recalculated.emit()

    @tracked_action("axis.manual.takeover", "human")
    def _set_manual_calibration(self, enabled):
        if self._panel is None or self._target is None:
            return
        if not self.allow_scope_change():
            with QSignalBlocker(self.chk_manual):
                self.chk_manual.setChecked(is_manual(self._target, self._panel, 'calibration'))
            return
        from app.workbench.smart_calibration import smart_state
        if smart_state(self._panel):
            # Continuing a reviewed smart calibration does not enter the
            # ordinary clear-and-redo path, even when measured points exist.
            with transaction(project_for(self), 'axis.manual.continue', 'human'):
                self._panel.calibration_mode = 'manual' if enabled else 'auto'
                from app.workbench.calibration_adoption import invalidate
                if project_for(self) is not None:
                    invalidate(project_for(self), self._target)
            self.load_panel(self._target, self._panel)
            self.recalculated.emit()
            self.btn_add_tick.setChecked(enabled)
            return
        if enabled and has_collected_points(self._panel):
            self.start_new_collection(('x', 'y'))
        set_manual_calibration(self._target, self._panel, enabled)
        self.load_panel(self._target, self._panel)
        self.recalculated.emit()
        self.btn_add_tick.setChecked(enabled)

    @tracked_action('collection.begin', 'human')
    def start_new_collection(self, clear_roles=('x', 'y')):
        if self._panel is None or self._target is None:
            return
        if not self.allow_scope_change():
            return
        previous = self._panel
        panel = begin_collection(self._target, previous, clear_roles)
        if panel is previous:
            return
        self.load_panel(self._target, panel)
        self.panel_switch_requested.emit(self._target.panels.index(panel))
        self._page_status('已进入新一组。请调整子图范围（含轴和刻度文字），'
                          '确认后明确选择智能定标或人工添加刻度。', 8000)

    def _tick_menu(self, group, position):
        table = self._group_widgets[group.group_id]['table']
        index = table.indexAt(position)
        if index.isValid() and not table.selectionModel().isSelected(index):
            table.setCurrentCell(index.row(), index.column())
        menu = QMenu(table)
        table.add_decimal_action(menu, lambda: self._format_selected_decimals(group))
        table.add_clipboard_actions(menu)
        row = index.row() if index.isValid() else table.rowCount()
        column = table.horizontalHeader().visualIndex(index.column()) if index.isValid() else table.columnCount()
        menu.addAction('在上方插入行', lambda: self._insert_tick_row(group, row))
        menu.addAction('在下方插入行', lambda: self._insert_tick_row(group, row + 1))
        menu.addAction('在左侧插入列', lambda: self._prompt_tick_column(group, column))
        menu.addAction('在右侧插入列', lambda: self._prompt_tick_column(group, column + 1))
        fields = self._group_widgets[group.group_id]['fields']
        if index.isValid():
            for field, name in (('pixel','像素'),('value','刻度值')):
                if field not in fields:
                    menu.addAction(f'填写本行{name}…', lambda checked=False, f=field: self._first_tick_input(group, row, f))
        menu.addSeparator()
        menu.addAction('清空所选内容', lambda: self._clear_selected(group))
        for name, role, side in (('X 轴', 'x', 'bottom'), ('Y1（左）', 'y', 'left'), ('Y2（右）', 'y', 'right')):
            if (group.role, group.side) == (role, side) or (group.role == role == 'x'):
                continue
            action = menu.addAction('选中行切换为 ' + name,
                lambda _=False, r=role, s=side: self._move_selected_ticks(group, r, s))
            action.setEnabled(bool(table.selectedIndexes()))
        menu.exec(table.viewport().mapToGlobal(position))

    def finish_blank_edits(self):
        from app.workbench.point_rows import compact_tick_rows
        edited_groups = self._blank_rows.keys() | self._blank_columns.keys()
        if not edited_groups or self._panel is None:
            return 0
        count = sum(compact_tick_rows(group) for group in self._panel.axis_groups
                    if group.group_id in edited_groups)
        self._blank_rows.clear()
        self._blank_columns.clear()
        if getattr(self, '_group_widgets', None):
            self._populate_tables()
        return count

    @tracked_action('axis.table.row.insert', 'human')
    def _insert_tick_row(self, group, index):
        rows = list(self._group_widgets[group.group_id]['rows'])
        tick = AxisTick(pixel=None, value=None, source='manual')
        rows.insert(index, tick)
        group.table_row_order = [t.tick_id for t in rows]
        group.draft_ticks.append(tick)
        self._blank_rows.setdefault(group.group_id, set()).add(tick.tick_id)
        self._populate_tables(group)
        self._select_tick(group, tick)

    @tracked_action('axis.tick.edit', 'human')
    def _first_tick_input(self, group, row, field):
        text, ok = QInputDialog.getText(self, '填写定标输入', '像素：' if field == 'pixel' else '刻度值：')
        if ok and text.strip():
            self._store_first_tick_input(group, self._group_widgets[group.group_id]['rows'][row], field, text)

    def _store_first_tick_input(self, group, tick, field, text):
        if field in group.deleted_table_fields:
            group.deleted_table_fields.remove(field)
        refs = self._group_widgets[group.group_id]
        refs['entry_field'] = field
        try:
            self._populate_tables(group)
            self._edit_tick_cells(group, [(refs['rows'].index(tick), refs['fields'].index(field), text)], single=False)
        finally:
            refs.pop('entry_field', None)
        self._populate_tables(group)
        self._select_tick(group, tick)

    def _prompt_tick_column(self, group, position):
        title, ok = QInputDialog.getText(self, '插入列', '列名')
        if ok:
            self._insert_tick_column(group, position, title)

    @tracked_action('axis.table.column.insert', 'human')
    def _insert_tick_column(self, group, position, title):
        if not title.strip():
            return
        key = uuid4().hex
        self._blank_columns.setdefault(group.group_id, set()).add(key)
        group.table_columns.append({'id': key, 'name': title, 'position': position})
        self._populate_tables(group)

    @tracked_action("axis.tick.reassign", "human")
    def _move_selected_ticks(self, group, role, side):
        table = self._group_widgets[group.group_id]['table']
        rows = sorted({i.row() for i in table.selectedIndexes()})
        displayed = self._group_widgets[group.group_id]["rows"]
        moved = [displayed[row] for row in rows if displayed[row] in group.ticks]
        if not moved:
            return
        destination = self._panel.group(role, side if role == 'y' else '')
        if destination is group:
            return
        if destination is None:
            destination = AxisGroup(role=role, side=side, manual_model_type='linear')
            self._panel.axis_groups.append(destination)
        import copy
        present = {c['id'] for c in destination.table_columns}
        for col in group.table_columns:
            if col['id'] not in present and any(col['id'] in tick.inputs for tick in moved):
                destination.table_columns.append(copy.deepcopy(col))
        for tick in moved:
            group.ticks.remove(tick)
            group.reference_page_ticks.pop(tick.tick_id, None)
            if group.role != role:
                tick.inputs.pop('pixel', None)
                tick.pixel = tick.image_position[0 if role == 'x' else 1] if tick.image_position else None
            tick.mark_manual("pixel")
            destination.ticks.append(tick)
        group.calibration_cleared = destination.calibration_cleared = True
        self._engine.recalc.refit_axis_group(group)
        self._engine.recalc.refit_axis_group(destination)
        self._panel.points_need_reextract = True
        self._recompute_points_only(group)
        self._recompute_points_only(destination)
        self._build_tabs()
        self.tabs.setCurrentIndex(self._panel.axis_groups.index(destination))
        self._draw_ticks()
        if any(t.pixel is None for t in moved):
            self._page_status("已切换轴并保留数值；旧记录缺少另一方向位置，请补填像素或重新添加刻度")
        self.recalculated.emit()

    def _build_tabs(self) -> None:
        self.btn_add_tick.setChecked(False)
        previous_pages = [self.tabs.widget(i) for i in range(self.tabs.count())]
        self.tabs.clear()
        for page in previous_pages:
            page.deleteLater()
        self._group_widgets = {}
        for group in self._panel.axis_groups:
            name = {"x": "X 轴", "y": "Y1（左）" if group.side == "left" else "Y2（右）"}[group.role] \
                if group.role == "y" else "X 轴"
            page = QWidget()
            page_layout = QVBoxLayout(page)

            table = EditableTable(0, 5, fill_writer=lambda cells, g=group: self._fill_ticks(g, cells))
            table.setItemDelegate(PointSelectionDelegate(table))
            table.currentCellChanged.connect(lambda *_, t=table: t.viewport().update())
            table.itemSelectionChanged.connect(table.viewport().update)
            table.cellClicked.connect(lambda row, col, g=group: self._center_tick(g, row))
            table.paste_requested.connect(lambda cells, g=group: self._paste_ticks(g, cells))
            table.clear_requested.connect(lambda g=group: self._clear_selected(g))
            table.set_structure_delete_handler(lambda kind, indices, g=group: self._delete_tick_selection(g, kind, indices))
            table.horizontalHeader().setContextMenuPolicy(Qt.CustomContextMenu)
            table.horizontalHeader().customContextMenuRequested.connect(
                lambda pos, t=table, g=group: t.clear_column_menu(pos, lambda: self._format_selected_decimals(g)))
            table.setContextMenuPolicy(Qt.CustomContextMenu)
            table.customContextMenuRequested.connect(lambda position, g=group: self._tick_menu(g, position))
            table.setHorizontalHeaderLabels(TICK_HEADERS)
            table.horizontalHeader().setStretchLastSection(True)
            # Excel 式选择：单点击单元格 / 拖动多选（第二类反馈）；
            # 【GUI 修复】单击选中即进入编辑（用户预期"点数值就能改"）
            table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectItems)
            table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
            table.setEditTriggers(
                QTableWidget.EditTrigger.AnyKeyPressed
                | QTableWidget.EditTrigger.DoubleClicked
                | QTableWidget.EditTrigger.EditKeyPressed)
            table.itemSelectionChanged.connect(
                lambda g=group: self._on_tick_selection(g))
            page_layout.addWidget(table)

            form = QFormLayout()
            model_combo = QComboBox()
            model_combo.addItems(AXIS_TYPES)
            label_edit = QPushButton("编辑标签/单位…", page)
            form.addRow("坐标类型：", model_combo)
            label_edit.hide()
            page_layout.insertLayout(0, form)

            btn_refit = QPushButton("重新拟合（应用以上修改）", page)
            btn_refit.hide()

            conf = QLabel("-")
            conf.setWordWrap(True)
            page_layout.addWidget(conf)

            self.tabs.addTab(page, name)
            widget_refs = {
                "table": table, "model_combo": model_combo,
                "btn_refit": btn_refit, "conf": conf, "label_edit": label_edit,
                "group": group,
            }
            self._group_widgets[group.group_id] = widget_refs

            btn_refit.clicked.connect(lambda _=False, g=group: self._manual_refit(g))
            table.itemChanged.connect(
                lambda item, g=group: self._on_table_edit(g, item))
            label_edit.clicked.connect(lambda _=False, g=group: self._edit_label(g))
            model_combo.textActivated.connect(
                lambda text, g=group: self._set_model_type(g, text))

        self._populate_tables()
        self._axis_tab_changed(self.tabs.currentIndex())

    def _populate_tables(self, group: Optional[AxisGroup] = None) -> None:
        for refs in self._group_widgets.values():
            axis_group = refs["group"]
            if group is not None and axis_group is not group:
                continue
            table: QTableWidget = refs["table"]
            # Keep row ownership when a tick crosses another tick during editing.
            selected = {(item.data(Qt.UserRole), item.column()) for item in table.selectedItems()}
            current = table.currentItem()
            current_id = current.data(Qt.UserRole) if current else None
            current_column = current.column() if current is not None else 0
            scroll = table.verticalScrollBar().value()
            table.blockSignals(True)
            # Display order must not rewrite another saved axis when rebuilding the tabs.
            ticks = ordered_ticks(axis_group.ticks) + axis_group.draft_ticks
            if axis_group.table_row_order:
                rank = {key: i for i, key in enumerate(axis_group.table_row_order)}
                ticks.sort(key=lambda t: rank.get(t.tick_id, len(rank)))
            refs["rows"] = ticks
            from app.workbench.point_rows import has_cell_value
            populated = {f for tick in ticks for f, v in tick.inputs.items() if has_cell_value(v)}
            populated.update(f for f in ('pixel','value') if any(getattr(t, f) is not None for t in ticks))
            if any(t.text.strip() for t in ticks):
                populated.add('value')
            if ticks:
                populated.update(('number','source','remove'))
            populated.add(refs.get('entry_field'))
            populated.update(self._blank_columns.get(axis_group.group_id, ()))
            if self._blank_rows.get(axis_group.group_id):
                populated.update(('pixel', 'value'))
            columns = [(key, name) for key, name in zip(TICK_FIELDS, TICK_HEADERS)
                       if key not in axis_group.deleted_table_fields and key in populated]
            for spec in axis_group.table_columns:
                if spec['id'] in populated:
                    columns.insert(spec['position'], (spec['id'], spec['name']))
            fields = refs['fields'] = [key for key, name in columns]
            table.setRowCount(0)
            table.setColumnCount(len(fields))
            table.setHorizontalHeaderLabels([name for _, name in columns])
            for index, tick in enumerate(ticks):
                row = table.rowCount()
                table.insertRow(row)
                for col, field in enumerate(fields):
                    item = QTableWidgetItem()
                    item.setData(Qt.UserRole, tick.tick_id)
                    if field in ('number', 'source', 'remove'):
                        item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                    table.setItem(row, col, item)
                self._write_tick_row(refs, row, tick)
            for row, tick in enumerate(ticks):
                if tick.tick_id == current_id:
                    table.setCurrentCell(row, current_column)
            table.clearSelection()
            for row, tick in enumerate(ticks):
                for column in range(table.columnCount()):
                    if table.item(row, column) and (tick.tick_id, column) in selected:
                        table.item(row, column).setSelected(True)
            table.verticalScrollBar().setValue(scroll)
            table.blockSignals(False)
            with QSignalBlocker(refs["model_combo"]):
                refs["model_combo"].setCurrentText(axis_group.manual_model_type or axis_group.model_type)
            self._refresh_group_status(refs)

    # ------------------------------------------------------------------ 可视化

    def _toggle_tick_labels(self, checked: bool) -> None:
        self.chk_labels.setText("隐藏数值" if checked else "显示数值")
        self._draw_ticks()

    def _draw_ticks(self) -> None:
        from app.gui.widgets.chart_image_view import MovableMarker

        self.image_view.clear_overlays()
        self._crop_rect_item = None
        self._guide_lines = []
        self._tick_markers: list[tuple[MovableMarker, AxisGroup, AxisTick]] = []
        if self.is_panel_reframing():
            self._draw_scope_boundary()
            self._draw_isolation_rect(reset_pending=False)
            self._refresh_continue_action()
            return
        if self._collection_origin is not None or (self._pending_panel and self._new_panel_rect is None):
            # The source ticks must not become draggable while defining a different group.
            if self._new_panel_rect is not None:
                self._draw_isolation_rect(reset_pending=False)
            self._refresh_continue_action()
            return
        if self._panel is not None:
            self._draw_scope_boundary()
            for group in self._panel.axis_groups:
                base = TICK_COLORS.get(group.side if group.role == "y" else "x", "#333")
                for tick in group.ticks:
                    if tick.pixel is None or tick.value is None:
                        continue
                    # 【V4 §5.5】刻度圈按修改来源着色（人工绿/VLM 橙/CV 紫/默认轴色）
                    mod_color, _label = tick_mod_style(tick)
                    color = mod_color or base
                    if group.role == "x":
                        x, y = tick.pixel, self.image_view.image_size()[1] - 8
                    else:
                        x, y = 8 if group.side == "left" else self.image_view.image_size()[0] - 8, tick.pixel
                    if tick.image_position is not None:
                        x, y = tick.image_position
                    marker = MovableMarker(x, y, radius=3, color=color)
                    marker.moved.connect(lambda nx, ny, g=group, t=tick: self._tick_dragged(g, t, nx, ny))
                    # 【GUI 修复】点击圈 = 选中：表格行选中（虚线随之）+ 圈高亮
                    marker.clicked_marker.connect(
                        lambda g=group, t=tick: self._select_tick(g, t))
                    self.image_view.scene().addItem(marker)
                    self._tick_markers.append((marker, group, tick))
                    if self.chk_labels.isChecked():
                        text = self.image_view.scene().addText(tick.inputs.get('value', tick.text or (str(tick.value) if tick.value is not None else '')))
                        text.setPos(x + 9, y - 14)
                        text.setDefaultTextColor(QColor(color))
                        # 不拦鼠标：z=0 在刻度圈(z=20)之下，双保险同取点页先例
                        text.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            self._draw_series_preview()
            self._draw_isolation_rect(reset_pending=False)   # 重画不顶动用户调整
            self._refresh_continue_action()

    # ---------------------------------------------------------------- 【V4】裁剪隔离框

    def _draw_scope_boundary(self):
        from PySide6.QtGui import QPainterPath, QPen, QBrush
        x1,y1,x2,y2 = self._panel.bbox_analysis
        width,height = self.image_view.image_size()
        if not self.is_panel_reframing():
            path = QPainterPath()
            path.addRect(QRectF(0,0,width,height))
            inner = QPainterPath()
            inner.addRect(QRectF(x1,y1,x2-x1,y2-y1))
            shade = self.image_view.scene().addPath(path.subtracted(inner), QPen(Qt.NoPen), QBrush(QColor(40,40,40,95)))
            shade.setAcceptedMouseButtons(Qt.NoButton)
            shade.setZValue(1)
        self.scope_boundary = self.image_view.add_rect(x1,y1,x2,y2, color='#2980b9', width=3)
        self.scope_boundary.setAcceptedMouseButtons(Qt.NoButton)
        self.scope_boundary.setZValue(2)
        self.title.setText(f'当前子图：{self._panel.label} ｜ 蓝框：定标对象　橙框：' +
                           ('子图新范围' if self.is_panel_reframing() else
                            '待确认子图' if self._pending_panel else '取点范围'))

    def _draw_isolation_rect(self, reset_pending: bool = True) -> None:
        """画可拖裁剪框（默认=计算值；拖动纯显示，确认按钮生效）。

        【用户实测②修复】reset_pending=False（表格编辑等触发的重画）绝不丢弃
        用户已拖好但未确认的调整——此前每次重画都把 pending 清空，框被顶回
        旧位置。有 pending 时画 pending（框钉在用户调整的位置）。
        """
        from PySide6.QtCore import QRectF

        from app.gui.widgets.chart_image_view import ResizableRectItem
        from app.workbench.crop_isolation import compute_isolation_bbox

        self._crop_rect_item = None
        if reset_pending:
            self._pending_crop_rect = None
        panel = self._panel
        if panel is None:
            return
        pending = self._new_panel_rect if self._pending_panel else getattr(self, "_pending_crop_rect", None)
        if self.is_panel_reframing():
            box = self._reframe['rect']
        elif pending is not None:
            box = (pending.x(), pending.y(),
                   pending.x() + pending.width(), pending.y() + pending.height())
        else:
            box = panel.isolation_bbox or compute_isolation_bbox(panel)
        width, height = self.image_view.image_size()
        bounds = QRectF(0, 0, width, height)
        if not self._pending_panel and not self.is_panel_reframing():
            x1, y1, x2, y2 = panel.bbox_analysis
            bounds = bounds.intersected(QRectF(x1, y1, x2 - x1, y2 - y1))
        frame = QRectF(box[0], box[1], box[2] - box[0], box[3] - box[1])
        if self.has_pending_region():
            frame = frame.intersected(bounds)
            if frame.isEmpty():
                frame = bounds
        rect = ResizableRectItem(frame, on_edited=self._on_crop_edited,
                                 editable=self._pending_panel or self._region_editing or self.is_panel_reframing(),
                                 bounds=bounds, handles_only=self.is_panel_reframing())
        self.image_view.scene().addItem(rect)
        self._crop_rect_item = rect

    def _page_status(self, message: str, ms: int = 8000) -> None:
        """页面无父窗口（单测）时静默；有则走主窗状态栏。"""
        self.operation_status.setText(message)
        win = self.window()
        status_bar = getattr(win, "statusBar", None)
        if callable(status_bar):
            status_bar().showMessage(message, ms)

    def _busy(self, message: str):
        """【批次3 §十一-3】>1s 同步操作反馈（繁忙光标+状态栏；异常必恢复）。"""
        from contextlib import contextmanager

        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        @contextmanager
        def _ctx(page):
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            page._page_status(f"⏳ {message}…", 30000)
            QApplication.processEvents()
            try:
                yield
            finally:
                QApplication.restoreOverrideCursor()

        return _ctx(self)

    def restore_pending_crop(self, rect):
        self._region_editing = False
        self._pending_crop_rect = QRectF(rect)
        self.btn_add_tick.setChecked(False)
        self.image_view.set_click_mode(False)
        self._draw_ticks()
        self._pending_crop_rect = QRectF(self._crop_rect_item.rect())
        self._refresh_region_controls()

    def _on_crop_edited(self, rect) -> None:
        if not (self.is_panel_reframing() or self._pending_panel or self._region_editing):
            return
        rect = rect.intersected(self._crop_rect_item.bounds)
        if rect.isEmpty():
            return
        if self.is_panel_reframing():
            self._crop_rect_item.setRect(rect)
            self._reframe.update(rect=list(rect.getCoords()), edited=True)
        elif self._pending_panel:
            self._new_panel_rect = rect
        else:
            self._pending_crop_rect = rect
        self._refresh_region_controls()

    def _confirm_crop_rect(self) -> None:
        if self.is_panel_reframing():
            self._confirm_panel_reframe()
        elif self.receivers(SIGNAL('panel_reframe_requested()')):
            self.panel_reframe_requested.emit()
            self.btn_confirm_crop.setChecked(self.is_panel_reframing())
        else:
            self.begin_panel_reframe()

    def _begin_isolation_edit(self):
        if self._panel is None or self._pending_panel or self.is_panel_reframing() or self._region_editing:
            return
        self.btn_add_tick.setChecked(False)
        self._region_editing = True
        self._pending_crop_rect = QRectF(self._crop_rect_item.rect())
        self._begin_region_edit()
        self._draw_ticks()
        self._pending_crop_rect = QRectF(self._crop_rect_item.rect())
        self._refresh_region_controls()

    def _confirm_secondary_region(self) -> None:
        if self._collection_origin is not None:
            self._confirm_collection_region()
            return
        if self.is_panel_reframing() or not self.has_pending_region():
            return
        details = {"target_id": self._target.target_id} if self._target else {}
        if self._panel:
            details["panel_id"] = self._panel.panel_id
        with transaction(project_for(self), "panel.manual.add" if self._pending_panel else "crop.bounds.edit",
                         actor="human", details=details):
            self._apply_crop_rect()

    def _confirm_collection_region(self):
        target, origin = self._target, self._panel
        owner, revision = self._collection_origin
        project = project_for(self)
        if (origin is None or target is None or owner != self._collection_region_owner()
                or revision != getattr(origin, '_extract_revision', None)
                or (project is not None and not any(t is target for t in project.targets))):
            self._cancel_region_edit()
            self._page_status('原采集组已改变，请重新框选新一组。')
            return
        if self._new_panel_rect is None:
            return
        bounds = self._new_panel_rect.getCoords()
        details = dict(target_id=target.target_id, panel_id=origin.panel_id, bounds=list(bounds))
        try:
            with transaction(project, 'collection.begin', 'human', details):
                new = self._engine.begin_collection_in_region(target, origin, bounds)
                details['new_panel_id'] = new.panel_id
        except ValueError as exc:
            self.region_status.setText(f'新一组范围未保存：{exc}')
            return
        # Navigation can autosave synchronously. Finish the user edit first.
        self.load_panel(target, new)
        self._page_status('新一组范围已保存，请在新组定标。')
        self.collection_region_committed.emit(target.panels.index(new))
        self.recalculated.emit()

    def _apply_crop_rect(self) -> None:
        rect = self._new_panel_rect if self._pending_panel else getattr(self, '_pending_crop_rect', None)
        if rect is None or self._panel is None:
            return
        bounds = (rect.x(), rect.y(), rect.right(), rect.bottom())
        target = self._target
        try:
            if self._pending_panel:
                labels = {p.label for p in target.panels}
                index = 1
                while f'新子图 {index}' in labels:
                    index += 1
                panel = self._engine.add_manual_panel(target, bounds, f'新子图 {index}', rescue=True)
                self.load_panel(target, panel)
                self.panel_switch_requested.emit(target.panels.index(panel))
                self._page_status('子图范围已保存。请选择智能定标或人工添加刻度。')
            else:
                from app.workbench.crop_isolation import compute_isolation_bbox
                original = self._panel.isolation_bbox or compute_isolation_bbox(self._panel)
                if tuple(original) == bounds:
                    self._cancel_region_edit()
                    return
                self._engine.confirm_panel_region(target, self._panel, bounds, isolation_only=True)
                self._region_editing = False
                self._pending_crop_rect = None
                self.load_panel(target, self._panel)
                self._page_status('范围已保存，已有刻度和数据已保留；请完成定标后明确取点。')
            self.recalculated.emit()
        except Exception as exc:
            self._refresh_region_controls()
            self.region_status.setText(f'范围未保存：{exc}')

    def _select_tick(self, group: AxisGroup, tick: AxisTick, column: int = 2) -> None:
        """点击图上圆圈 → 表格对应行选中（虚线随之画出）+ 圈选中态高亮。"""
        refs = self._group_widgets.get(group.group_id)
        if refs is None:
            return
        try:
            row = refs["rows"].index(tick)
        except ValueError:
            return
        table: QTableWidget = refs["table"]
        fields = refs['fields']
        if not fields:
            return
        column = fields.index(TICK_FIELDS[column]) if TICK_FIELDS[column] in fields else 0
        table.blockSignals(True)
        table.clearSelection()
        table.setCurrentCell(row, column)
        table.item(row, column).setSelected(True)
        table.scrollToItem(table.item(row, column))
        table.blockSignals(False)
        table.viewport().update()
        for marker, g, t in getattr(self, "_tick_markers", []):
            marker.set_selected_look(g is group and t is tick)
        self._on_tick_selection(group)

    def _draw_series_preview(self) -> None:
        if self._panel is None:
            return
        for series in self._panel.series:
            for point in series.points:
                self.image_view.add_point_marker(
                    point.pixel_x, point.pixel_y, "", "#16a085", radius=3)

    # ------------------------------------------------------------------ 交互

    def _toggle_add_tick(self, checked: bool) -> None:
        if not checked:
            self._pending_click = None
            self.image_view.set_click_mode(False)
            self.btn_add_tick.setText("添加刻度")
            return
        if not self.allow_scope_change():
            self.btn_add_tick.setChecked(False)
            return
        groups = self._panel.axis_groups if self._panel else []
        if not groups:
            self.btn_add_tick.setChecked(False)
            self._page_status("请先在「更多 → 添加缺失轴…」中选择要添加的坐标轴。")
            return
        self._axis_tab_changed(self.tabs.currentIndex())

    def _axis_tab_changed(self, index: int) -> None:
        self._refresh_model_scope()
        if not self.btn_add_tick.isChecked():
            return
        groups = self._panel.axis_groups if self._panel else []
        if not 0 <= index < len(groups):
            self.btn_add_tick.setChecked(False)
            return
        group = groups[index]
        self._pending_click = group.group_id
        self.image_view.set_click_mode(True)
        name = self.tabs.tabText(index)
        self.btn_add_tick.setText(f"添加{name.replace(' 轴', '')}中")
        self._page_status(f"连续添加 {name}刻度：点击位置后输入值；切换右侧轴标签换轴，按 Esc 结束", 0)

    def _manual_tick_value(self, group: AxisGroup, text: str):
        try:
            return manual_tick_value(group, text)
        except ValueError as exc:
            self._page_status(str(exc))
            return None

    @tracked_action("axis.category.pdf_review", "human")
    def _review_pdf_categories(self):
        from PySide6.QtWidgets import QMessageBox
        from app.workbench.category_axis import pdf_category_changes
        panel, target = self._panel, self._target
        axis = panel.group("x") if panel else None
        doc = getattr(getattr(self._engine, "document", None), "_doc", None)
        if axis is None or doc is None or target is None:
            self._page_status("请先打开原 PDF 并选择有类别 X 轴的子图。")
            return
        changes = pdf_category_changes(doc[target.page_no-1], target.transform, panel, axis)
        if not changes:
            self._page_status("原文未提供可确定的类别差异；可在本组添加刻度或直接改字。")
            return
        lines = [f"{x:.1f} 像素　{tick.text if tick else '新增刻度'} → {label}"
                 for tick,x,y,label in changes]
        answer = QMessageBox.question(self, "核对本组 PDF 类别刻度",
                                      "采用以下原文与位置？\n" + "\n".join(lines),
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        for tick,x,y,label in changes:
            if tick is None:
                tick = AxisTick(pixel=x, value=float(len(axis.ticks)), image_position=(x,y),
                                click_order=next_click_order(panel,ticks=True))
                axis.ticks.append(tick)
            tick.kind, tick.text = "category", label
            tick.mark_manual("value")
        axis.manual_model_type = "category"
        self._refit_group(axis)
        self.recalculated.emit()

    @tracked_action("axis.tick.add", "human")
    def _on_image_click(self, x: float, y: float) -> None:
        if not self._pending_click or self._panel is None:
            return
        group = next((g for g in self._panel.axis_groups if g.group_id == self._pending_click), None)
        if group is None:
            return
        import math
        width, height = self.image_view.image_size()
        if not (math.isfinite(x) and math.isfinite(y) and 0 <= x <= width and 0 <= y <= height):
            self._page_status("请点击图像内的刻度位置")
            return
        from PySide6.QtWidgets import QInputDialog

        axis_name = self.tabs.tabText(self.tabs.currentIndex())
        panel = self._panel
        entry_axis = prepare_tick_axis(panel, group, preview=True) if not has_collected_points(panel) else group
        model_type = entry_axis.manual_model_type or entry_axis.model_type
        entry = {
            'category': '类别文字（如处理组名称）',
            'datetime': '日期或年份（如 2025-06-01）',
        }.get(model_type, '数值（如 1.5 或 1e3）')
        if group.role == 'x' and model_type != 'category':
            entry = '刻度值（输入非数字文字会自动切换为 category）'
        value_text, ok = QInputDialog.getText(
            self, f'添加 {axis_name}刻度 · {model_type}',
            f'{axis_name}当前坐标类型为 {model_type}。\n在像素位置 ({x:.0f}, {y:.0f}) 输入{entry}：')
        if not ok:
            return
        if (self._panel is not panel or not any(g is group for g in panel.axis_groups)
                or (entry_axis is not group and has_collected_points(panel))):
            self._page_status('本组的坐标轴或取点结果已更新，请重新选择刻度位置。')
            return
        promoted = promote_text_x_axis(entry_axis, value_text)
        try:
            kind, value, _ = manual_tick_value(entry_axis, value_text)
        except ValueError as exc:
            title = f'{axis_name}刻度未添加'
            reason = f'当前坐标类型为 {model_type}。{exc}'
            next_step = f'关闭提示后，重新点击图中刻度位置并输入{entry}。'
            if group.role != 'x' and model_type != 'category':
                next_step += (f'\n若原图刻度是文字类别，请先在右侧 {axis_name}标签下的'
                              '「坐标类型」中选择 category，再点图输入类别文字。')
            self._page_status(f'{title}。{reason}')
            QMessageBox.warning(self, title, f'{reason}\n\n{next_step}')
            return
        if entry_axis is not group:
            prepare_tick_axis(panel, group)
            if promoted:
                promote_text_x_axis(group, value_text)
        pixel = x if group.role == "x" else y
        if group.model_type == "category" and not group.manual_model_type:
            group.manual_model_type = "category"
        tick = AxisTick(pixel=pixel, value=value, text=value_text, inputs={'value': value_text},
                        kind=kind, source="manual", confidence=1.0, image_position=(x, y),
                        click_order=next_click_order(self._panel, ticks=True))
        group.deleted_table_fields = [f for f in group.deleted_table_fields if f not in ('pixel', 'value')]
        group.ticks.append(tick)
        self._refit_group(group)
        self.recalculated.emit()
        message = f'已添加 {axis_name}刻度 · 当前 {len(group.ticks)} 个刻度。'
        self._page_status(message + ('X 轴已切换为 category。' if promoted else ''))

    @tracked_action("axis.tick.move", "human")
    def _tick_dragged(self, group: AxisGroup, tick: AxisTick, x: float, y: float) -> None:
        if self._panel is None or not any(g is group for g in self._panel.axis_groups):
            return
        tick.pixel = x if group.role == "x" else y
        tick.inputs.pop('pixel', None)
        group.reference_page_ticks.pop(tick.tick_id, None)
        tick.image_position = (x, y)
        tick.mark_manual("pixel")
        self._refit_group(group)
        self._refresh_tick_row(group, tick)   # 【用户实测④】拖圈→表格像素即时联动
        # 【GUI 修复】拖动的刻度行自动选中 → 深红虚线跟随新位置画出
        # （此前虚线只画"表格选中行"，用户不点表格就永远看不到虚线动）
        self._select_tick(group, tick)
        self.recalculated.emit()

    @staticmethod
    def _tick_decimal_text(group, tick, field):
        if field == 'pixel':
            return decimal_text(tick.pixel)
        if field == 'value' and (group.manual_model_type or group.model_type) not in ('category', 'datetime'):
            if tick.kind == 'numeric':
                return decimal_text(tick.value)
        if field not in TICK_FIELDS:
            title = next((c['name'] for c in group.table_columns if c['id'] == field), '')
            return numeric_condition_text(tick.inputs.get(field), title)
        return None

    @tracked_action('table.decimals', 'human')
    def _format_selected_decimals(self, group):
        refs = self._group_widgets.get(group.group_id)
        if refs is None or refs['group'] is not group:
            return
        table = refs['table']
        with QSignalBlocker(table):
            for index in table.selectedIndexes():
                row, col = index.row(), index.column()
                if table.isRowHidden(row) or table.isColumnHidden(col):
                    continue
                tick, field = refs['rows'][row], refs['fields'][col]
                text = self._tick_decimal_text(group, tick, field)
                if text is not None:
                    mark_decimal_cell(self._panel, tick.tick_id, field)
                    item = table.item(row, col)
                    item.setText(text)
                    item.setData(table.COPY_VALUE, text)

    def _write_tick_row(self, refs, row, tick):
        from app.workbench.point_rows import is_blank_tick
        table = refs['table']
        group = refs['group']
        blank = tick in group.draft_ticks and is_blank_tick(tick)
        for col, field in enumerate(refs['fields']):
            item = table.item(row, col)
            if field == 'remove':
                button = table.cellWidget(row, col)
                if blank and button is not None:
                    table.removeCellWidget(row, col)
                elif not blank and button is None:
                    button = QPushButton("删除")
                    button.clicked.connect(lambda _=False: self._remove_tick(group, tick))
                    table.setCellWidget(row, col, button)
                continue
            numeric = field in ('pixel', 'value')
            manual = tick.field_is_manual(field) if numeric else (
                tick.field_is_manual('pixel') and tick.field_is_manual('value'))
            item.setBackground(QColor("#ffffff" if manual else "#303030"))
            item.setForeground(QColor("#111111" if manual else "#f0f0f0"))
            if numeric:
                number = getattr(tick, field)
                if field in tick.inputs:
                    text = clipboard = tick.inputs[field]
                elif field == 'pixel':
                    text, clipboard = ('' if number is None else f'{number:.1f}'), number
                else:
                    text = tick.text or ('' if number is None else f'{number:g}')
                    clipboard = tick.text or number
                item.setData(EditableTable.COPY_VALUE, clipboard)
                pending = bool(text.strip()) and number is None
                item.setToolTip('待修：请输入有效的像素或刻度值。' if pending else '')
                if pending:
                    item.setForeground(QColor('#ae241c'))
            elif field == 'number':
                text = '' if blank else str(row + 1)
            elif field == 'source':
                text = '' if blank else '草稿' if tick in group.draft_ticks else tick.source
            else:
                text = tick.inputs.get(field, '')
                item.setData(EditableTable.COPY_VALUE, None)
            if is_decimal_cell(self._panel, tick.tick_id, field):
                formatted = self._tick_decimal_text(group, tick, field)
                if formatted is not None:
                    text = formatted
                    item.setData(EditableTable.COPY_VALUE, formatted)
            item.setText(text)

    def _refresh_tick_row(self, group: AxisGroup, tick: AxisTick) -> None:
        """定点刷新该刻度的表格行（像素/值/来源/人工底色）——不重建表格、
        不动滚动位置（全量 _populate_tables 按 ordered_ticks 重排=行跳位的根因）。"""
        refs = self._group_widgets.get(group.group_id)
        if refs is None:
            return
        table = refs["table"]
        try:
            row = refs["rows"].index(tick)
        except ValueError:
            return
        table.blockSignals(True)
        self._write_tick_row(refs, row, tick)
        table.blockSignals(False)
        self._refresh_group_status(refs)

    @tracked_action("axis.tick.edit", "human")
    def _on_table_edit(self, group: AxisGroup, item: QTableWidgetItem) -> None:
        self._edit_tick_cells(group, [(item.row(), item.column(), item.text())], single=True)

    @tracked_action("axis.ticks.paste", "human")
    def _paste_ticks(self, group, cells):
        self._edit_tick_cells(group, cells, single=False)

    @tracked_action("axis.ticks.fill", "human")
    def _fill_ticks(self, group, cells):
        self._edit_tick_cells(group, cells, single=False)

    def _edit_tick_cells(self, group, cells, *, single, removed_active=False):
        from math import isfinite
        if self._panel is None or not any(g is group for g in self._panel.axis_groups):
            return
        table = self._group_widgets[group.group_id]["table"]
        rows = self._group_widgets[group.group_id]["rows"]
        changed_fit = removed_active
        promoted = False
        edited = {}
        errors = []
        for row, col, text in cells:
            if not 0 <= row < len(rows):
                continue
            tick = rows[row]
            field = self._group_widgets[group.group_id]['fields'][col]
            if field not in TICK_FIELDS:
                tick.inputs[field] = text
                edited[tick.tick_id] = tick
                continue
            if field not in ('pixel', 'value'):
                continue
            if field == 'value' and promote_text_x_axis(group, text):
                promoted = changed_fit = True
            draft = tick in group.draft_ticks
            old_number = getattr(tick, field)
            kind = tick.kind
            number = None
            if text.strip():
                if field == 'pixel':
                    try:
                        number = float(text.strip().replace('−', '-'))
                        if not isfinite(number):
                            number = None
                    except ValueError:
                        pass
                else:
                    parsed = self._manual_tick_value(group, text)
                    if parsed is not None:
                        kind, number, _ = parsed
                if number is None:
                    errors.append(f'第 {row+1} 行的{"像素" if col == 1 else "刻度值"}待修')
            if field == 'value' and kind == 'category' and tick.kind == kind and tick.text == text:
                number = old_number
            different = old_number != number or (field == 'value' and
                (tick.kind != kind or (kind == 'category' and tick.text != text)))
            if not different and tick.inputs.get(field) == text:
                continue
            tick.inputs[field] = text
            edited[tick.tick_id] = tick
            if not different:
                if field == 'value' and kind not in ('numeric', 'category') and number is not None:
                    tick.text = text
                continue
            setattr(tick, field, number)
            tick.mark_manual(field)
            if field == 'value':
                tick.kind, tick.text = kind, text if number is not None else ''
            elif different:
                group.reference_page_ticks.pop(tick.tick_id, None)
                if number is None:
                    tick.image_position = None
                elif tick.image_position is not None:
                    px, py = tick.image_position
                    tick.image_position = (number, py) if group.role == 'x' else (px, number)
            if not draft and different:
                changed_fit = True
                if number is None:
                    group.calibration_cleared = True
        if edited and not group.table_row_order:
            group.table_row_order = [tick.tick_id for tick in rows]
        for tick in list(group.draft_ticks):
            if tick.pixel is not None and tick.value is not None:
                group.draft_ticks.remove(tick)
                group.ticks.append(tick)
                changed_fit = True
        if changed_fit:
            if group.model_type == 'category' and not group.manual_model_type:
                group.manual_model_type = 'category'
            if single and not promoted:
                self._panel.points_need_reextract = True
                self._engine.recalc.refit_axis_group(group)
                self._recompute_points_only(group)
                self._draw_ticks()
            else:
                self._refit_group(group)
        if single or not changed_fit:
            for tick in edited.values():
                self._refresh_tick_row(group, tick)
        if any(not str(text).strip() for _, _, text in cells):
            from app.workbench.point_rows import compact_tick_rows
            compact_tick_rows(group, keep_rows=self._blank_rows.get(group.group_id, ()),
                              keep_columns=self._blank_columns.get(group.group_id, ()))
            self._populate_tables(group)
        if errors:
            self._page_status('；'.join(errors))
        elif promoted:
            self._page_status('X 轴已切换为 category，可在“坐标类型”中手动更改。')
        if changed_fit:
            self.recalculated.emit()

    @tracked_action("axis.tick.delete", "human")
    def _remove_tick(self, group: AxisGroup, tick: AxisTick) -> None:
        self._delete_tick_dimensions(group, {tick.tick_id}, set())

    @tracked_action("axis.table.selection.delete", "human")
    def _delete_tick_selection(self, group, kind, indices):
        refs = self._group_widgets[group.group_id]
        if kind == 'column':
            fields = {refs['fields'][i] for i in indices if 0 <= i < len(refs['fields'])}
            self._delete_tick_dimensions(group, set(), fields)
        else:
            ids = {refs['rows'][i].tick_id for i in indices if 0 <= i < len(refs['rows'])}
            self._delete_tick_dimensions(group, ids, set())

    def _delete_tick_dimensions(self, group, ids, fields):
        from app.workbench.point_rows import compact_tick_rows
        if not ids and not fields:
            return
        active = {t.tick_id for t in group.ticks}
        changes_fit = bool(ids & active or fields & {'pixel', 'value'})
        from app.workbench.category_axis import remember_deleted_category_ticks
        untied = remember_deleted_category_ticks(self._panel, group, active if fields & {'pixel', 'value'} else ids)
        group.deleted_table_fields = list(dict.fromkeys(
            [*group.deleted_table_fields, *(f for f in TICK_FIELDS if f in fields)]))
        if fields:
            current_fields = self._group_widgets[group.group_id]['fields']
            remaining = [f for f in current_fields if f not in fields]
            group.table_columns = sorted((s for s in group.table_columns if s['id'] in remaining),
                                         key=lambda s: remaining.index(s['id']))
            for spec in group.table_columns:
                spec['position'] = remaining.index(spec['id'])
        group.ticks[:] = [t for t in group.ticks if t.tick_id not in ids]
        group.draft_ticks[:] = [t for t in group.draft_ticks if t.tick_id not in ids]
        group.table_row_order = [key for key in group.table_row_order if key not in ids]
        for key in ids:
            group.reference_page_ticks.pop(key, None)
        for tick in [*group.ticks, *group.draft_ticks]:
            for field in fields:
                tick.inputs.pop(field, None)
            if 'pixel' in fields:
                tick.pixel = tick.image_position = None
                group.reference_page_ticks.pop(tick.tick_id, None)
            if 'value' in fields:
                tick.value, tick.text = None, ''
        if fields & {'pixel', 'value'}:
            group.draft_ticks.extend(group.ticks)
            group.ticks.clear()
        compact_tick_rows(group, keep_rows=self._blank_rows.get(group.group_id, ()),
                          keep_columns=self._blank_columns.get(group.group_id, ()))
        if changes_fit:
            group.calibration_cleared = True
            role = group.role.upper()
            for series in self._panel.series:
                if group.role == 'x' or series_y_group(self._panel, series) is group:
                    for point in series.points:
                        saved = set(point.extra.get('preserved_calibration_roles', ()))
                        point.extra['preserved_calibration_roles'] = sorted(saved | {role})
            self._refit_group(group, structural_delete=True)
            self.recalculated.emit()
            if not validate_axis_group(group)[0]:
                self._page_status('刻度不足，需重新定标。已有点和数值已保留，请复核。')
            elif untied:
                self._page_status(f'原属已删类别刻度的 {untied} 条观测保留原类别和数值，请重新定标并复核。')
        else:
            self._populate_tables(group)

    @tracked_action("axis.cells.clear", "human")
    def _clear_selected(self, group: AxisGroup) -> None:
        table = self._group_widgets[group.group_id]["table"]
        selected = {(i.row(), i.column()) for i in table.selectedIndexes()}
        rows = self._group_widgets[group.group_id]["rows"]
        fields = self._group_widgets[group.group_id]['fields']
        emptied = [t for r, t in enumerate(rows) if t in group.ticks and all(
            key in fields and (r, fields.index(key)) in selected for key in ('pixel', 'value'))]
        if emptied:
            group.table_row_order = [t.tick_id for t in rows]
            for tick in emptied:
                group.ticks.remove(tick)
                group.draft_ticks.append(tick)
                group.reference_page_ticks.pop(tick.tick_id, None)
        if emptied:
            group.calibration_cleared = True
        self._edit_tick_cells(group, [(r,c,'') for r,c in selected], single=False, removed_active=bool(emptied))

    @tracked_action("axis.model.edit", "human")
    def _set_model_type(self, group: AxisGroup, model_type: str) -> None:
        if self._panel is None or not any(g is group for g in self._panel.axis_groups):
            return
        try:
            if not change_axis_type(self._panel, group, model_type, self._engine.recalc, allow_draft=True):
                return
        except ValueError as exc:
            self._populate_tables(group)
            self._page_status(f'未切换坐标类型：{exc}')
            return
        self._populate_tables(group)
        self._draw_ticks()
        self.recalculated.emit()

    def _edit_label(self, group: AxisGroup) -> None:
        from PySide6.QtWidgets import QInputDialog

        label, ok = QInputDialog.getText(self, "轴标签", "标签：", text=group.label)
        if ok:
            with transaction(project_for(self), "axis.label.edit", details={"axis_id": group.group_id}):
                from app.workbench.smart_calibration import set_manual_axis_label
                set_manual_axis_label(self._target, self._panel, group, label)
                from app.workbench.calibration_adoption import invalidate,refresh_human_provenance
                invalidate(project_for(self),self._target);refresh_human_provenance(self._panel)
            unit, ok2 = QInputDialog.getText(self, "单位", "单位：", text=group.unit)
            if ok2:
                with transaction(project_for(self), "axis.unit.edit", details={"axis_id": group.group_id}):
                    from app.workbench.metric_units import set_manual_axis_unit
                    set_manual_axis_unit(self._target, self._panel, group, unit)
                    invalidate(project_for(self),self._target);refresh_human_provenance(self._panel)

    # ------------------------------------------------------------------ 重拟合

    @tracked_action("axis.refit", "human", force=True)
    def _manual_refit(self, group: AxisGroup) -> None:
        self._refit_group(group, force=True)
        self.recalculated.emit()

    def _refit_group(self, group: AxisGroup, *, force: bool = False,
                     force_type: Optional[str] = None, structural_delete=False) -> None:
        if self._panel is not None:
            self._panel.points_need_reextract = True
        self._engine.recalc.refit_axis_group(
            group, force_type=force_type)
        self._populate_tables(group)
        refs = self._group_widgets.get(group.group_id)
        if refs:
            self._refresh_group_status(refs)
        self._recompute_points_only(group, structural_delete=structural_delete)
        self._draw_ticks()
        # 虚线跟随重拟合后的最新像素位置重绘（改值/拖动/换模型后不再停留在旧位置）
        self._on_tick_selection(group)

    def _refresh_group_status(self, refs: dict) -> None:
        group: AxisGroup = refs["group"]
        error = group.fit_error or {}
        valid, reason = validate_axis_group(group)
        refs["conf"].setText(f"{'定标有效，请核对' if valid else '待定标'} · {len(group.ticks)} 个刻度")
        if group.role == "y" and group.model_type == "category":
            try:
                numeric = [float(t.text) for t in group.ticks]
            except (ValueError, TypeError):
                numeric = []
            if numeric and any(t.value != number for t,number in zip(group.ticks,numeric)):
                count = sum(len(s.points) for s in self._panel.series
                            if series_y_group(self._panel, s) is group)
                mapping = "，".join(f"{t.text}→{t.value:g}" for t in group.ticks if t.value is not None)
                refs["conf"].setText(f"数字类别按序号定标（{mapping}）。若为定量轴，请选数值模型；本组将重算 {count} 点。")
        refs["conf"].setToolTip((reason + "\n" if reason else "") +
            f"模型：{group.model_type} | 置信度：{group.confidence:.0%} | "
            f"R²={error.get('r2', 0):.4f} nRMSE={error.get('normalized_rmse', 0):.4f} | "
            f"刻度 {len(group.ticks)} 个（{group.review_state}）"
        )

    def _recompute_points_only(self, group, *, structural_delete=False) -> None:
        if self._panel:
            if not structural_delete and group.role == 'x' and validate_axis_group(group)[0]:
                from app.workbench.category_axis import apply_explicit_category_calibration
                apply_explicit_category_calibration(self._panel, group)
            self._engine.recalc.recompute_panel(self._panel, changed_axis=group)

    @tracked_action("axis.recompute", "human")
    def _recompute_all(self) -> None:
        panel = self._panel
        if panel:
            with self._busy("正在重新计算全部数据"):
                if self._panel is not panel:
                    return
                self._engine.recalc.recompute_panel(panel)
            self._draw_ticks()
            self.recalculated.emit()

    @tracked_action("axis.confirm", "human")
    def confirm_all(self) -> None:
        if not self.calibration_ready():
            return
        if self.has_pending_region():
            target, panel = self._target, self._panel
            choice = QMessageBox.question(self, '使用已保存的定标',
                f'放弃尚未确认的框选，使用子图 {panel.label} 已保存的定标进入取点页？',
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
            if choice != QMessageBox.Yes or self._target is not target or self._panel is not panel:
                return
            # Cancelling a full-panel reframe can restore an earlier isolation draft.
            if self.is_panel_reframing():
                self._cancel_region_edit()
            if self.has_pending_region():
                self._cancel_region_edit()
            if self._panel is not panel or self._target is not target or not self.calibration_ready():
                return
        for group in self._panel.axis_groups:
            if validate_axis_group(group)[0]:
                group.review_state = ReviewState.CONFIRMED
        from app.workbench.smart_calibration import smart_state
        if smart_state(self._panel):
            from app.workbench.calibration_adoption import invalidate, refresh_human_provenance
            if project_for(self) is not None:
                invalidate(project_for(self), self._target)
            refresh_human_provenance(self._panel)
            self.refresh_model_calibration_status()
        self.btn_add_tick.setChecked(False)
        self.confirmed.emit()

    def calibration_ready(self) -> bool:
        if self._panel is None:
            return False
        reason = point_calibration_error(self._panel)
        if reason:
            self._page_status(f"待定标：{reason}")
            return False
        return True
