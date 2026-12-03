"""图表/文档通用图像视图（P2/P6/P7 复用）。

- scene 坐标 = 图像像素（1:1）；显示缩放只作用于 view（第七节：缩放不改变分析坐标）
- 滚轮缩放、拖拽平移、rubber band 框选、点击取点、图元拖动回调
"""

from __future__ import annotations

from math import isfinite
from typing import Optional

import numpy as np
from PySide6.QtCore import QObject, QPoint, QPointF, QLineF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen, QPixmap, QTransform
from PySide6.QtWidgets import QApplication, QGraphicsEllipseItem, QGraphicsItem, QGraphicsPixmapItem, QGraphicsRectItem, QGraphicsScene, QGraphicsView, QLabel, QRubberBand, QSizePolicy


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


# ---------------------------------------------------------------- 【V4 §5.5】修改来源颜色体系（定标/取点两页同一套）
SOURCE_COLORS = {
    "manual": "#27ae60",         # 绿：人工修改
    "vlm_fix": "#e67e22",        # 橙：VLM/LLM 自动修正
    "vlm_proposed": "#2980b9",   # 蓝：B 路径 VLM 新增点
    "cv_snapped": "#8e44ad",     # 紫：CV 校正（延长线吸附等）
    "suggest_delete": "#c0392b", # 红：建议删除（未执行）
}
SOURCE_LEGEND_HTML = (
    f"<span style='color:{SOURCE_COLORS['manual']}'>■ 人工</span>&nbsp;&nbsp;"
    f"<span style='color:{SOURCE_COLORS['vlm_fix']}'>■ 自动修正</span>&nbsp;&nbsp;"
    f"<span style='color:{SOURCE_COLORS['vlm_proposed']}'>■ VLM新增</span>&nbsp;&nbsp;"
    f"<span style='color:{SOURCE_COLORS['cv_snapped']}'>■ CV校正</span>&nbsp;&nbsp;"
    f"<span style='color:{SOURCE_COLORS['suggest_delete']}'>■ 建议删除</span>"
)


def point_mod_style(point) -> tuple[str, str]:
    """点的修改来源 → (显示色, 状态标签)；优先级 人工>建议删除>自动修正>
    VLM新增>CV校正；无标记返回 ("","")（用系列默认色）。颜色不持久化，
    渲染时从元数据映射（§5.5 硬规则 1）。"""
    from app.workbench.models import ReviewState

    extra = point.extra or {}
    if (point.source == "manual"
            or point.review_state in (ReviewState.MANUAL_CORRECTED,
                                      ReviewState.CONFIRMED)):
        return SOURCE_COLORS["manual"], "人工"
    if extra.get("suggest_delete"):
        return SOURCE_COLORS["suggest_delete"], "建议删除"
    if extra.get("vlm_auto_fix"):
        return SOURCE_COLORS["vlm_fix"], "自动修正"
    if point.source == "vlm_proposed" or extra.get("vlm_proposed"):
        return SOURCE_COLORS["vlm_proposed"], "VLM新增"
    if extra.get("cv_snapped"):
        return SOURCE_COLORS["cv_snapped"], "CV校正"
    return "", ""


def tick_mod_style(tick) -> tuple[str, str]:
    """刻度的修改来源 → (显示色, 标签)。"""
    if tick.source == "manual":
        return SOURCE_COLORS["manual"], "人工"
    if tick.source == "vlm":
        return SOURCE_COLORS["vlm_fix"], "VLM"
    if tick.source == "cv_snap":
        return SOURCE_COLORS["cv_snapped"], "CV"
    return "", ""


