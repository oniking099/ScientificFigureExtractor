"""Double-click the corner of a rectangular selection to repeat it down the table."""
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QAbstractItemView, QTableWidget


class FillHandleTable(QTableWidget):
    COPY_VALUE = Qt.ItemDataRole.UserRole + 1

    def __init__(self, *args, fill_writer=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fill_writer = fill_writer or self._write_cell_values
        self._handle_pressed = False
        self.itemSelectionChanged.connect(self.viewport().update)

    def add_decimal_action(self, menu, callback):
        action = menu.addAction('保留小数')
        action.setToolTip('选区的数值保留三位小数，第三位为 0 时显示两位。计算使用原始精度。')
        action.setEnabled(any(not self.isRowHidden(i.row()) and not self.isColumnHidden(i.column())
                              for i in self.selectedIndexes()))
        action.triggered.connect(lambda: callback())
        return action

    def _source_sections(self, ranges):
        rows, cols = set(), set()
        count = 0
        for area in ranges:
            rr = [r for r in range(area.topRow(), area.bottomRow() + 1) if not self.isRowHidden(r)]
            cc = [c for c in range(area.leftColumn(), area.rightColumn() + 1) if not self.isColumnHidden(c)]
            rows.update(rr)
            cols.update(cc)
            count += len(rr) * len(cc)
        if not count or len(rows) * len(cols) != count:
            return None
        result = []
        for selected, header in ((rows, self.verticalHeader()), (cols, self.horizontalHeader())):
            ordered = sorted(selected, key=header.visualIndex)
            if len(ranges) > 1 or header.sectionsMoved():
                for pos in range(header.visualIndex(ordered[0]), header.visualIndex(ordered[-1]) + 1):
                    section = header.logicalIndex(pos)
                    if section not in selected and not header.isSectionHidden(section):
                        return None
            result.append(ordered)
        return result

    def _handle_rect(self):
        if (not self.isEnabled() or self.editTriggers() == QAbstractItemView.NoEditTriggers
                or self.state() == QAbstractItemView.EditingState):
            return QRect()
        ranges = self.selectedRanges()
        if not ranges:
            return QRect()
        area = ranges[0]
        # Repainting even a whole-sheet selection normally needs only its last cell.
        if len(ranges) == 1 and not self.horizontalHeader().sectionsMoved() and not self.verticalHeader().sectionsMoved():
            row, col = area.bottomRow(), area.rightColumn()
            while row >= area.topRow() and self.isRowHidden(row):
                row -= 1
            while col >= area.leftColumn() and self.isColumnHidden(col):
                col -= 1
            if row < area.topRow() or col < area.leftColumn():
                return QRect()
        else:
            source = self._source_sections(ranges)
            if not source:
                return QRect()
            row, col = source[0][-1], source[1][-1]
        if len(ranges) == 1 and area.rowCount() == area.columnCount() == 1 and not self._editable_cell(row, col):
            return QRect()
        corner = self.visualRect(self.model().index(row, col)).bottomRight()
        return QRect(corner.x() - 6, corner.y() - 6, 7, 7)

    def paintEvent(self, event):
        super().paintEvent(event)
        rect = self._handle_rect()
        if rect.intersects(event.rect()):
            painter = QPainter(self.viewport())
            painter.fillRect(rect, Qt.white)
            painter.fillRect(rect.adjusted(1, 1, -1, -1), QColor('#107c41'))
            painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self._handle_rect().contains(event.position().toPoint()):
            # The first click of the double-click must keep the whole source selection.
            self._handle_pressed = True
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton and self._handle_rect().contains(event.position().toPoint()):
            self._handle_pressed = True
            self._fill_down()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._handle_pressed:
            self._handle_pressed = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _span_anchor_cell(self, row, col):
        if self.rowSpan(row, col) == self.columnSpan(row, col) == 1:
            return True
        rect = self.visualRect(self.model().index(row, col))
        return rect.x() == self.columnViewportPosition(col) and rect.y() == self.rowViewportPosition(row)

    def _editable_cell(self, row, col):
        flags = self.model().flags(self.model().index(row, col))
        return (flags & Qt.ItemIsEditable and flags & Qt.ItemIsEnabled and self.cellWidget(row, col) is None
                and self._span_anchor_cell(row, col))

    def _fill_text(self, row, col):
        item = self.item(row, col)
        if item is None:
            return ''
        value = item.data(self.COPY_VALUE)
        return item.text() if value is None else str(value)

    def _fill_down(self):
        rows, cols = self._source_sections(self.selectedRanges())
        header = self.verticalHeader()
        below = [header.logicalIndex(i) for i in range(header.visualIndex(rows[-1]) + 1, header.count())]
        # Snapshot the extent and pattern before page handlers recalculate or rebuild their rows.
        end = next((i + 1 for i in reversed(range(len(below)))
                    if any(self._fill_text(below[i], col).strip() for col in range(self.columnCount()))), 0)
        changes = []
        for offset, row in enumerate(below[:end]):
            source = rows[offset % len(rows)]
            for col in cols:
                if self.cellWidget(source, col) is not None or not self._span_anchor_cell(source, col):
                    continue
                if self._editable_cell(row, col):
                    text = self._fill_text(source, col)
                    if text != self._fill_text(row, col):
                        changes.append((row, col, text))
        if changes:
            self.fill_writer(changes)

    def _write_cell_values(self, changes):
        model = self.model()
        for row, col, text in changes:
            model.setData(model.index(row, col), text, Qt.EditRole)
