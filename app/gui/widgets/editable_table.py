"""Clipboard ranges follow the displayed grid; data changes belong to the page."""
import csv
import io

from PySide6.QtCore import QEvent, Qt, Signal, QTimer
from PySide6.QtGui import QColor, QPen, QBrush, QPalette, QKeySequence
from PySide6.QtWidgets import (QAbstractButton, QAbstractItemDelegate, QAbstractItemView, QApplication,
                               QHeaderView, QLineEdit, QMenu, QStyledItemDelegate, QStyle, QStyleOptionHeader,
                               QToolTip)

from app.gui.widgets.fill_handle_table import FillHandleTable


class ManualColumnHeader(QHeaderView):
    """Native Windows styles may ignore BackgroundRole on a header section."""
    def paintSection(self, painter, rect, logical_index):
        brush = self.model().headerData(logical_index, self.orientation(), Qt.ItemDataRole.BackgroundRole)
        if isinstance(brush, QColor):
            brush = QBrush(brush)
        if not isinstance(brush, QBrush) or brush.style() == Qt.BrushStyle.NoBrush:
            super().paintSection(painter, rect, logical_index)
            return
        option = QStyleOptionHeader()
        self.initStyleOption(option)
        self.initStyleOptionForIndex(option, logical_index)
        option.rect = rect
        option.palette.setColor(QPalette.ColorRole.ButtonText, QColor("#202020"))
        painter.save()
        painter.fillRect(rect, brush)
        painter.setPen(QColor("#999999"))
        painter.drawLine(rect.topRight(), rect.bottomRight())
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        self.style().drawControl(QStyle.ControlElement.CE_HeaderLabel, option, painter, self)
        painter.restore()


class LiteralCellDelegate(QStyledItemDelegate):
    """Commit an explicit re-entry even if its text matches the rounded display."""
    def setModelData(self, editor, model, index):
        if isinstance(editor, QLineEdit) and editor.isModified() and editor.text() == index.data(Qt.EditRole):
            model.dataChanged.emit(index, index, [Qt.EditRole])
            return
        super().setModelData(editor, model, index)


