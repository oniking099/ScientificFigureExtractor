"""Saved-project export must retain category labels and current series identity."""
from copy import deepcopy

import pytest
from openpyxl import Workbook, load_workbook

from app.io.exporter import build_user_sheet, export_paper_workbook, preview_user_sheet
from app.workbench.figure_schema import FigureSchema
from app.workbench.models import (
    AxisGroup, AxisTick, DataPoint, ExtractionTarget, Panel, Series, WorkbenchProject,
)
from app.workbench.project_store import load_project, save_project_pair


def project_with(*names, factors=None, kind="category", labels=("Control", "Drought"),
                 pixels=(100, 200), x_value=-0.19622374962050748):
    xg = AxisGroup(role="x", ticks=[
        AxisTick(pixel=pixel, value=index, text=text, kind=kind)
        for index, (pixel, text) in enumerate(zip(pixels, labels))])
    yg = AxisGroup(role="y", label="response")
    panel = Panel(label="a", title="Site A", axis_groups=[xg, yg], series=[
        Series(name=name, axis_group_id=yg.group_id, points=[
            DataPoint(pixel_x=101, x_value=x_value, y_value=index + 1.25)])
        for index, name in enumerate(names)])
    return WorkbenchProject(targets=[ExtractionTarget(panels=[panel],
        figure_schema=FigureSchema(experiment_factors=factors or []))])


def rows(project):
    sheet = build_user_sheet(Workbook(), project)
    headers = [c.value for c in sheet[4]]
    return headers, [dict(zip(headers, row)) for row in
                     sheet.iter_rows(min_row=5, values_only=True)]


def test_manual_category_text_wins_over_nearest_tick_through_save(tmp_path):
    from pathlib import Path
    from PySide6.QtWidgets import QApplication
    from app.gui.pages.points_page import PointsPage
    from app.workbench.engine import WorkbenchEngine
    from app.workbench.session_undo import SessionUndo
    original = next((Path(__file__).parents[1] / '测试产物/人工验收/20261119_01_人工编辑联动与单误差/原始副本').rglob('2026-84 *.sfeproj'))
    project = load_project(original)
    app = QApplication.instance() or QApplication([])
    target = project.targets[0]
    panel = target.panels[0]
    other_panel = deepcopy(target.panels[1].to_dict())
    page = PointsPage(WorkbenchEngine())
    page._history_project_provider = lambda: project
    page._target, page._panel = target, panel
    page._reload_table()
    undo = SessionUndo(project, dict, lambda: None)
    point = max((p for s in panel.series for p in s.points), key=lambda p:p.pixel_x)
    before = deepcopy(point.to_dict())
    row = next(i for i, (_, p) in enumerate(page._ordered_rows()) if p is point)
    col = page._table_fields.index('x_value')
    page.table.item(row, col).setText('+co2+o3')
    page.table.setCurrentCell(row, col)
    page.table.copy_selection()
    assert app.clipboard().text() == '+co2+o3'
    assert (point.pixel_x, point.pixel_y, point.error_pixel_upper, point.error_pixel_lower) == tuple(
        before[k] for k in ('pixel_x','pixel_y','error_pixel_upper','error_pixel_lower'))
    project_path, xlsx_path = save_project_pair(project, tmp_path/'category.sfeproj')
    book = load_workbook(xlsx_path, read_only=True)
    try:
        assert sum(cell == '+co2+o3' for row in book.active.values for cell in row) == 1
    finally:
        book.close()
    loaded = load_project(project_path)
    from app.io.exporter import _point_x_for_export
    restored = loaded.targets[0].panels[0]
    assert _point_x_for_export(restored, next(p for s in restored.series for p in s.points
                                               if p.point_id == point.point_id)) == '+co2+o3'
    assert target.panels[1].to_dict() == other_panel
    undo.undo()
    assert point.to_dict() == before
    page.close()


