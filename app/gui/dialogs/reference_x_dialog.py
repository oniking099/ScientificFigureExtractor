from math import isclose

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton,
                               QTableWidgetItem, QVBoxLayout)

from app.gui.widgets.chart_image_view import ChartImageView
from app.workbench.caption_registry import display_identity
from app.workbench.decimal_display import decimal_text, is_decimal_cell
from app.gui.widgets.editable_table import EditableTable
from app.workbench.reference_axis import fit_reference_x, plot_box


class ReferenceXDialog(QDialog):
    """Select reference marks on the original page without editing the live panel."""

    def __init__(self, engine, target, panel, axis_types, parent=None):
        super().__init__(parent)
        self.engine, self.target, self.panel = engine, target, panel
        self.candidate = None
        self.decimal_cells = []
        self.setWindowTitle("从原文引用 X 刻度")
        self.resize(940, 680)
        root = QVBoxLayout(self)
        label = panel.label or str(target.panels.index(panel)+1)
        root.addWidget(QLabel(f"当前子图：第 {target.page_no} 页  {display_identity(target)} / {label}（绿框）"))
        instructions = QLabel("上下图的 X 刻度对齐时，点击同列参考轴上的至少两个刻度线，填写各自的原文值。"
                              "滚轮缩放，中键平移。应用后替换绿框子图的 X 定标。")
        instructions.setWordWrap(True)
        root.addWidget(instructions)
        body = QHBoxLayout()
        root.addLayout(body, 1)
        owner_view = getattr(parent, "image_view", None)
        self.image_view = ChartImageView(view_states=getattr(owner_view, "view_states", None))
        dpi = int(round(target.analysis_dpi))
        self.scale = dpi / 72.
        self.image_view.set_image(engine.document.render_page(target.page_no, dpi),
                                  key=f"reference-x/{target.target_id}/{panel.panel_id}/{target.page_no}")
        self.image_view.set_click_mode(True)
        self.image_view.clicked.connect(self.pick)
        body.addWidget(self.image_view, 3)
        side = QVBoxLayout()
        body.addLayout(side, 1)
        side.addWidget(QLabel("X 轴类型"))
        self.axis_type = QComboBox()
        self.axis_type.addItems(axis_types)
        group = panel.group("x")
        if group:
            self.axis_type.setCurrentText(group.manual_model_type or group.model_type)
        side.addWidget(self.axis_type)
        self.values = EditableTable(0, 0)
        self.values.set_structure_delete_handler(self._delete_sections)
        self.values.set_decimal_action(self._format_selected_decimals)
        self.values.horizontalHeader().setContextMenuPolicy(Qt.CustomContextMenu)
        self.values.horizontalHeader().customContextMenuRequested.connect(self.values.clear_column_menu)
        self.values.paste_requested.connect(self._paste_values)
        self.values.itemChanged.connect(self._value_edited)
        self.axis_type.currentTextChanged.connect(self._refresh_value_display)
        self.values.horizontalHeader().setStretchLastSection(True)
        side.addWidget(self.values)
        remove = QPushButton("移除选中刻度")
        remove.clicked.connect(self._remove)
        side.addWidget(remove)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)
        buttons = QHBoxLayout()
        buttons.addStretch()
        self.apply_button = QPushButton("应用到当前子图")
        self.apply_button.clicked.connect(self._prepare)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(self.apply_button)
        buttons.addWidget(cancel)
        root.addLayout(buttons)
        for button in (remove,self.apply_button,cancel):
            button.setAutoDefault(False)
        if group:
            for tick in group.ticks:
                source = group.reference_page_ticks.get(tick.tick_id)
                if source and tick.pixel is not None and isclose(target.transform.page_to_analysis(*source)[0], tick.pixel):
                    self._add(*source, tick.inputs.get('value', tick.text), tick.tick_id)
        self._redraw()

    def _add(self, x, y, text, tick_id=None):
        for key, name in (('position', '原文位置（pt）'), ('value', '刻度值')):
            if self._column(key) < 0:
                col = 0 if key == 'position' else self.values.columnCount()
                self.values.insertColumn(col)
                header = QTableWidgetItem(name)
                header.setData(Qt.UserRole, key)
                self.values.setHorizontalHeaderItem(col, header)
        row = self.values.rowCount()
        self.values.insertRow(row)
        pos = QTableWidgetItem()
        self._set_position(pos, (x, y), bool(tick_id and is_decimal_cell(self.panel, tick_id, 'reference_position')))
        pos.setFlags(pos.flags() & ~Qt.ItemIsEditable)
        self.values.setItem(row,self._column('position'),pos)
        value = QTableWidgetItem()
        self._set_value(value, text, bool(tick_id and is_decimal_cell(self.panel, tick_id, 'value')))
        with QSignalBlocker(self.values):
            self.values.setItem(row, self._column('value'), value)

    @staticmethod
    def _set_position(item, point, marked):
        item.setData(Qt.UserRole, {'point': point, 'decimal_display': marked})
        item.setText(', '.join(decimal_text(n) if marked else f'{n:.1f}' for n in point))

    def _decimal_value(self, raw):
        if self.axis_type.currentText() not in ('category', 'datetime'):
            return decimal_text(raw)
        return None

    def _set_value(self, item, raw, marked):
        # Dialog undo restores UserRole as well as the visible text. Keep the exact
        # original here so accepting a display-only edit cannot change the fit.
        item.setData(Qt.UserRole, raw if marked else None)
        item.setText((self._decimal_value(raw) if marked else None) or raw)

    def _format_selected_decimals(self):
        with QSignalBlocker(self.values):
            for index in self.values.selectedIndexes():
                if self.values.isRowHidden(index.row()) or self.values.isColumnHidden(index.column()):
                    continue
                item = self.values.item(index.row(), index.column())
                if index.column() == self._column('position') and item is not None:
                    self._set_position(item, item.data(Qt.UserRole)['point'], True)
                elif item is not None:
                    raw = item.data(Qt.UserRole) if item.data(Qt.UserRole) is not None else item.text()
                    if self._decimal_value(raw) is not None:
                        self._set_value(item, raw, True)
        if draft := getattr(self, '_undo_draft', None):
            draft.schedule()

    def _refresh_value_display(self):
        column = self._column('value')
        with QSignalBlocker(self.values):
            for row in range(self.values.rowCount()):
                item = self.values.item(row, column)
                if item is not None and item.data(Qt.UserRole) is not None:
                    self._set_value(item, item.data(Qt.UserRole), True)

    def _value_edited(self, item):
        if item.column() == self._column('value') and item.data(Qt.UserRole) is not None:
            with QSignalBlocker(self.values):
                self._set_value(item, item.text(), True)

    def _paste_values(self, changes):
        for row, col, raw in changes:
            if col == self._column('value') and (item := self.values.item(row, col)) is not None:
                with QSignalBlocker(self.values):
                    self._set_value(item, raw, item.data(Qt.UserRole) is not None)
        if draft := getattr(self, '_undo_draft', None):
            draft.schedule()

    def _column(self, key):
        return next((c for c in range(self.values.columnCount())
                     if self.values.horizontalHeaderItem(c).data(Qt.UserRole) == key), -1)

    def _delete_sections(self, kind, indexes):
        self.values.remove_grid_sections(kind, indexes)
        self._redraw()

    def pick(self, x, y):
        width,height = self.image_view.image_size()
        if not (0 <= x < width and 0 <= y < height):
            return
        px,py = x/self.scale, y/self.scale
        left,_,right,_ = plot_box(self.panel)
        if not left <= self.target.transform.page_to_analysis(px,py)[0] <= right:
            self.hint.setText("点在当前子图的左右边界之外。请选与绿框同列的参考刻度。")
            return
        self._add(px,py,"")
        self._redraw()
        item = self.values.item(self.values.rowCount()-1,self._column('value'))
        self.values.setCurrentItem(item)
        self.values.setFocus()
        self.values.editItem(item)
        self.hint.setText("填写选中刻度的值，然后可继续点下一处。")

    def _remove(self):
        self._delete_sections('row', {i.row() for i in self.values.selectedIndexes()})

    def _redraw(self):
        view = self.image_view
        view.clear_overlays()
        x1,y1,x2,y2 = plot_box(self.panel)
        transform = self.target.transform
        coords = (*transform.analysis_to_page(x1,y1), *transform.analysis_to_page(x2,y2))
        view.add_rect(*(v*self.scale for v in coords),color="#168039")
        col = self._column('position')
        for row in range(self.values.rowCount()):
            item = self.values.item(row, col) if col >= 0 else None
            if item is None or item.data(Qt.UserRole) is None:
                continue
            x,y = item.data(Qt.UserRole)['point']
            view.add_axis_guide("x", x*self.scale)
            view.add_point_marker(x*self.scale,y*self.scale,label=str(row+1))

    def _prepare(self):
        self.apply_button.setFocus()  # commit an open value editor
        position, value = self._column('position'), self._column('value')
        observations = []
        formats = {}
        for row in range(self.values.rowCount()):
            pos = self.values.item(row,position) if position >= 0 else None
            cell = self.values.item(row,value) if value >= 0 else None
            if pos is None or cell is None or not cell.text().strip():
                self.hint.setText('请补齐参考位置与刻度值，或移除不完整的行。')
                return
            location = pos.data(Qt.UserRole)
            point = tuple(location['point'])
            original = cell.data(Qt.UserRole)
            label = original if original is not None else cell.text()
            observations.append((*point, label))
            formats[point] = (location['decimal_display'], original if self._decimal_value(original) is not None else None)
        try:
            self.candidate = fit_reference_x(self.engine.recalc, self.target, self.panel,
                                             observations, self.axis_type.currentText())
        except (ValueError, ArithmeticError) as exc:
            self.hint.setText(str(exc))
            return
        self.decimal_cells = []
        for tick in self.candidate.ticks:
            marked_position, original = formats[self.candidate.reference_page_ticks[tick.tick_id]]
            if marked_position:
                self.decimal_cells.append((tick.tick_id, 'reference_position'))
            if original is not None:
                self.decimal_cells.append((tick.tick_id, 'value'))
                tick.inputs['value'] = original
        self.accept()
