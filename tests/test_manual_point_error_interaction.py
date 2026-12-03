"""User-visible manual point/error editing, independent numeric expectations."""
import copy
import math

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog

from app.workbench.models import AxisGroup, AxisTick, DataPoint, Panel, WorkbenchProject
from app.workbench.recalc import RecalcEngine
from app.workbench.history import start_history, verify_history, replay_history
from app.workbench.project_store import save_project, load_project
from app.gui.pages.points_page import PointsPage
from tests.test_v4_review_b07_manual import panel_with_series, make_page


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def row_of(page, point):
    return next(r for r in range(page.table.rowCount())
                if page.table.item(r, 0).data(Qt.UserRole)[1] == point.point_id)


def colors(page, point):
    row = row_of(page, point)
    return [page.table.item(row, c).background().color().name()
            for c in range(page.table.columnCount())]


def test_point_input_spelling_survives_clipboard_undo_and_reopen(qapp, tmp_path):
    from app.workbench.session_undo import SessionUndo
    from app.workbench.project_store import save_project_pair
    from pathlib import Path
    root = Path(__file__).parents[1]/'测试产物/人工验收/20261120_01_原文行序与单位/原始副本'
    project = load_project(next(root.glob('2026-88 *.sfeproj')))
    target = project.targets[0]
    panel = target.panels[1]
    page = make_page(panel)
    page.load_panel(target, panel)
    page._history_project_provider = lambda: project
    undo = SessionUndo(project, dict, lambda: None)
    point = panel.series[0].points[0]
    col = page._table_fields.index('y_value')
    for spelling in ('100', '100.0', '100.00', '1e2', '+100', '00100'):
        row = row_of(page, point)
        if spelling == '100':
            page.table.item(row, col).setText(spelling)
            pixel = (point.pixel_x, point.pixel_y)
        else:
            page._paste_point_cells([(row, col, spelling)])
        page.load_panel(target, panel)
        row = row_of(page, point)
        assert page.table.item(row, col).text() == spelling
        page.table.setCurrentCell(row, col)
        page.table.copy_selection()
        assert QApplication.clipboard().text() == spelling
        assert point.y_value == 100.0 and (point.pixel_x, point.pixel_y) == pixel
    undo.undo()
    page.load_panel(target, panel)
    assert page.table.item(row_of(page, point), col).text() == '+100'
    saved, _ = save_project_pair(project, tmp_path/'literal.sfeproj')
    p2 = load_project(saved)
    reloaded = p2.targets[0].panels[1]
    page.load_panel(p2.targets[0], reloaded)
    assert page.table.item(row_of(page, point), col).text() == '+100'
    from app.gui.pages.points_page import PointEditorDialog
    ser = reloaded.series[0]
    edited = next(q for q in ser.points if q.point_id == point.point_id)
    dialog = PointEditorDialog(edited, ser, page)
    assert dialog.y_value.text() == '+100'
    dialog.y_value.setText('  +100.000 ')
    dialog.apply_to(edited, ser, page._engine, reloaded)
    page.load_panel(p2.targets[0],reloaded)
    assert page.table.item(row_of(page,edited),col).text() == '  +100.000 '
    assert (edited.pixel_x,edited.pixel_y)==pixel
    dialog.close()
    page.close()