def reviewed_native_categories(number, tmp_path):
    from pathlib import Path
    from PySide6.QtWidgets import QApplication
    from app.gui.pages.axis_page import AxisPage
    from app.workbench.engine import WorkbenchEngine
    from app.workbench.project_store import materialize_project_source
    folder = Path(__file__).parents[1]/'测试产物/人工验收/20261119_01_人工编辑联动与单误差/原始副本'
    project = load_project(next(folder.rglob(f'2026-{number} *.sfeproj')))
    engine = WorkbenchEngine()
    engine.load_document(materialize_project_source(project,tmp_path/'source'))
    app = QApplication.instance() or QApplication([])
    return app, AxisPage(engine), project


def test_missing_fourth_category_cannot_absorb_combined_treatment(tmp_path, monkeypatch):
    from collections import Counter
    from PySide6.QtWidgets import QMessageBox
    from app.io.exporter import _point_x_for_export
    app, page, project = reviewed_native_categories(84,tmp_path)
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Yes)
    def labels(panel):
        return [_point_x_for_export(panel,p) for s in panel.series for p in s.points]
    def coordinates():
        return {p.point_id:(p.pixel_x,p.pixel_y,p.error_pixel_upper,p.error_pixel_lower)
                for t in project.targets for panel in t.panels for s in panel.series for p in s.points}
    before = coordinates()
    original = [value for t in project.targets for panel in t.panels for value in labels(panel)]
    assert Counter(original) == {'Control':12,'+CO2':12,'+03':12,'+CO2+O3':4,'':8}
    for t in project.targets:
        for panel in t.panels:
            page.load_panel(t,panel)
            page._review_pdf_categories()
            assert Counter(labels(panel)) == {'Control':4,'+CO2':4,'+O3':4,'+CO2+O3':4}
    assert coordinates() == before
    saved, xlsx = save_project_pair(project,tmp_path/'reviewed.sfeproj')
    for t in load_project(saved).targets:
        for panel in t.panels:
            assert Counter(labels(panel)) == {'Control':4,'+CO2':4,'+O3':4,'+CO2+O3':4}
    book = load_workbook(xlsx,read_only=True)
    try:
        sheet = book.active
        header = list(next(sheet.iter_rows(min_row=4,max_row=4,values_only=True)))
        category = header.index('treatments')
        metrics = [i for i,h in enumerate(header) if str(h).startswith(('gs ','gc ','gbs '))]
        counts = Counter()
        for row in sheet.iter_rows(min_row=5,values_only=True):
            counts[row[category]] += sum(isinstance(row[i],(float,int)) for i in metrics)
        assert counts == {'Control':12,'+CO2':12,'+O3':12,'+CO2+O3':12}
    finally:
        book.close()
        page.close()


def test_reviewed_chemical_label_keeps_original_bar_pixels(tmp_path,monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from app.io.exporter import _point_x_for_export
    app, page, project = reviewed_native_categories(83,tmp_path)
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Yes)
    target = project.targets[0]
    panel = target.panels[0]
    points = [p for s in panel.series for p in s.points]
    def geometry():
        return [(s.series_id,p.point_id,p.pixel_x,p.pixel_y,p.error_pixel_upper,p.error_pixel_lower)
                for s in panel.series for p in s.points]
    before = geometry()
    old = [_point_x_for_export(panel,p) for p in points]
    assert len(old) == 8 and old.count('03') == 2
    page.load_panel(target,panel)
    page._review_pdf_categories()
    assert [_point_x_for_export(panel,p) for p in points] == ['O3' if x=='03' else x for x in old]
    assert geometry() == before
    page.close()


@pytest.mark.parametrize("kind,labels,expected", [
    ("category", ("Control", "Drought"), "Control"),
    ("month", ("Jan", "Feb"), "Jan"),
    ("full-date", ("2026-01-02", "2026-02-02"), "2026-01-02"),
    ("numeric", (" C ", "DO"), "C"),
])
def test_category_x_exports_nearest_original_tick_text(kind, labels, expected):
    project = project_with("Initial", kind=kind, labels=labels)
    assert rows(project)[1][0]["x"] == expected


