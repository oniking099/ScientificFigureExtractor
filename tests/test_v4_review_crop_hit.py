"""Qt item hit testing, without mocks; actual EXE verification is separate."""
import numpy as np
import pytest
from PySide6.QtCore import QRectF
from PySide6.QtWidgets import QApplication

from app.gui.widgets.chart_image_view import ChartImageView, ResizableRectItem
from tests.integration.test_mouse_interaction import drag


@pytest.mark.parametrize("zoom", [.44, 1.0, 2.0])
@pytest.mark.parametrize("handle", ["e", "se"])
def test_visible_outer_crop_handle_receives_mouse_drag(zoom, handle):
    app = QApplication.instance() or QApplication([])
    view = ChartImageView()
    view.resize(900, 680)
    view.set_image(np.full((800, 1000, 3), 255, np.uint8))
    edited = []
    rectangle = ResizableRectItem(QRectF(180, 40, 400, 440), on_edited=edited.append)
    view.scene().addItem(rectangle)
    view.show()
    view.zoom_to(zoom)
    app.processEvents()
    try:
        r = rectangle.rect()
        # The handle is painted 3.5 scene pixels either side of its center.
        # Existing tests clicked exactly on the mathematical rectangle edge.
        x, y = r.right() + 2, r.center().y() if handle == "e" else r.bottom() + 2
        drag(view, x, y, x - 40, y)
        assert edited, "Visible outer half of crop handle was treated as blank canvas"
        assert rectangle.rect().right() == pytest.approx(r.right() - 40, abs=2 / zoom)
        assert rectangle.rect().left() == r.left()
    finally:
        view.close()
        view.deleteLater()
        app.processEvents()


def test_crop_index_bounds_include_painted_handles_and_hit_shape():
    app = QApplication.instance() or QApplication([])
    item = ResizableRectItem(QRectF(10, 20, 100, 200))
    assert item.boundingRect().contains(item.shape().boundingRect())
