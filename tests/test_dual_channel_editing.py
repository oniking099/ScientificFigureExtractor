"""Continuous editing and explicit series axes, with independent expectations."""
import copy
import pytest
from PySide6.QtCore import Qt, QPointF
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog
from app.workbench.models import WorkbenchProject, Series
from app.workbench.history import start_history, verify_history
from test_v4_review_b07_manual import panel_with_series, make_page


@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])


def editor():
    panel=panel_with_series();page=make_page(panel)
    project=WorkbenchProject(targets=[page._target])
    start_history(project,'test_start');page._history_project_provider=lambda:project
    page.resize(1400,850);page.show();QApplication.processEvents();page.image_view.reset_zoom()
    return page,panel,project


def image_click(page,x,y):
    QTest.mouseClick(page.image_view.viewport(),Qt.LeftButton,
                     pos=page.image_view.mapFromScene(QPointF(x,y)))
    QApplication.processEvents()


def test_data_tool_stays_on_for_three_clicks_and_records_each(qapp):
    page,panel,project=editor()
    page.input_y_axis.setCurrentIndex(page.input_y_axis.findData(panel.series[0].axis_group_id))
    QTest.mouseClick(page.btn_add,Qt.LeftButton)
    for xy in ((240,250),(260,270),(280,290)): image_click(page,*xy)
    added=[p for p in panel.series[0].points if p.extra.get('manual_added')]
    assert len(added)==3
    assert [v for p in added for v in (p.x_value,p.y_value)]==pytest.approx([240,250,260,270,280,290],abs=2)
    assert all(p.error is None for p in added)
    assert page.btn_add.isChecked()
    assert len([e for e in project.operation_history['events'] if e['action']=='point.add'])==3
    assert verify_history(project)['valid']
    QTest.mouseClick(page.btn_add,Qt.LeftButton);assert not page._add_mode
    page.close()


def test_error_default_advances_visible_order_and_stops_at_end_without_disarming(qapp):
    page,panel,project=editor()
    original=[(p.x_value,p.y_value) for s in panel.series for p in s.points]
    page.table.clearSelection();QTest.mouseClick(page.btn_add_error,Qt.LeftButton)
    image_click(page,200,180);image_click(page,300,350)
    assert panel.series[0].points[0].error==pytest.approx(20,abs=2)
    assert panel.series[1].points[0].error==pytest.approx(500,abs=20)
    after=copy.deepcopy(panel.to_dict());image_click(page,300,390)
    assert panel.to_dict()==after, 'Completed pass must not wrap and overwrite first row'
    assert page.btn_add_error.isChecked()
    assert [(p.x_value,p.y_value) for s in panel.series for p in s.points]==original
    assert len([e for e in project.operation_history['events'] if e['action']=='point.error.pick'])==2
    assert verify_history(project)['valid']
    page.close()


def test_clicking_error_cell_retargets_without_closing_tool(qapp):
    page,panel,project=editor()
    QTest.mouseClick(page.btn_add_error,Qt.LeftButton)
    item=page.table.item(1,3)
    QTest.mouseClick(page.table.viewport(),Qt.LeftButton,pos=page.table.visualItemRect(item).center())
    image_click(page,300,350)
    assert panel.series[1].points[0].error==pytest.approx(500,abs=20)
    assert panel.series[0].points[0].error==2
    item=page.table.item(0,3)
    QTest.mouseClick(page.table.viewport(),Qt.LeftButton,pos=page.table.visualItemRect(item).center())
    image_click(page,200,180)
    assert panel.series[0].points[0].error==pytest.approx(20,abs=2)
    assert page.btn_add_error.isChecked()
    assert verify_history(project)['valid']
    page.close()


def test_error_cursor_uses_id_after_x_edit_resorts_rows(qapp):
    page,panel,project=editor()
    page.btn_add_error.setChecked(True);page._on_image_click(200,180)
    first=panel.series[0].points[0];second=panel.series[1].points[0]
    page.table.item(0,1).setText('400')
    page._on_image_click(300,350)
    assert second.error==pytest.approx(500)
    assert first.error==pytest.approx(20)
    assert page.btn_add_error.isChecked()
    page.close()


def test_new_points_follow_bound_axis_without_renaming_series(qapp):
    page,panel,project=editor()
    left, right = panel.series
    before = copy.deepcopy(left.to_dict())
    page.input_y_axis.setCurrentIndex(page.input_y_axis.findData(right.axis_group_id))
    page.btn_add.setChecked(True)
    page._on_image_click(350,400)
    page._on_image_click(360,420)
    assert [(p.x_value,p.y_value) for p in right.points[-2:]] == [(350,4000),(360,4200)]
    assert left.to_dict() == before
    assert verify_history(project)['valid']
    page.close()


def test_unknown_axis_binding_does_not_silently_add_to_left_axis(qapp):
    page,panel,project=editor()
    series=panel.series[0];series.axis_group_id='deleted-axis'
    before = copy.deepcopy(panel.to_dict())
    page.btn_add.setChecked(True)
    page._on_image_click(350,400)
    assert panel.to_dict() == before
    assert page.btn_add.isChecked()
    page.close()


def test_loading_different_panel_disarms_both_tools(qapp):
    page,panel,project=editor()
    page.btn_add_error.setChecked(True)
    other=panel_with_series();page._target.panels.append(other)
    page.load_panel(page._target,other)
    assert not page.btn_add_error.isChecked() and not page.btn_add.isChecked()
    page.close()