def test_real_88_blank_row_and_pasted_error_projection(qapp, tmp_path):
    from app.workbench.project_store import save_project_pair
    from app.workbench.recalc import axis_model_of
    from pathlib import Path
    from openpyxl import load_workbook
    root = Path(__file__).parents[1]/'测试产物/人工验收/20261120_01_原文行序与单位/原始副本'
    project = load_project(next(root.glob('2026-88 *.sfeproj')))
    target = project.targets[0]
    panel = target.panels[1]
    page = make_page(panel)
    page.load_panel(target, panel)
    page._history_project_provider = lambda: project
    s = panel.series[0]
    point = next(q for q in s.points if q.error is None)
    model = axis_model_of(panel.group('y'))
    row = row_of(page, point)
    c = page._table_fields.index('error')
    ycol = page._table_fields.index('y_value')
    xcol = page._table_fields.index('x_value')
    donor = next(q for q in s.points if q.error_pixel_lower is not None and q.error is not None)
    page._paste_point_cells([(row,xcol,str(donor.x_value)), (row,ycol,str(donor.y_value)),
                             (row,c,str(donor.error))])
    assert page._error_locations(s,point) == [pytest.approx(
        (point.pixel_x, model.value_to_pixel(point.y_value - point.error)))]
    page._paste_point_cells([(row,page._table_fields.index('series'),'another treatment'),
                             (row,c,str(donor.error))])
    assert page._error_locations(s,point) == [pytest.approx(
        (point.pixel_x, model.value_to_pixel(point.y_value - point.error)))]
    page._paste_point_cells([(row,ycol,'200'),(row,c,'30')])
    assert page._error_locations(s,point) == [pytest.approx((point.pixel_x, model.value_to_pixel(230)))]
    page._paste_point_cells([(row, i, '') for i,field in enumerate(page._table_fields)
                             if field in ('series','x_value','y_value','error') or field.startswith('custom:')])
    assert page.table.rowCount() == 8
    assert sum(len(ser.points) for ser in panel.series) == 7
    assert len(page._point_markers) == 7
    saved, xlsx = save_project_pair(project, tmp_path/'blank.sfeproj')
    q2 = load_project(saved)
    page.load_panel(q2.targets[0],q2.targets[0].panels[1])
    assert page.table.rowCount() == 8 and len(page._point_markers) == 7
    book=load_workbook(xlsx)
    assert all(point.point_id not in cell.comment.text for r in book.active for cell in r if cell.comment)
    book.close()
    page.close()


def test_invalid_numeric_point_draft_preserves_raw_and_recovers(qapp):
    panel = panel_with_series()
    page = make_page(panel)
    s = panel.series[0]
    p = s.points[0]
    row = row_of(page,p)
    c = page._table_fields.index('y_value')
    page.table.item(row,c).setText(' 10e+? ')
    page.load_panel(page._target,panel)
    assert page.table.item(row,c).text() == ' 10e+? '
    assert page.table.item(row,c).toolTip()
    assert len(page._point_markers)==1 and not s.points
    page.table.item(row,c).setText('100.00')
    page.load_panel(page._target,panel)
    assert page.table.item(row,c).text()=='100.00'
    assert len(s.points)==1 and s.points[0].point_id==p.point_id
    assert s.points[0].y_value==100 and len(page._point_markers)==2
    c = page._table_fields.index('error')
    page.table.item(row,c).setText('x?')
    assert page.table.item(row,c).text()=='x?' and page.table.item(row,c).toolTip()
    assert len(page._point_markers)==2 and s.points[0].error is None
    page.close()


def test_manual_endpoint_or_scalar_is_the_only_active_error(qapp, tmp_path):
    from app.workbench.session_undo import SessionUndo
    from tests.real_bar_feedback import real_chart

    with real_chart(79, tmp_path) as (original, _):
        panel = original.targets[0].panels[0]
        series = panel.series[0]
        point = next(p for p in series.points if p.extra.get("manual_error_endpoint"))
        page = make_page(panel)
        project = WorkbenchProject(targets=[page._target])
        page._history_project_provider = lambda: project
        undo = SessionUndo(project, dict, lambda: None)
        row = row_of(page, point)
        column = page._table_fields.index("error")
        page.table.setCurrentCell(row, column)
        page.btn_add_error.setChecked(True)
        page._on_image_click(point.pixel_x, point.pixel_y + 4)
        assert page._error_locations(series, point) == [(point.pixel_x, point.pixel_y + 4)]
        assert point.error > 0 and point.error_pixel_upper is None
        assert point.error_lower is point.error_upper is None
        for value in ("2.5", "0", ""):
            page.table.item(row, column).setText(value)
            assert point.error == (float(value) if value else None)
            assert point.error_lower is point.error_upper is None
            locations = page._error_locations(series, point)
            assert len(locations) == int(value != "")
            if locations:
                from app.workbench.recalc import axis_model_of
                model = axis_model_of(panel.group("y"))
                assert model.pixel_to_value(locations[0][1]) == pytest.approx(point.y_value - float(value))
            assert point.error_pixel_upper is point.error_pixel_lower is None
        undo.undo()
        assert point.error == 0 and point.extra["manual_error_value"] == 0
        assert page._error_locations(series, point) == [pytest.approx((point.pixel_x, point.pixel_y))]


