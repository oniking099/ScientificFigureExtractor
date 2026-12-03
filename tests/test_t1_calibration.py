"""Continuous calibration developer checks; no human acceptance is simulated."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog
from app.gui.pages.axis_page import AxisPage
from test_v4_review_b07_manual import make_page, panel_with_series

@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])

@pytest.mark.parametrize('mode',['manual','auto'])
def test_repeated_tick_entry_stays_on_chosen_axis_until_tab_switch(qapp,monkeypatch,mode):
    panel=panel_with_series();points=make_page(panel);points._target.extraction_mode=mode
    page=AxisPage(points._engine);page.load_panel(points._target,panel)
    page.tabs.setCurrentIndex(0)
    monkeypatch.setattr(QInputDialog,'getItem',lambda *a,**k:('X 轴',True))
    answers=iter([('250',True),('350',True),('',False),('250',True),('350',True)])
    monkeypatch.setattr(QInputDialog,'getText',lambda *a,**k:next(answers))
    page.btn_add_tick.click()
    page._on_image_click(250,650)
    assert page.btn_add_tick.isChecked(), 'one successful entry must not exit continuous calibration'
    page._on_image_click(350,650)
    assert [(t.pixel,t.value) for t in panel.group('x').ticks]==[(100,100),(250,250),(350,350),(500,500)]
    page._on_image_click(450,650)
    assert page.btn_add_tick.isChecked() and len(panel.group('x').ticks)==4
    page.tabs.setCurrentIndex(1)
    page._on_image_click(50,250);page._on_image_click(50,350)
    assert sorted((t.pixel,t.value) for t in panel.group('y','left').ticks)==[(100,100),(250,250),(350,350),(500,500)]
    assert len(panel.group('x').ticks)==4
    assert [s.points[0].y_value for s in panel.series]==pytest.approx([200,3000])
    page.btn_add_tick.click();page._on_image_click(50,450)
    assert not page.btn_add_tick.isChecked() and len(panel.group('y','left').ticks)==4
    page.close();points.close()

def test_selected_y_axis_is_used_without_reprompt_and_loading_panel_stops(qapp,monkeypatch):
    panel=panel_with_series();points=make_page(panel)
    page=AxisPage(points._engine);page.load_panel(points._target,panel);page.tabs.setCurrentIndex(2)
    def forbidden(*a,**k):
        raise AssertionError('selected axis must not be asked again')
    monkeypatch.setattr(QInputDialog,'getItem',forbidden)
    monkeypatch.setattr(QInputDialog,'getText',lambda *a,**k:('2500',True))
    page.btn_add_tick.click();page._on_image_click(900,250)
    assert sorted((t.pixel,t.value) for t in panel.group('y','right').ticks)==[(100,1000),(250,2500),(500,5000)]
    page.load_panel(points._target,panel)
    assert not page.btn_add_tick.isChecked() and page._pending_click is None
    page.close();points.close()
