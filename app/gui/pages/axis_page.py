"""XY 轴定标页（P6，第十至十四节）：机器先定标 → 用户可视化确认/修改。

左：目标高质量图像（缩放/平移；点击添加 Tick、拖动 Tick 圆点）
右：轴组面板（X / Y1 / Y2 tab）——Tick 表（像素/值可编辑）、添加/删除、
    坐标类型下拉、置信度、确认按钮。任何修改 → 立即重拟合 + 全量重算。
"""

from __future__ import annotations

from typing import Optional

from app.workbench.history import tracked_action, transaction, project_for

from PySide6.QtCore import Qt, Signal, QSignalBlocker
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QPushButton,
    QSplitter, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget, QMenu,
)

from app.gui.widgets.chart_image_view import (ChartImageView,
                                               SOURCE_LEGEND_HTML,
                                               tick_mod_style)
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import AxisGroup, AxisTick, ExtractionTarget, Panel, ReviewState
from app.workbench.recalc import axis_model_of, validate_axis_group
from app.gui.widgets.editable_table import EditableTable
from app.workbench.manual_stages import clear_axis, ensure_axes, is_manual, set_manual_calibration

TICK_COLORS = {"x": "#2980b9", "left": "#c0392b", "right": "#8e44ad"}
AXIS_TYPES = ["linear", "log10", "ln", "datetime", "category"]


