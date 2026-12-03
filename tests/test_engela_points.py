from pathlib import Path
from copy import deepcopy

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from app.gui.pages.points_page import PointsPage
from app.workbench.project_store import load_project, save_project_pair, materialize_project_source
from app.workbench.engine import WorkbenchEngine


SOURCE = Path(__file__).resolve().parents[1] / '测试产物/开发回归/20261031_T14/原始工程/2026-1 Engela_STE_2021.sfeproj'
# Stored Fig. 6b calibration and original, observed vertical caps (204 and 251).
A, B = -0.0003065179095713447, 0.1530669406928949


@pytest.fixture
def evidence(tmp_path):
    if not SOURCE.exists():
        pytest.skip("需用归档 Engela 实测工程")
    app = QApplication.instance() or QApplication([])
    project = load_project(SOURCE)
    target = project.targets[0]
    panel = target.panels[1]
    engine = WorkbenchEngine()
    engine.load_document(materialize_project_source(project, tmp_path))
    page = PointsPage(engine)
    page.load_panel(target, panel)
    series = panel.series[0]
    point = series.points[1]
    assert point.point_id == 'pt-2c4d7433'
    y_col = page._table_fields.index('y_value')
    row = next(i for i in range(page.table.rowCount()) if page.table.item(i, 0).data(Qt.UserRole)[1] == point.point_id)
    yield project, page, point, row, y_col
    page.close()
    engine.document.close()


def test_keyboard_updates_marker_and_handles_input_outside_the_plot(evidence):
    project, page, point, row, y_col = evidence
    item = page.table.item(row, y_col)
    item.setText('0.06')
    assert point.pixel_y == pytest.approx((0.06-B)/A)
    assert any(m.pos().x() == point.pixel_x and m.pos().y() == pytest.approx(point.pixel_y) for m in page._point_markers)
    assert point.error is None and point.extra["error_review_reason"]
    item.setText(str(A*80+B))
    assert point.pixel_y == pytest.approx(80)
    assert page._panel.plot_bbox_analysis[1] > point.pixel_y
    assert "Y" in point.extra["manual_value_outside_plot"]
    assert not any(m.pos().x() == point.pixel_x and m.pos().y() == pytest.approx(80)
                   for m in page._point_markers)
    page.table.setCurrentCell(row,y_col)
    item.setText('13')
    assert point.pixel_y == pytest.approx((13-B)/A)
    assert point.y_value == 13 and point.error is None
    assert not page._guide_rings.get(point.point_id)
    assert point.error_pixel_upper is point.error_pixel_lower is None
    assert (point._historical_error["upper"], point._historical_error["lower"]) == (204, 251)


def test_repick_saved_bad_y_recomputes_precision_and_roundtrips(evidence, tmp_path):
    project, page, point, row, y_col = evidence
    stable = [(p,deepcopy(p.to_dict())) for panel in project.targets[0].panels for s in panel.series for p in s.points if p is not point]
    x = (point.pixel_x,point.x_value)
    assert point.error is None
    assert point._historical_error["value"] == pytest.approx(12.916665883734586)
    page.table.setCurrentCell(row,y_col)
    page.btn_add.setChecked(True)
    page._on_image_click(1449.5,227.63211382113823)
    assert point.error is point.error_upper is point.error_lower is None
    # Select the observed lower cap explicitly after correcting the point.
    page.btn_add.setChecked(False)
    page.table.setCurrentCell(row, page._table_fields.index("error"))
    page.btn_add_error.setChecked(True)
    page._on_image_click(point.pixel_x, 251)
    assert point.error == pytest.approx(abs(A*251+B-point.y_value))
    assert point.error_pixel_lower == 251 and point.error_pixel_upper is None
    assert (point.pixel_x,point.x_value) == x and point.pixel_y == pytest.approx(227.63211382113823)
    assert 'manual_value_outside_plot' not in point.extra
    assert all(p.to_dict() == original for p,original in stable)
    path,xlsx=save_project_pair(project,tmp_path/'engela-edit.sfeproj')
    assert load_project(path).targets[0].panels[1].series[0].points[1].to_dict() == point.to_dict()
    from openpyxl import load_workbook
    wb=load_workbook(xlsx,data_only=True,read_only=True)
    try:
        assert any(any(isinstance(v,float) and abs(v-point.y_value)<1e-10 for v in cells) and any(isinstance(v,float) and abs(v-point.error)<1e-10 for v in cells) for cells in wb.active.values)
    finally:
        wb.close()


def test_confirm_does_not_add_inferred_group(evidence):
    from app.workbench.history import replay_history
    from app.workbench.models import WorkbenchProject
    project, page, *_ = evidence
    target = WorkbenchProject.from_dict(replay_history(project.operation_history, through=12)).targets[0]
    target.figure_schema.experiment_factors.append({'name':'grape','levels':['red','green']})
    target.panels[1].point_table.setdefault('headers', {})['y_value'] = '人工列名'
    target.panels[1].point_table['custom_columns'] = [{'id':'custom:note','name':'记录'}]
    def columns():
        return [(page._table_fields[c], page.table.horizontalHeaderItem(c).text())
                for c in range(page.table.columnCount())]
    before = {}
    for panel in target.panels:
        page.load_panel(target, panel)
        before[panel.panel_id] = columns()
    page.btn_confirm.click()
    assert columns() == before[target.panels[1].panel_id]
    for panel in target.panels:
        page.load_panel(target, panel)
        assert columns() == before[panel.panel_id]
        headers = [page.table.horizontalHeaderItem(i).text() for i in range(page.table.columnCount())]
        print(panel.label, headers)
        assert 'factor:group' not in page._table_fields
        assert {page.table.item(row, page._table_fields.index('series')).text() for row in range(page.table.rowCount())} == {'ambient air','elevated o3'}
    panel = target.panels[0]
    page.btn_mode_toggle.click()  # Explicit user action opens the separate detail view.
    panel.point_table.setdefault('headers', {})['factor:group'] = '研究分组'
    panel.point_table['custom_columns'] = [{'id':'custom:independent','name':'group','anchor':'series','side':'right'}]
    target.figure_schema.experiment_factors.append({'name':'ozone treatment','levels':['ambient air','elevated o3'],'value_source':'semantic_capture','panel_id_map':{panel.panel_id:'ambient air'}})
    page.load_panel(target, panel)
    headers = [page.table.horizontalHeaderItem(i).text() for i in range(page.table.columnCount())]
    assert {'group','研究分组','ozone treatment'} <= set(headers)
    page.load_panel(target, target.panels[1])
    assert 'factor:group' not in page._table_fields
    page.btn_mode_toggle.click()
    page.load_panel(target,panel)
    assert 'custom:independent' in page._table_fields
    
