"""Screen-size and pixel-coordinate invariants under view zoom."""
import copy
import pytest
import numpy as np
from PySide6.QtCore import QEvent, QPointF
from PySide6.QtWidgets import QApplication, QGraphicsEllipseItem
from app.gui.pages.axis_page import AxisPage
from app.gui.widgets.chart_image_view import ChartImageView, MovableMarker
from tests.integration.test_mouse_interaction import drag, send_mouse
from test_v4_review_b07_manual import make_page, panel_with_series

@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])

@pytest.mark.parametrize('mode',['manual','auto'])
@pytest.mark.parametrize('kind',['points','axis'])
def test_all_page_circles_keep_screen_size_and_image_anchor(qapp,mode,kind):
    panel=panel_with_series();points=make_page(panel);points._target.extraction_mode=mode
    page=points if kind=='points' else AxisPage(points._engine)
    if kind=='axis': page.load_panel(points._target,panel)
    else: page.table.setCurrentCell(0,2)
    before=copy.deepcopy(panel.to_dict())
    view=page.image_view
    circles=[item for item in view.scene().items() if isinstance(item,QGraphicsEllipseItem)]
    assert circles
    sizes={}
    anchors={id(item):item.mapToScene(item.rect().center()) for item in circles}
    for zoom in [1,.25,2,8,16]:
        view.zoom_to(zoom)
        for item in circles:
            transform=item.deviceTransform(view.viewportTransform())
            rect=transform.mapRect(item.rect())
            sizes.setdefault(id(item),(rect.width(),rect.height()))
            assert (rect.width(),rect.height())==pytest.approx(sizes[id(item)]), 'circle grows with zoom'
            center=transform.map(item.rect().center())
            expected=view.viewportTransform().map(anchors[id(item)])
            assert (center.x(),center.y())==pytest.approx((expected.x(),expected.y())), 'circle center drifts from its image pixel'
    assert panel.to_dict()==before
    page.close();points.close()

@pytest.mark.parametrize('zoom',[.5,1,4,8])
def test_marker_drag_reports_image_pixels_at_every_zoom(qapp,zoom):
    view=ChartImageView();view.resize(800,600);view.set_image(np.full((800,1000,3),255,np.uint8))
    marker=MovableMarker(200,200);view.scene().addItem(marker)
    reported=[];marker.moved.connect(lambda x,y:reported.append((x,y)))
    view.show();qapp.processEvents();view.zoom_to(zoom);view.centerOn(200,200);qapp.processEvents()
    drag(view,200,200,230,220)
    assert reported and reported[-1]==pytest.approx((230,220),abs=1.1/zoom)
    rect=marker.deviceTransform(view.viewportTransform()).mapRect(marker.rect())
    expected=view.viewportTransform().map(QPointF(*reported[-1]))
    assert (rect.center().x(),rect.center().y())==pytest.approx((expected.x(),expected.y()))
    view.close()


@pytest.mark.parametrize('zoom',[.5,1,4])
def test_drag_keeps_image_delta_when_viewport_moves_mid_drag(qapp,zoom):
    view=ChartImageView();view.resize(400,300);view.set_image(np.full((800,1000,3),255,np.uint8))
    marker=MovableMarker(200,200);view.scene().addItem(marker)
    reported=[];marker.moved.connect(lambda x,y:reported.append((x,y)))
    view.show();qapp.processEvents();view.zoom_to(zoom);view.centerOn(200,200);qapp.processEvents()
    def event(kind,x,y):
        send_mouse(view,kind,view.mapFromScene(QPointF(x,y)))
    # Preserve the grab offset, even if scrolling/layout changes the view mapping.
    event(QEvent.Type.MouseButtonPress,201,200)
    event(QEvent.Type.MouseMove,221,210)
    view.centerOn(260,250);qapp.processEvents()
    event(QEvent.Type.MouseMove,241,220)
    event(QEvent.Type.MouseButtonRelease,241,220)
    assert reported and reported[-1]==pytest.approx((240,220),abs=1.1/zoom)
    view.close()


@pytest.mark.parametrize('zoom',[4,8,16])
def test_zoomed_fine_drag_updates_point_and_saved_coordinates(qapp,zoom):
    panel=panel_with_series();page=make_page(panel);point=panel.series[0].points[0]
    page.resize(1000,700);page.show();qapp.processEvents()
    view=page.image_view;view.zoom_to(zoom);view.centerOn(200,200);qapp.processEvents()
    drag(view,200,200,201,200)
    assert (point.pixel_x,point.pixel_y)==pytest.approx((201,200),abs=.1)
    saved=panel.to_dict()['series'][0]['points'][0]
    assert (saved['pixel_x'],saved['pixel_y'])==pytest.approx((201,200),abs=.1)
    assert (point.x_value,point.y_value)==pytest.approx((201,200),abs=.1)
    page.close()


def test_click_jitter_restores_circle_to_saved_point(qapp):
    panel=panel_with_series();page=make_page(panel);point=panel.series[0].points[0]
    before=copy.deepcopy(panel.to_dict())
    page.resize(1000,700);page.show();qapp.processEvents()
    view=page.image_view;view.zoom_to(1);view.centerOn(200,200);qapp.processEvents()
    drag(view,200,200,202,200)
    assert panel.to_dict()==before
    marker=page._point_markers[0]
    center=marker.mapToScene(marker.rect().center())
    assert (center.x(),center.y())==(point.pixel_x,point.pixel_y)
    page.close()
