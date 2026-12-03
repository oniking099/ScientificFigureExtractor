from copy import copy, deepcopy
from contextlib import nullcontext
import re

from PySide6.QtCore import Qt, QSignalBlocker, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QPushButton,
                               QDialog, QDialogButtonBox, QListWidget, QListWidgetItem, QInputDialog, QMessageBox, QTableWidgetItem, QTableWidgetSelectionRange,
                               QVBoxLayout, QWidget)
from app.gui.pages.table_edit_actions import TableEditActions
from app.workbench.caption_registry import display_identity
from app.tables.edit_layout import arrange_columns, arrange_rows
from app.io.paper_sheet import metric_heading, table_output_conflicts
from app.tables.selected_view import selected_table_view, save_selected_cells, select_table_metrics
from app.tables.paper_observations import _family, available_table_metrics
from app.tables.numeric_export import (bind_manual_identifier,
                                       parse_measurement_value, pending_cell, review_hint,
                                       rename_measurement_header, table_decimal_headers, table_decimal_text, table_number_spelling,
                                       table_display_value, table_spans, visible_table_text)
from app.workbench.history import transaction
from app.workbench.metric_units import split_metric_label
from app.core.task_feedback import TaskCancelled, data_step
from app.gui.widgets.panel_selector import PanelSelector
from app.gui.widgets.editable_table import PointSelectionDelegate
from app.gui.widgets.source_table_grid import SourceTableGrid