def test_selects_better_supported_cap_on_either_side(tmp_path):
    from tests.real_bar_feedback import real_chart
    from app.markers import vector_errorbars

    with real_chart(83, tmp_path) as (project, engine):
        target = project.targets[0]
        drawings = engine.document._doc[target.page_no - 1].get_drawings()
        transform = target.transform
        center_x, center_y = transform.page_to_analysis(87.941, 128.06195)
        width = (94.588 - 81.294) * transform.scale
        # Original printed paths 39/40 are lower cap/stem, 47/48 upper cap/stem.
        upper_pdf_y = drawings[47]["rect"].y0
        lower_pdf_y = drawings[39]["rect"].y0
        assert upper_pdf_y < 128.06195 < lower_pdf_y
        assert hasattr(vector_errorbars, "native_endpoint_candidates")
        from app.workbench.vertical_error import adopt_candidates
        for omit, expected_y in (({39}, upper_pdf_y), ({47}, lower_pdf_y), (set(), None)):
            paths = [d for i, d in enumerate(drawings) if i not in omit]
            candidates = vector_errorbars.native_endpoint_candidates(
                paths, transform, center_x, center_y, width, target.panels[0].bbox_analysis)
            for order in (candidates, list(reversed(candidates))):
                point = DataPoint(pixel_x=center_x, pixel_y=center_y, confidence=0.01)
                adopt_candidates(point, order)
                RecalcEngine().recompute_point(point, None, group(-.1, 100))
                locations = PointsPage._error_locations(None, None, point)
                if expected_y is None:
                    assert point.error is None and not locations and point.extra["error_review_reason"]
                else:
                    y = transform.page_to_analysis(87.941, expected_y)[1]
                    assert len(locations) == 1 and locations[0][1] == pytest.approx(y)
                    assert point.error == pytest.approx(abs(center_y - y) * .1)


def test_legacy_manual_clear_wins_over_stale_scalar_at_load_and_save(tmp_path):
    import json
    from app.workbench.vertical_error import Endpoint, adopt_candidates
    from tests.real_bar_feedback import real_chart

    with real_chart(79, tmp_path) as (original, _):
        project = WorkbenchProject(targets=original.targets[:1])
        series = project.targets[0].panels[0].series[0]
        point = series.points[0]
        point.error_pixel_upper = point.error_pixel_lower = None
        point.error_upper = point.error_lower = None
        point.extra.pop("manual_error_endpoint", None)
        point.extra.pop("error_endpoint_evidence", None)
        point.extra["manual_error_value"] = None
        point.error = 1.25  # older scalar cache conflicts with an explicit human blank
        legacy = tmp_path / "legacy.sfeproj"
        # The real PDF was materialized by real_chart; use the self-contained copy for this save.
        project.document_path = str(tmp_path / "79.pdf")
        legacy.write_text(json.dumps(project.to_dict(), ensure_ascii=False), encoding="utf8")
        restored = load_project(legacy)
        current = restored.targets[0].panels[0].series[0].points[0]
        assert current.error is None and current.extra["manual_error_value"] is None
        adopt_candidates(current, [Endpoint(current.pixel_x, current.pixel_y-3, "bitmap", .95, "cap")])
        saved = save_project(restored, tmp_path / "next.sfeproj")
        snapshot = list(restored.operation_history["events"])
        reopened = load_project(saved)
        assert reopened.operation_history["events"] == snapshot
        p = reopened.targets[0].panels[0].series[0].points[0]
        assert p.error is p.error_pixel_upper is p.error_pixel_lower is None