def test_reverse_pixel_category_uses_pixel_not_internal_ordinal():
    project = project_with("Initial", pixels=(200, 100), x_value=0.01)
    assert rows(project)[1][0]["x"] == "Drought"


@pytest.mark.parametrize("kind", ["numeric", "log"])
def test_numeric_x_is_exact_and_not_snapped_or_formatted(kind, tmp_path):
    value = -0.196223749620507
    project = project_with("Initial", kind=kind, labels=("0", "1"), x_value=value)
    assert rows(project)[1][0]["x"] == value
    path = export_paper_workbook(project, tmp_path / "numeric.xlsx")
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        assert book["Sheet1"]["E5"].value == value
        assert book["Sheet1"]["E5"].data_type == "n"
    finally:
        book.close()


@pytest.mark.parametrize("value", [0.0, -0.196223749620507])
def test_explicit_manual_x_override_stays_numeric(value):
    project = project_with("Initial", x_value=value)
    point = project.targets[0].panels[0].series[0].points[0]
    point.extra["manual_x_value"] = value
    assert rows(project)[1][0]["x"] == value


@pytest.mark.parametrize("missing", ["ticks", "text", "x_value"])
def test_missing_category_evidence_does_not_invent_label(missing):
    project = project_with("Initial")
    panel = project.targets[0].panels[0]
    if missing == "ticks":
        panel.group("x").ticks = []
    elif missing == "text":
        panel.group("x").ticks[0].text = ""
    else:
        panel.series[0].points[0].x_value = None
    assert rows(project)[1][0]["x"] == ("" if missing == "x_value" else -0.19622374962050748)


def test_renamed_initial_final_series_keep_same_category_distinct():
    project = project_with("Initial", "Final", factors=[
        {"name": "group", "levels": ["Old heading"], "value_source": "panel_title"}])
    headers, data = rows(project)
    assert "treatment" in headers
    assert [(r["treatment"], r["x"], r["response (单位待确认)"]) for r in data] == [
        ("Initial", "Control", 1.25), ("Final", "Control", 2.25)]
    assert all(r["group"] == "" for r in data)


def test_renaming_invalidates_stale_series_level_without_changing_schema():
    project = project_with("Initial", factors=[{"name": "phase", "levels": ["Initial"]}])
    assert "treatment" not in rows(project)[0]
    project.targets[0].panels[0].series[0].name = "Final"
    headers, data = rows(project)
    assert data[0]["phase"] == ""
    assert data[0]["treatment"] == "Final"
    assert project.targets[0].figure_schema.experiment_factors[0]["levels"] == ["Initial"]


def test_known_series_factor_does_not_duplicate_name_in_fallback():
    project = project_with("Initial", "Final", factors=[
        {"name": "phase", "levels": ["Initial"]}])
    headers, data = rows(project)
    assert data[0]["phase"] == "Initial" and data[0]["treatment"] == ""
    assert data[1]["phase"] == "" and data[1]["treatment"] == "Final"
    project.targets[0].figure_schema.experiment_factors[0]["levels"].append("Final")
    assert "treatment" not in rows(project)[0]


def test_explicit_panel_map_keeps_panel_and_series_identity():
    project = project_with("Initial", factors=[{"name": "group", "levels": ["Site A"],
        "value_source": "panel_title", "panel_map": {"a": "Site A"}}])
    headers, data = rows(project)
    assert data[0]["group"] == "Site A"
    assert data[0]["treatment"] == "Initial"


@pytest.mark.parametrize("ambiguity", ["duplicate_label", "conflicting_title", "outside_levels"])
def test_ambiguous_panel_map_is_not_guessed(ambiguity):
    project = project_with("Initial", factors=[{"name": "group", "levels": ["Site A"],
        "value_source": "panel_title", "panel_map": {"a": "Site A"}}])
    target = project.targets[0]
    if ambiguity == "duplicate_label":
        target.panels.append(Panel(label="a", title="Site B"))
    elif ambiguity == "conflicting_title":
        target.panels[0].title = "Site B"
    else:
        target.figure_schema.experiment_factors[0]["levels"] = ["Site B"]
    _, data = rows(project)
    assert data[0]["group"] == ""
    assert data[0]["treatment"] == "Initial"


