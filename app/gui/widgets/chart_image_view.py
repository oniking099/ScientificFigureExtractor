"""图表/文档通用图像视图（P2/P6/P7 复用）。

- scene 坐标 = 图像像素（1:1）；显示缩放只作用于 view（第七节：缩放不改变分析坐标）
- 滚轮缩放、拖拽平移、rubber band 框选、点击取点、图元拖动回调
"""

from __future__ import annotations

from typing import Optional

import numpy as np
from PySide6.QtCore import QObject, QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QGraphicsEllipseItem, QGraphicsItem, QGraphicsPixmapItem, QGraphicsRectItem, QGraphicsScene, QGraphicsView


def ndarray_to_pixmap(image: np.ndarray) -> QPixmap:
    """BGR ndarray → QPixmap（经 PNG 编码中转，规避 QImage 借用 numpy 缓冲的
    生命周期问题）。"""
    import cv2

    ok, buffer = cv2.imencode(".png", image)
    if not ok:
        return QPixmap()
    pixmap = QPixmap()
    pixmap.loadFromData(buffer.tobytes(), "PNG")
    return pixmap


class ChartImageView(QGraphicsView):
    """图像视图：zoom/pan/click/rubber-band 拖选。"""

    clicked = Signal(float, float)                # scene 坐标（图像像素）
    rubber_selected = Signal(float, float, float, float)  # x1,y1,x2,y2

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self._pixmap_item: Optional[QGraphicsPixmapItem] = None
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self._rubber_mode = False
        self._zoom = 1.0

    # ------------------------------------------------------------------ 图像

    def set_image(self, image: np.ndarray) -> None:
        self._scene.clear()
        self._pixmap_item = None
        if image is not None and image.size:
            self._pixmap_item = self._scene.addPixmap(ndarray_to_pixmap(image))
            self._scene.setSceneRect(QRectF(0, 0, image.shape[1], image.shape[0]))

    def image_size(self) -> tuple[float, float]:
        rect = self._scene.sceneRect()
        return rect.width(), rect.height()

    def add_rect(self, x1, y1, x2, y2, color="#e67e22", width=2, dashed=False) -> QGraphicsRectItem:
        pen = QPen(QColor(color), width)
        if dashed:
            pen.setStyle(Qt.PenStyle.DashLine)
        item = self._scene.addRect(QRectF(x1, y1, x2 - x1, y2 - y1), pen)
        item.setZValue(10)
        return item

    def add_point_marker(self, x, y, label: str = "", color="#e74c3c",
                         radius: float = 6.0) -> QGraphicsEllipseItem:
        item = QGraphicsEllipseItem(x - radius, y - radius, radius * 2, radius * 2)
        item.setPen(QPen(QColor(color), 2))
        item.setBrush(QBrush(QColor(0, 0, 0, 0)))
        item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
        item.setZValue(20)
        self._scene.addItem(item)
        if label:
            text = self._scene.addText(label)
            text.setPos(x + radius + 2, y - 12)
            text.setDefaultTextColor(QColor(color))
        return item

    def clear_overlays(self) -> None:
        """清空除底图外的所有图元。"""
        if self._pixmap_item is None:
            self._scene.clear()
            return
        for item in list(self._scene.items()):
            if item is not self._pixmap_item:
                self._scene.removeItem(item)

    # ------------------------------------------------------------------ 交互

    def set_rubber_mode(self, enabled: bool) -> None:
        self._rubber_mode = enabled
        self.setDragMode(
            QGraphicsView.DragMode.RubberBandDrag if enabled
            else QGraphicsView.DragMode.ScrollHandDrag
        )

    def zoom_in(self, factor: float = 1.25) -> None:
        self._apply_zoom(self._zoom * factor)

    def zoom_out(self, factor: float = 0.8) -> None:
        self._apply_zoom(self._zoom * factor)

    def zoom_to(self, zoom: float) -> None:
        self._apply_zoom(zoom)

    def reset_zoom(self) -> None:
        self.fitInView(self._scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
        self._zoom = self.transform().m11()

    def current_zoom(self) -> float:
        return self._zoom

    def _apply_zoom(self, zoom: float) -> None:
        from PySide6.QtGui import QTransform

        zoom = max(0.05, min(16.0, zoom))
        self._zoom = zoom
        self.setTransform(QTransform.fromScale(zoom, zoom))


    def fitInView(self, *args, **kwargs):
        super().fitInView(*args, **kwargs)
        self._zoom = self.transform().m11()

    def wheelEvent(self, event) -> None:  # noqa: N802
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier or True:
            if event.angleDelta().y() > 0:
                self.zoom_in()
            else:
                self.zoom_out()
            event.accept()
        else:
            super().wheelEvent(event)



    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._press_pos = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        # 单击（按下/释放位移 <4px 且非框选/拖动图元）→ clicked 信号
        press = getattr(self, "_press_pos", None)
        if press is not None:
            moved = (event.position().toPoint() - press).manhattanLength()
            if moved < 4 and not self._rubber_mode:
                scene_pos = self.mapToScene(event.position().toPoint())
                item = self.itemAt(event.position().toPoint())
                if item is None or not hasattr(item, "moved"):  # 空白处单击
                    self.clicked.emit(float(scene_pos.x()), float(scene_pos.y()))
            self._press_pos = None
        if self._rubber_mode:
            band = self.rubberBandRect()  # viewport 坐标
            if band is not None and band.width() > 4 and band.height() > 4:
                top_left = self.mapToScene(band.topLeft())
                bottom_right = self.mapToScene(band.bottomRight())
                self.rubber_selected.emit(
                    float(min(top_left.x(), bottom_right.x())),
                    float(min(top_left.y(), bottom_right.y())),
                    float(max(top_left.x(), bottom_right.x())),
                    float(max(top_left.y(), bottom_right.y())),
                )
        super().mouseReleaseEvent(event)


class MovableMarker(QObject, QGraphicsEllipseItem):
    """可拖动标记：拖动结束发出 moved(new_x, new_y)——scene 坐标；
    单击发出 clicked_marker（选中态：页面联动高亮/表格定位）。

    需要 QObject 混入才能定义 Signal（QGraphicsItem 本身无信号能力）。
    """

    moved = Signal(float, float)
    clicked_marker = Signal()

    def __init__(self, x: float, y: float, radius: float = 7.0, color: str = "#e74c3c") -> None:
        QObject.__init__(self)
        QGraphicsEllipseItem.__init__(self, x - radius, y - radius, radius * 2, radius * 2)
        self.setPen(QPen(QColor(color), 2))
        self.setBrush(QBrush(QColor(0, 0, 0, 0)))
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges, True)
        self.setZValue(20)
        self._radius = radius
        self._press_center = None

    def set_selected_look(self, selected: bool) -> None:
        """选中态视觉：加粗描边 + 半透明填充。"""
        pen = self.pen()
        pen.setWidthF(4.0 if selected else 2.0)
        self.setPen(pen)
        color = QColor(self.pen().color())
        color.setAlpha(90 if selected else 0)
        self.setBrush(QBrush(color))

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._press_center = (event.scenePos().x(), event.scenePos().y())
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        super().mouseReleaseEvent(event)
        center = self.pos() + QPointF(self._radius, self._radius)
        if self._press_center is not None:
            moved = ((event.scenePos().x() - self._press_center[0]) ** 2
                     + (event.scenePos().y() - self._press_center[1]) ** 2) ** 0.5
            if moved < 4:
                self.clicked_marker.emit()      # 单击 = 选中（不移动）
                self._press_center = None
                return
            self._press_center = None
        self.moved.emit(float(center.x()), float(center.y()))
