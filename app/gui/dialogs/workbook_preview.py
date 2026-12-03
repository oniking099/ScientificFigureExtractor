"""Preview the exported Sheet1 and edit its sources on a private project copy."""
from copy import deepcopy

from openpyxl import Workbook
from openpyxl.utils import get_column_letter
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox,
                               QHBoxLayout, QLabel, QMenu, QPushButton, QStackedWidget,
                               QTableWidgetItem, QVBoxLayout)

from app.gui.pages.points_page import PointsPage
from app.gui.pages.table_page import TablePage
from app.gui.widgets.editable_table import EditableTable
from app.io.paper_sheet import write_paper_sheet
from app.io.visible_workbook import visible_blocks
from app.workbench.calibration_adoption import invalidate
from app.workbench.caption_registry import display_identity
from app.workbench.history import _copy, _merge_revision, transaction
from app.workbench.models import WorkbenchProject
from app.workbench.session_undo import SessionUndo


_TABLE = ('table_cells', 'table_header_rows', 'empty_table_rows', 'table_output')
_POINTS = ('point_table', 'series')


class _PreviewPoints(PointsPage):
    def show_grid(self, target, panel, focus):
        self._target, self._panel, self._focus_mode = target, panel, focus
        self._entry_rows, self._entry_fields = set(), set()
        self._reload_table(defer_selection=True)

    def _redraw(self):
        # The workbook has no image or draggable overlays.
        pass

    def _on_table_selection(self, **kwargs):
        pass


def _source_state(target):
    return _copy({field: getattr(target, field) for field in _TABLE})


def _chart_state(panel):
    return _copy({'point_table': panel.point_table, 'series': [s.to_dict() for s in panel.series],
                  'points_user_emptied': panel.collection.get('points_user_emptied')})


def _sheet_text(cell):
    value = cell.value
    if value is None:
        return ''
    if cell.data_type != 'n':
        return str(value)
    text = format(value, '.15g') if isinstance(value, float) else str(value)
    mask = cell.number_format
    if len(mask) > 1 and not mask.strip('0') and value == int(value):
        return format(int(value), f'0{len(mask) + (value < 0)}d')
    number_mask, quoted, suffix = mask.partition('"')
    if number_mask in ("0.00", "0.000"):
        text = format(value, f'.{len(number_mask) - 2}f')
    if quoted and suffix.endswith('"') and number_mask in ("General", "0.00", "0.000"):
        text += suffix[:-1].replace('""', '"')
    return text


