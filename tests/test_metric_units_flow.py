"""Local axis semantics and dimensional export; never mutate source measurements."""
from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from openpyxl import Workbook

from app.workbench.models import AxisGroup, DataPoint, ExtractionTarget, Panel, Series, WorkbenchProject
from app.workbench.figure_schema import FigureSchema
from app.io.exporter import build_user_sheet, collect_user_columns


def chart(name, unit, value, error=2, side="left"):
    group = AxisGroup(role="y", side=side, label=name, unit=unit)
    series = Series(name="control", axis_group_id=group.group_id,
                    points=[DataPoint(x_value=1, y_value=value, error=error,
                                      extra={"error_type": "SE"})])
    panel = Panel(label="a", axis_groups=[group], series=[series])
    return ExtractionTarget(panels=[panel], figure_schema=FigureSchema(
        metrics=[{"name": name, "unit": unit, "axis": f"Y({side})"}]))


def sheet(project):
    return build_user_sheet(Workbook(), project)


def test_auto_metric_names_drive_bound_error_headers_in_both_views(qapp):
    from app.gui.pages.points_page import PointsPage
    from app.workbench.engine import WorkbenchEngine
    a, b = chart('gs','mmol m-2 s-1',3), chart('Pn','mg m-2',12,side='right')
    panel = a.panels[0]
    panel.axis_groups.extend(b.panels[0].axis_groups)
    panel.series.extend(b.panels[0].series)
    page = PointsPage(WorkbenchEngine())
    page._target, page._panel = a, panel
    for focus in (True, False):
        page._focus_mode = focus
        page._reload_table()
        assert page.table.horizontalHeaderItem(page._table_fields.index('error')).text() == 'gs-error / Pn-error'
    panel.point_table['headers'] = {'y_value':'V（单位）', 'error':'old-error'}
    page._reload_table()
    assert page.table.horizontalHeaderItem(page._table_fields.index('error')).text() == 'V-error'
    page.close()


