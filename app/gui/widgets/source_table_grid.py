"""Clipboard and explicit row/column selection for the source table editor."""
import csv
import io
from functools import partial
from math import ceil

from PySide6.QtCore import QEvent, QItemSelectionModel, QRect, Qt
from PySide6.QtGui import QFontMetricsF, QKeySequence
from PySide6.QtWidgets import QAbstractButton, QApplication, QMenu, QStyle, QStyledItemDelegate, QStyleOptionViewItem

from app.gui.widgets.editable_table import EditableTable, ManualColumnHeader, PointSelectionDelegate


class SourceTableGrid(EditableTable):
    def __init__(self, *args, **kwargs):
        self._axis = 'cells'
        self._header_gesture = None
        super().__init__(*args, **kwargs)
        self._content_delegate = QStyledItemDelegate(self)
        self.setHorizontalHeader(ManualColumnHeader(Qt.Horizontal, self))
        for header in (self.horizontalHeader(), self.verticalHeader()):
            header.setSectionsClickable(True)
            header.viewport().installEventFilter(self)
            header.sectionPressed.connect(self._header_section_pressed)
            # These newly created headers only have QTableView's default resize slot.
            # Replace that slot while preserving Qt's grip hit testing and title double clicks.
            header.sectionHandleDoubleClicked.disconnect()
            header.sectionHandleDoubleClicked.connect(partial(self._fit_at_divider, header))
        corner = self.findChild(QAbstractButton, 'qt_tableview_cornerbutton')
        if corner is not None:
            corner.clicked.connect(self._mark_all)

    def _fit_at_divider(self, header, section):
        full_table = self.has_full_selection()
        sections = [section]
        if full_table:
            ordered = (header.logicalIndex(i) for i in range(header.count()))
            sections = [i for i in ordered if not header.isSectionHidden(i)]
        if header.orientation() == Qt.Horizontal:
            self._fit_columns(sections, full_table=full_table)
        else:
            for row in sections:
                self._fit_row(row, full_table=full_table)

    def _header_section_pressed(self, _section):
        # A resize grip receives a press too, but keeps the existing cell selection.
        if self._header_gesture:
            self._axis = self._header_gesture

    def _content_size(self, option, index, full_table):
        delegate = self.itemDelegateForIndex(index)
        # The selection delegate only adds colors and outlines. Measuring with it
        # would materialize the full selection again for every cell in the table.
        if full_table and type(delegate) is PointSelectionDelegate:
            delegate = self._content_delegate
        return delegate.sizeHint(option, index)

    def _cell_width(self, option, index, full_table):
        width = self._content_size(option, index, full_table).width()
        styled = QStyleOptionViewItem(option)
        self._content_delegate.initStyleOption(styled, index)
        metrics = QFontMetricsF(styled.font, self.viewport())
        margin = self.style().pixelMetric(QStyle.PM_FocusFrameHMargin, styled, self) + 1
        for line in styled.text.splitlines():
            ink = metrics.tightBoundingRect(line)
            extent = max(metrics.horizontalAdvance(line), ink.right()) - min(0.0, ink.left())
            width = max(width, ceil(extent) + 2 * margin)
        return width + int(self.showGrid())

    def resizeColumnsToContents(self):
        """Use the same full-text widths on load and on a select-all double click."""
        header = self.horizontalHeader()
        columns = [c for c in range(header.count()) if not header.isSectionHidden(c)]
        self._fit_columns(columns, full_table=True)

    def _fit_columns(self, columns, *, full_table):
        header = self.horizontalHeader()
        widths = {c: header.sectionSizeHint(c) for c in columns}
        merged_widths = {}
        seen_spans = set()
        option = QStyleOptionViewItem()
        self.initViewItemOption(option)
        option.features &= ~QStyleOptionViewItem.WrapText
        for row in range(self.rowCount()):
            if self.isRowHidden(row):
                continue
            for col in columns:
                r, c = row, col
                if self.rowSpan(row, col) > 1 or self.columnSpan(row, col) > 1:
                    r, c = self._span_anchor(row, col)
                    if (r, c) in seen_spans:
                        continue
                    seen_spans.add((r, c))
                if self.item(r, c) is None:
                    continue
                required = self._cell_width(option, self.model().index(r, c), full_table)
                span = self.columnSpan(r, c)
                if span == 1:
                    widths[col] = max(widths[col], required)
                else:
                    members = tuple(i for i in range(c, c + span) if not header.isSectionHidden(i))
                    merged_widths[members] = max(merged_widths.get(members, 0), required)
        # A spanning label needs its width once across the group. Satisfy narrow
        # spans first, then add only the missing space to the columns being fitted.
        for members in sorted(merged_widths, key=lambda group: (len(group), group)):
            available = sum(widths[c] if c in widths else self.columnWidth(c) for c in members)
            missing = merged_widths[members] - available
            if missing > 0:
                adjustable = [c for c in members if c in widths]
                if adjustable:
                    share, remainder = divmod(missing, len(adjustable))
                    for i, c in enumerate(adjustable):
                        widths[c] += share + int(i < remainder)
        for col, width in widths.items():
            self.setColumnWidth(col, width)

    def _fit_row(self, row, *, full_table=False):
        height = self.verticalHeader().sectionSizeHint(row)
        option = QStyleOptionViewItem()
        self.initViewItemOption(option)
        anchors = {self._span_anchor(row, col) for col in range(self.columnCount())
                   if not self.isColumnHidden(col)}
        for r, c in anchors:
            if self.item(r, c) is None:
                continue
            index = self.model().index(r, c)
            option.rect = QRect(0, 0, self.visualRect(index).width(), 1)
            hint = self._content_size(option, index, full_table)
            other_rows = sum(self.rowHeight(rr) for rr in range(r, r + self.rowSpan(r, c))
                             if rr != row and not self.isRowHidden(rr))
            height = max(height, hint.height() + int(self.showGrid()) - other_rows)
        self.setRowHeight(row, height)

    def _selection_changed(self):
        super()._selection_changed()
        self._axis = self._header_gesture or 'cells'

    def _mark_all(self):
        self._axis = 'all'
        self.select_all_requested = True

    def selectAll(self):
        super().selectAll()
        self._mark_all()

    def selectRow(self, row):
        self.clearSelection()
        super().selectRow(row)
        self._axis = 'row'

    def selectColumn(self, column):
        super().selectColumn(column)
        self._axis = 'column'

    def selection_axis(self):
        return self._axis

    def reset_selection_intent(self):
        """Forget the previous target's header gestures after a blocked model reset."""
        self._header_gesture = None
        self._axis = 'cells'
        self.select_all_requested = False

    def has_full_selection(self):
        """Verify actual model selection, including covered coordinates in merged cells."""
        selection = self.selectionModel()
        if not selection.hasSelection():
            return False
        rows, cols = self._visible_axes()
        model = self.model()
        return bool(rows and cols) and all(selection.isSelected(model.index(row, col))
                                           for row in rows for col in cols)

    def selected_rows(self):
        """Visible logical row numbers, ordered as displayed."""
        rows, _ = self._visible_axes()
        if self._axis == 'row':
            whole_rows = {index.row() for index in self.selectionModel().selectedRows()}
            return [r for r in rows if r in whole_rows]
        selection = self.selectionModel().selection()
        return [r for r in rows if any(s.top() <= r <= s.bottom() for s in selection)]

    def selected_columns(self):
        _, cols = self._visible_axes()
        if self._axis == 'column':
            whole_cols = {index.column() for index in self.selectionModel().selectedColumns()}
            return [c for c in cols if c in whole_cols]
        selection = self.selectionModel().selection()
        return [c for c in cols if any(s.left() <= c <= s.right() for s in selection)]

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease) and event.button() == Qt.LeftButton:
            if obj in (self.horizontalHeader().viewport(), self.verticalHeader().viewport()):
                if event.type() == QEvent.MouseButtonPress:
                    self._header_gesture = 'column' if obj is self.horizontalHeader().viewport() else 'row'
                    self.setFocus(Qt.MouseFocusReason)
                else:
                    self._header_gesture = None
        return super().eventFilter(obj, event)

    def mousePressEvent(self, event):
        if event.button() == Qt.RightButton:
            index = self.indexAt(event.position().toPoint())
            if index.isValid():
                self.setFocus(Qt.MouseFocusReason)
                if not self.selectionModel().isSelected(index):
                    self._axis = 'cells'
                    self.setCurrentIndex(index)
                    self.selectionModel().select(index, QItemSelectionModel.ClearAndSelect)
                event.accept()
                return
        if event.button() == Qt.LeftButton:
            self._axis = 'cells'
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.SelectAll):
            self.selectAll()
            event.accept()
            return
        super().keyPressEvent(event)

    def _clipboard_axes(self):
        rows, cols = self._visible_axes()
        # The table page displays a hidden source row 0 in the column header.
        # Include it once only when the user explicitly selects complete columns.
        if self._axis in ('all', 'column') and self.rowCount() and self.isRowHidden(0):
            rows.insert(0, 0)
        return rows, cols

    def selected_cells(self):
        """Selected logical coordinates, including physical slots under a merge."""
        rows, cols = self._clipboard_axes()
        selection = self.selectionModel().selection()
        cells = {(r, c) for s in selection
                 for r in range(s.top(), s.bottom() + 1)
                 for c in range(s.left(), s.right() + 1)}
        if len(cells) == 1 and self._axis == 'cells':
            r, c = next(iter(cells))
            # setCurrentCell selects just the anchor, while a mouse click selects its whole span.
            if self.rowSpan(r, c) > 1 or self.columnSpan(r, c) > 1:
                r, c = self._span_anchor(r, c)
                cells.update((rr, cc) for rr in range(r, r + self.rowSpan(r, c))
                             for cc in range(c, c + self.columnSpan(r, c)))
        selected_rows = {r for r, _ in cells}
        selected_cols = {c for _, c in cells}
        rows = [r for r in rows if r in selected_rows]
        cols = [c for c in cols if c in selected_cols]
        return [(r, c) for r in rows for c in cols if (r, c) in cells]

    def _span_anchor(self, r, c):
        rect = self.visualRect(self.model().index(r, c))
        index = self.indexAt(rect.center())
        return (index.row(), index.column()) if index.isValid() else (r, c)

    def _rectangle(self, rows, cols):
        cells = self.selected_cells()
        if not cells:
            return None
        selected_rows = {r for r, _ in cells}
        selected_cols = {c for _, c in cells}
        rr = [i for i, r in enumerate(rows) if r in selected_rows]
        cc = [i for i, c in enumerate(cols) if c in selected_cols]
        height, width = rr[-1] - rr[0] + 1, cc[-1] - cc[0] + 1
        if height * width != len(cells):
            self.clipboard_hint('请先选择一块连续的矩形区域。')
            return None
        return rr[0], cc[0], height, width

    def copy_selection(self):
        rows, cols = self._clipboard_axes()
        rect = self._rectangle(rows, cols)
        if rect is None:
            return
        top, left, height, width = rect
        buffer = io.StringIO(newline='')
        writer = csv.writer(buffer, delimiter='\t', lineterminator='\r\n')
        for r in rows[top:top + height]:
            values = []
            for c in cols[left:left + width]:
                item = None
                if r == 0 and self.isRowHidden(0):
                    item = self.horizontalHeaderItem(c) or self.item(r, c)
                elif (self.rowSpan(r, c) == self.columnSpan(r, c) == 1 or
                      self._span_anchor(r, c) == (r, c)):
                    item = self.item(r, c)
                value = item.data(self.COPY_VALUE) if item is not None else ''
                values.append(item.text() if value is None else value)
            writer.writerow(values)
        QApplication.clipboard().setText(buffer.getvalue()[:-2])

    def paste_selection(self):
        text = QApplication.clipboard().text()
        if not text:
            return
        try:
            matrix = [line or [''] for line in csv.reader(io.StringIO(text, newline=''), delimiter='\t')]
        except csv.Error:
            self.clipboard_hint('剪贴板内容不能按表格读取。')
            return
        h, w = len(matrix), len(matrix[0])
        if any(len(line) != w for line in matrix):
            self.clipboard_hint('剪贴板各行的列数不同，请复制一个矩形区域。')
            return

        rows, cols = self._clipboard_axes()
        rect = self._rectangle(rows, cols)
        if rect is None:
            if rows and cols:
                return
            rect = (0, 0, 1, 1)
        top, left, height, width = rect
        single = (height, width) == (1, 1)
        if not single and self._axis == 'cells':
            r, c = rows[top], cols[left]
            span_size = self.rowSpan(r, c), self.columnSpan(r, c)
            single = span_size == (height, width) and self._span_anchor(r, c) == (r, c)
        if single:
            height, width = h, w
        elif height % h or width % w:
            self.clipboard_hint('请选择一个起始单元格，或选择大小与复制区域匹配的矩形。')
            return
        rows.extend(range(self.rowCount(), self.rowCount() + max(0, top + height - len(rows))))
        cols.extend(range(self.columnCount(), self.columnCount() + max(0, left + width - len(cols))))
        changes = [(r, c, matrix[y % h][x % w])
                   for y, r in enumerate(rows[top:top + height])
                   for x, c in enumerate(cols[left:left + width])]
        self.paste_requested.emit(changes)

    def add_clipboard_actions(self, menu):
        copy = menu.addAction('复制\tCtrl+C', self.copy_selection)
        copy.setEnabled(self.selectionModel().hasSelection())
        paste = menu.addAction('粘贴\tCtrl+V', self.paste_selection)
        paste.setEnabled(bool(QApplication.clipboard().text()) and
                         (copy.isEnabled() or not self.rowCount() or not self.columnCount()))
        menu.addSeparator()

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        self.add_clipboard_actions(menu)
        labels = {'row': '删除所选行', 'column': '删除所选列', 'all': '删除整个表格', 'cells': '清空所选内容'}
        clear = menu.addAction(labels[self._axis])
        clear.setEnabled(self.selectionModel().hasSelection())
        if menu.exec(event.globalPos()) == clear:
            self.clear_requested.emit()
