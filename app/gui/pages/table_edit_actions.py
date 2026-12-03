"""Row, column and range actions for the editable source table."""
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QMenu

from app.tables.selected_view import save_selected_cells
from app.tables.edit_layout import arrange_columns, arrange_rows, compact_table, moved_row_order, sorted_row_order
from app.workbench.history import transaction


class TableEditActions:
    @staticmethod
    def _compact_view(cells, headers, *, keep_rows=(), keep_cols=()):
        retained = set(keep_cols)
        retained.update(c['col'] for c in cells if c['row'] == 0 and c.get('table_role')
                        and c.get('text') not in ('', None))
        return compact_table(cells, headers, keep_rows=keep_rows, keep_cols=retained)


    def _commit_layout(self, cells, action, *, keep_rows=(), keep_cols=(), header_rows=None):
        headers = self.view.table_header_rows if header_rows is None else header_rows
        cells, rows, cols = self._compact_view(cells, headers, keep_rows=keep_rows, keep_cols=keep_cols)
        from app.gui.command_log import command, command_id
        fields = dict(target_id=self.target.target_id,rows_before=self.grid.rowCount(),
                      columns_before=self.grid.columnCount(),rows_after=len(rows),columns_after=len(cols))
        if 'delete' in action or 'clear' in action:
            selected = self.grid.selectedIndexes()
            fields.update(rows=sorted({i.row()+1 for i in selected}),columns=sorted({i.column()+1 for i in selected}))
        with command(action,**fields) as report:
            with transaction(self.project_provider(), action, details={**fields,'operation_id':command_id()}):
                save_selected_cells(self.target, cells, sum(r < headers for r in rows) if cells else 1, previous=self.view)
            report['outcome']='committed'
        self.load_target(self.target, keep_rows=[n for n, r in enumerate(rows) if r in keep_rows],
                         keep_cols=[n for n, c in enumerate(cols) if c in keep_cols])
        return rows, cols

    def _layout(self, order, action, new_title=''):
        titles = {c: new_title for c, old in enumerate(order) if old is None}
        height = self.grid.rowCount()
        cells = arrange_columns(self._cells(), order, height or 2, titles)
        return self._commit_layout(cells, action, keep_cols=titles, keep_rows=(1,) if not height and titles else ())

    def insert_column(self, index, title='', count=1):
        order = list(range(self.grid.columnCount()))
        index = max(0, min(index, len(order)))
        order[index:index] = [None] * count
        current_row = self.grid.currentRow()
        rows, cols = self._layout(order, 'table.column.insert', title)
        if index in cols and rows:
            row = rows.index(current_row) if current_row in rows else min(self.view.table_header_rows, len(rows)-1)
            self.grid.setCurrentCell(row, cols.index(index))

    def delete_columns(self, columns):
        selected = set(columns)
        if selected:
            self._layout([c for c in range(self.grid.columnCount()) if c not in selected], 'table.column.delete')

    def delete_column(self, index):
        self.delete_columns([index])

    def insert_rows(self, index, count=1):
        height = self.grid.rowCount()
        headers = self.view.table_header_rows
        width = self.grid.columnCount()
        cells = self._cells()
        needs_column = not width
        if needs_column:
            width = 1
            height = headers
            cells = arrange_columns([], [None], height)
        order = list(range(height))
        index = max(headers, min(index, height))
        order[index:index] = [None] * count
        rows, _ = self._commit_layout(arrange_rows(cells, order, width, headers), 'table.row.insert',
                                      keep_rows=range(index, index+count), keep_cols=(0,) if needs_column else ())
        self.grid.setCurrentCell(rows.index(index), 0)

    def delete_rows(self, rows):
        selected = {r for r in rows if 0 <= r < self.grid.rowCount() and not self.grid.isRowHidden(r)}
        if selected:
            order = [r for r in range(self.grid.rowCount()) if r not in selected]
            headers = sum(r < self.view.table_header_rows for r in order)
            cells = arrange_rows(self._cells(), order, self.grid.columnCount(), headers)
            self._commit_layout(cells, 'table.row.delete', header_rows=headers)

    def move_rows(self, rows, direction):
        selected = sorted(set(rows))
        if not selected or selected[0] < self.view.table_header_rows:
            return
        gap = selected[0]-1 if direction < 0 else selected[-1]+2
        if gap < self.view.table_header_rows or gap > self.grid.rowCount():
            return
        order = moved_row_order(self.grid.rowCount(), selected, gap)
        rows, _ = self._commit_layout(arrange_rows(self._cells(), order, self.grid.columnCount(),
                                                   self.view.table_header_rows), 'table.row.move')
        destination = order.index(selected[0])
        if destination in rows:
            self.grid.selectRow(rows.index(destination))

    def sort_rows(self, column, descending):
        cells = self._cells()
        order = sorted_row_order(cells, column, descending, self.view.table_header_rows)
        if order != list(range(self.grid.rowCount())):
            self._commit_layout(arrange_rows(cells, order, self.grid.columnCount(),
                                             self.view.table_header_rows), 'table.rows.sort')

    def delete_selection(self):
        axis = self.grid.selection_axis()
        if axis == 'all':
            if self.target is not None and self.grid.has_full_selection():
                self._commit_layout([], 'table.grid.delete')
        elif axis == 'row':
            self.delete_rows(self.grid.selected_rows())
        elif axis == 'column':
            self.delete_columns(self.grid.selected_columns())
        else:
            self.clear_selection()

    def edit_menu(self, origin, row, column):
        menu = QMenu(self.grid)
        self._populate_edit_menu(menu, origin, row, column)
        return menu

    def _populate_edit_menu(self, menu, origin, row, column):
        menu.clear()
        if self.target is None:
            return
        self.grid.add_decimal_action(menu, self._format_selected_decimals)
        menu.addSeparator()
        if ((origin == 'column' and column < 0) or (origin == 'row' and row < 0)
                or (origin == 'cells' and (row < 0 or column < 0))):
            if origin != 'column':
                menu.addAction('在末尾添加行', lambda: self.insert_rows(self.grid.rowCount()))
            if origin != 'row':
                menu.addAction('在末尾添加列', lambda: self.insert_column(self.grid.columnCount()))
            if not self.grid.rowCount() or not self.grid.columnCount():
                menu.addSeparator()
                self.grid.add_clipboard_actions(menu)
            return
        axis = self.grid.selection_axis()
        rows = self.grid.selected_rows() if axis != 'column' else []
        cols = self.grid.selected_columns() if axis != 'row' else []
        if row >= 0 and row not in rows:
            rows = [row]
        if column >= 0 and column not in cols:
            cols = [column]
        visible_rows = [r for r in rows if not self.grid.isRowHidden(r)]
        rows = [r for r in visible_rows if r >= self.view.table_header_rows]
        height, width = self.grid.rowCount(), self.grid.columnCount()
        if origin != 'column':
            first_row = min(rows) if rows else (self.view.table_header_rows if row >= 0 else height)
            last_row = max(rows)+1 if rows else first_row
            row_count = len(rows) if axis == 'row' and rows else 1
            menu.addAction('在上方插入行', lambda: self.insert_rows(first_row, row_count))
            menu.addAction('在下方插入行', lambda: self.insert_rows(last_row, row_count))
            menu.addAction('删除所选行', lambda: self.delete_rows(visible_rows)).setEnabled(bool(visible_rows))
            menu.addAction('将所选行上移', lambda: self.move_rows(rows, -1)).setEnabled(
                bool(rows) and min(rows) > self.view.table_header_rows)
            menu.addAction('将所选行下移', lambda: self.move_rows(rows, 1)).setEnabled(
                bool(rows) and max(rows) < height-1)
        if origin != 'row':
            if menu.actions():
                menu.addSeparator()
            first = min(cols) if cols else width
            last = max(cols)+1 if cols else first
            count = len(cols) if axis == 'column' and cols else 1
            menu.addAction('在左侧插入列', lambda: self.insert_column(first, count=count))
            menu.addAction('在右侧插入列', lambda: self.insert_column(last, count=count))
            menu.addAction('删除所选列', lambda: self.delete_columns(cols)).setEnabled(bool(cols))
            menu.addAction('修改列名', lambda: self.prompt_rename(column)).setEnabled(column >= 0)
            menu.addAction('按此列升序排列数据行', lambda: self.sort_rows(column, False)).setEnabled(column >= 0)
            menu.addAction('按此列降序排列数据行', lambda: self.sort_rows(column, True)).setEnabled(column >= 0)
        if origin != 'toolbar':
            menu.addSeparator()
            self.grid.add_clipboard_actions(menu)
            menu.addAction('清空所选内容', self.clear_selection).setEnabled(bool(self.grid.selectedIndexes()))

    def _header_menu(self, origin, pos):
        is_row = origin == 'row'
        header = self.grid.verticalHeader() if is_row else self.grid.horizontalHeader()
        index = header.logicalIndexAt(pos)
        if index >= 0:
            selected = self.grid.selected_rows() if is_row else self.grid.selected_columns()
            if self.grid.selection_axis() not in (origin, 'all') or index not in selected:
                if is_row:
                    self.grid.selectRow(index)
                else:
                    self.grid.selectColumn(index)
        menu = self.edit_menu(origin, index if is_row else -1, -1 if is_row else index)
        menu.exec(header.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def _content_menu(self, pos):
        index = self.grid.indexAt(pos)
        if index.isValid() and not self.grid.selectionModel().isSelected(index):
            self.grid.setCurrentIndex(index)
        menu = self.edit_menu('cells', index.row(), index.column())
        menu.exec(self.grid.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def _toolbar_menu(self):
        menu = self.edit_menu('toolbar', self.grid.currentRow(), self.grid.currentColumn())
        menu.addAction('选择保留指标', self.choose_metrics)
        menu.exec(self.layout_button.mapToGlobal(QPoint(0, self.layout_button.height())))
        menu.deleteLater()