def test_manual_flux_heading_binds_only_the_selected_y_axis(qapp, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QInputDialog
    from app.gui.pages.points_page import PointsPage
    from app.workbench.engine import WorkbenchEngine
    from app.workbench.metric_units import series_metric
    from app.io.exporter import export_paper_workbook
    from openpyxl import load_workbook

    target = chart('rate','mol.m-2.s-1',2)
    panel = target.panels[0]
    rhs = chart('mass','mg',7,side='right').panels[0]
    panel.axis_groups.extend(rhs.axis_groups)
    panel.series.extend(rhs.series)
    panel.point_table={'headers':{'y_value':'old(mmol.m-2.s-1)'}}
    page = PointsPage(WorkbenchEngine())
    page._target, page._panel = target, panel
    page._reload_table()
    c = page._table_fields.index('y_value')
    assert 'mass' in page.table.horizontalHeaderItem(c).text()
    before = deepcopy(panel.to_dict())
    monkeypatch.setattr(QInputDialog, 'getText', lambda *args, **kwargs: ('gs（mmolm.-2 s-1）', True))
    monkeypatch.setattr(QInputDialog, 'getItem', lambda *args, **kwargs: ('', False))
    page._rename_table_header(c)
    assert before == panel.to_dict()
    monkeypatch.setattr(QInputDialog, 'getItem', lambda *args, **kwargs: (args[3][0], True))
    page._rename_table_header(c)
    heading = page.table.horizontalHeaderItem(c).text()
    assert 'Gs(mmol.m-2.s-1)' in heading and 'mass' in heading
    left, right = [series_metric(target,panel,s) for s in panel.series]
    assert left == {'name':'gs','unit':'mmol.m-2.s-1'} and right == {'name':'mass','unit':'mg'}
    sheet = load_workbook(export_paper_workbook(WorkbenchProject(targets=[target]),tmp_path/'axes.xlsx')).active
    headers = [str(cell.value) for cell in sheet[4]]
    l = headers.index('Gs(umol.m-2.s-1)')+1
    r = next(i for i,h in enumerate(headers,1) if 'mass' in h and 'mg' in h and 'error' not in h and '-se' not in h)
    assert [v for row in sheet.iter_rows(min_row=5) if (v:=row[l-1].value) is not None] == [2000.]
    assert [v for row in sheet.iter_rows(min_row=5) if (v:=row[r-1].value) is not None] == [7.]
    assert '左 Y' in page.table.horizontalHeaderItem(c).toolTip() and '右 Y' in page.table.horizontalHeaderItem(c).toolTip()
    rebuilt = ExtractionTarget.from_dict(target.to_dict())
    restored = rebuilt.panels[0]
    assert series_metric(rebuilt,restored,restored.series[0]) == left
    assert series_metric(rebuilt,restored,restored.series[1]) == right
    # An unused second axis need not prompt when the binding is unique.
    panel.series[1].points.clear()
    monkeypatch.setattr(QInputDialog,'getItem',lambda *a,**k: pytest.fail('unexpected axis prompt'))
    monkeypatch.setattr(QInputDialog,'getText',lambda *a,**k: ('Ps(umol.m-2.s-1)',True))
    page._rename_table_header(c)
    assert series_metric(target,panel,panel.series[0])['name'] == 'Ps'
    assert series_metric(target,panel,panel.series[1]) == right
    # A legacy single-axis alias must not leak to the other axis after removal.
    old_id = panel.axis_groups.pop(0).group_id
    panel.point_table = {'headers':{'y_value':'old(mmol.m-2.s-1)'},'header_unit_axis':old_id}
    assert series_metric(target,panel,panel.series[1]) == right
    page.close()


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_reviewed_source_and_export_units_remain_bound_to_measured_panel(tmp_path):
    from app.workbench.project_store import load_project, save_project_pair
    from openpyxl import load_workbook
    archive = Path(__file__).resolve().parents[1]/'测试产物/人工验收/20261119_01_人工编辑联动与单误差/原始副本'
    project = load_project(next(archive.glob('2026-79 *.sfeproj')))
    panels = project.targets[0].panels
    positions = [[(q.point_id, q.pixel_x, q.pixel_y) for s in p.series for q in s.points] for p in panels]
    path, workbook = save_project_pair(project, tmp_path/'reviewed.sfeproj')
    with open(workbook, 'rb') as stream:
        book = load_workbook(stream)
        sheet = book.active
        header = [str(c.value) for c in sheet[4]]
        assert 'Pn(umol.m-2.s-1)' in header and 'gs(umol.m-2.s-1)' in header
        assert sheet['A1'].value == 'Pn & gs from Fig1'
        index = header.index('Pn(umol.m-2.s-1)') + 1
        assert sheet.cell(5, index).value == pytest.approx(panels[0].series[0].points[0].y_value)
        assert 'SD' in sheet.cell(4, index+1).comment.text
        book.close()
    saved = load_project(path)
    assert [[(q.point_id,q.pixel_x,q.pixel_y) for s in p.series for q in s.points]
            for p in saved.targets[0].panels] == positions


def test_shipped_llm_and_vlm_defaults_enabled():
    cfg = yaml.safe_load((Path(__file__).parents[1]/"config/default.yaml").read_text(encoding="utf-8"))
    assert cfg["llm"]["enabled"] is True
    assert cfg["v4"]["enhance"] is True
    assert cfg["v4"]["bpath"] is True


def test_initial_status_reflects_effective_config_without_network(qapp):
    from app.gui.workbench_window import WorkbenchFlowBar
    from app.workbench.llm_audit import LLMAudit
    flow = WorkbenchFlowBar()
    flow.set_mode(True, LLMAudit())
    assert flow.mode_label.text() == "智能辅助：开"
    assert "LLM" in flow.mode_label.toolTip() and "VLM" in flow.mode_label.toolTip()
    flow.close()


@pytest.mark.parametrize("focus", [True, False])
def test_point_table_uses_current_axis_not_first_metric(qapp, focus):
    from app.gui.pages.points_page import PointsPage
    from app.workbench.recalc import RecalcEngine
    a, b = chart("gs", "mmol m-2 s-1", 300), chart("Ps", "µmol CO2 m-2s-1", 12)
    a.panels.extend(b.panels)
    a.figure_schema.metrics.extend(b.figure_schema.metrics)
    class Engine:
        recalc = RecalcEngine()
    page = PointsPage(Engine())
    page._target, page._panel, page._focus_mode = a, b.panels[0], focus
    page._reload_table()
    headers = [page.table.horizontalHeaderItem(i).text() for i in range(page.table.columnCount())]
    assert "Ps(umol.m-2.s-1)" in headers
    assert not any(h.startswith("gs") for h in headers)
    qapp.processEvents()
    for column, text in enumerate(headers):
        if text.startswith("Ps"):
            assert page.table.columnWidth(column) >= page.table.horizontalHeader().fontMetrics().horizontalAdvance(text)
    assert page.table.columnWidth(0) >= page.table.fontMetrics().horizontalAdvance("control")
    assert b.panels[0].series[0].points[0].y_value == 12
    page.close()


def test_mixed_units_convert_values_and_errors_without_changing_project():
    project = WorkbenchProject(targets=[chart("gs", "mmol m-2 s-1", 300, 20),
                                         chart("gs", "mol m-2 s-1", .4, .03)])
    before = deepcopy(project.to_dict())
    ws = sheet(project)
    headers = [c.value for c in ws[4]]
    assert headers[-2:] == ["gs (umol.m-2.s-1)", "gs-se (umol.m-2.s-1)"]
    assert [ws.cell(5,c).value for c in (4,5)] == pytest.approx([300000,20000])
    assert [ws.cell(6,c).value for c in (4,5)] == pytest.approx([400000,30000])
    assert project.to_dict() == before


def test_local_unit_wins_over_global_schema():
    t = chart("gs", "mmol m-2 s-1", 250, 10)
    t.figure_schema.metrics[0]["unit"] = "mol m-2 s-1"
    ws = sheet(WorkbenchProject(targets=[t]))
    assert ws.cell(5,4).value == pytest.approx(250000)
    assert ws.cell(5,5).value == pytest.approx(10000)


def test_two_y_axes_have_separate_units_and_columns():
    a, b = chart("gs", "mmol m-2 s-1", 400), chart("Ps", "mmol m-2 s-1", .012, .001, "right")
    a.panels[0].axis_groups.extend(b.panels[0].axis_groups)
    a.panels[0].series.extend(b.panels[0].series)
    a.figure_schema.metrics.extend(b.figure_schema.metrics)
    ws = sheet(WorkbenchProject(targets=[a]))
    assert ws.cell(5,4).value == pytest.approx(400000)
    assert ws.cell(6,6).value == pytest.approx(12)
    assert ws.cell(6,7).value == pytest.approx(1)


def test_unit_missing_does_not_borrow_another_figures_unit():
    p = WorkbenchProject(targets=[chart("gs", "mol m-2 s-1", .2), chart("gs", "", 200)])
    ws = sheet(p)
    headers = [c.value for c in ws[4]]
    assert any("单位待确认" in str(h) for h in headers)
    assert ws.cell(6,4).value in (None, "")
    assert ws.cell(6,6).value == 200


def test_incompatible_units_never_share_column():
    p = WorkbenchProject(targets=[chart("rate", "mg g-1", 4), chart("rate", "mg m-2", 7)])
    ws = sheet(p)
    assert ws.cell(5,4).value == 4 and ws.cell(6,6).value == 7
    assert ws.cell(6,4).value in (None, "")


def test_table_and_chart_use_same_metric_unit_plan():
    tab = ExtractionTarget(kind="table", table_header_rows=1, table_cells=[
        {"row":0,"col":0,"text":"gs (mmol m-2 s-1)"},
        {"row":0,"col":1,"text":"gs-SE (mmol m-2 s-1)"},
        {"row":1,"col":0,"text":"350"},{"row":1,"col":1,"text":"12"}])
    ws = sheet(WorkbenchProject(targets=[chart("gs", "mol m-2 s-1", .2),tab]))
    assert "umol.m-2.s-1" in ws.cell(1,1).value
    assert ws.cell(2,1).value == pytest.approx(350000)
    assert ws.cell(2,2).value == pytest.approx(12000)


def test_real_project_backfills_embedded_axis_units_without_numeric_change():
    from app.workbench.project_store import load_project
    import json, zipfile
    path = Path(__file__).parents[1]/"数据汇总20250606/2025-7 Chaudhary et al.2013/2025-7 Chaudhary et al.2013.sfeproj"
    if not path.exists():
        pytest.skip("user-provided evidence available only on this workstation")
    with zipfile.ZipFile(path) as z:
        old=json.loads(z.read("manifest.json"))
    p=load_project(path)
    for i,panel in enumerate(p.targets[0].panels):
        group=panel.group("y")
        assert "mol" in group.unit
        assert [s.to_dict() for s in panel.series] == old["targets"][0]["panels"][i]["series"]


@pytest.mark.parametrize("source,destination,value,expected", [
    ("µmol m⁻² s⁻¹", "mol.m-2.s-1", 1e6, 1),
    ("nmol cm-2 min-1", "umol.m-2.s-1", 6, 1),
    ("mmol/m2/s", "mol.m-2.s-1", 200, .2),
    ("mg g-1", "g kg-1", 12, 12),
    ("kg ha-1", "g m-2", 1000, 100),
    ("°C", "K", 25, 298.15),
    ("°F", "°C", 68, 20),
    ("%", "1", 50, .5),
])
def test_dimensional_conversion(source,destination,value,expected):
    from app.workbench.metric_units import convert_value
    assert convert_value(value,source,destination) == pytest.approx(expected,rel=1e-12)


@pytest.mark.parametrize("unit", ["mystery mol", "mol maybe", "mol /", "mol bananas", "mol CO2 H2O m-2 s-1"])
def test_unit_parser_rejects_partial_matches(unit):
    from app.workbench.metric_units import parse_unit
    assert parse_unit(unit) is None


def test_temperature_error_scales_without_offset():
    p=WorkbenchProject(targets=[chart("temperature","°C",20,2),chart("temperature","°F",68,3.6)])
    ws=sheet(p)
    assert ws.cell(6,4).value == pytest.approx(20)
    assert ws.cell(6,5).value == pytest.approx(2)


def test_gas_identity_prevents_invalid_conductance_conversion():
    from app.workbench.metric_units import convert_value
    with pytest.raises(ValueError):
        convert_value(1,"mol CO2 m-2 s-1","mol H2O m-2 s-1")


def test_asymmetric_and_horizontal_errors_do_not_overwrite_next_metric():
    a,b=chart("gs","mmol m-2 s-1",300,20),chart("Ps","umol m-2 s-1",12,1)
    point=a.panels[0].series[0].points[0]
    point.error_lower,point.error_upper=10,25
    point.extra["error_x_left"],point.extra["error_x_right"]=2,3
    ws=sheet(WorkbenchProject(targets=[a,b]))
    assert [ws.cell(5,c).value for c in (4,5)] == pytest.approx([300000,20000])
    assert ws.cell(5,6).value in (None,"")
    assert ws.cell(5,8).value == "2~3"
    assert ws.cell(6,6).value == 12


def test_ai_status_distinguishes_disabled_missing_and_ready(qapp):
    from app.core.config_manager import ConfigManager
    from app.gui.workbench_window import WorkbenchFlowBar
    from app.workbench.llm_audit import LLMAudit
    cfg=ConfigManager()
    cfg.set("llm",{"enabled":True})
    flow=WorkbenchFlowBar()
    flow.set_mode(True,LLMAudit(),cfg)
    assert "待配置" in flow.mode_label.text()
    cfg.set("llm",{"enabled":True,"base_url":"https://example.invalid","api_key":"test","model":"test"})
    flow.set_mode(True,LLMAudit(),cfg)
    assert flow.mode_label.text() == "智能辅助：开"
    assert "配置已就绪" in flow.mode_label.toolTip()
    assert "不代表已成功调用" in flow.mode_label.toolTip()
    flow.set_mode(False,LLMAudit(),cfg)
    assert flow.mode_label.text() == "智能辅助：关"
    flow.close()


def test_schema_completes_unique_unit_but_preserves_existing_metadata():
    from app.workbench.figure_schema import apply_llm_schema
    schema=FigureSchema(metrics=[{"name":"gs","unit":"","axis":"Y(left)"},
                                 {"name":"Ps","unit":"umol.m-2.s-1"}])
    apply_llm_schema(schema,{"metrics":[{"name":"gs","unit":"mol.m-2.s-1"},
                                        {"name":"Ps","unit":"mol.m-2.s-1"}]})
    assert schema.metrics[0]["unit"] == "mol.m-2.s-1"
    assert schema.metrics[1]["unit"] == "umol.m-2.s-1"


def test_ambiguous_schema_units_do_not_leak_between_panels():
    from app.workbench.metric_units import series_metric
    t=chart("gs","",200)
    t.figure_schema.metrics=[{"name":"gs","unit":"mol m-2 s-1"},
                             {"name":"gs","unit":"mmol m-2 s-1"}]
    assert series_metric(t,t.panels[0],t.panels[0].series[0])["unit"] == ""


def test_old_header_override_cannot_hide_or_mislabel_converted_unit():
    p=WorkbenchProject(targets=[chart("gs","mmol m-2 s-1",200,10)])
    ws=build_user_sheet(Workbook(),p,{"header":["n", "treatment", "x", "My gs (mmol m-2 s-1)","SE"]})
    assert ws.cell(4,4).value == "My gs (umol.m-2.s-1)"
    assert ws.cell(4,5).value == "SE (umol.m-2.s-1)"
    assert ws.cell(5,4).value == pytest.approx(200000)


def test_real_window_initializes_mode_from_effective_configuration(qapp):
    from app.core.context import AppContext
    from app.gui.workbench_window import WorkbenchWindow
    ctx=AppContext.build(log_to_console=False)
    ctx.config.set("llm", {"enabled":True,"base_url":"https://example.invalid","api_key":"test","model":"test"})
    win=WorkbenchWindow(ctx)
    assert win.flow.mode_label.text() == "智能辅助：开"
    assert "纯算法" not in win.flow.mode_label.text()
    win.close()


@pytest.mark.parametrize("dpi",[96,300,450])
def test_pdf_unit_recovery_is_target_and_row_local_at_any_dpi(dpi):
    import pymupdf as fitz
    from app.workbench.models import CropTransform
    from app.workbench.metric_units import enrich_target_units
    pdf=fitz.open();pg=pdf.new_page(width=300,height=400)
    pg.insert_text((20,150),"gs (mmol m-2 s-1)",fontsize=10,rotate=90)
    pg.insert_text((20,350),"gs (mol m-2 s-1)",fontsize=10,rotate=90)
    a,b=chart("gs","",200),chart("gs","",.2)
    a.panels.extend(b.panels)
    a.bbox_pt=(0,0,300,400);a.transform=CropTransform(page_no=1,bbox_pt=a.bbox_pt,dpi=dpi)
    for panel, y in zip(a.panels,[50,250]):
        panel.plot_bbox_analysis=tuple(v*dpi/72 for v in (60,y,250,y+100))
    enrich_target_units(a,pdf)
    assert [p.group("y").unit for p in a.panels] == ["mmol m-2 s-1","mol m-2 s-1"]
    a.panels[0].group("y").unit="manual unit"
    enrich_target_units(a,pdf)
    assert a.panels[0].group("y").unit=="manual unit"
    pdf.close()


@pytest.mark.parametrize("unit",["m s-1","m.s-1","m*s-1"])
def test_separators_must_not_turn_metres_into_milliseconds(unit):
    from app.workbench.metric_units import convert_value
    with pytest.raises(ValueError):
        convert_value(1,unit,"s-1")
    assert convert_value(2,unit,"cm/s") == pytest.approx(200)


def test_table_error_inheritance_stops_at_intervening_column():
    from app.workbench.metric_units import table_metrics
    t=ExtractionTarget(kind="table",table_cells=[
        {"row":0,"col":i,"text":h} for i,h in enumerate(["gs (mmol m-2 s-1)","height","SD"])])
    assert set(table_metrics(t)) == {0}


def test_bound_schema_cannot_leak_to_other_same_side_axis():
    from app.workbench.metric_units import series_metric
    t=chart("gs","",200)
    other=AxisGroup(role="y",label="gs",unit="mmol m-2 s-1")
    t.panels[0].axis_groups.append(other)
    t.figure_schema.metrics=[{"name":"gs","unit":other.unit,"axis_group_id":other.group_id}]
    assert series_metric(t,t.panels[0],t.panels[0].series[0])["unit"] == ""


def test_multilevel_table_headers_and_missing_markers():
    tab=ExtractionTarget(kind="table",table_header_rows=2,table_cells=[
        {"row":r,"col":c,"text":text} for r,row in enumerate([
            ["gs (mmol m-2 s-1)","gs (mmol m-2 s-1)"],["Mean","SE"],["300","20"],["ND","-"]])
        for c,text in enumerate(row)])
    ws=sheet(WorkbenchProject(targets=[tab]))
    assert ws.cell(2,1).value == pytest.approx(300000)
    assert ws.cell(2,2).value == pytest.approx(20000)
    assert ws.cell(3,1).value is None and ws.cell(3,2).value is None


def test_current_panel_shows_both_axis_units(qapp):
    from app.gui.pages.points_page import PointsPage
    from app.workbench.recalc import RecalcEngine
    a,b=chart("gs","mol m-2 s-1",.2),chart("Ps","umol m-2 s-1",12,side="right")
    a.panels[0].axis_groups.extend(b.panels[0].axis_groups);a.panels[0].series.extend(b.panels[0].series)
    class Engine: recalc=RecalcEngine()
    page=PointsPage(Engine());page._target=a;page._panel=a.panels[0];page._focus_mode=False
    page._reload_table()
    header = page.table.horizontalHeaderItem(2).text()
    assert "Ps(umol.m-2.s-1)" in header and "gs(mol.m-2.s-1)" in header
    assert page.table.rowCount()==2
    page.close()


def test_keyless_local_provider_status(qapp):
    from app.core.config_manager import ConfigManager
    from app.gui.workbench_window import WorkbenchFlowBar
    from app.workbench.llm_audit import LLMAudit
    cfg=ConfigManager();cfg.set("llm",{"enabled":True,"provider":"ollama","base_url":"http://127.0.0.1:11434/v1","model":"local"})
    flow=WorkbenchFlowBar();flow.set_mode(True,LLMAudit(),cfg)
    assert "待配置" not in flow.mode_label.text()
    flow.close()


@pytest.mark.parametrize("next_left",[320,275])
def test_pdf_shared_row_does_not_borrow_neighbors_right_axis_unit(next_left):
    import pymupdf as fitz
    from app.workbench.models import CropTransform
    from app.workbench.metric_units import enrich_target_units
    pdf=fitz.open();pg=pdf.new_page(width=600,height=220)
    pg.insert_text((20,150),"gs (mol m-2 s-1)",fontsize=10,rotate=90)
    pg.insert_text((265,150),"gs (mmol m-2 s-1)",fontsize=10,rotate=90)
    a,b=chart("gs","",.2),chart("gs","",.3)
    a.panels[0].axis_groups.append(AxisGroup(role="y",side="right",label="gs"))
    a.panels[0].plot_bbox_analysis=(60,30,240,180)
    b.panels[0].plot_bbox_analysis=(next_left,30,550,180)
    a.panels.extend(b.panels);a.bbox_pt=(0,0,600,220);a.transform=CropTransform(1,a.bbox_pt,72)
    enrich_target_units(a,pdf)
    assert a.panels[0].group("y").unit == "mol m-2 s-1"
    assert b.panels[0].group("y").unit != "mmol m-2 s-1"
    pdf.close()


def test_table_name_and_unit_in_separate_header_rows():
    tab=ExtractionTarget(kind="table",table_header_rows=2,table_cells=[
        {"row":0,"col":0,"text":"gs"}, {"row":1,"col":0,"text":"(mmol m-2 s-1)"},
        {"row":2,"col":0,"text":"300"}])
    ws=sheet(WorkbenchProject(targets=[tab]))
    assert ws.cell(1,1).value == "gs(umol.m-2.s-1)"
    assert ws.cell(2,1).value == pytest.approx(300000)
    assert ws.cell(2,2).value is None


def test_unresolved_binding_cannot_fall_back_to_explicit_other_axis():
    from app.workbench.metric_units import series_metric
    t=chart("gs","",200);panel=t.panels[0]
    panel.axis_groups.append(AxisGroup(role="y",side="right",label="Ps"))
    panel.series[0].axis_group_id="missing-axis"
    t.figure_schema.metrics=[{"name":"gs","unit":"mmol m-2 s-1","axis_group_id":"other-axis","panel_id":"other-panel"}]
    assert series_metric(t,panel,panel.series[0])["unit"] == ""


@pytest.mark.parametrize("name",["gs","Ps","Asat"])
def test_metric_names_are_not_implicit_unit_products(name):
    from app.workbench.metric_units import parse_unit
    assert parse_unit(name) is None
