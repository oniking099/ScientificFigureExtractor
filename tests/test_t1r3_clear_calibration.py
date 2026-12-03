"""Selected calibration contents are human-owned, including explicit blanks."""
import copy
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox
from app.gui.pages.axis_page import AxisPage
from app.workbench.models import Panel
from app.workbench.recalc import RecalcEngine, validate_axis_group
from test_v4_review_b07_manual import make_page, panel_with_series

@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])

def editor(mode):
    panel = panel_with_series(); pp = make_page(panel)
    pp._target.extraction_mode = mode
    if mode == 'manual':
        for g in panel.axis_groups:
            g.manual_model_type = 'linear'
    page = AxisPage(pp._engine); page.load_panel(pp._target, panel)
    return page, panel

@pytest.mark.parametrize('mode', ['auto','manual'])
@pytest.mark.parametrize('column', [1,2])
def test_delete_column_only_clears_selected_contents_and_can_refill(qapp,mode,column):
    page,panel = editor(mode); g = panel.group('x'); before = copy.deepcopy(g.ticks)
    table = page._group_widgets[g.group_id]['table']
    table.selectColumn(column); QTest.keyClick(table,Qt.Key_Delete)
    assert len(g.ticks) == 2
    for original,t in zip(before,g.ticks):
        assert t.pixel == (None if column == 1 else original.pixel)
        assert t.value == (None if column == 2 else original.value)
    assert not validate_axis_group(g)[0] and not g.model_params
    assert panel.series[0].points[0].x_value is None
    assert panel.series[0].points[0].y_value == pytest.approx(200)
    restored = Panel.from_dict(panel.to_dict())
    assert restored.group('x').to_dict() == g.to_dict()
    for original in before:
        row = next(i for i,t in enumerate(g.ticks) if t.tick_id == original.tick_id)
        table.item(row,column).setText(str(original.pixel if column == 1 else original.value))
    assert validate_axis_group(g)[0]
    assert panel.series[0].points[0].x_value == pytest.approx(200)

@pytest.mark.parametrize('mode', ['auto','manual'])
def test_ctrl_a_delete_removes_all_ticks_but_keeps_axis_and_points(qapp,mode):
    page,panel=editor(mode); g=panel.group('y'); p=panel.series[0].points[0]
    table=page._group_widgets[g.group_id]['table']
    QTest.keyClick(table,Qt.Key_A,Qt.ControlModifier); QTest.keyClick(table,Qt.Key_Backspace)
    assert g.ticks == [] and g.model_params == {}
    assert p.y_value is None and p.error is None
    assert (p.pixel_x,p.pixel_y,p.x_value) == (200,200,200)

@pytest.mark.parametrize('mode', ['auto','manual'])
def test_delete_referenced_axis_leaves_points_pending_never_binds_other_y(qapp,mode,monkeypatch):
    page,panel=editor(mode); left=panel.group('y'); other=copy.deepcopy(panel.series[1].to_dict())
    monkeypatch.setattr(QMessageBox,'question',lambda *a,**k:QMessageBox.Yes)
    page.tabs.setCurrentIndex(1); page._delete_axis()
    assert left not in panel.axis_groups
    p=panel.series[0].points[0]
    assert p.y_value is None and p.error is None and p.extra['calibration_pending']==['Y']
    assert panel.series[0].axis_group_id == left.group_id
    assert panel.series[1].to_dict() == other
    RecalcEngine().recompute_panel(panel)
    assert p.y_value is None

def test_edit_auto_tick_value_keeps_original_pixel(qapp):
    page,panel=editor('auto'); g=panel.group('x')
    from app.workbench.models import AxisTick
    g.ticks.insert(1,AxisTick(pixel=300,value=300,text='300'))
    page.load_panel(page._target,panel)
    page._group_widgets[g.group_id]['table'].item(1,2).setText('350')
    assert [(t.pixel,t.value) for t in g.ticks] == [(100,100),(300,350),(500,500)]

def test_single_blank_value_keeps_other_row_and_pixel(qapp):
    page,panel=editor('auto'); g=panel.group('x'); original=copy.deepcopy(g.ticks[1].to_dict())
    table=page._group_widgets[g.group_id]['table']; table.item(0,2).setText('')
    assert g.ticks[0].value is None and g.ticks[0].pixel==100 and g.ticks[0].text==''
    assert g.ticks[1].to_dict()==original