def group(a, b=0, kind="linear"):
    values = [10 ** (a * p + b) if kind == "log10" else a * p + b for p in (0, 100)]
    return AxisGroup(role="y", model_type=kind, model_params={"a": a, "b": b},
                     ticks=[AxisTick(pixel=p, value=v) for p,v in zip((0,100),values)])


@pytest.mark.parametrize("a,b,kind,endpoint,want_error", [
    (-.1, 20, "linear", 80, 2),
    (.1, 0, "linear", 150, 5),
    (.01, 0, "log10", 150, 21.622776601683793),
])
def test_error_is_absolute_endpoint_distance_on_any_axis(a,b,kind,endpoint,want_error):
    p = DataPoint(pixel_x=0, pixel_y=100, extra={"manual_error_endpoint": {"x": 0, "y": endpoint}})
    RecalcEngine().recompute_point(p, None, group(a,b,kind))
    assert p.error == pytest.approx(want_error)
    assert p.error_upper is p.error_lower is None


@pytest.mark.parametrize("endpoint", [80, 120])
def test_single_observed_error_endpoint_is_not_halved(endpoint):
    p=DataPoint(pixel_y=100, error_pixel_upper=endpoint)
    RecalcEngine().recompute_point(p,None,group(.1))
    assert p.error == pytest.approx(2)


@pytest.mark.parametrize("focus", [True, False])
def test_only_edited_cell_white_and_save_reopen_keeps_it(qapp,tmp_path,focus):
    panel=panel_with_series();page=make_page(panel)
    page._focus_mode=focus;page._reload_table()
    p=panel.series[0].points[0]
    page.table.item(row_of(page,p),2).setText("210")
    c=colors(page,p)
    assert c[2]=="#ffffff"
    assert all(x!="#ffffff" for i,x in enumerate(c) if i!=2)
    assert page.table.item(row_of(page,p),2).foreground().color().lightness()<100
    project=WorkbenchProject(targets=[page._target])
    restored=load_project(save_project(project,tmp_path/"manual.sfeproj"))
    new_panel=restored.targets[0].panels[0]; reopened=make_page(new_panel)
    reopened._focus_mode=focus;reopened._reload_table()
    assert colors(reopened,new_panel.series[0].points[0])==c


def test_new_point_appends_white_row_with_empty_error(qapp):
    panel=panel_with_series();panel.series=panel.series[:1]
    panel.series[0].points.append(DataPoint(pixel_x=400,pixel_y=400,x_value=400,y_value=400))
    page=make_page(panel)
    page.input_y_axis.setCurrentIndex(page.input_y_axis.findData(panel.series[0].axis_group_id))
    page.btn_add.setChecked(True);page._on_image_click(250,250)
    assert page.table.rowCount()==3
    assert [float(page.table.item(r,1).text()) for r in range(3)]==[200,400,250]
    added=next(p for p in panel.series[0].points if p.source=="manual")
    assert colors(page,added)==["#ffffff"]*4
    assert added.error is None
    assert page.table.item(row_of(page,added),3).text()==""


def test_real_button_prompts_series_and_click_adds_using_selected_axis(qapp,monkeypatch):
    panel=panel_with_series();page=make_page(panel)
    page.resize(1400,800);page.show();qapp.processEvents();page.image_view.reset_zoom()
    monkeypatch.setattr(QInputDialog,"getItem",lambda parent,title,label,items,*a,**k:(items[-1],True))
    QTest.mouseClick(page.btn_add,Qt.LeftButton);qapp.processEvents()
    pos=page.image_view.mapFromScene(QPointF(350,350))
    QTest.mouseClick(page.image_view.viewport(),Qt.LeftButton,pos=pos);qapp.processEvents()
    assert [len(s.points) for s in panel.series]==[1,2]
    added=panel.series[1].points[-1]
    assert added.y_value==pytest.approx(3500,abs=15)
    assert colors(page,added)==["#ffffff"]*4
    page.close()