class AxisPage(QWidget):
    """阶段④：XY 定标确认/修正。"""

    recalculated = Signal()          # 任何重拟合/重算完成后发出（刷新下游）
    confirmed = Signal()
    panel_switch_requested = Signal(int)   # 【方案 3】定标页 panel 下拉切换

    def __init__(self, engine: WorkbenchEngine, parent=None) -> None:
        super().__init__(parent)
        self._engine = engine
        self._target: Optional[ExtractionTarget] = None
        self._panel: Optional[Panel] = None
        self._pending_click: Optional[str] = None   # 待加 tick 的轴组 id
        self._pending_panel = False
        self._guide_lines = []
        self._loading_panel = False   # 【方案 3】装载中抑制切换信号
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.title = QLabel("XY 轴定标")
        self.title.setStyleSheet("font-weight: bold;")
        # 【方案 3】panel 切换下拉（多子图常驻切换，替换一次性弹窗——每个
        # 子图独立 XY 定标，随时来回切）
        self.panel_selector = QComboBox()
        self.panel_selector.setMinimumWidth(120)
        self.panel_selector.currentIndexChanged.connect(
            lambda index: self.panel_switch_requested.emit(index)
            if self._loading_panel is False and index >= 0 else None)
        self.btn_panel = QPushButton("子图管理…")
        panel_menu = QMenu(self.btn_panel)
        panel_menu.addAction("框选新增子图…", self._start_manual_panel)
        panel_menu.addAction("改名…", self._rename_manual_panel)
        panel_menu.addAction("删除当前子图…", self._delete_manual_panel)
        panel_menu.addAction("取消新增框选", self._cancel_manual_panel)
        self.btn_panel.setMenu(panel_menu)
        self.btn_panel.hide()
        self.btn_axis = QPushButton("增删坐标轴…")
        axis_menu = QMenu(self.btn_axis)
        axis_menu.addAction("添加缺失轴…", self._add_axis)
        axis_menu.addAction("清空当前轴定标", self._delete_axis)
        self.btn_axis.setMenu(axis_menu)
        self.btn_add_tick = QPushButton("添加刻度")
        self.btn_add_tick.setToolTip("先选择右侧 X/Y 轴标签，再连续点击图中刻度并填值；切换标签可换轴，再次点击按钮或按 Esc 结束")
        self.btn_add_tick.setCheckable(True)
        self.btn_confirm = QPushButton("确认并取点")
        self.btn_confirm_crop = QPushButton("确认裁剪范围")
        self.btn_confirm_crop.setEnabled(False)
        self.btn_confirm_crop.setToolTip(
            "橙虚线框=对象提取范围。拖动角、边或矩形调整，点此确认后按当前"
            "定标重新取点并校验；扩大范围会重新扫描。人工修改的系列保留并提示核对。"
            "新范围无有效结果时保留原范围和数据。")
        self.source_legend = QLabel(SOURCE_LEGEND_HTML, self)
        self.source_legend.setStyleSheet("font-size: 11px;")
        self.source_legend.hide()
        self.title.setToolTip(SOURCE_LEGEND_HTML)
        top.addWidget(self.title)
        top.addWidget(self.panel_selector)
        top.addWidget(self.btn_panel)
        self.chk_manual = QCheckBox("人工定标")
        self.chk_manual.setToolTip("勾选后清空当前子图全部 X/Y 定标，保留轴表；取点方式单独选择。取消不会恢复已清空的定标。")
        self.chk_manual.toggled.connect(self._set_manual_calibration)
        top.addWidget(self.chk_manual)
        top.addStretch(1)
        top.addWidget(self.btn_add_tick)
        top.addWidget(self.btn_confirm)
        top.addWidget(self.btn_confirm_crop)
        layout.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.image_view = ChartImageView()
        splitter.addWidget(self.image_view)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.addWidget(self.btn_axis)
        self.tabs = QTabWidget()
        self.tabs.currentChanged.connect(self._axis_tab_changed)
        self._group_widgets: dict[str, dict] = {}
        right_layout.addWidget(self.tabs)

        self.conf_label = QLabel("-")
        right_layout.addWidget(self.conf_label)
        self.btn_recompute = QPushButton("重新计算全部数据")
        right_layout.addWidget(self.btn_recompute)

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

        self.btn_add_tick.toggled.connect(self._toggle_add_tick)
        self.image_view.clicked.connect(self._on_image_click)
        self.image_view.rubber_selected.connect(self._on_manual_panel_selected)
        from PySide6.QtGui import QShortcut, QKeySequence
        self._cancel_panel_shortcut = QShortcut(QKeySequence("Esc"), self)
        self._cancel_panel_shortcut.activated.connect(self._cancel_manual_panel)
        self._cancel_panel_shortcut.activated.connect(lambda: self.btn_add_tick.setChecked(False))
        self.btn_recompute.clicked.connect(self._recompute_all)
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
        height, width = self.image_view.image_size()
        from PySide6.QtGui import QColor, QPen
        from PySide6.QtCore import QLineF

        pen = QPen(QColor("#8B0000"), 2, Qt.PenStyle.DashLine)  # 深红虚线
        for row in rows:
            if row >= len(group.ticks):
                continue
            tick = group.ticks[row]
            if tick.pixel is None:
                continue
            if group.role == "x":
                line = self.image_view.scene().addLine(QLineF(tick.pixel, 0, tick.pixel, height), pen)
            else:
                line = self.image_view.scene().addLine(QLineF(0, tick.pixel, width, tick.pixel), pen)
            line.setZValue(30)
            self._guide_lines.append(line)

    def _clear_guide_lines(self) -> None:
        for line in getattr(self, "_guide_lines", []):
            try:
                self.image_view.scene().removeItem(line)
            except Exception:
                pass
        self._guide_lines = []

    # ------------------------------------------------------------------ 装载

    def load_panel(self, target: ExtractionTarget, panel: Panel) -> None:
        self._target = target
        self._panel = panel
        ensure_axes(panel)
        with QSignalBlocker(self.chk_manual):
            self.chk_manual.setChecked(is_manual(target, panel, 'calibration'))
        self._pending_panel = False
        self._pending_click = None
        self.image_view.set_click_mode(False)
        self.image_view.set_rubber_mode(False)
        self.btn_add_tick.setChecked(False)
        self.btn_add_tick.setText("添加刻度")
        self.btn_panel.setVisible(target.extraction_mode == "manual")
        if not hasattr(self, "_automatic_crop_tooltip"):
            self._automatic_crop_tooltip = self.btn_confirm_crop.toolTip()
        self.btn_confirm_crop.setToolTip(
            "保存人工子图范围，保留已有刻度和数据；范围外的点会提示核对，不会删除。"
            if target.extraction_mode == "manual" else self._automatic_crop_tooltip)
        # 【用户实测②】装载新画面 = 新的裁剪框生命周期：清未确认调整、
        # 复位确认按钮（重画链 _draw_ticks 不再负责重置）
        self._pending_crop_rect = None
        self.btn_confirm_crop.setEnabled(False)
        # 【方案 3】panel 下拉：多子图时列出全部（a/b/c…），当前项跟随；
        # 单图隐藏（无切换需求）
        self._loading_panel = True
        self.panel_selector.blockSignals(True)
        self.panel_selector.clear()
        panels = target.panels if target else []
        if len(panels) > 1 or target.extraction_mode == "manual":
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
        self.title.setText(
            f"XY 轴定标 — {target.caption[:40] or target.target_id} / Panel {panel.label}"
        )
        self._build_tabs()
        self._draw_ticks()

    def _start_manual_panel(self) -> None:
        if self._target is None or self._target.extraction_mode != "manual":
            return
        if self._pending_crop_rect is not None:
            self._page_status("请先点击「确认裁剪范围」保存当前调整，再新增子图")
            return
        self.btn_add_tick.setChecked(False)
        self.image_view.set_click_mode(False)
        self._pending_panel = True
        self.image_view.clear_overlays()
        self._guide_lines = []
        self.image_view.set_rubber_mode(True)
        self._page_status("在整幅图上框选新子图的绘图区；按 Esc 取消")

    def _cancel_manual_panel(self) -> None:
        if self._pending_panel:
            self._pending_panel = False
            self.image_view.set_rubber_mode(False)
            self._draw_ticks()

    @tracked_action("panel.manual.add", "human")
    def _on_manual_panel_selected(self, x1, y1, x2, y2) -> None:
        if not self._pending_panel or self._target is None:
            return
        from PySide6.QtWidgets import QInputDialog
        label, ok = QInputDialog.getText(self, "新增子图", "子图名称：")
        if not ok or not label.strip():
            self._cancel_manual_panel()
            return
        try:
            panel = self._engine.add_manual_panel(self._target, (x1, y1, x2, y2), label)
        except ValueError as exc:
            self._page_status(str(exc))
            return
        self.load_panel(self._target, panel)
        self.panel_switch_requested.emit(self._target.panels.index(panel))
        self.recalculated.emit()

    @tracked_action("panel.label.edit", "human")
    def _rename_manual_panel(self) -> None:
        if self._target is None or self._target.extraction_mode != "manual":
            return
        from PySide6.QtWidgets import QInputDialog
        label, ok = QInputDialog.getText(self, "子图改名", "子图名称：", text=self._panel.label)
        if ok and label.strip():
            self._panel.label = label.strip()
            self.load_panel(self._target, self._panel)
            self.recalculated.emit()

    @tracked_action("panel.manual.delete", "human")
    def _delete_manual_panel(self) -> None:
        if self._target is None or self._target.extraction_mode != "manual":
            return
        if len(self._target.panels) <= 1:
            self._page_status("请保留至少一个子图；可直接修改当前子图名称和范围")
            return
        from PySide6.QtWidgets import QMessageBox
        count = sum(len(s.points) for s in self._panel.series)
        ticks = sum(len(g.ticks) for g in self._panel.axis_groups)
        if (count or ticks) and QMessageBox.question(
                self, "删除子图", f"删除子图 {self._panel.label} 将移除 {count} 个点、"
                f"{ticks} 个刻度及该子图的系列。确认删除？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        index = self._target.panels.index(self._panel)
        self._target.selected_panel_ids = [pid for pid in self._target.selected_panel_ids
                                          if pid != self._panel.panel_id]
        self._target.panels.pop(index)
        index = min(index, len(self._target.panels) - 1)
        self.load_panel(self._target, self._target.panels[index])
        self.panel_switch_requested.emit(index)
        self.recalculated.emit()

    @tracked_action("axis.add", "human")
    def _add_axis(self) -> None:
        if self._panel is None:
            return
        choices = [("X 轴", "x", "bottom"), ("Y1（左）", "y", "left"), ("Y2（右）", "y", "right")]
        choices = [(name, role, side) for name, role, side in choices
                   if self._panel.group(role, side if role == "y" else None) is None]
        if not choices:
            self._page_status("X、左 Y、右 Y 轴已存在，请在对应标签页编辑")
            return
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getItem(self, "添加坐标轴", "轴：", [c[0] for c in choices], 0, False)
        if not ok:
            return
        _, role, side = next(c for c in choices if c[0] == name)
        self._panel.axis_groups.append(AxisGroup(role=role, side=side, manual_model_type="linear"))
        self._build_tabs()
        self.tabs.setCurrentIndex(len(self._panel.axis_groups) - 1)
        self._draw_ticks()
        self.recalculated.emit()

    @tracked_action("axis.delete", "human")
    def _delete_axis(self) -> None:
        index = self.tabs.currentIndex()
        if self._panel is None or not 0 <= index < len(self._panel.axis_groups):
            return
        group = self._panel.axis_groups[index]
        clear_axis(group)
        self._panel.points_need_reextract = True
        self._recompute_points_only()
        self._populate_tables(group)
        self._draw_ticks()
        self.recalculated.emit()

    @tracked_action("axis.manual.takeover", "human")
    def _set_manual_calibration(self, enabled):
        if self._panel is None or self._target is None:
            return
        set_manual_calibration(self._target, self._panel, enabled)
        self._build_tabs()
        self._draw_ticks()
        self.recalculated.emit()

    def _tick_menu(self, group, position):
        table = self._group_widgets[group.group_id]['table']
        menu = QMenu(table)
        menu.addAction('清空所选内容', lambda: self._clear_selected(group))
        for name, role, side in (('X 轴', 'x', 'bottom'), ('Y1（左）', 'y', 'left'), ('Y2（右）', 'y', 'right')):
            if (group.role, group.side) == (role, side) or (group.role == role == 'x'):
                continue
            action = menu.addAction('选中行切换为 ' + name,
                lambda _=False, r=role, s=side: self._move_selected_ticks(group, r, s))
            action.setEnabled(bool(table.selectedIndexes()))
        menu.exec(table.viewport().mapToGlobal(position))

    @tracked_action("axis.tick.reassign", "human")
    def _move_selected_ticks(self, group, role, side):
        table = self._group_widgets[group.group_id]['table']
        rows = sorted({i.row() for i in table.selectedIndexes()})
        moved = [group.ticks[row] for row in rows if row < len(group.ticks)]
        if not moved:
            return
        destination = self._panel.group(role, side if role == 'y' else '')
        if destination is group:
            return
        if destination is None:
            destination = AxisGroup(role=role, side=side, manual_model_type='linear')
            self._panel.axis_groups.append(destination)
        for tick in moved:
            group.ticks.remove(tick)
            if group.role != role:
                tick.pixel = tick.image_position[0 if role == 'x' else 1] if tick.image_position else None
            tick.source = 'manual'
            destination.ticks.append(tick)
        group.calibration_cleared = destination.calibration_cleared = True
        self._engine.recalc.refit_axis_group(group)
        self._engine.recalc.refit_axis_group(destination)
        self._panel.points_need_reextract = True
        self._recompute_points_only()
        self._build_tabs()
        self.tabs.setCurrentIndex(self._panel.axis_groups.index(destination))
        self._draw_ticks()
        if any(t.pixel is None for t in moved):
            self._page_status("已切换轴并保留数值；旧记录缺少另一方向位置，请补填像素或重新添加刻度")
        self.recalculated.emit()

    def _build_tabs(self) -> None:
        self.btn_add_tick.setChecked(False)
        self.tabs.clear()
        self._group_widgets = {}
        for group in self._panel.axis_groups:
            name = {"x": "X 轴", "y": "Y1（左）" if group.side == "left" else "Y2（右）"}[group.role] \
                if group.role == "y" else "X 轴"
            page = QWidget()
            page_layout = QVBoxLayout(page)

            table = EditableTable(0, 5)
            table.clear_requested.connect(lambda g=group: self._clear_selected(g))
            table.horizontalHeader().setContextMenuPolicy(Qt.CustomContextMenu)
            table.horizontalHeader().customContextMenuRequested.connect(table.clear_column_menu)
            table.setContextMenuPolicy(Qt.CustomContextMenu)
            table.customContextMenuRequested.connect(lambda position, g=group: self._tick_menu(g, position))
            table.setHorizontalHeaderLabels(["序号", "像素", "值", "来源", "删除"])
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
            label_edit = QPushButton("编辑标签/单位…")
            form.addRow("坐标类型：", model_combo)
            form.addRow("", label_edit)
            page_layout.addLayout(form)

            btn_refit = QPushButton("重新拟合（应用以上修改）")
            page_layout.addWidget(btn_refit)

            conf = QLabel("-")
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

    def _populate_tables(self, group: Optional[AxisGroup] = None) -> None:
        for refs in self._group_widgets.values():
            axis_group = refs["group"]
            if group is not None and axis_group is not group:
                continue
            table: QTableWidget = refs["table"]
            # Keep row ownership when a tick crosses another tick during editing.
            selected = {(table.item(item.row(), 0).data(Qt.ItemDataRole.UserRole),
                         item.column()) for item in table.selectedItems()}
            current = table.currentItem()
            current_id = (table.item(current.row(), 0).data(Qt.ItemDataRole.UserRole)
                          if current is not None else None)
            current_column = current.column() if current is not None else 0
            scroll = table.verticalScrollBar().value()
            table.blockSignals(True)
            if axis_group.role == "x":
                axis_group.ticks.sort(key=lambda tick: (tick.pixel is None, tick.pixel or 0))
            table.setRowCount(0)
            for index, tick in enumerate(axis_group.ticks):
                row = table.rowCount()
                table.insertRow(row)
                no_item = QTableWidgetItem(str(index + 1))
                no_item.setData(Qt.ItemDataRole.UserRole, tick.tick_id)
                no_item.setFlags(no_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                table.setItem(row, 0, no_item)
                table.setItem(row, 1, QTableWidgetItem("" if tick.pixel is None else f"{tick.pixel:.1f}"))
                table.setItem(row, 2, QTableWidgetItem(tick.text or ("" if tick.value is None else f"{tick.value:g}")))
                table.setItem(row, 3, QTableWidgetItem(tick.source))
                btn = QPushButton("删除")
                btn.clicked.connect(lambda _=False, g=refs["group"], t=tick: self._remove_tick(g, t))
                table.setCellWidget(row, 4, btn)
            for row, tick in enumerate(axis_group.ticks):
                if tick.tick_id == current_id:
                    table.setCurrentCell(row, current_column)
            table.clearSelection()
            for row, tick in enumerate(axis_group.ticks):
                for column in range(4):
                    if (tick.tick_id, column) in selected:
                        table.item(row, column).setSelected(True)
            table.verticalScrollBar().setValue(scroll)
            table.blockSignals(False)
            with QSignalBlocker(refs["model_combo"]):
                refs["model_combo"].setCurrentText(axis_group.manual_model_type or axis_group.model_type)
            self._refresh_group_status(refs)

    # ------------------------------------------------------------------ 可视化

    def _draw_ticks(self) -> None:
        from app.gui.widgets.chart_image_view import MovableMarker

        self.image_view.clear_overlays()
        self._guide_lines = []
        self._tick_markers: list[tuple[MovableMarker, AxisGroup, AxisTick]] = []
        if self._panel is not None:
            for group in self._panel.axis_groups:
                base = TICK_COLORS.get(group.side if group.role == "y" else "x", "#333")
                for tick in group.ticks:
                    if tick.pixel is None:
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
            self._draw_series_preview()
            self._draw_isolation_rect(reset_pending=False)   # 重画不顶动用户调整

    # ---------------------------------------------------------------- 【V4】裁剪隔离框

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
            self.btn_confirm_crop.setEnabled(False)
        else:
            self.btn_confirm_crop.setEnabled(
                getattr(self, "_pending_crop_rect", None) is not None)
        panel = self._panel
        if panel is None:
            return
        pending = getattr(self, "_pending_crop_rect", None)
        if pending is not None:
            box = (pending.x(), pending.y(),
                   pending.x() + pending.width(), pending.y() + pending.height())
        else:
            box = panel.isolation_bbox or compute_isolation_bbox(panel)
        rect = ResizableRectItem(
            QRectF(box[0], box[1], box[2] - box[0], box[3] - box[1]),
            on_edited=self._on_crop_edited)
        self.image_view.scene().addItem(rect)
        self._crop_rect_item = rect

    def _page_status(self, message: str, ms: int = 8000) -> None:
        """页面无父窗口（单测）时静默；有则走主窗状态栏。"""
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

    def _on_crop_edited(self, rect) -> None:
        self._pending_crop_rect = rect
        self.btn_confirm_crop.setEnabled(True)
        if self._target and self._target.extraction_mode == "manual":
            self._page_status("子图范围已修改（未生效）——点「确认裁剪范围」保存范围，保留已有定标与数据")
            return
        self._page_status(
            "裁剪范围已修改（未生效）——点「确认裁剪范围」按当前定标重新取点并校验")

    def _confirm_crop_rect(self) -> None:
        manual = self._target and self._target.extraction_mode == "manual"
        details = {"target_id": self._target.target_id} if self._target else {}
        if self._panel:
            details["panel_id"] = self._panel.panel_id
        with transaction(project_for(self), "crop.bounds.edit" if manual else "crop.apply_reextract",
                         actor="human", details=details):
            self._apply_crop_rect()

    def _apply_crop_rect(self) -> None:
        rect = getattr(self, "_pending_crop_rect", None)
        if rect is None or self._panel is None:
            return
        bounds = (rect.x(), rect.y(), rect.x() + rect.width(), rect.y() + rect.height())
        manual = self._target.extraction_mode == "manual"
        try:
            with self._busy("正在保存人工子图范围" if manual else "正在按新裁剪范围重新取点并校验"):
                stats = self._engine.apply_panel_crop(self._target, self._panel, bounds)
            if manual:
                self._page_status(f"子图范围已保存，定标与数据保持不变；范围外有 {stats['outside_points']} 个点，请核对")
            else:
                self._page_status(
                    f"裁剪范围已确认：已按当前定标重新取点（剔除 {stats['removed']}、"
                    f"多点参考区间 {stats.get('multiple_slots', 0)}）")
            self.recalculated.emit()
        except Exception as exc:
            self._page_status(f"裁剪范围未应用：{exc}")
            return
        self.load_panel(self._target, self._panel)   # 重载：画新框+刷新表与圆圈

    def _select_tick(self, group: AxisGroup, tick: AxisTick) -> None:
        """点击图上圆圈 → 表格对应行选中（虚线随之画出）+ 圈选中态高亮。"""
        try:
            row = [t.tick_id for t in group.ticks].index(tick.tick_id)
        except ValueError:
            return
        refs = self._group_widgets.get(group.group_id)
        if refs is None:
            return
        table: QTableWidget = refs["table"]
        table.blockSignals(True)
        table.clearSelection()
        table.setCurrentCell(row, 2)
        table.scrollToItem(table.item(row, 2))
        table.blockSignals(False)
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
        self._cancel_manual_panel()
        groups = self._panel.axis_groups if self._panel else []
        if not groups:
            self.btn_add_tick.setChecked(False)
            self._page_status("请先通过「增删坐标轴…」添加坐标轴")
            return
        self._axis_tab_changed(self.tabs.currentIndex())

    def _axis_tab_changed(self, index: int) -> None:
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
        self.btn_add_tick.setText(f"连续添加 {name}（点击结束）")
        self._page_status(f"连续添加 {name}刻度：点击位置后输入值；切换右侧轴标签换轴，按 Esc 结束", 0)

    def _manual_tick_value(self, group: AxisGroup, text: str):
        from app.axes.tick_ocr import parse_tick
        import math
        if group.manual_model_type == "category":
            return ("category", float(len(group.ticks)), text) if text.strip() else None
        parsed = parse_tick(text)
        if parsed and math.isfinite(parsed[1]):
            return parsed
        self._page_status("数值刻度必须输入有效数值；文字类别请先选择 category 坐标类型")
        return None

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

        value_text, ok = QInputDialog.getText(self, "刻度值", f"在 ({x:.0f}, {y:.0f}) 添加刻度，输入数值：")
        if not ok or not value_text.strip():
            return
        from app.axes.tick_ocr import parse_tick

        parsed = (self._manual_tick_value(group, value_text.strip()) if group.manual_model_type
                  else parse_tick(value_text.strip()))
        if group.manual_model_type and parsed is None:
            return
        pixel = x if group.role == "x" else y
        kind, value, text = (parsed if parsed else ("category", float("nan"), value_text.strip()))
        if value != value:  # NaN → category 用索引
            value = float(len(group.ticks))
        tick = AxisTick(pixel=pixel, value=value, text=value_text.strip(),
                        kind=kind, source="manual", confidence=1.0, image_position=(x, y))
        group.ticks.append(tick)
        self._refit_group(group)
        self.recalculated.emit()

    @tracked_action("axis.tick.move", "human")
    def _tick_dragged(self, group: AxisGroup, tick: AxisTick, x: float, y: float) -> None:
        tick.pixel = x if group.role == "x" else y
        tick.image_position = (x, y)
        tick.source = "manual"
        self._refit_group(group)
        self._refresh_tick_row(group, tick)   # 【用户实测④】拖圈→表格像素即时联动
        # 【GUI 修复】拖动的刻度行自动选中 → 深红虚线跟随新位置画出
        # （此前虚线只画"表格选中行"，用户不点表格就永远看不到虚线动）
        self._select_tick(group, tick)
        self.recalculated.emit()

    def _refresh_tick_row(self, group: AxisGroup, tick: AxisTick) -> None:
        """定点刷新该刻度的表格行（像素/来源列）——不重建表格、不动滚动位置。"""
        refs = self._group_widgets.get(group.group_id)
        if refs is None:
            return
        table = refs["table"]
        try:
            row = group.ticks.index(tick)
        except ValueError:
            return
        if table.item(row, 1) is None:
            return
        table.blockSignals(True)
        table.item(row, 1).setText(f"{tick.pixel:.1f}")
        table.item(row, 3).setText(tick.source)
        table.blockSignals(False)
        self._refresh_group_status(refs)

    @tracked_action("axis.tick.edit", "human")
    def _on_table_edit(self, group: AxisGroup, item: QTableWidgetItem) -> None:
        row = item.row()
        if row >= len(group.ticks):
            return
        if item.column() == 0:
            return  # 序号列只读
        tick = group.ticks[row]
        text = item.text().strip()
        if item.column() in (1, 2) and not text:
            group.calibration_cleared = True
            if item.column() == 1:
                tick.pixel = None
                tick.image_position = None
            else:
                tick.value, tick.text = None, ""
            tick.source = "manual"
            self._refit_group(group)
            self.recalculated.emit()
            return
        if item.column() == 1:
            try:
                new_pixel = float(text)
                import math
                if not math.isfinite(new_pixel):
                    raise ValueError("刻度位置必须是有限数值")
                tick.pixel = new_pixel
                if tick.image_position is not None:
                    px, py = tick.image_position
                    tick.image_position = (new_pixel, py) if group.role == 'x' else (px, new_pixel)
            except ValueError:
                table = item.tableWidget()
                blocked = table.blockSignals(True)
                item.setText("" if tick.pixel is None else f"{tick.pixel:g}")
                table.blockSignals(blocked)
                return
            tick.source = "manual"
            # 【A7 联动修复】像素编辑后图上刻度圈立即移动（与值编辑分支同款
            # 跟手——此前只重拟合+画虚线，圆圈不动=用户实测"图上不联动"）
            self._draw_ticks()
        elif item.column() == 2:
            from app.axes.tick_ocr import parse_tick

            if group.manual_model_type:
                parsed = self._manual_tick_value(group, text)
                if parsed is None:
                    with QSignalBlocker(item.tableWidget()):
                        item.setText(tick.text or str(tick.value))
                    return
                tick.kind, tick.value, tick.text = parsed
                tick.source = "manual"
                self._refit_group(group)
                self._draw_ticks()
                self._select_tick(group, tick)
                self.recalculated.emit()
                return
            parsed = parse_tick(text)
            value_ok = parsed is not None
            if value_ok:
                _kind, tick.value, tick.text = parsed
            else:
                tick.text = text
                tick.value = float(len(group.ticks))
            tick.source = "manual"
            # 修改刻度含义不改变用户指定的像素位置。
        self._refit_group(group)
        # 【GUI 修复】刚编辑的刻度行自动选中 → 虚线立即跟随（值变→吸附→
        # 圆圈+虚线都到新位置；像素变→虚线到新像素）
        self._select_tick(group, tick)
        self.recalculated.emit()

    @tracked_action("axis.tick.delete", "human")
    def _remove_tick(self, group: AxisGroup, tick: AxisTick) -> None:
        group.ticks = [t for t in group.ticks if t.tick_id != tick.tick_id]
        group.calibration_cleared = True
        self._refit_group(group)
        self.recalculated.emit()

    @tracked_action("axis.cells.clear", "human")
    def _clear_selected(self, group: AxisGroup) -> None:
        table = self._group_widgets[group.group_id]["table"]
        selected = {(i.row(), i.column()) for i in table.selectedIndexes()}
        if not any(c in (1, 2) for _, c in selected):
            return
        remaining = []
        for row, tick in enumerate(group.ticks):
            pixel, value = (row, 1) in selected, (row, 2) in selected
            if pixel and value:
                continue
            if pixel:
                tick.pixel = None
                tick.image_position = None
            if value:
                tick.value, tick.text = None, ""
            if pixel or value:
                tick.source = "manual"
            remaining.append(tick)
        group.ticks = remaining
        group.calibration_cleared = True
        self._refit_group(group)
        self.recalculated.emit()

    @tracked_action("axis.model.edit", "human")
    def _set_model_type(self, group: AxisGroup, model_type: str) -> None:
        if group.manual_model_type != model_type or group.model_type != model_type:
            group.manual_model_type = model_type
            self._refit_group(group, force_type=model_type)
            self.recalculated.emit()

    def _edit_label(self, group: AxisGroup) -> None:
        from PySide6.QtWidgets import QInputDialog

        label, ok = QInputDialog.getText(self, "轴标签", "标签：", text=group.label)
        if ok:
            with transaction(project_for(self), "axis.label.edit", details={"axis_id": group.group_id}):
                group.label = label
            unit, ok2 = QInputDialog.getText(self, "单位", "单位：", text=group.unit)
            if ok2:
                with transaction(project_for(self), "axis.unit.edit", details={"axis_id": group.group_id}):
                    group.unit = unit

    # ------------------------------------------------------------------ 重拟合

    @tracked_action("axis.refit", "human", force=True)
    def _manual_refit(self, group: AxisGroup) -> None:
        self._refit_group(group, force=True)
        self.recalculated.emit()

    def _refit_group(self, group: AxisGroup, *, force: bool = False,
                     force_type: Optional[str] = None) -> None:
        if self._panel is not None and is_manual(self._target, self._panel, 'calibration'):
            self._panel.points_need_reextract = True
        self._engine.recalc.refit_axis_group(
            group, force_type=force_type)
        self._populate_tables(group)
        refs = self._group_widgets.get(group.group_id)
        if refs:
            self._refresh_group_status(refs)
        self._recompute_points_only()
        self._draw_ticks()
        # 虚线跟随重拟合后的最新像素位置重绘（改值/拖动/换模型后不再停留在旧位置）
        self._on_tick_selection(group)

    def _refresh_group_status(self, refs: dict) -> None:
        group: AxisGroup = refs["group"]
        error = group.fit_error or {}
        valid, reason = validate_axis_group(group)
        refs["conf"].setText(f"{'定标有效，请核对' if valid else '待定标'} · {len(group.ticks)} 个刻度")
        refs["conf"].setToolTip((reason + "\n" if reason else "") +
            f"模型：{group.model_type} | 置信度：{group.confidence:.0%} | "
            f"R²={error.get('r2', 0):.4f} nRMSE={error.get('normalized_rmse', 0):.4f} | "
            f"刻度 {len(group.ticks)} 个（{group.review_state}）"
        )

    def _recompute_points_only(self) -> None:
        if self._panel:
            self._engine.recalc.recompute_panel(self._panel)

    @tracked_action("axis.recompute", "human")
    def _recompute_all(self) -> None:
        if self._panel:
            with self._busy("正在重新计算全部数据"):
                self._engine.recalc.recompute_panel(self._panel)
            self._draw_ticks()
            self.recalculated.emit()

    @tracked_action("axis.confirm", "human")
    def confirm_all(self) -> None:
        if self._panel is None:
            return
        if not self.calibration_ready():
            return
        for group in self._panel.axis_groups:
            group.review_state = ReviewState.CONFIRMED
        self.btn_add_tick.setChecked(False)
        self.confirmed.emit()

    def calibration_ready(self) -> bool:
        if self._panel is None:
            return False
        groups = self._panel.axis_groups
        if self._target.extraction_mode == "manual":
            if self._panel.group("x") is None:
                self._page_status("待定标：请先添加 X 轴")
                return False
            if not self._panel.series or any(not any(g.role == "y" and g.group_id == s.axis_group_id
                    for g in groups) for s in self._panel.series):
                self._page_status("待定标：系列缺少有效 Y 轴绑定，请先建立坐标轴并检查系列归属")
                return False
        for group in groups:
            valid, reason = validate_axis_group(group)
            if not valid:
                self._page_status(f"待定标：{group.role.upper()}（{group.side}）{reason}")
                return False
        return True
