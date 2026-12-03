"""Clear selected values without deleting unselected data or reviving blanks."""
import copy
import pytest
from openpyxl import load_workbook
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from app.workbench.models import WorkbenchProject
from app.workbench.project_store import save_project_pair, load_project
from app.workbench.recalc import RecalcEngine
from test_v4_review_b07_manual import make_page,panel_with_series

@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])

def row_of(page, point):
    return next(r for r in range(page.table.rowCount())
                if page.table.item(r,0).data(Qt.UserRole)[1] == point.point_id)

@pytest.mark.parametrize('mode',['auto','manual'])
@pytest.mark.parametrize('field',['x_value','y_value','error'])
def test_single_clear_keeps_other_cells_and_recompute_never_revives(qapp,mode,field,tmp_path):
    panel=panel_with_series()
    panel.group('y','left').label='LeftMeasure'
    panel.group('y','right').label='RightMeasure'
    page=make_page(panel); page._target.extraction_mode=mode
    p=panel.series[0].points[0]; other=copy.deepcopy(panel.series[1].to_dict())
    before={f:getattr(p,f) for f in ('x_value','y_value','error','pixel_x','pixel_y')}
    col=page._table_fields.index(field); page.table.setCurrentCell(0,col)
    QTest.keyClick(page.table,Qt.Key_Delete)
    assert getattr(p,field) is None
    assert {f:getattr(p,f) for f in before if f!=field} == {f:v for f,v in before.items() if f!=field}
    assert panel.series[1].to_dict()==other
    RecalcEngine().recompute_panel(panel)
    assert getattr(p,field) is None
    page._reload_table(); assert page.table.item(row_of(page,p),col).text()==''
    project=WorkbenchProject(targets=[page._target]); path=tmp_path/'clear.sfeproj'
    save_project_pair(project,path)
    reopened=load_project(path); rp=reopened.targets[0].panels[0].series[0].points[0]
    assert getattr(rp,field) is None
    sheet=load_workbook(path.with_suffix('.xlsx')).active
    headers=[c.value for c in sheet[4]]
    index = headers.index('x') if field=='x_value' else headers.index('LeftMeasure' + ('-error' if field=='error' else '') + ' (单位待确认)')
    assert sheet.cell(5,index+1).value is None
    page.table.item(row_of(page,p),col).setText('210' if field!='error' else '3')
    assert getattr(p,field)==(210 if field!='error' else 3)

def test_empty_text_is_intentional_blank_not_rejected(qapp):
    page=make_page(panel_with_series()); p=page._panel.series[0].points[0]
    page.table.item(0,2).setText('')
    assert p.y_value is None and page.table.item(0,2).text()==''

def test_selected_column_clear_keeps_rows_and_other_columns(qapp):
    panel=panel_with_series(); page=make_page(panel)
    page.table.selectColumn(1); QTest.keyClick(page.table,Qt.Key_Backspace)
    assert page.table.rowCount()==2 and page.table.columnCount()==4
    assert [s.points[0].x_value for s in panel.series]==[None,None]
    assert [s.points[0].y_value for s in panel.series]==[200,3000]

@pytest.mark.parametrize('focus',[True,False])
def test_select_all_clear_removes_points_keeps_axes_layout_series_and_can_add(qapp,focus):
    panel=panel_with_series(); page=make_page(panel)
    page._focus_mode=focus; page._reload_table()
    axes=copy.deepcopy([g.to_dict() for g in panel.axis_groups]); fields=page._table_fields[:]
    QTest.keyClick(page.table,Qt.Key_A,Qt.ControlModifier); QTest.keyClick(page.table,Qt.Key_Delete)
    assert all(s.points==[] for s in panel.series) and page.table.rowCount()==0
    assert len(panel.series)==2 and page._table_fields==fields
    assert [g.to_dict() for g in panel.axis_groups]==axes
    page.input_y_axis.setCurrentIndex(1); page.btn_add.setChecked(True); page._on_image_click(250,275)
    assert len(panel.series[0].points)==1
    assert (panel.series[0].points[0].x_value,panel.series[0].points[0].y_value)==pytest.approx((250,275))

def test_clearing_series_cell_is_per_point_and_exported(qapp,tmp_path):
    panel=panel_with_series(); page=make_page(panel); p=panel.series[0].points[0]
    page.table.setCurrentCell(0,0); QTest.keyClick(page.table,Qt.Key_Delete)
    assert page.table.item(0,0).text()==''
    assert page.table.item(1,0).text()=='B'
    assert p.y_value==200 and panel.series[0].axis_group_id==panel.group('y').group_id
    path=tmp_path/'identity.sfeproj'; save_project_pair(WorkbenchProject(targets=[page._target]),path)
    sheet=load_workbook(path.with_suffix('.xlsx')).active
    headers=[c.value for c in sheet[4]]
    assert sheet.cell(5,headers.index('treatment')+1).value is None
    assert sheet.cell(6,headers.index('treatment')+1).value=='B'

@pytest.mark.parametrize('previous_select_all',[False,True])
def test_column_clear_with_only_one_visible_column_does_not_delete_records(qapp,previous_select_all):
    panel=panel_with_series(); panel.point_table={'deleted':['series','y_value','error']}
    page=make_page(panel)
    if previous_select_all:QTest.keyClick(page.table,Qt.Key_A,Qt.ControlModifier)
    page.table.selectColumn(0); QTest.keyClick(page.table,Qt.Key_Delete)
    assert [len(s.points) for s in panel.series]==[1,1]
    assert all(s.points[0].x_value is None for s in panel.series)

def test_clear_renamed_raw_series_export_cell(qapp,tmp_path):
    panel=panel_with_series(); panel.series=panel.series[:1]; panel.series[0].name='Series 1'
    panel.point_table={'headers':{'series':'分组'}}
    page=make_page(panel); page.table.setCurrentCell(0,0); QTest.keyClick(page.table,Qt.Key_Delete)
    path=tmp_path/'raw.sfeproj'; save_project_pair(WorkbenchProject(targets=[page._target]),path)
    sheet=load_workbook(path.with_suffix('.xlsx')).active; headers=[c.value for c in sheet[4]]
    assert sheet.cell(5,headers.index('分组')+1).value is None

def test_clear_series_does_not_clear_shared_factor_export_cell(qapp,tmp_path):
    from app.workbench.figure_schema import FigureSchema
    panel=panel_with_series(); page=make_page(panel)
    page._target.figure_schema=FigureSchema(experiment_factors=[{'name':'treatment','levels':['A','B']}])
    page._focus_mode=False; page._reload_table()
    page.table.setCurrentCell(0,page._table_fields.index('series')); QTest.keyClick(page.table,Qt.Key_Delete)
    assert page.table.item(0,page._table_fields.index('factor:treatment')).text()=='A'
    path=tmp_path/'factor.sfeproj'; save_project_pair(WorkbenchProject(targets=[page._target]),path)
    sheet=load_workbook(path.with_suffix('.xlsx')).active; headers=[c.value for c in sheet[4]]
    assert sheet.cell(5,headers.index('treatment')+1).value=='A'
    assert sheet.cell(5,headers.index('系列')+1).value is None