def test_add_mode_receives_click_even_on_existing_overlay(qapp):
    panel=panel_with_series();panel.series=panel.series[:1];page=make_page(panel)
    page.resize(1400,800);page.show();qapp.processEvents();page.image_view.reset_zoom()
    page.btn_add.setChecked(True)
    pos=page.image_view.mapFromScene(QPointF(200,200))
    QTest.mouseClick(page.image_view.viewport(),Qt.LeftButton,pos=pos);qapp.processEvents()
    assert len(panel.series[0].points)==2
    page.close()


def test_error_pick_changes_selected_cell_not_row_count_or_xy(qapp,tmp_path):
    panel=panel_with_series();page=make_page(panel);p=panel.series[0].points[0]
    before=copy.deepcopy(panel.to_dict());project=WorkbenchProject(targets=[page._target])
    import fitz
    pdf = fitz.open(); pdf.new_page()
    project.source_document_bytes = pdf.tobytes(); pdf.close()
    project.source_document_name = "manual-interaction.pdf"
    page._history_project_provider=lambda:project;start_history(project,"new_document")
    page.table.setCurrentCell(row_of(page,p),3)
    page.btn_add_error.setChecked(True);page._on_image_click(201,180)
    assert page.table.rowCount()==2
    assert (p.pixel_x,p.pixel_y,p.x_value,p.y_value)==(200,200,200,200)
    assert p.error==pytest.approx(20)
    assert panel.series[1].to_dict()==before['series'][1]
    assert colors(page,p)==["#303030"]*3+["#ffffff"]
    assert project.operation_history['events'][-1]['action']=="point.error.pick"
    assert verify_history(project)['valid']
    restored=load_project(save_project(project,tmp_path/"error.sfeproj"))
    assert verify_history(restored)['valid']
    rp=restored.targets[0].panels[0].series[0].points[0]
    assert rp.error==pytest.approx(20)
    assert rp.extra['manual_error_endpoint']=={'x':201.0,'y':180.0}
    assert replay_history(restored.operation_history,0)['targets'][0]['panels'][0]['series'][0]['points'][0]['error']==2


def guide_centers(page):
    return [(r.mapToScene(r.rect().center()).x(),r.mapToScene(r.rect().center()).y()) for r in page._highlight_rings]


def assert_crosshair(page,x,y):
    lines=[item.line() for item in page._guide_lines]
    assert any(l.x1()==pytest.approx(x) and l.x2()==pytest.approx(x) for l in lines)
    assert any(l.y1()==pytest.approx(y) and l.y2()==pytest.approx(y) for l in lines)


def test_error_and_data_selection_both_have_circle_and_two_lines(qapp):
    panel=panel_with_series();page=make_page(panel);p=panel.series[0].points[0]
    page.table.setCurrentCell(0,3);page.btn_add_error.setChecked(True);page._on_image_click(201,180)
    assert (200,180) in guide_centers(page);assert_crosshair(page,200,180)
    page.table.setCurrentCell(0,2)
    assert (200,200) in guide_centers(page);assert_crosshair(page,200,200)
    assert (200,180) not in guide_centers(page)
    page.table.setCurrentCell(0,3)
    assert (200,180) in guide_centers(page);assert_crosshair(page,200,180)


def test_ambiguous_automatic_error_selection_shows_no_endpoint(qapp):
    panel=panel_with_series();page=make_page(panel)
    page.table.setCurrentCell(0,3)
    assert guide_centers(page) == []
    assert page._guide_lines == []
    page.table.setCurrentCell(0,1)
    assert guide_centers(page)==[(200,200)]
    assert_crosshair(page,200,200)


def test_missing_error_selection_does_not_fake_data_point_as_error(qapp):
    panel=panel_with_series();page=make_page(panel)
    page.table.setCurrentCell(1,3)
    assert guide_centers(page)==[]
    assert page._guide_lines==[]


def test_error_uses_series_right_axis_and_recomputes_after_data_edit(qapp):
    panel=panel_with_series();page=make_page(panel);p=panel.series[1].points[0]
    page.table.setCurrentCell(1,3);page.btn_add_error.setChecked(True);page._on_image_click(300,350)
    assert p.error==pytest.approx(500)
    page.table.item(1,2).setText("3100")
    assert p.error==pytest.approx(400)
    assert colors(page,p)==["#303030","#303030","#ffffff","#ffffff"]