class ResizableRectItem(QGraphicsRectItem):
    """【V4】可拖裁剪框（截图式）：8 手柄缩放 + 整体拖动。

    拖动期间纯显示（虚线橙框，不改数据）；释放时回调 on_edited(rect)——
    "你裁图我判定，我修改，我确定"：确认重算由页面的「确认裁剪范围」按钮
    触发，不在拖动路径上。
    """

    HANDLE = 9

    def __init__(self, rect: QRectF, on_edited=None, parent=None, *, on_edit_started=None,
                 editable=True, bounds=None, handles_only=False) -> None:
        super().__init__(rect, parent)
        self._on_edited = on_edited
        self._on_edit_started = on_edit_started
        self._edit_started = False
        self._mode = ""
        self._origin_rect = QRectF()
        self._press_scene = QPointF()
        self.bounds = bounds
        self.editable = editable
        self.handles_only = handles_only
        self.setAcceptedMouseButtons(Qt.LeftButton if editable else Qt.NoButton)
        self.setAcceptHoverEvents(editable)
        # 【UX 修复】Selectable 接收鼠标；Movable=False（自管移动，防 scene
        # 内置拖动与自定义 resize 冲突造成双重位移）
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, False)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, editable)
        self.setPen(QPen(QColor("#e67e22"), 2, Qt.PenStyle.DashLine))
        self.setZValue(25)

    def boundingRect(self):  # noqa: N802
        # Qt indexes this rectangle before testing shape(). Include both the
        # painted handles and the existing 8px hit area, including at low zoom.
        margin = max(self.HANDLE + 3 if self.handles_only else 8.0, self.pen().widthF() / 2)
        return self.rect().adjusted(-margin, -margin, margin, margin)

    def shape(self):
        """覆盖默认（QGraphicsRectItem 只返回轮廓线）：返回填充矩形使
        内部点击也能选中/拖动。"""
        from PySide6.QtGui import QPainterPath
        path = QPainterPath()
        if self.handles_only:
            # In reframe mode the viewport owns a fresh drag everywhere except a handle.
            radius = self.HANDLE + 3
            for pt in self._handles().values():
                x, y = pt.x(), pt.y()
                path.moveTo(x - radius, y)
                path.lineTo(x, y - radius)
                path.lineTo(x + radius, y)
                path.lineTo(x, y + radius)
                path.closeSubpath()
            return path
        path.addRect(self.rect().adjusted(-8, -8, 8, 8))  # 扩 8px 含手柄
        return path

    def _handles(self) -> dict:
        r = self.rect()
        return {
            "nw": r.topLeft(), "n": QPointF(r.center().x(), r.top()),
            "ne": r.topRight(), "e": QPointF(r.right(), r.center().y()),
            "se": r.bottomRight(), "s": QPointF(r.center().x(), r.bottom()),
            "sw": r.bottomLeft(), "w": QPointF(r.left(), r.center().y()),
        }

    def _hit_handle(self, pos) -> str:
        for key, pt in self._handles().items():
            if (pos - pt).manhattanLength() <= self.HANDLE + 3:
                return key
        return ""

    def hoverMoveEvent(self, event) -> None:  # noqa: N802
        key = self._hit_handle(event.pos())
        shapes = {"": Qt.CursorShape.SizeAllCursor,
                  "n": Qt.CursorShape.SizeVerCursor, "s": Qt.CursorShape.SizeVerCursor,
                  "e": Qt.CursorShape.SizeHorCursor, "w": Qt.CursorShape.SizeHorCursor,
                  "nw": Qt.CursorShape.SizeFDiagCursor, "se": Qt.CursorShape.SizeFDiagCursor,
                  "ne": Qt.CursorShape.SizeBDiagCursor, "sw": Qt.CursorShape.SizeBDiagCursor}
        self.setCursor(shapes[key])

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._edit_started = False
        self._mode = self._hit_handle(event.pos()) or "move"
        self._origin_rect = QRectF(self.rect())
        self._press_scene = event.scenePos()
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if not self._mode:
            event.ignore()
            return
        delta = event.scenePos() - self._press_scene
        self.setRect(self.drag_rect(self._origin_rect, self._mode, delta))
        if not self._edit_started and self.rect() != self._origin_rect:
            self._edit_started = True
            if self._on_edit_started:
                self._on_edit_started(QRectF(self.rect()))
        event.accept()

    def drag_rect(self, origin, mode, delta):
        rect = QRectF(origin)
        dx, dy = delta.x(), delta.y()
        bounds = self.bounds
        if mode == "move":
            if bounds is not None:
                dx = min(max(dx, bounds.left() - rect.left()), bounds.right() - rect.right())
                dy = min(max(dy, bounds.top() - rect.top()), bounds.bottom() - rect.bottom())
            rect.translate(dx, dy)
            return rect
        if "w" in mode:
            rect.setLeft(min(rect.left() + dx, rect.right() - min(1, rect.width())))
        if "e" in mode:
            rect.setRight(max(rect.right() + dx, rect.left() + min(1, rect.width())))
        if "n" in mode:
            rect.setTop(min(rect.top() + dy, rect.bottom() - min(1, rect.height())))
        if "s" in mode:
            rect.setBottom(max(rect.bottom() + dy, rect.top() + min(1, rect.height())))
        return rect if bounds is None else rect.intersected(bounds)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._mode:
            self._mode = ""
            if self._on_edited and self._edit_started:
                self._on_edited(self.rect().normalized())

    def paint(self, painter, option, widget=None) -> None:  # noqa: N802
        super().paint(painter, option, widget)
        if not self.editable:
            return
        painter.setPen(QPen(QColor("#e67e22"), 1))
        painter.setBrush(QBrush(QColor("#f0ad4e")))
        for pt in self._handles().values():
            painter.drawRect(QRectF(pt.x() - 3.5, pt.y() - 3.5, 7, 7))


