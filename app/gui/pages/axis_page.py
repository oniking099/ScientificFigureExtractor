"""XY 轴定标页（P6，第十至十四节）：机器先定标 → 用户可视化确认/修改。

左：目标高质量图像（缩放/平移；点击添加 Tick、拖动 Tick 圆点）
右：轴组面板（X / Y1 / Y2 tab）——Tick 表（像素/值可编辑）、添加/删除、
    坐标类型下拉、置信度、确认按钮。任何修改 → 立即重拟合 + 全量重算。
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QPushButton,
    QSplitter, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.gui.widgets.chart_image_view import (ChartImageView,
                                               SOURCE_LEGEND_HTML,
                                               tick_mod_style)
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import AxisGroup, AxisTick, ExtractionTarget, Panel, ReviewState
from app.workbench.recalc import axis_model_of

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
        self.btn_add_tick = QPushButton("图上添加刻度（点击后选图中位置）")
        self.btn_add_tick.setCheckable(True)
        self.btn_confirm = QPushButton("✓ 确认定标，进入取点")
        self.btn_confirm_crop = QPushButton("确认裁剪范围")
        self.btn_confirm_crop.setEnabled(False)
        self.btn_confirm_crop.setToolTip(
            "【V4】橙虚线框=裁剪隔离范围（量程边界）。拖动角/边手柄或整体拖动"
            "调整（纯显示不改数据），点此确认后重跑：隔离过滤→延长线吸附→"
            "数量校验→排序。注意：扩大范围不会找回已剔除的点（需「重新取点」）")
        self.source_legend = QLabel(SOURCE_LEGEND_HTML)
        self.source_legend.setStyleSheet("font-size: 11px;")
        top.addWidget(self.title)
        top.addWidget(self.panel_selector)
        top.addStretch(1)
        top.addWidget(self.source_legend)
        top.addWidget(self.btn_add_tick)
        top.addWidget(self.btn_confirm)
        top.addWidget(self.btn_confirm_crop)
        layout.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.image_view = ChartImageView()
        splitter.addWidget(self.image_view)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        self.tabs = QTabWidget()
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
        self.title.setText(
            f"XY 轴定标 — {target.caption[:40] or target.target_id} / Panel {panel.label}"
        )
        self._build_tabs()
        self._draw_ticks()

    def _build_tabs(self) -> None:
        self.tabs.clear()
        self._group_widgets = {}
        for group in self._panel.axis_groups:
            name = {"x": "X 轴", "y": "Y1（左）" if group.side == "left" else "Y2（右）"}[group.role] \
                if group.role == "y" else "X 轴"
            page = QWidget()
            page_layout = QVBoxLayout(page)

            table = QTableWidget(0, 5)
            table.setHorizontalHeaderLabels(["序号", "像素", "值", "来源", "删除"])
            table.horizontalHeader().setStretchLastSection(True)
            # Excel 式选择：单点击单元格 / 拖动多选（第二类反馈）；
            # 【GUI 修复】单击选中即进入编辑（用户预期"点数值就能改"）
            table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectItems)
            table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
            table.setEditTriggers(
                QTableWidget.EditTrigger.CurrentChanged
                | QTableWidget.EditTrigger.AnyKeyPressed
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

            model_combo.currentTextChanged.connect(lambda _t, g=group: None)
            btn_refit.clicked.connect(lambda _=False, g=group: self._refit_group(g, force=True))
            table.itemChanged.connect(
                lambda item, g=group: self._on_table_edit(g, item))
            label_edit.clicked.connect(lambda _=False, g=group: self._edit_label(g))
            model_combo.currentTextChanged.connect(
                lambda text, g=group: self._set_model_type(g, text))

        self._populate_tables()

    def _populate_tables(self) -> None:
        for refs in self._group_widgets.values():
            table: QTableWidget = refs["table"]
            table.blockSignals(True)
            table.setRowCount(0)
            for index, tick in enumerate(refs["group"].ticks):
                row = table.rowCount()
                table.insertRow(row)
                no_item = QTableWidgetItem(str(index + 1))
                no_item.setFlags(no_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                table.setItem(row, 0, no_item)
                table.setItem(row, 1, QTableWidgetItem(f"{tick.pixel:.1f}"))
                table.setItem(row, 2, QTableWidgetItem(tick.text or f"{tick.value:g}"))
                table.setItem(row, 3, QTableWidgetItem(tick.source))
                btn = QPushButton("删除")
                btn.clicked.connect(lambda _=False, g=refs["group"], t=tick: self._remove_tick(g, t))
                table.setCellWidget(row, 4, btn)
            table.blockSignals(False)
            refs["model_combo"].setCurrentText(refs["group"].model_type)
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
                    # 【V4 §5.5】刻度圈按修改来源着色（人工绿/VLM 橙/CV 紫/默认轴色）
                    mod_color, _label = tick_mod_style(tick)
                    color = mod_color or base
                    if group.role == "x":
                        x, y = tick.pixel, self.image_view.image_size()[1] - 8
                    else:
                        x, y = 8 if group.side == "left" else self.image_view.image_size()[0] - 8, tick.pixel
                    marker = MovableMarker(x, y, radius=7, color=color)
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
        self._page_status(
            "裁剪范围已修改（未生效）——点「确认裁剪范围」重跑隔离过滤/吸附/校验")

    def _confirm_crop_rect(self) -> None:
        rect = getattr(self, "_pending_crop_rect", None)
        if rect is None or self._panel is None:
            return
        self._panel.isolation_bbox = (rect.x(), rect.y(),
                                      rect.x() + rect.width(),
                                      rect.y() + rect.height())
        try:
            from app.workbench.v4_pipeline import post_process_panel
            with self._busy("正在按新裁剪范围重新校验"):
                stats = post_process_panel(self._panel, engine=self._engine)
            self._page_status(
                f"裁剪范围已确认：重跑后处理（剔除 {stats['removed']}、"
                f"吸附 {stats['snapped']}、疑似重复 {stats['dups']}）")
        except Exception as exc:
            self._page_status(f"裁剪确认后处理失败：{exc}")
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
                    point.pixel_x, point.pixel_y, "", "#16a085", radius=4)

    # ------------------------------------------------------------------ 交互

    def _toggle_add_tick(self, checked: bool) -> None:
        if not checked:
            self._pending_click = None
            return
        groups = self._panel.axis_groups if self._panel else []
        names = []
        for g in groups:
            names.append("X 轴" if g.role == "x" else ("Y1（左）" if g.side == "left" else "Y2（右）"))
        from PySide6.QtWidgets import QInputDialog

        which, ok = QInputDialog.getItem(self, "添加刻度到哪个轴", "轴：", names, 0, False)
        if not ok:
            self.btn_add_tick.setChecked(False)
            return
        index = names.index(which)
        self._pending_click = groups[index].group_id
        self.image_view.setDragMode(self.image_view.dragMode())  # 保持
        self.btn_add_tick.setText("请在图中点击刻度位置…")

    def _on_image_click(self, x: float, y: float) -> None:
        if not self._pending_click or self._panel is None:
            return
        group = next((g for g in self._panel.axis_groups if g.group_id == self._pending_click), None)
        if group is None:
            return
        from PySide6.QtWidgets import QInputDialog

        value_text, ok = QInputDialog.getText(self, "刻度值", f"在 ({x:.0f}, {y:.0f}) 添加刻度，输入数值：")
        if not ok or not value_text.strip():
            self.btn_add_tick.setChecked(False)
            self.btn_add_tick.setText("图上添加刻度（点击后选图中位置）")
            return
        from app.axes.tick_ocr import parse_tick

        parsed = parse_tick(value_text.strip())
        pixel = x if group.role == "x" else y
        value, kind, text = (parsed if parsed else (float("nan"), "category", value_text.strip()))
        if value != value:  # NaN → category 用索引
            value = float(len(group.ticks))
        tick = AxisTick(pixel=pixel, value=value, text=value_text.strip(),
                        kind=kind, source="manual", confidence=1.0)
        group.ticks.append(tick)
        self._pending_click = None
        self.btn_add_tick.setChecked(False)
        self.btn_add_tick.setText("图上添加刻度（点击后选图中位置）")
        self._refit_group(group)
        self.recalculated.emit()

    def _tick_dragged(self, group: AxisGroup, tick: AxisTick, x: float, y: float) -> None:
        tick.pixel = x if group.role == "x" else y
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

    def _on_table_edit(self, group: AxisGroup, item: QTableWidgetItem) -> None:
        row = item.row()
        if row >= len(group.ticks):
            return
        if item.column() == 0:
            return  # 序号列只读
        tick = group.ticks[row]
        text = item.text().strip()
        if item.column() == 1:
            try:
                tick.pixel = float(text)
            except ValueError:
                return
            tick.source = "manual"
            # 【A7 联动修复】像素编辑后图上刻度圈立即移动（与值编辑分支同款
            # 跟手——此前只重拟合+画虚线，圆圈不动=用户实测"图上不联动"）
            self._draw_ticks()
        elif item.column() == 2:
            from app.axes.tick_ocr import parse_tick

            parsed = parse_tick(text)
            value_ok = parsed is not None
            if value_ok:
                _kind, tick.value, tick.text = parsed
            else:
                tick.text = text
                tick.value = float(len(group.ticks))
            tick.source = "manual"
            # 【P2 值→像素吸附】值编辑后先按"新值+旧像素"重拟合，若新值的
            # 隐含像素与当前像素差 >2px，把像素吸附过去再重拟合一次（仅一次，
            # 防振荡）；图上圆圈与深红虚线随新像素移动——改值立即跟手
            if value_ok:
                self._engine.recalc.refit_axis_group(group)
                implied = axis_model_of(group).value_to_pixel(tick.value)
                if implied == implied and abs(implied - tick.pixel) > 2:  # NaN（log 轴越界）跳过
                    tick.pixel = implied
                    self._engine.recalc.refit_axis_group(group)
                self._draw_ticks()
        self._refit_group(group)
        # 【GUI 修复】刚编辑的刻度行自动选中 → 虚线立即跟随（值变→吸附→
        # 圆圈+虚线都到新位置；像素变→虚线到新像素）
        self._select_tick(group, tick)
        self.recalculated.emit()

    def _remove_tick(self, group: AxisGroup, tick: AxisTick) -> None:
        group.ticks = [t for t in group.ticks if t.tick_id != tick.tick_id]
        self._refit_group(group)
        self.recalculated.emit()

    def _set_model_type(self, group: AxisGroup, model_type: str) -> None:
        if group.model_type != model_type:
            self._refit_group(group, force_type=model_type)
            self.recalculated.emit()

    def _edit_label(self, group: AxisGroup) -> None:
        from PySide6.QtWidgets import QInputDialog

        label, ok = QInputDialog.getText(self, "轴标签", "标签：", text=group.label)
        if ok:
            group.label = label
            unit, ok2 = QInputDialog.getText(self, "单位", "单位：", text=group.unit)
            if ok2:
                group.unit = unit

    # ------------------------------------------------------------------ 重拟合

    def _refit_group(self, group: AxisGroup, *, force: bool = False,
                     force_type: Optional[str] = None) -> None:
        self._engine.recalc.refit_axis_group(
            group, force_type=force_type)
        refs = self._group_widgets.get(group.group_id)
        if refs:
            self._refresh_group_status(refs)
        self._recompute_points_only()
        # 虚线跟随重拟合后的最新像素位置重绘（改值/拖动/换模型后不再停留在旧位置）
        self._on_tick_selection(group)

    def _refresh_group_status(self, refs: dict) -> None:
        group: AxisGroup = refs["group"]
        error = group.fit_error or {}
        refs["conf"].setText(
            f"模型：{group.model_type} | 置信度：{group.confidence:.0%} | "
            f"R²={error.get('r2', 0):.4f} nRMSE={error.get('normalized_rmse', 0):.4f} | "
            f"刻度 {len(group.ticks)} 个（{group.review_state}）"
        )

    def _recompute_points_only(self) -> None:
        if self._panel:
            self._engine.recalc.recompute_panel(self._panel)

    def _recompute_all(self) -> None:
        if self._panel:
            with self._busy("正在重新计算全部数据"):
                self._engine.recalc.recompute_panel(self._panel)
            self._draw_ticks()
            self.recalculated.emit()

    def confirm_all(self) -> None:
        if self._panel is None:
            return
        for group in self._panel.axis_groups:
            group.review_state = ReviewState.CONFIRMED
        self.confirmed.emit()