def test_error_mode_defaults_to_first_row_without_an_error_cell(qapp):
    panel=panel_with_series();page=make_page(panel)
    page.table.setCurrentCell(0,2);page.btn_add_error.setChecked(True)
    page._on_image_click(200,180)
    assert panel.series[0].points[0].error==pytest.approx(20)
    assert page.btn_add_error.isChecked()


def test_changing_error_cell_retargets_armed_error_pick(qapp):
    panel=panel_with_series();page=make_page(panel)
    page.table.setCurrentCell(0,3);page.btn_add_error.setChecked(True)
    page.table.setCurrentCell(1,3);page._on_image_click(300,350)
    assert panel.series[1].points[0].error==pytest.approx(500)
    assert panel.series[0].points[0].error==2
    assert page.btn_add_error.isChecked()


def test_drag_colors_only_coordinates_and_keeps_data_crosshair(qapp):
    panel=panel_with_series();page=make_page(panel);p=panel.series[0].points[0]
    page.table.setCurrentCell(0,3)
    page._point_moved(panel.series[0],p,250,250)
    assert colors(page,p)==["#303030","#ffffff","#ffffff","#303030"]
    assert (250,250) in guide_centers(page);assert_crosshair(page,250,250)


def test_x_edit_keeps_row_position_without_losing_edited_point(qapp):
    panel=panel_with_series();page=make_page(panel);p=panel.series[0].points[0]
    page.table.item(0,1).setText("400")
    # 【2026-11-02 契约更新】X 编辑后就地刷新该行、不再按新像素重排
    # （用户实测：修改后该行跳到表格最下方）；选中仍跟随被编辑点
    assert [float(page.table.item(r,1).text()) for r in range(2)]==[400,300]
    assert page.table.currentItem().data(Qt.UserRole)[1]==p.point_id


def test_outside_image_cannot_create_point(qapp):
    panel=panel_with_series();panel.series=panel.series[:1];page=make_page(panel)
    page.btn_add.setChecked(True);page._on_image_click(-100,100)
    assert len(panel.series[0].points)==1


def test_invalid_zero_slope_axis_cannot_write_error(qapp):
    panel=panel_with_series();page=make_page(panel);p=panel.series[1].points[0]
    group=panel.group('y','right');group.ticks[1].pixel=group.ticks[0].pixel
    group.model_params={'a':0,'b':1000}
    before=p.to_dict()
    page.table.setCurrentCell(1,3);page.btn_add_error.setChecked(True)
    page._on_image_click(300,350)
    assert p.to_dict()==before
    assert '定标' in page.edit_hint.text() and '已更新' not in page.edit_hint.text()


def test_log_overflow_rejected_without_mutation(qapp):
    panel=panel_with_series();page=make_page(panel);p=panel.series[1].points[0]
    group=panel.group('y','right');group.model_type='log10'
    group.model_params={'a':1,'b':-100}
    group.ticks=[AxisTick(pixel=100,value=1),AxisTick(pixel=101,value=10)]
    p.y_value=1e200;before=p.to_dict()
    page.table.setCurrentCell(1,3);page.btn_add_error.setChecked(True)
    page._on_image_click(300,450)
    assert p.to_dict()==before
    assert '定标' in page.edit_hint.text() and '已更新' not in page.edit_hint.text()


def test_gray_automatic_cells_have_readable_explicit_foreground(qapp):
    page=make_page(panel_with_series());item=page.table.item(0,2)
    assert item.background().color().name()=='#303030'
    assert item.foreground().color().lightness()>200


def test_explicit_error_cell_retargets_continuous_error_tool(qapp):
    page=make_page(panel_with_series());page._focus_mode=False;page._reload_table()
    page.table.setCurrentCell(0,3)
    page.btn_add_error.setChecked(True)
    assert page._highlight_rings
    page.table.setCurrentCell(1,3)
    assert page.btn_add_error.isChecked()
    page._on_image_click(300,350)
    assert page._panel.series[1].points[0].error==pytest.approx(500)
    assert page._panel.series[0].points[0].error==2