class WorkbookPreviewDialog(QDialog):
    owns_undo_history = True

    def __init__(self, window):
        super().__init__(window)
        self.workbench = window
        self.original = window.project
        # Legacy table recovery verifies the automatic result against the original journal.
        self.project = WorkbenchProject.from_dict(deepcopy(self.original.to_dict()))
        self.project.source_document_bytes = self.original.source_document_bytes
        self.project.rendered_pdf_bytes = self.original.rendered_pdf_bytes
        self.base = {}
        self.entries = {}
        self._base_summary_decimals = list(self.original.export_overrides.get('decimal_summary_cells', ()))
        self._summary_decimal_keys = {}
        self.setWindowTitle('预览 Excel')
        self.resize(920, 580)
        layout = QVBoxLayout(self)
        self.blocks = QComboBox()
        self.blocks.setAccessibleName('选择文献汇总或要编辑的来源')
        self.blocks.addItem('Sheet1 · 本篇文献汇总')
        layout.addWidget(self.blocks)
        for block in visible_blocks(self.project):
            target, panel = block.target, block.panel
            key = (target.target_id, panel.panel_id if panel is not None else '')
            self.entries[key] = (target, panel)
            self.base[key] = _chart_state(panel) if panel is not None else _source_state(target)
            label = f'编辑来源 · 第 {target.page_no} 页 · {display_identity(target)} · '
            self.blocks.addItem(label + ('原表' if panel is None else f'子图 {panel.label}'), key)

        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.summary = EditableTable()
        self.summary.setAccessibleName('文献汇总表 Sheet1')
        self.summary.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.summary.setWordWrap(False)
        self.summary.setContextMenuPolicy(Qt.CustomContextMenu)
        self.summary.customContextMenuRequested.connect(
            lambda pos: self._decimal_menu(self.summary, pos, self._format_summary_decimals))
        self.stack.addWidget(self.summary)
        self.source = TablePage(window._engine, lambda: self.project)
        self.source.setParent(self)
        self.source.hide()
        self.points = _PreviewPoints(window._engine, self)
        self.points._history_project_provider = lambda: self.project
        self.points.hide()
        for grid, ordinary_menu, format_cells in (
                (self.source.grid, self.source._content_menu, self.source._format_selected_decimals),
                (self.points.table, self.points._table_content_menu, self.points._format_selected_decimals)):
            # Retain the header's normal rename operation and structural Delete.
            grid.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            grid.customContextMenuRequested.disconnect(ordinary_menu)
            grid.customContextMenuRequested.connect(
                lambda pos, table=grid, handler=format_cells: self._decimal_menu(table, pos, handler))
            for header in (grid.horizontalHeader(), grid.verticalHeader()):
                header.setSectionsMovable(False)
                header.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
            self.stack.addWidget(grid)
        self.source.grid.paste_requested.disconnect(self.source._paste_cells)
        self.points.table.paste_requested.disconnect(self.points._paste_point_cells)
        self.points.table.clear_requested.disconnect(self.points._clear_selected_contents)
        self.source.grid.clear_requested.disconnect(self.source.delete_selection)
        self.source.grid.clear_requested.connect(self._delete_source_sections)

        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        controls = QHBoxLayout()
        self.undo_button = QPushButton('撤回')
        self.redo_button = QPushButton('重做')
        controls.addWidget(self.undo_button)
        controls.addWidget(self.redo_button)
        controls.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText('应用到工程')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('取消')
        controls.addWidget(buttons)
        layout.addLayout(controls)
        self.history = SessionUndo(self.project, self._location, self._update_buttons)
        self.undo_button.clicked.connect(self.undo)
        self.redo_button.clicked.connect(self.redo)
        for binding, slot in ((QKeySequence.StandardKey.Undo, self.undo),
                              (QKeySequence.StandardKey.Redo, self.redo)):
            shortcut = QShortcut(QKeySequence(binding), self)
            shortcut.activated.connect(slot)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.finished.connect(lambda _: self.history.close())
        self.blocks.currentIndexChanged.connect(self._show_block)
        self._update_buttons()
        self._show_block()

    @property
    def grid(self):
        return self.stack.currentWidget()

    def _delete_source_sections(self):
        if self.source.grid.selection_axis() in ('all', 'row', 'column'):
            self.source.delete_selection()

    def _decimal_menu(self, table, pos, handler):
        index = table.indexAt(pos)
        if index.isValid() and not table.selectionModel().isSelected(index):
            table.setCurrentIndex(index)
        menu = QMenu(table)
        action = table.add_decimal_action(menu, handler)
        if table is self.summary:
            action.setEnabled(any((i.row() + 1, i.column() + 1) in self._summary_decimal_keys
                                  for i in table.selectedIndexes()))
        menu.addAction('复制\tCtrl+C', table.copy_selection).setEnabled(table.selectionModel().hasSelection())
        menu.exec(table.viewport().mapToGlobal(pos))

    def _format_summary_decimals(self):
        grid = self.summary
        selected = {self._summary_decimal_keys[(i.row() + 1, i.column() + 1)] for i in grid.selectedIndexes()
                    if (i.row() + 1, i.column() + 1) in self._summary_decimal_keys}
        previous = set(self.project.export_overrides.get('decimal_summary_cells', ()))
        if not selected.difference(previous):
            return
        ranges = grid.selectedRanges()
        current = grid.currentRow(), grid.currentColumn()
        with transaction(self.project, 'table.decimals', 'human'):
            self.project.export_overrides['decimal_summary_cells'] = sorted(previous | selected)
        with QSignalBlocker(grid):
            self._refresh_summary()
            grid.setCurrentCell(*current)
            grid.clearSelection()
            for area in ranges:
                grid.setRangeSelected(area, True)

    def _location(self):
        key = self.blocks.currentData() or ('', '')
        return {'target_id': key[0], 'panel_id': key[1]}

    def _update_buttons(self):
        self.undo_button.setEnabled(self.history.can_undo)
        self.redo_button.setEnabled(self.history.can_redo)

    def _refresh_summary(self):
        book = Workbook()
        try:
            self._summary_decimal_keys.clear()
            write_paper_sheet(book, self.project, decimal_keys=self._summary_decimal_keys)
            sheet = book['Sheet1']
            grid = self.summary
            grid.clearSpans()
            grid.clear()
            grid.setRowCount(sheet.max_row)
            grid.setColumnCount(sheet.max_column)
            letters = [get_column_letter(c) for c in range(1, sheet.max_column + 1)]
            grid.setHorizontalHeaderLabels(letters)
            for row in sheet.iter_rows():
                for cell in row:
                    if cell.value is None:
                        continue
                    item = QTableWidgetItem(_sheet_text(cell))
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    if cell.font.bold:
                        font = grid.font()
                        font.setBold(True)
                        item.setFont(font)
                    if cell.data_type == 'n':
                        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    grid.setItem(cell.row - 1, cell.column - 1, item)
            for area in sheet.merged_cells.ranges:
                grid.setSpan(area.min_row - 1, area.min_col - 1,
                             area.max_row - area.min_row + 1, area.max_col - area.min_col + 1)
            digit_width = grid.fontMetrics().horizontalAdvance('0')
            for c, letter in enumerate(letters):
                size = sheet.column_dimensions.get(letter)
                if size and size.width:
                    grid.setColumnWidth(c, round(size.width * digit_width) + 8)
            # Excel displays A1 across the adjacent empty title cells.
            title = grid.item(0, 0)
            if title and grid.columnSpan(0, 0) == 1:
                needed = grid.fontMetrics().horizontalAdvance(title.text()) + 8
                width = grid.columnWidth(0)
                edge = 1
                while width < needed and edge < grid.columnCount() and grid.item(0, edge) is None:
                    width += grid.columnWidth(edge)
                    edge += 1
                if edge > 1:
                    grid.setSpan(0, 0, 1, edge)
        finally:
            book.close()

    def _show_block(self):
        key = self.blocks.currentData()
        if key is None:
            self.stack.setCurrentWidget(self.summary)
            try:
                self._refresh_summary()
            except ValueError as exc:
                self.summary.clearSpans()
                self.summary.setRowCount(0)
                self.hint.setText(f'汇总待核对。{exc}。可从上方选择对应原表修改后再查看。')
                return
            self.hint.setText('选择上方的原表或子图可编辑数据。')
            return
        self.hint.setText('点行号或列头后按 Delete 删除，按住 Ctrl 或 Shift 可多选。双击列头可改名。')
        target, panel = self.entries[tuple(key)]
        if panel is None:
            self.source.load_target(target)
            self.stack.setCurrentWidget(self.source.grid)
        else:
            self.points.show_grid(target, panel, self.project.view_state.get('points_focus_mode', True))
            self.stack.setCurrentWidget(self.points.table)

    def _history_action(self, action):
        state = action()
        if state is None:
            return
        key = (state.get('target_id'), state.get('panel_id'))
        for index in range(1, self.blocks.count()):
            if tuple(self.blocks.itemData(index)) == key:
                if self.blocks.currentIndex() != index:
                    self.blocks.setCurrentIndex(index)
                    return
                break
        self._show_block()

    def undo(self):
        self._history_action(self.history.undo)

    def redo(self):
        self._history_action(self.history.redo)

    def _changes(self):
        if self.workbench.project is not self.original:
            raise ValueError('当前工程已切换。请取消预览，并从当前工程重新打开。')
        live_targets = {t.target_id: t for t in self.original.targets}
        changes = []
        for key, (target, panel) in self.entries.items():
            before = self.base[key]
            after = _chart_state(panel) if panel is not None else _source_state(target)
            if before == after:
                continue
            live_target = live_targets.get(key[0])
            live_panel = next((p for p in live_target.panels if p.panel_id == key[1]), None) if live_target else None
            if (live_target is None or (panel is not None and live_panel is None)
                    or (panel is None and _source_state(live_target) != before)
                    or (panel is not None and _chart_state(live_panel) != before)):
                raise ValueError('预览期间该表格的数据已更新。请取消并重新打开预览，核对最新内容。')
            changes.append((live_target, live_panel, target, panel))
        return changes

    def accept(self):
        try:
            changes = self._changes()
            decimals = self.project.export_overrides.get('decimal_summary_cells', [])
            summary_changed = decimals != self._base_summary_decimals
            if summary_changed and self.original.export_overrides.get('decimal_summary_cells', []) != self._base_summary_decimals:
                raise ValueError('预览期间汇总表的小数格式已更新，请重新打开预览。')
        except ValueError as exc:
            self.hint.setText(str(exc))
            return
        if changes or summary_changed:
            with transaction(self.original, 'export.preview.edit', 'human'):
                if summary_changed:
                    self.original.export_overrides['decimal_summary_cells'] = list(decimals)
                touched = {}
                for target, panel, edited_target, edited_panel in changes:
                    touched[target.target_id] = target
                    if panel is None:
                        _merge_revision(target, edited_target, only_fields=_TABLE, skip_equal=True)
                    else:
                        _merge_revision(panel, edited_panel, only_fields=_POINTS, skip_equal=True)
                        if 'points_user_emptied' in edited_panel.collection:
                            panel.collection['points_user_emptied'] = edited_panel.collection['points_user_emptied']
                        else:
                            panel.collection.pop('points_user_emptied', None)
                        panel._extract_revision = getattr(panel, '_extract_revision', 0) + 1
                for target in touched.values():
                    invalidate(self.original, target)
                    self.workbench._retire_target_jobs(target)
            for target, panel, _, _ in changes:
                if panel is None and self.workbench.table_page.target is target:
                    self.workbench.table_page.load_target(target)
                elif panel is not None and self.workbench.points_page._panel is panel:
                    self.workbench.points_page._redraw()
                    self.workbench.points_page._reload_table()
        super().accept()


def review_visible_workbook(window) -> bool:
    dialog = WorkbookPreviewDialog(window)
    try:
        return dialog.exec() == QDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()