def test_same_name_in_multiple_factors_is_not_inferred():
    project = project_with("Initial", factors=[
        {"name": "phase", "levels": ["Initial"]},
        {"name": "location", "levels": ["Initial"]}])
    _, data = rows(project)
    assert data[0]["phase"] == data[0]["location"] == ""
    assert data[0]["treatment"] == "Initial"


def test_factor_levels_do_not_leak_between_targets():
    first = project_with("Initial", factors=[{"name": "phase", "levels": ["Initial"]}])
    second = project_with("Initial", factors=[{"name": "phase", "levels": ["Final"]}])
    first.targets.extend(second.targets)
    _, data = rows(first)
    assert data[0]["phase"] == "Initial" and data[0]["treatment"] == ""
    assert data[1]["phase"] == "" and data[1]["treatment"] == "Initial"


def test_existing_treatment_panel_factor_is_not_overwritten_by_series():
    project = project_with("Initial", factors=[{"name": "treatment", "levels": ["Site A"],
        "value_source": "panel_title", "panel_map": {"a": "Site A"}}])
    headers, data = rows(project)
    assert headers.count("treatment") == 1
    assert data[0]["treatment"] == "Site A"
    assert list(data[0].values()).count("Initial") == 1


def test_x_named_treatment_retains_separate_series_identity():
    project = project_with("Initial")
    project.targets[0].figure_schema.x_var = {"name": "treatment"}
    headers, data = rows(project)
    assert headers.count("treatment") == 1
    assert data[0]["treatment"] == "Control"
    assert list(data[0].values()).count("Initial") == 1


def test_excluded_and_merged_series_do_not_create_fallback():
    project = project_with("Initial", "Final", factors=[{"name": "phase", "levels": ["Initial"]}])
    target = project.targets[0]
    target.confirmed_excluded_series_ids = [target.panels[0].series[1].series_id]
    merged = project_with("Other").targets[0]
    merged.merged_into = target.target_id
    project.targets.append(merged)
    headers, data = rows(project)
    assert "treatment" not in headers and len(data) == 1


def test_distinct_panels_with_same_label_repeat_group_identity():
    project = project_with("Initial")
    target = project.targets[0]
    target.panels.extend(project_with("Initial").targets[0].panels)
    _, data = rows(project)
    assert [r["treatment"] for r in data] == ["Initial", "Initial"]


def test_save_reopen_export_preserves_project_values_and_history(tmp_path):
    project = project_with("Initial", "Final", factors=[{"name": "group", "levels": ["Old"]}])
    project.export_overrides = {"header": ["n(leaves)", "group", "x", "response", "response-error"]}
    saved, xlsx = save_project_pair(project, tmp_path / "pair.sfeproj")
    original_bytes = saved.read_bytes()
    reopened = load_project(saved)
    before = deepcopy(reopened.to_dict())
    preview = preview_user_sheet(reopened)
    output = export_paper_workbook(reopened, tmp_path / "reopened.xlsx", reopened.export_overrides)
    assert "treatment" in preview["header"]
    for path in (xlsx, output):
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            sheet = book["Sheet1"]
            header = [cell.value for cell in sheet[4]][2:]
            data = [dict(zip(header, row[2:])) for row in sheet.iter_rows(min_row=5, values_only=True)]
            assert [(r["treatment"], r["x"], r["response (单位待确认)"]) for r in data] == [
                ("Initial", "Control", 1.25), ("Final", "Control", 2.25)]
        finally:
            book.close()
    assert reopened.to_dict() == before
    assert saved.read_bytes() == original_bytes
    assert [s.points[0].x_value for s in reopened.targets[0].panels[0].series] == [-0.19622374962050748] * 2
