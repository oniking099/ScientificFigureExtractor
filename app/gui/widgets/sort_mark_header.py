"""Sort marks on a column header: the level and direction of each sorted column."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter

from app.gui.widgets.editable_table import ManualColumnHeader


class SortMarkHeader(ManualColumnHeader):
    """A manual-colour header that also paints each sorted column's level and direction."""
    MARK_WIDTH = 30

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.marks = {}

    def set_marks(self, marks):
        """Show {logical column: (level, descending)}; an empty dict clears every mark."""
        self.marks = dict(marks)
        self.viewport().update()

    def paintSection(self, painter, rect, logical_index):
        super().paintSection(painter, rect, logical_index)
        mark = self.marks.get(logical_index)
        if mark and rect.width() > self.MARK_WIDTH:
            self._paint_mark(painter, rect, *mark)

    def _paint_mark(self, painter, rect, level, descending):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setClipRect(rect)
        side = max(12, min(18, rect.height() - 8))
        centre = QPointF(rect.right() - side / 2 - 3, rect.center().y())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#2f6fd0'))
        painter.drawEllipse(centre, side / 2, side / 2)
        font = QFont(self.font())
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor('#ffffff'))
        painter.drawText(QRectF(centre.x() - side / 2, centre.y() - side / 2, side, side),
                         Qt.AlignmentFlag.AlignCenter, str(level))
        painter.setPen(QColor('#202020'))
        arrow = QRectF(rect.right() - self.MARK_WIDTH, rect.top(),
                       self.MARK_WIDTH - side - 4, rect.height())
        painter.drawText(arrow, Qt.AlignmentFlag.AlignCenter, '▼' if descending else '▲')
        painter.restore()