class EditableTable(FillHandleTable):
    clear_requested = Signal()
    paste_requested = Signal(object)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.select_all_requested = False
        self._delete_sections = None
        self._local_history = None
        self._decimal_callback = None
        self._selection_kind = 'cells'
        self._pressed_header = None
        self._empty_section = -1
        self._connected_delegate = None
        self.itemSelectionChanged.connect(self._selection_changed)
        # Excel 手感：编辑器内回车提交后光标下移一行同列。页面可能再
        # setItemDelegate 替换委托（如取点页样式委托），重载里自动重连。
        self.setItemDelegate(LiteralCellDelegate(self))

    def setItemDelegate(self, delegate):
        super().setItemDelegate(delegate)
        if self._connected_delegate is not delegate:
            previous = self._connected_delegate
            if previous is not None:
                try:
                    previous.closeEditor.disconnect(self._advance_after_enter)
                except RuntimeError:
                    pass
            delegate.closeEditor.connect(self._advance_after_enter)
            self._connected_delegate = delegate

    def _advance_after_enter(self, _editor, hint):
        # SubmitModelCache 是编辑器内回车提交的指纹（Tab=EditNextItem 自带
        # 右移、Esc=Revert、程序化关闭=NoHint，均不在此列）；最后一行停在原地
        if hint == QAbstractItemDelegate.EndEditHint.SubmitModelCache:
            self.setCurrentIndex(self.moveCursor(
                QAbstractItemView.CursorAction.MoveDown, Qt.KeyboardModifier.NoModifier))

    def _selection_changed(self):
        self.select_all_requested = False
        self._selection_kind = self._pressed_header or 'cells'

    def set_structure_delete_handler(self, handler):
        """Bind Delete after installing the table's final headers. Cell edits stay with the page."""
        self._delete_sections = handler
        for header in (self.horizontalHeader(), self.verticalHeader()):
            header.setSectionsClickable(True)
            header.viewport().installEventFilter(self)
            header.sectionPressed.connect(self._header_pressed)
        corner = self.findChild(QAbstractButton, 'qt_tableview_cornerbutton')
        if corner is not None:
            corner.clicked.connect(self._mark_whole_table)

    def _mark_whole_table(self):
        self._selection_kind = 'all'
        self.select_all_requested = True

    def set_structure_history(self, snapshot, restore):
        """Standalone batch windows have no parent workbench undo stack."""
        self._local_history = (snapshot, restore, [], [])

    def delete_structure(self, kind, indices):
        self._with_local_history(self._delete_sections, kind, indices)

    def _with_local_history(self, handler, *args):
        if self._local_history is None:
            handler(*args)
            return
        snapshot, _, past, future = self._local_history
        before = snapshot()
        handler(*args)
        after = snapshot()
        if after != before:
            past.append((before, after))
            future.clear()

    def _fill_down(self):
        self._with_local_history(super()._fill_down)

    def _header_pressed(self, section):
        if self._pressed_header:
            self._selection_kind = self._pressed_header
            self._empty_section = section

    def eventFilter(self, obj, event):
        if getattr(self, '_delete_sections', None) and event.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
            if event.button() == Qt.LeftButton:
                if event.type() == QEvent.MouseButtonPress:
                    self._pressed_header = 'row' if obj is self.verticalHeader().viewport() else 'column'
                    self.setFocus(Qt.MouseFocusReason)
                else:
                    self._pressed_header = None
        return super().eventFilter(obj, event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._selection_kind = 'cells'
        super().mousePressEvent(event)

    def selectAll(self):
        super().selectAll()
        self._mark_whole_table()

    def selectRow(self, row):
        self.clearSelection()
        super().selectRow(row)
        self._selection_kind, self._empty_section = 'row', row

    def selectColumn(self, column):
        # An explicit column command must not toggle an already selected column
        # off or inherit the previous whole-table deletion intent.
        self.select_all_requested = False
        self.clearSelection()
        super().selectColumn(column)
        self._selection_kind, self._empty_section = 'column', column

    def remove_grid_sections(self, kind, indices):
        """A dialog with cell-owned data may directly remove its physical sections."""
        if kind == 'all':
            self.setRowCount(0)
            self.setColumnCount(0)
            return
        remove = self.removeRow if kind == 'row' else self.removeColumn
        for index in sorted(set(indices), reverse=True):
            remove(index)
        for row in reversed(range(self.rowCount())):
            if not any(self.item(row,col) and self.item(row,col).text().strip() for col in range(self.columnCount())):
                self.removeRow(row)
        for col in reversed(range(self.columnCount())):
            if not any(self.item(row,col) and self.item(row,col).text().strip() for row in range(self.rowCount())):
                self.removeColumn(col)

    def keyPressEvent(self, event):
        if self._local_history and (event.matches(QKeySequence.Undo) or event.matches(QKeySequence.Redo)):
            snapshot, restore, past, future = self._local_history
            undo = event.matches(QKeySequence.Undo)
            source, dest = (past, future) if undo else (future, past)
            if source:
                before, after = source[-1]
                if snapshot() == (after if undo else before):
                    dest.append(source.pop())
                    restore(before if undo else after)
            event.accept()
            return
        if self._delete_sections and event.matches(QKeySequence.StandardKey.SelectAll):
            self.selectAll()
            event.accept()
            return
        if self._delete_sections and event.key() == Qt.Key_Delete and self._selection_kind != 'cells':
            kind = self._selection_kind
            rows, columns = self._visible_axes()
            if kind == 'all':
                indices = rows
            elif kind == 'row':
                selected = {i.row() for i in self.selectedIndexes()}
                indices = [r for r in rows if r in selected or (not columns and r == self._empty_section)]
            else:
                selected = {i.column() for i in self.selectedIndexes()}
                indices = [c for c in columns if c in selected or (not rows and c == self._empty_section)]
            if indices or kind == 'all':
                self.delete_structure(kind, indices)
            self._selection_kind = 'cells'
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy_selection()
            event.accept()
            return
        if event.matches(QKeySequence.StandardKey.Paste):
            self.paste_selection()
            event.accept()
            return
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            self.clear_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def clipboard_hint(self, text):
        from app.gui.workbench_presentation import CenteredNotice
        surface = self.window()
        owner = surface
        while owner is not None and not hasattr(owner, '_presentation'):
            owner = owner.parentWidget()
        if owner is None:
            QToolTip.showText(self.viewport().mapToGlobal(self.viewport().rect().center()), text, self)
            return
        parent = surface.centralWidget() if surface is owner else surface
        notice = parent.findChild(CenteredNotice, 'clipboardNotice', Qt.FindDirectChildrenOnly)
        if notice is None:
            notice = CenteredNotice(text, parent)
            notice.setObjectName('clipboardNotice')
            notice.timer = QTimer(notice)
            notice.timer.setSingleShot(True)
            notice.timer.timeout.connect(notice.hide)
        notice.update_text(text)
        notice.show()
        notice.timer.start(4500)

    def _visible_axes(self):
        cols = self.horizontalHeader()
        rows = self.verticalHeader()
        return ([rows.logicalIndex(i) for i in range(rows.count()) if not self.isRowHidden(rows.logicalIndex(i))],
                [cols.logicalIndex(i) for i in range(cols.count()) if not self.isColumnHidden(cols.logicalIndex(i))])

    def _rectangle(self, rows, cols):
        selected = {(i.row(), i.column()) for i in self.selectedIndexes()
                    if not self.isRowHidden(i.row()) and not self.isColumnHidden(i.column())}
        if not selected:
            return None
        selected_rows = {r for r,_ in selected}
        selected_cols = {c for _,c in selected}
        rr = [i for i,r in enumerate(rows) if r in selected_rows]
        cc = [i for i,c in enumerate(cols) if c in selected_cols]
        height, width = rr[-1]-rr[0]+1, cc[-1]-cc[0]+1
        if height*width != len(selected):
            self.clipboard_hint('请先选择一块连续的矩形区域。')
            return None
        return rr[0], cc[0], height, width

    def copy_selection(self):
        rows, cols = self._visible_axes()
        rect = self._rectangle(rows, cols)
        if rect is None:
            return
        top, left, height, width = rect
        buffer = io.StringIO(newline='')
        writer = csv.writer(buffer, delimiter='\t', lineterminator='\r\n')
        for row in rows[top:top+height]:
            values = []
            for col in cols[left:left+width]:
                item = self.item(row, col)
                value = item.data(self.COPY_VALUE) if item is not None else ''
                values.append(item.text() if value is None else value)
            writer.writerow(values)
        QApplication.clipboard().setText(buffer.getvalue()[:-2])

    def paste_selection(self):
        text = QApplication.clipboard().text()
        rows, cols = self._visible_axes()
        rect = self._rectangle(rows, cols)
        if not text or rect is None:
            return
        try:
            # A completely empty Excel line is still a one-cell row.
            matrix = [row or [''] for row in csv.reader(io.StringIO(text, newline=''), delimiter='\t')]
        except csv.Error:
            self.clipboard_hint('剪贴板内容不能按表格读取。')
            return
        h, w = len(matrix), len(matrix[0])
        if any(len(row) != w for row in matrix):
            self.clipboard_hint('剪贴板各行的列数不同，请复制一个矩形区域。')
            return
        top, left, height, width = rect
        if (height, width) == (1, 1):
            height, width = h, w
        elif height % h or width % w:
            self.clipboard_hint('请选择一个起始单元格，或选择大小与复制区域匹配的矩形。')
            return
        if top+height > len(rows) or left+width > len(cols):
            self.clipboard_hint('粘贴区域超出了当前表格范围。')
            return
        changes = []
        for y, row in enumerate(rows[top:top+height]):
            for x, col in enumerate(cols[left:left+width]):
                if self.model().flags(self.model().index(row,col)) & Qt.ItemFlag.ItemIsEditable and not self.cellWidget(row,col):
                    changes.append((row, col, matrix[y % h][x % w]))
        if changes:
            self.paste_requested.emit(changes)

    def add_clipboard_actions(self, menu):
        copy = menu.addAction('复制\tCtrl+C', self.copy_selection)
        paste = menu.addAction('粘贴\tCtrl+V', self.paste_selection)
        copy.setEnabled(bool(self.selectedIndexes()))
        paste.setEnabled(copy.isEnabled() and bool(QApplication.clipboard().text()))
        menu.addSeparator()

    def set_decimal_action(self, callback):
        self._decimal_callback = callback

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        if self._decimal_callback is not None:
            self.add_decimal_action(menu, self._decimal_callback)
        self.add_clipboard_actions(menu)
        clear = menu.addAction('清空所选内容')
        clear.setEnabled(bool(self.selectedIndexes()))
        if menu.exec(event.globalPos()) == clear:
            self.clear_requested.emit()

    def clear_column_menu(self, position, decimal_callback=None):
        header = self.horizontalHeader()
        column = header.logicalIndexAt(position)
        if column < 0:
            return
        menu = QMenu(self)
        if decimal_callback is None:
            decimal_callback = self._decimal_callback
        if decimal_callback is not None:
            self.add_decimal_action(menu, decimal_callback)
        clear = menu.addAction('清空此列内容')
        if menu.exec(header.mapToGlobal(position)) == clear:
            self.selectColumn(column)
            self.clear_requested.emit()


class PointSelectionDelegate(LiteralCellDelegate):
    """Paint selection above source colors without changing cell data or history."""

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        table = self.parent()
        current = table.currentIndex()
        if not current.isValid() or not table.selectedIndexes():
            return
        active = index == current
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        cross = index.row() == current.row() or index.column() == current.column()
        if active or selected or cross:
            background = "#b71c1c" if active else ("#ef9a9a" if selected else "#ffebee")
            foreground = "#ffffff" if active else "#7f0000"
            option.backgroundBrush = QBrush(QColor(background))
            for role in (QPalette.ColorRole.Highlight, QPalette.ColorRole.Base):
                option.palette.setColor(role, QColor(background))
            for role in (QPalette.ColorRole.Text, QPalette.ColorRole.HighlightedText):
                option.palette.setColor(role, QColor(foreground))
            option.state &= ~QStyle.StateFlag.State_HasFocus

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        table = self.parent()
        if index == table.currentIndex() and table.selectedIndexes():
            painter.save()
            painter.setPen(QPen(QColor("#7f0000"), 2))
            painter.drawRect(option.rect.adjusted(1, 1, -1, -1))
            painter.restore()