class TablePage(TableEditActions, QWidget):
    """Review the measurement grid used by Excel. Materialize it when the user edits or selects columns."""
    def __init__(self, engine, project_provider):
        super().__init__()
        self.engine = engine
        self.project_provider = project_provider
        self.target = None
        self._draft_rows = set()
        self._draft_cols = set()
        self._draft_timer = QTimer(self)
        self._draft_timer.setSingleShot(True)
        self._draft_timer.timeout.connect(self._finish_departed_drafts)
        layout = QVBoxLayout(self)
        self.panel_selector = PanelSelector(layout)
        toolbar = QHBoxLayout()
        self.title = QLabel()
        toolbar.addWidget(self.title)
        toolbar.addStretch()
        self.layout_button = QPushButton('行列编辑')
        self.layout_button.clicked.connect(self._toolbar_menu)
        toolbar.addWidget(self.layout_button)
        reread_button = QPushButton('重新读取框内表格')
        reread_button.setToolTip('按当前选框恢复整张原表；Ctrl+Z 撤回本次重读。')
        reread_button.clicked.connect(self.reread)
        toolbar.addWidget(reread_button)
        self.review_pairs = QPushButton('核对均值与误差')
        self.review_pairs.clicked.connect(self._review_pairs)
        toolbar.addWidget(self.review_pairs)
        layout.addLayout(toolbar)
        self.default_hint = '右键增删行列、移动或排序。选行号或列头后按 Delete 删除。双击列头右边线调宽、行号下边线调高。'
        self.hint = QLabel(self.default_hint)
        layout.addWidget(self.hint)
        self.grid = SourceTableGrid(fill_writer=lambda cells: self._edit_cells(cells, single=False, fill=True))
        self.grid.paste_requested.connect(self._paste_cells)
        self.grid.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.grid.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.grid.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed
                                  | QAbstractItemView.AnyKeyPressed)
        self.grid.setItemDelegate(PointSelectionDelegate(self.grid))
        self.grid.currentCellChanged.connect(lambda *_: self.grid.viewport().update())
        self.grid.currentCellChanged.connect(self._draft_cell_changed)
        self.grid.itemSelectionChanged.connect(self.grid.viewport().update)
        self.grid.clear_requested.connect(self.delete_selection)
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self._content_menu)
        rows = self.grid.verticalHeader()
        rows.setContextMenuPolicy(Qt.CustomContextMenu)
        rows.customContextMenuRequested.connect(lambda pos: self._header_menu('row', pos))
        header = self.grid.horizontalHeader()
        header.setSectionsMovable(True)
        header.setFirstSectionMovable(True)
        header.setContextMenuPolicy(Qt.CustomContextMenu)
        header.customContextMenuRequested.connect(lambda pos: self._header_menu('column', pos))
        header.sectionDoubleClicked.connect(self.prompt_rename)
        header.sectionMoved.connect(self.column_moved)
        self.grid.itemChanged.connect(self.edit)
        layout.addWidget(self.grid)

    def refresh_title(self):
        self.title.setText(f'表格取数 · 第 {self.target.page_no} 页 · {display_identity(self.target)}')

    def load_target(self, target, *, keep_rows=(), keep_cols=()):
        if self.target is not target and (self._draft_rows or self._draft_cols):
            self._finish_blank_drafts(refresh=False)
        self._draft_timer.stop()
        self.target = target
        self.panel_selector.load(target)
        self.refresh_title()
        self.hint.setText(self.default_hint)
        self.view = copy(selected_table_view(self.project_provider(), target))
        cells, rows, cols = self._compact_view(self.view.table_cells, self.view.table_header_rows,
                                          keep_rows=keep_rows, keep_cols=keep_cols)
        self._projection_axes = rows, cols
        self.view.table_header_rows = sum(r < self.view.table_header_rows for r in rows) if cells else 1
        self.view.table_cells = cells
        self._draft_rows = {n for n, r in enumerate(rows) if r in keep_rows}
        self._draft_cols = {n for n, c in enumerate(cols) if c in keep_cols}
        pending = [c for c in cells if pending_cell(c)]
        if getattr(self.view, 'table_metric_choice_needed', False):
            self.hint.setText('当前框内有其他指标，请从「行列编辑 → 选择保留指标」选择需要的列。')
        if getattr(self.view, 'table_source_warning', False):
            self.hint.setText(f'{self.view.table_source_warning}。已保留框内原文供编辑。')
        if pending:
            prefix = f'{self.view.table_source_warning}。' if getattr(self.view, 'table_source_warning', '') else ''
            self.hint.setText(f'{prefix}有 {len(pending)} 格识别结果待核，保存时按当前显示内容写入 Excel。')
        conflict = table_output_conflicts(self.project_provider(), target)
        if conflict:
            self.hint.setText((self.hint.text() + ' ' if pending else '') + conflict)
        with QSignalBlocker(self.grid), QSignalBlocker(self.grid.horizontalHeader()):
            self.grid.clearSpans()
            self.grid.setColumnCount(0)
            self.grid.clear()
            self.grid.setRowCount(max((c['row'] + c.get('rowspan', 1) for c in cells), default=0))
            self.grid.setColumnCount(max((c['col'] + c.get('colspan', 1) for c in cells), default=0))
            # The saved grid includes its heading row. Present it once, in the
            # draggable Qt header; the workbook keeps the original row layout.
            spans = list(table_spans(cells))
            has_heading = self.view.table_header_rows == 1 and not any(r == 0 for r, *_ in spans)
            if self.grid.rowCount():
                self.grid.setRowHidden(0, has_heading)
            if has_heading:
                self.grid.setVerticalHeaderLabels([''] + [str(i) for i in range(1, self.grid.rowCount())])
            for c in cells:
                value = self._cell_text(c)
                item = QTableWidgetItem(value)
                self._style_item(item, c)
                self.grid.setItem(c['row'], c['col'], item)
                if c['row'] == 0 and has_heading:
                    self._set_heading(c, value)
            for r, c, h, w in spans:
                self.grid.setSpan(r, c, h, w)
            self.grid.resizeColumnsToContents()
        self.grid.reset_selection_intent()

    def _draft_cell_changed(self, row, col, previous_row, previous_col):
        if ((previous_row in self._draft_rows and row not in self._draft_rows and row >= 0)
                or (previous_col in self._draft_cols and col not in self._draft_cols and col >= 0)):
            # Let the Qt delegate commit the previous editor before dropping empty slots.
            self._draft_timer.start(0)

    def _finish_departed_drafts(self):
        row, col = self.grid.currentRow(), self.grid.currentColumn()
        self._finish_blank_drafts(self._draft_rows if row in self._draft_rows else (),
                                  self._draft_cols if col in self._draft_cols else ())

    def finish_blank_edits(self):
        """Commit the table's shape before the workbench captures a save or navigation snapshot."""
        self._finish_blank_drafts()

    def _finish_blank_drafts(self, keep_rows=(), keep_cols=(), *, refresh=True):
        self._draft_timer.stop()
        if not (self._draft_rows or self._draft_cols):
            return
        target, project = self.target, self.project_provider()
        self._draft_rows, self._draft_cols = set(keep_rows), set(keep_cols)
        if target is None or not any(t is target for t in project.targets):
            return
        old = self.view.table_cells
        cells, rows, cols = self._compact_view(old, self.view.table_header_rows,
                                          keep_rows=keep_rows, keep_cols=keep_cols)
        if cells is old:
            return
        row, col = self.grid.currentRow(), self.grid.currentColumn()
        with transaction(project, 'table.empty.compact', 'system', {'target_id': target.target_id}):
            save_selected_cells(target, cells, sum(r < self.view.table_header_rows for r in rows) if cells else 1, previous=self.view)
        if refresh:
            self.load_target(target, keep_rows=[i for i, r in enumerate(rows) if r in keep_rows],
                             keep_cols=[i for i, c in enumerate(cols) if c in keep_cols])
            if row in rows and col in cols:
                self.grid.setCurrentCell(rows.index(row), cols.index(col))

    def hideEvent(self, event):
        self.finish_blank_edits()
        super().hideEvent(event)

    def _cells(self):
        cells = [dict(c) for c in self.view.table_cells]
        headers = {c['col']: c for c in cells if c['row'] == 0}
        # Legacy adjacent pairs acquire stable IDs before the first layout edit.
        for col, header in headers.items():
            if header.get('table_role') == 'value' and 'pair_id' not in header:
                header['pair_id'] = f'v{col}'
                partner = headers.get(col+1, {})
                if partner.get('table_role') == 'error' and 'pair_id' not in partner:
                    partner['pair_id'] = header['pair_id']
        return cells

    def _format_selected_decimals(self):
        if self.target is None:
            return
        selected = set(self.grid.selected_cells())
        headers = table_decimal_headers(self.view.table_cells, self.view.table_header_rows)
        changed = {(cell['row'], cell['col']): cell for cell in self.view.table_cells
                   if (cell['row'], cell['col']) in selected and cell['row'] >= self.view.table_header_rows
                   and not cell.get('decimal_display')
                   and table_decimal_text(cell, headers.get(cell['col'], {})) is not None}
        if not changed:
            return
        output = dict(self.target.table_output or {})
        stored = output.get('cells')
        if stored is None:
            stored = deepcopy(self.view.table_cells)
            output['header_rows'] = self.view.table_header_rows
            self._projection_axes = range(self.grid.rowCount()), range(self.grid.columnCount())
        source_rows, source_cols = self._projection_axes
        positions = {(source_rows[r], source_cols[c]) for r, c in changed}
        # A saved grid can include hidden empty rows and the original spelling of its headings.
        # Write only the selected cell flags back to their physical positions.
        with transaction(self.project_provider(), 'table.decimals',
                         details={'target_id': self.target.target_id}):
            output['cells'] = [dict(cell, decimal_display=True) if (cell['row'], cell['col']) in positions
                               else cell for cell in stored]
            self.target.table_output = output
        self.view.table_output = output
        with QSignalBlocker(self.grid):
            for (row, col), cell in changed.items():
                cell['decimal_display'] = True
                self.grid.item(row, col).setText(self._cell_text(cell))

    @staticmethod
    def _style_item(item, cell):
        manual = cell.get('manual_edit') or ('input_text' in cell and not pending_cell(cell))
        pending = pending_cell(cell)
        item.setToolTip(review_hint(cell) if pending else '')
        item.setBackground(QColor('#ffffff' if manual else '#303030'))
        if pending:
            item.setForeground(QColor('#ae241c' if manual else '#ff9b95'))
        else:
            item.setForeground(QColor('#111111' if manual else '#f0f0f0'))

    def _set_heading(self, cell, value):
        heading = QTableWidgetItem('' if value is None else str(value))
        if cell.get('manual_edit') or 'input_text' in cell:
            self._style_item(heading, cell)
        self.grid.setHorizontalHeaderItem(cell['col'], heading)

    def column_moved(self, logical, old, new):
        header = self.grid.horizontalHeader()
        self._layout([header.logicalIndex(i) for i in range(header.count())], 'table.column.move')

    def rename_column(self, column, name):
        if not self.view.table_header_rows:
            width = self.grid.columnCount()
            cells = arrange_rows(self._cells(), [None, *range(self.grid.rowCount())], width, 1)
            for cell in cells:
                if cell['row'] == 0 and cell['col'] == column:
                    cell.update(text=name, input_text=name, manual_edit=True)
            self._commit_layout(cells, 'table.header.rename', header_rows=1)
            return
        column = self._header_anchor(column)
        item = self.grid.item(0, column)
        if item:
            item.setText(name)
        else:
            self.grid.setItem(0, column, QTableWidgetItem(name))

    def prompt_rename(self, column):
        column = self._header_anchor(column)
        item = self.grid.item(0, column) if self.view.table_header_rows else None
        name, ok = QInputDialog.getText(self, '修改列名', '列名', text=item.text() if item else '')
        if ok:
            self.rename_column(column, name)

    def _header_anchor(self, column):
        if not self.view.table_header_rows:
            return column
        return next((col for row, col, _, width in table_spans(self.view.table_cells)
                     if row == 0 and col <= column < col + width), column)

    def clear_selection(self):
        indexes = {(r, c) for r, c in self.grid.selected_cells() if not self.grid.isRowHidden(r)}
        if not indexes:
            return
        cells = self._cells()
        headers = {c['col']:c for c in cells if c['row'] == 0}
        for c in cells:
            if (c['row'], c['col']) in indexes:
                c['text'] = None
                c['manual_edit'] = True
                c.pop('input_text', None)
                c.pop('input_invalid', None)
                c.pop('needs_review', None)
                header = headers.get(c['col'], {})
                if c['row'] >= self.view.table_header_rows and header.get('table_role') == 'identifier':
                    bind_manual_identifier(cells, header, c, '')
        self._commit_layout(cells, 'table.cells.clear')

    def _source_state(self):
        project = self.project_provider()
        window = self.window()
        stack = getattr(window, 'stack', None)
        stage = (id(stack.currentWidget()), stack.isHidden()) if stack is not None else None
        document = getattr(self.engine, 'document', None)
        return (id(project), id(self.target), id(getattr(window, '_active_target', None)),
                any(t is self.target for t in getattr(project, 'targets', ())), stage,
                id(document), getattr(document, 'file_hash', None), getattr(project, 'document_hash', None),
                id(getattr(project, 'source_document_bytes', None)), id(getattr(project, 'rendered_pdf_bytes', None)),
                self.target.to_dict() if self.target else None)

    def _read_source(self, message, original_state):
        project = self.project_provider()
        if self.target is None or self.target.kind != 'table' or not any(
                t is self.target for t in getattr(project, 'targets', ())):
            self.hint.setText('当前工程没有选中的表格，请先选择框选表格。')
            return None
        document = getattr(self.engine, 'document', None)
        if document is None:
            self.hint.setText('工程原文未打开，请重新打开工程后重读。已保留当前表格。')
            return None
        if project.document_hash and document.file_hash != project.document_hash:
            self.hint.setText('当前原文与工程保存的原文不匹配，请重新打开工程。已保留当前表格。')
            return None
        busy = getattr(self.window(), '_busy', None)
        try:
            # Start from the saved rectangle. A runtime target can own a cached
            # crop, an entire live project, Qt callbacks and worker locks.
            candidate = type(self.target).from_dict(dict(
                self.target.to_dict(), transform=None, table_cells=[], table_header_rows=1,
                empty_table_rows=0, table_output={}, panels=[]))
            if not 1 <= candidate.page_no <= document.page_count:
                raise ValueError(f'原文没有第 {candidate.page_no} 页')
            with busy(message) if busy else nullcontext():
                count = data_step(self.engine._extract_table_cells, candidate)
        except TaskCancelled:
            self.hint.setText('已取消读取原表，当前表格保留。')
            return None
        except Exception as exc:
            self.hint.setText(f'读取原表失败，已保留当前表格：{exc}')
            return None
        if self._source_state() != original_state:
            self.hint.setText('核对期间页面或原表已改变，请在当前目标重新核对。')
            return None
        if not count or not candidate.table_cells:
            self.hint.setText(f'第 {candidate.page_no} 页框内未读出表格。已保留当前表格，请回到原文核对范围。')
            return None
        return candidate

    def reread(self):
        from app.gui.command_log import command, command_id
        with command('table.reread',target=getattr(self.target,'target_id',None)) as result:
            result['outcome'] = self._reread_table(command_id()) or self.hint.text()

    def _reread_table(self, operation_id):
        candidate = self._read_source('正在重新读取框内表格', deepcopy(self._source_state()))
        if candidate is None:
            return
        try:
            metrics = self.target.table_output.get('metrics')
            if metrics is not None:
                candidate.table_output = {'metrics': list(metrics)}
                select_table_metrics(self.project_provider(), candidate, metrics)
            fresh = selected_table_view(self.project_provider(), candidate)
        except ValueError as exc:
            self.hint.setText(f'读取原表失败，已保留当前表格：{exc}')
            return
        if not fresh.table_cells:
            self.hint.setText(f'第 {fresh.page_no} 页框内未读出表格正文，已保留当前表格。')
            return
        identical = (self.view.table_cells == fresh.table_cells
                     and self.view.table_header_rows == fresh.table_header_rows
                     and self.target.table_cells == candidate.table_cells
                     and self.target.table_header_rows == candidate.table_header_rows
                     and self.target.empty_table_rows == candidate.empty_table_rows)
        if not identical:
            if self.target.table_output.get('cells') is not None and QMessageBox.question(
                    self, '重新读取', '用原文重新生成当前表格？已编辑的内容可通过撤销恢复。') != QMessageBox.StandardButton.Yes:
                return 'cancelled'
            with transaction(self.project_provider(), 'table.reread', details={
                    'target_id':self.target.target_id,'operation_id':operation_id}):
                self.target.table_cells = candidate.table_cells
                self.target.table_header_rows = candidate.table_header_rows
                self.target.empty_table_rows = candidate.empty_table_rows
                self.target.table_output = dict(candidate.table_output)
                save_selected_cells(self.target, fresh.table_cells, fresh.table_header_rows)
            self.load_target(self.target)
        result = '与当前表格一致' if identical else '已替换当前表格，可撤销'
        pending = sum(bool(pending_cell(c)) for c in fresh.table_cells)
        review = f'，其中 {pending} 格待核对' if pending else ''
        self.hint.setText(f'已重新读取第 {fresh.page_no} 页框内表格，共 {self.grid.rowCount()} 行 × '
                          f'{self.grid.columnCount()} 列（含表头）{review}。{result}。')
        return 'unchanged' if identical else 'replaced'

    def _review_pairs(self):
        before = deepcopy(self._source_state())
        candidate = self._read_source('正在按原文核对均值与误差', before)
        if candidate is None:
            return
        project = self.project_provider()
        if self.target.table_output.get('metrics') is not None:
            candidate.table_output = {'metrics': list(self.target.table_output['metrics'])}
        reference = selected_table_view(project, candidate)
        def measurements(view):
            columns = {c['col'] for c in view.table_cells if c['row'] == 0
                       and c.get('table_role') in ('value', 'error')}
            return {(c['row'], c['col']): self._cell_text(c) for c in view.table_cells
                    if c['col'] in columns}
        current, source = measurements(self.view), measurements(reference)
        if not current or not source:
            self.hint.setText('当前选框缺少可比较的测量列，请对照原文核对。')
        elif current == source:
            self.hint.setText('当前均值、误差及列标题逐格与原文重读结果一致。')
        else:
            positions = sorted(k for k in current.keys() | source.keys() if current.get(k) != source.get(k))
            row, col = positions[0]
            self.hint.setText(f'当前表与重读结果有 {len(positions)} 处位置或内容不同，'
                              f'首处为第 {row + 1} 行、第 {col + 1} 列（含表头）。已保留人工内容。')

    def choose_metrics(self):
        project = self.project_provider()
        try:
            names = available_table_metrics(project, self.target)
        except ValueError as exc:
            self.hint.setText(f'无法确定可选指标，已保留当前表格。{exc}')
            return
        displayed = [metric_heading(c.get('text', ''))[0] for c in self.view.table_cells
                     if c['row'] == 0 and c.get('table_role') == 'value']
        # 同一参数只列一次（大小写、全称与符号、空格写法不同也算同一参数）。
        shown = {_family(name) for name in displayed}
        names = [name for name in names if _family(name) not in shown]
        dialog = QDialog(self)
        dialog.setWindowTitle('选择保留指标')
        layout = QVBoxLayout(dialog)
        listing = QListWidget(dialog)
        listing.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        layout.addWidget(listing)
        for name in dict.fromkeys([*displayed, *names]):
            item = QListWidgetItem(name, listing)
            item.setCheckState(Qt.Checked if name in displayed else Qt.Unchecked)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.Accepted:
            chosen = [listing.item(i).text() for i in range(listing.count())
                      if listing.item(i).checkState() == Qt.Checked]
            if chosen != displayed:
                try:
                    with transaction(project, 'table.metrics.select', details={'target_id': self.target.target_id}):
                        select_table_metrics(project, self.target, chosen)
                except ValueError as exc:
                    self.hint.setText(str(exc))
                    return
                self.load_target(self.target)

    def keep_columns(self):
        cols = sorted({i.column() for i in self.grid.selectedIndexes()})
        if not cols:
            self.hint.setText('请先点击要保留的列头，按住 Ctrl 可多选。')
            return
        selected = set(cols)
        headers = [c for c in self._cells() if c['row'] == 0]
        pairs = {c['pair_id'] for c in headers if c['col'] in selected and 'pair_id' in c}
        if any(c['col'] in selected and c.get('table_role') in ('value', 'error') for c in headers):
            selected.update(c['col'] for c in headers if c.get('table_role') == 'identifier'
                            or c.get('pair_id') in pairs)
        self._layout(sorted(selected), 'table.columns.keep')

    def edit(self, item):
        self._edit_cells([(item.row(), item.column(), item.text())], single=True)

    def _paste_cells(self, changes):
        if not self.grid.rowCount() and not self.grid.columnCount():
            # With no selected heading, the first clipboard row is user data.
            # Keep the editor's schema row separate so a single pasted zero survives.
            header_rows = self.view.table_header_rows
            changes = [(r+header_rows, c, text) for r, c, text in changes]
        self._edit_cells(changes, single=False)

    @staticmethod
    def _cell_text(cell):
        mask = cell.get('number_mask', '')
        if not cell.get('manual_edit') and re.fullmatch(r'0+', mask or '') and type(cell.get('text')) is int:
            return str(cell['text']).zfill(len(mask))
        return visible_table_text(cell)

    @staticmethod
    def _cell_value(row, heading, value, row_role):
        if row_role == 'statistic' or (row and heading.get('table_role') == 'custom'):
            if re.fullmatch(r'[+−-]?(?:(?:0|[1-9]\d*)(?:\.\d*)?|\.\d+)(?:[eE][+−-]?\d+)?', value.strip()):
                try:
                    return parse_measurement_value(value.strip())
                except ValueError:
                    pass
            return (value.strip() or None) if row_role == 'statistic' else value
        if row and heading.get('table_role') in ('value','error','standalone_error'):
            try:
                return parse_measurement_value(value.strip())
            except ValueError:
                return value
        return value

    def _edit_cells(self, changes, *, single, fill=False):
        if self.target is None or not changes:
            return
        first_row = min(r for r, _, _ in changes)
        first_col = min(c for _, c, _ in changes)
        last_row = max(r for r, _, _ in changes)
        last_col = max(c for _, c, _ in changes)
        cells = self._cells()
        rows, cols = self.grid.rowCount(), self.grid.columnCount()
        new_rows = max(rows, 1+last_row)
        new_cols = max(cols, 1+last_col)
        reload_layout = (new_rows, new_cols) != (rows, cols)
        if new_cols > cols:
            cells = arrange_columns(cells, [*range(cols), *([None]*(new_cols-cols))], max(1,rows))
            rows = max(1,rows)
        if new_rows > rows:
            cells = arrange_rows(cells, [*range(rows), *([None]*(new_rows-rows))],
                                 new_cols, self.view.table_header_rows)
        by_position = {(c['row'],c['col']): c for c in cells}
        if not single:
            try:
                changes = self._paired_header_changes(changes, by_position)
            except ValueError as exc:
                self.hint.setText(str(exc))
                self.grid.clipboard_hint(str(exc))
                return
        incoming = {(r,c) for r,c,text in changes if text != ''}
        covered = set()
        for r, c, height, width in list(table_spans(cells)):
            slots = {(rr, cc) for rr in range(r, r+height) for cc in range(c, c+width)} - {(r, c)}
            if incoming.isdisjoint(slots):
                covered.update(slots)
                continue
            # An explicit value under a merged heading/statistic needs its own visible cell.
            anchor = by_position[r,c]
            for field in ('rowspan', 'colspan', 'span_columns', 'span_rows'):
                anchor.pop(field, None)
            anchor['manual_edit'] = True
            reload_layout = True
        invalid = []
        changed = set()
        for row,col,text in changes:
            if (row,col) in covered:
                continue
            heading = by_position.get((0,col), {}) if self.view.table_header_rows else {}
            cell = by_position.get((row,col))
            if cell is None:
                cell = dict(row=row, col=col)
                by_position[row,col] = cell
                cells.append(cell)
            changed.add((row, col))
            if self.view.table_header_rows and row == 0 and cell.get('table_role') in ('value', 'error', 'standalone_error'):
                for h in rename_measurement_header(cells, cell, text):
                    changed.add((h['row'], h['col']))
                continue
            try:
                if not self.view.table_header_rows:
                    heading = {'table_role': cell.get('cell_role')}
                spelling = table_number_spelling(text, cell.get('excel_unit'))
                value = self._cell_value(row if self.view.table_header_rows else row + 1, heading, spelling, cell.get('row_role'))
                cell['text'] = value
                cell.pop('input_invalid', None)
                cell.pop('needs_review', None)
                if row and heading.get('table_role') == 'identifier':
                    for dependent in bind_manual_identifier(cells, heading, cell, value):
                        changed.add((dependent['row'], dependent['col']))
            except ValueError:
                cell.update(text=None, input_invalid=True)
                invalid.append((row, col))
            cell.update(input_text=text, manual_edit=True)
        # A renamed quantity can become an ID, or a pasted value can become literal source text.
        headers_by_col = table_decimal_headers(cells, self.view.table_header_rows)
        for cell in cells:
            if (cell.get('decimal_display') and cell.get('text') not in (None, '')
                    and table_decimal_text(cell, headers_by_col.get(cell['col'], {})) is None):
                cell.pop('decimal_display')
                changed.add((cell['row'], cell['col']))
        headers = self.view.table_header_rows
        keep_rows = self._draft_rows - {r for r, _, _ in changes if r >= headers}
        keep_cols = self._draft_cols - {c for r, c, _ in changes if r >= headers}
        cells, kept_rows, kept_cols = self._compact_view(cells, headers, keep_rows=keep_rows, keep_cols=keep_cols)
        reload_layout |= (len(kept_rows), len(kept_cols)) != (new_rows, new_cols)
        self._draft_rows = {i for i, r in enumerate(kept_rows) if r in keep_rows}
        self._draft_cols = {i for i, c in enumerate(kept_cols) if c in keep_cols}
        action = 'table.cells.fill' if fill else 'table.cell.edit' if single else 'table.cells.paste'
        with transaction(self.project_provider(), action,
                         details={'target_id':self.target.target_id}):
            save_selected_cells(self.target, cells, sum(r < headers for r in kept_rows) if cells else 1, previous=self.view)
        self.view = selected_table_view(self.project_provider(), self.target)
        if reload_layout:
            self.load_target(self.target, keep_rows=self._draft_rows, keep_cols=self._draft_cols)
        else:
            self._projection_axes = range(self.grid.rowCount()), range(self.grid.columnCount())
            with QSignalBlocker(self.grid):
                for row, col in changed:
                    cell = by_position[row,col]
                    text = self._cell_text(cell)
                    if row == 0 and self.grid.isRowHidden(0):
                        self._set_heading(cell, text)
                    item = self.grid.item(row,col)
                    if item is None:
                        item = QTableWidgetItem(text)
                        self.grid.setItem(row,col,item)
                    else:
                        item.setText(text)
                    self._style_item(item, cell)
        if not single:
            pasted_rows = [i for i, r in enumerate(kept_rows) if first_row <= r <= last_row]
            pasted_cols = [i for i, c in enumerate(kept_cols) if first_col <= c <= last_col]
            if pasted_rows and pasted_cols:
                self.grid.clearSelection()
                self.grid.setCurrentCell(pasted_rows[0], pasted_cols[0])
                self.grid.setRangeSelected(QTableWidgetSelectionRange(
                    pasted_rows[0], pasted_cols[0], pasted_rows[-1], pasted_cols[-1]), True)
        if invalid:
            row, col = invalid[0]
            self.hint.setText(f'第 {row+1} 行、第 {col+1} 列保留为原文，Excel 将按文本写入。')
        elif self.hint.text() != self.default_hint:
            remaining = sum(pending_cell(c) for c in cells)
            self.hint.setText(f'还有 {remaining} 格待核对。' if remaining else self.default_hint)
        elif not single:
            operation = '填充' if fill else '粘贴'
            self.hint.setText(f'已{operation} {last_row-first_row+1} 行 × {last_col-first_col+1} 列，可按 Ctrl+Z 撤回。')

    @staticmethod
    def _paired_header_changes(changes, by_position):
        """Resolve a value/error heading once so the second paste cell cannot overwrite the first."""
        groups = {}
        for row, col, text in changes:
            if row != 0:
                continue
            cell = by_position.get((0, col), {})
            role, pair = cell.get('table_role'), cell.get('pair_id')
            if pair is None or role not in ('value', 'error'):
                continue
            name, unit = split_metric_label(text.strip())
            if role == 'error':
                name = re.sub(r'[-_\s]+(?:error|sd|se|sem|ci)$', '', name, flags=re.I).strip()
            groups.setdefault(pair, {})[role] = (col, name, unit)
        skip, replacements = set(), {}
        for pair in groups.values():
            if 'value' not in pair or 'error' not in pair:
                continue
            col, name, unit = pair['value']
            error_col, error_name, error_unit = pair['error']
            if ((name and error_name and name != error_name) or (unit and error_unit and unit != error_unit)):
                raise ValueError(f'粘贴未应用。第 {col+1} 列与第 {error_col+1} 列是同一指标，'
                                 '请使用相同参数名，或单独修改一个表头。')
            name, unit = name or error_name, unit or error_unit
            replacements[col] = f'{name}({unit})' if unit else name
            skip.add(error_col)
        return [(r, c, replacements.get(c, text) if r == 0 else text)
                for r, c, text in changes if r != 0 or c not in skip]