class FittedPixmapLabel(QLabel):
    """Static preview scaled from its original pixels after every layout change."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._original = QPixmap()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)

    def setPixmap(self, pixmap):
        self._original = pixmap
        self._fit_pixmap()

    def setText(self, text):
        self._original = QPixmap()
        super().setText(text)

    def clear(self):
        self._original = QPixmap()
        super().clear()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_pixmap()

    def _fit_pixmap(self):
        size = self.contentsRect().size()
        if self._original.isNull() or size.isEmpty():
            return
        ratio = self.devicePixelRatioF()
        fitted = self._original.scaled(size * ratio, Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation)
        fitted.setDevicePixelRatio(ratio)
        super().setPixmap(fitted)


class ChartImageView(QGraphicsView):
    """图像视图：zoom/pan/click/rubber-band 拖选。"""

    clicked = Signal(float, float)                # scene 坐标（图像像素）
    rubber_selected = Signal(float, float, float, float)  # x1,y1,x2,y2
    delete_clicked = Signal(QPoint)               # viewport hit test (fixed-size markers)
    delete_region_selected = Signal(QRectF)       # image pixels
    zoom_changed = Signal()

    def __init__(self, parent=None, *, view_states=None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self._pixmap_item: Optional[QGraphicsPixmapItem] = None
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        # 【V4 批次1 A7 修复】默认 NoDrag（编辑优先）：ScrollHandDrag/RubberBandDrag
        # 模式下视图吞掉鼠标按下做平移/橡皮筋，图元（刻度圈/点圈/裁剪框）
        # 收不到任何鼠标事件——"图上内容全灭"根因。平移改中键拖动。
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self._rubber_mode = False
        self._click_mode = False
        self._click_press = None
        self._delete_mode = False
        self._delete_press = None
        self._discard_delete_release = False
        self._delete_band = QRubberBand(QRubberBand.Shape.Rectangle, self.viewport())
        self._delete_band.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._zoom = 1.0
        self.bind_view_states(view_states)
        self._panning = False
        self._pan_pos = None

    # ------------------------------------------------------------------ 图像

    def bind_view_states(self, view_states=None) -> None:
        """Start a project or standalone viewing session with its own image positions."""
        self.view_states = view_states if view_states is not None else {}
        self._image_key = None
        self._zoom_mode = "fit"
        self._pending_center = None

    def set_image(self, image: np.ndarray | None, *, key=None) -> None:
        pixmap = ndarray_to_pixmap(image) if image is not None and image.size else QPixmap()
        self.set_pixmap(pixmap, key=key)

    def set_pixmap(self, pixmap: QPixmap, *, key=None) -> None:
        self.remember_view()
        self._scene.clear()
        self._pixmap_item = None
        self._image_key = key
        if not pixmap.isNull():
            self._pixmap_item = self._scene.addPixmap(pixmap)
        self._scene.setSceneRect(self._pixmap_item.boundingRect() if self._pixmap_item else QRectF())
        self.restore_view(self.view_states.get(key, {}))

    def image_size(self) -> tuple[float, float]:
        rect = self._scene.sceneRect()
        return rect.width(), rect.height()

    def has_image(self) -> bool:
        return self._pixmap_item is not None

    def guide_segment(self, axis: str, pixel: float) -> QLineF:
        bounds = self._pixmap_item.sceneBoundingRect() if self._pixmap_item else QRectF()
        if axis == "x":
            return QLineF(pixel, bounds.top(), pixel, bounds.bottom())
        return QLineF(bounds.left(), pixel, bounds.right(), pixel)

    def add_axis_guide(self, axis: str, pixel: float, *, bounds: QRectF = None):
        pen = QPen(QColor(190, 0, 0, 128), 1, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        segment = self.guide_segment(axis, pixel)
        if bounds is not None:
            segment = (QLineF(pixel, bounds.top(), pixel, bounds.bottom()) if axis == "x"
                       else QLineF(bounds.left(), pixel, bounds.right(), pixel))
        item = self._scene.addLine(segment, pen)
        item.setZValue(30)
        item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        return item

    def add_rect(self, x1, y1, x2, y2, color="#e67e22", width=2, dashed=False) -> QGraphicsRectItem:
        pen = QPen(QColor(color), width)
        if dashed:
            pen.setStyle(Qt.PenStyle.DashLine)
        item = self._scene.addRect(QRectF(x1, y1, x2 - x1, y2 - y1), pen)
        item.setZValue(10)
        return item

    def add_point_marker(self, x, y, label: str = "", color="#e74c3c",
                         radius: float = 3.0) -> QGraphicsEllipseItem:
        item = QGraphicsEllipseItem(-radius, -radius, radius * 2, radius * 2)
        item.setPos(x, y)
        item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        item.setPen(QPen(QColor(color), 1))
        item.setBrush(QBrush(QColor(color)))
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

    def set_click_mode(self, enabled: bool) -> None:
        """Explicit picking takes precedence over movable overlays; pan remains middle-button."""
        self._click_mode = enabled
        self._click_press = None
        self._update_pointer()

    def set_rubber_mode(self, enabled: bool) -> None:
        self._rubber_mode = enabled
        self.setDragMode(
            QGraphicsView.DragMode.RubberBandDrag if enabled
            else QGraphicsView.DragMode.NoDrag   # 【A7】恢复编辑优先（非平移）
        )

    def rubber_scene_rect(self):
        band = self.rubberBandRect()
        if band.width() > 4 and band.height() > 4:
            return QRectF(self.mapToScene(band.topLeft()), self.mapToScene(band.bottomRight())).normalized()
        return None

    def set_delete_mode(self, enabled: bool) -> None:
        self._delete_mode = enabled
        self._cancel_delete_gesture()
        self._click_press = None
        self._update_pointer()

    def _update_pointer(self) -> None:
        if self._panning:
            shape = Qt.CursorShape.ClosedHandCursor
        elif self._click_mode or self._delete_mode:
            shape = Qt.CursorShape.CrossCursor
        else:
            self.viewport().unsetCursor()
            self.unsetCursor()
            return
        self.setCursor(shape)
        self.viewport().setCursor(shape)

    def _cancel_delete_gesture(self) -> None:
        if self._delete_press is not None:
            self._discard_delete_release = True
        self._delete_press = None
        self._delete_band.hide()

    def zoom_in(self, factor: float = 1.25) -> None:
        self.zoom_to(self._zoom * factor)

    def zoom_out(self, factor: float = 0.8) -> None:
        self.zoom_to(self._zoom * factor)

    def zoom_to(self, zoom: float) -> None:
        self._pending_center = None
        self._set_zoom_mode("manual")
        self._apply_zoom(max(0.05, min(16.0, zoom)))
        self.zoom_changed.emit()

    def reset_zoom(self) -> None:
        self.restore_view({"mode": "fit"})

    def fit_width(self) -> None:
        self.restore_view({"mode": "width"})

    def current_zoom(self) -> float:
        return self._zoom

    def _apply_zoom(self, zoom: float) -> None:
        self._zoom = zoom
        self.setTransform(QTransform.fromScale(zoom, zoom))

    def _set_zoom_mode(self, mode: str) -> None:
        self._zoom_mode = mode
        auto, off = Qt.ScrollBarPolicy.ScrollBarAsNeeded, Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        self.setHorizontalScrollBarPolicy(auto if mode == "manual" else off)
        self.setVerticalScrollBarPolicy(auto if mode == "manual" else off)

    def _fit_viewport(self) -> None:
        if self._pixmap_item is None or self._zoom_mode == "manual":
            return
        bounds = self._pixmap_item.boundingRect()
        if bounds.isEmpty():
            return
        if self._zoom_mode == "width":
            # Decide using the full area before reserving the vertical bar.
            # Otherwise adding the bar can make a barely-too-tall page fit,
            # repeatedly removing and adding it during resize.
            area = self.contentsRect().size()
            taller = bounds.height() * (area.width() - 1) > area.height() * bounds.width()
            self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn if taller
                                            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        viewport = self.viewport().size()
        if min(viewport.width(), viewport.height()) < 2:
            return
        # Leave one device-independent pixel for integer viewport edge rounding.
        scale = (viewport.width() - 1) / bounds.width()
        if self._zoom_mode == "fit":
            scale = min(scale, (viewport.height() - 1) / bounds.height())
        self._apply_zoom(scale)
        if self._zoom_mode == "fit":
            self.centerOn(bounds.center())

    def _view_center(self) -> QPointF:
        size = self.viewport().size()
        inverse, _ = self.viewportTransform().inverted()
        center = inverse.map(QPointF(size.width() / 2, size.height() / 2))
        bounds = self.sceneRect().center()
        for bar, assign, middle in ((self.horizontalScrollBar(), center.setX, bounds.x()),
                                    (self.verticalScrollBar(), center.setY, bounds.y())):
            if bar.minimum() == bar.maximum():
                assign(middle)
        return center

    def view_state(self) -> dict:
        state = {"mode": self._zoom_mode}
        if self._image_key is not None:
            state["key"] = self._image_key
        if self._zoom_mode != "fit":
            center = self._pending_center if self._pending_center is not None else self._view_center()
            state["center"] = [center.x(), center.y()]
            state["size"] = list(self.image_size())
            if self._zoom_mode == "manual":
                state["zoom"] = self._zoom
        return state

    def remember_view(self) -> None:
        if self._image_key is not None and self._pixmap_item is not None:
            if self._zoom_mode == "fit":
                self.view_states.pop(self._image_key, None)
            else:
                self.view_states[self._image_key] = self.view_state()

    def restore_view(self, state) -> None:
        state = state if isinstance(state, dict) else {}
        if "key" in state and state["key"] != self._image_key:
            return  # A navigation/undo snapshot belongs to another page or panel.
        if "size" in state and state["size"] != list(self.image_size()):
            state = {}
        mode = state.get("mode")
        zoom = state.get("zoom")
        if mode == "manual" and isinstance(zoom, (int, float)) and isfinite(zoom) and zoom > 0:
            self.zoom_to(zoom)
        else:
            self._set_zoom_mode("width" if mode == "width" else "fit")
            self._fit_viewport()
        self._pending_center = None
        coords = state.get("center")
        if (self._zoom_mode != "fit" and isinstance(coords, (tuple, list)) and len(coords) == 2
                and all(isinstance(v, (float, int)) and isfinite(v) for v in coords)):
            center = QPointF(*coords)
            self.centerOn(center)
            if not self.isVisible():
                self._pending_center = center
        self.zoom_changed.emit()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._fit_viewport()
        if self._pending_center is not None:
            self.centerOn(self._pending_center)
            self._pending_center = None

    def hideEvent(self, event) -> None:
        self.remember_view()
        if self._zoom_mode != "fit" and self._pending_center is None:
            self._pending_center = self._view_center()
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_viewport()

    def fitInView(self, *args, **kwargs):
        super().fitInView(*args, **kwargs)
        self._zoom = self.transform().m11()

    def wheelEvent(self, event) -> None:  # noqa: N802
        self._cancel_delete_gesture()
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier or True:
            if event.angleDelta().y() > 0:
                self.zoom_in()
            else:
                self.zoom_out()
            event.accept()
        else:
            super().wheelEvent(event)



    def mousePressEvent(self, event) -> None:  # noqa: N802
        # 中键 = 平移；左键空白处 = 平移（用户钦定交互：点中图元=拖图元，
        # 空白=移动工作图）；空白单击（<4px）仍发 clicked（添加刻度/点依赖）
        if event.button() == Qt.MouseButton.MiddleButton:
            self._cancel_delete_gesture()
            self._start_pan(event)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._discard_delete_release = False
            if self._delete_mode:
                self._delete_press = event.position().toPoint()
                event.accept()
                return
        if event.button() == Qt.MouseButton.LeftButton and self._click_mode:
            self._click_press = event.position().toPoint()
            event.accept()
            return
        if (event.button() == Qt.MouseButton.LeftButton
                and not self._rubber_mode
                and not self._interactive_item_at(event.position().toPoint())):
            self._start_pan(event, remember_click=True)
            event.accept()
            return
        self._press_pos = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if (self._delete_mode or self._click_mode) and event.button() == Qt.MouseButton.LeftButton:
            self.mousePressEvent(event)
            return
        super().mouseDoubleClickEvent(event)

    def _interactive_item_at(self, pos):
        """该点是否压着可交互图元（刻度圈/点圈/裁剪框）——穿透判定：
        十字线(z30)/高亮环/文字标签叠在圈上时，itemAt 只返回最顶层，
        会把"点中了圈"误判成空白（实测十字线挡住拖动）。背景 pixmap、
        线条、标签一律不算。"""
        from PySide6.QtWidgets import QGraphicsItem as _QGI

        try:
            stack = self.items(pos)
        except Exception:
            return False
        for item in stack:
            if isinstance(item, (MovableMarker, ResizableRectItem)):
                if item.acceptedMouseButtons() == Qt.MouseButton.NoButton:
                    continue          # 高亮环等鼠标穿透件，不算交互层
                return True
        return False

    def _start_pan(self, event, remember_click: bool = False) -> None:
        self._panning = True
        self._pan_pos = event.position()
        self._pan_start = event.position().toPoint()
        self._pan_remember_click = remember_click
        self._update_pointer()

    def _end_pan(self, event) -> None:
        self._panning = False
        self._pan_pos = None
        self._update_pointer()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._delete_press is not None:
            pos = event.position().toPoint()
            if (self._delete_band.isVisible() or
                    (pos - self._delete_press).manhattanLength() >= QApplication.startDragDistance()):
                self._delete_band.setGeometry(QRect(self._delete_press, pos).normalized())
                self._delete_band.show()
            event.accept()
            return
        if self._panning and self._pan_pos is not None:
            h, v = self.horizontalScrollBar(), self.verticalScrollBar()
            delta = event.position() - self._pan_pos
            self._pan_pos = event.position()
            h.setValue(int(h.value() - delta.x()))
            v.setValue(int(v.value() - delta.y()))
            event.accept()
            return
        if self._click_mode or self._delete_mode:
            # The point picker owns the viewport; underlying resize handles must
            # not replace the crosshair or process hover as an editing gesture.
            self._update_pointer()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and (self._delete_mode or self._discard_delete_release):
            start, self._delete_press = self._delete_press, None
            end = event.position().toPoint()
            dragged = self._delete_band.isVisible()
            self._delete_band.hide()
            self._discard_delete_release = False
            if start is not None:
                if dragged or (end - start).manhattanLength() >= QApplication.startDragDistance():
                    region = QRectF(self.mapToScene(start), self.mapToScene(end)).normalized()
                    self.delete_region_selected.emit(region)
                else:
                    self.delete_clicked.emit(end)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._click_mode:
            press, self._click_press = self._click_press, None
            if press is not None and (event.position().toPoint() - press).manhattanLength() < 4:
                inverse, valid = self.viewportTransform().inverted()
                if valid:
                    pos = inverse.map(event.position())
                    self.clicked.emit(pos.x(), pos.y())
            event.accept()
            return
        if (event.button() in (Qt.MouseButton.MiddleButton,
                               Qt.MouseButton.LeftButton) and self._panning):
            was_left = event.button() == Qt.MouseButton.LeftButton
            start = getattr(self, "_pan_start", None)
            self._end_pan(event)
            # 左键空白单击（几乎没动）→ 仍按空白单击发 clicked
            if (was_left and getattr(self, "_pan_remember_click", False)
                    and start is not None
                    and (event.position().toPoint() - start).manhattanLength() < 4
                    and not self._rubber_mode):
                scene_pos = self.mapToScene(event.position().toPoint())
                self.clicked.emit(float(scene_pos.x()), float(scene_pos.y()))
            event.accept()
            return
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
            scene_rect = self.rubber_scene_rect()
            if scene_rect is not None:
                self.rubber_selected.emit(*scene_rect.getCoords())
        super().mouseReleaseEvent(event)


class MovableMarker(QObject, QGraphicsEllipseItem):
    """可拖动标记：拖动结束发出 moved(new_x, new_y)——scene 坐标；
    单击发出 clicked_marker（选中态：页面联动高亮/表格定位）。

    需要 QObject 混入才能定义 Signal（QGraphicsItem 本身无信号能力）。
    """

    moved = Signal(float, float)
    clicked_marker = Signal()
    position_changing = Signal(float, float)   # 拖动全程实时发（十字线跟随用）

    def __init__(self, x: float, y: float, radius: float = 3.0, color: str = "#e74c3c") -> None:
        QObject.__init__(self)
        # The local origin is the measured image pixel. Only the circle's
        # screen size ignores zoom; its scene position and emitted values do not.
        QGraphicsEllipseItem.__init__(self, -radius, -radius, radius * 2, radius * 2)
        self.setPos(x, y)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self.setPen(QPen(QColor(color), 1))
        self.setBrush(QBrush(QColor(color)))
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges, True)
        self.setZValue(20)
        self._radius = radius
        self._press_center = None
        self._press_origin = None
        self._press_screen = None

    def set_selected_look(self, selected: bool) -> None:
        """选中态加粗描边，始终保持小实心点。"""
        pen = self.pen()
        pen.setWidthF(2.0 if selected else 1.0)
        self.setPen(pen)
        color = QColor(self.pen().color())
        color.setAlpha(255)
        self.setBrush(QBrush(color))

    def boundingRect(self) -> QRectF:  # noqa: N802
        # Keep the grab target usable without covering the image with a large dot.
        return super().boundingRect().united(QRectF(-7, -7, 14, 14))

    def shape(self) -> QPainterPath:
        path = super().shape()
        path.addEllipse(QRectF(-7, -7, 14, 14))
        return path

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._press_center = (event.scenePos().x(), event.scenePos().y())
        self._press_origin = self.scenePos()
        self._press_screen = event.screenPos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        """拖动全程实时上报新圆心（scene 坐标）——供十字线实时跟随。

        不用 itemChange：在其回调内增删场景图元是 Qt 未定义行为
        （实测坐标被污染，拖点跳到 -46px）。"""
        if self._press_center is not None and self._press_origin is not None:
            # Qt's default drag for unscaled items uses screen deltas. A layout
            # change or scroll during the gesture would shift the measured pixel.
            center = self._press_origin + event.scenePos() - QPointF(*self._press_center)
            parent = self.parentItem()
            self.setPos(parent.mapFromScene(center) if parent else center)
            event.accept()
            center = self.scenePos()
            self.position_changing.emit(center.x(), center.y())
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        super().mouseReleaseEvent(event)
        center = self.scenePos()
        if self._press_center is not None:
            delta = event.screenPos() - self._press_screen
            clicked = delta.x() ** 2 + delta.y() ** 2 < 16
            origin = self._press_origin
            self._press_center = self._press_origin = self._press_screen = None
            if clicked:
                # A click-sized jitter must not leave a visual move that was
                # never committed to the measured point.
                parent = self.parentItem()
                self.setPos(parent.mapFromScene(origin) if parent else origin)
                self.clicked_marker.emit()
                return
        self.moved.emit(float(center.x()), float(center.y()))
