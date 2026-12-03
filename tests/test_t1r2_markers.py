"""Small solid markers retain pixel anchors and usable pointer targets."""
import copy

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication, QGraphicsEllipseItem

from app.gui.pages.axis_page import AxisPage
from app.gui.widgets.chart_image_view import ChartImageView, MovableMarker
from tests.integration.test_mouse_interaction import drag
from test_v4_review_b07_manual import make_page, panel_with_series


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("mode", ["manual", "auto"])
@pytest.mark.parametrize("kind", ["axis", "points"])
def test_page_markers_are_small_solid_and_do_not_change_measurements(qapp, mode, kind):
    panel = panel_with_series()
    points = make_page(panel)
    points._target.extraction_mode = mode
    page = points if kind == "points" else AxisPage(points._engine)
    if kind == "axis":
        page.load_panel(points._target, panel)
    else:
        page.table.setCurrentCell(0, page._table_fields.index("y_value"))
    before = copy.deepcopy(panel.to_dict())
    circles = [item for item in page.image_view.scene().items() if isinstance(item, QGraphicsEllipseItem)]
    assert circles
    for zoom in (.25, 1, 8, 16):
        page.image_view.zoom_to(zoom)
        for circle in circles:
            device = circle.deviceTransform(page.image_view.viewportTransform()).mapRect(circle.rect())
            assert device.width() <= 8.01 and device.height() <= 8.01, "visible dots must be at most 8 screen pixels"
            assert circle.brush().color().alpha() == 255, "marker center must be solid"
    assert panel.to_dict() == before
    page.close()
    points.close()


@pytest.mark.parametrize("selected", [False, True])
def test_selected_tick_keeps_solid_fill(qapp, selected):
    marker = MovableMarker(100, 100)
    marker.set_selected_look(selected)
    assert marker.rect().width() == 6
    assert marker.brush().color().alpha() == 255


@pytest.mark.parametrize("zoom", [1, 8])
def test_small_dot_still_accepts_grab_near_its_edge(qapp, zoom):
    view = ChartImageView()
    view.resize(700, 500)
    view.set_image(np.full((800, 1000, 3), 255, np.uint8))
    marker = MovableMarker(200, 200)
    view.scene().addItem(marker)
    moved = []
    marker.moved.connect(lambda x, y: moved.append((x, y)))
    view.show()
    qapp.processEvents()
    view.zoom_to(zoom)
    view.centerOn(200, 200)
    qapp.processEvents()
    drag(view, 200 + 5/zoom, 200, 230 + 5/zoom, 220)
    assert moved and moved[-1] == pytest.approx((230, 220), abs=1/zoom)
    view.close()
