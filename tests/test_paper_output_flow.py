"""A paper should produce one reopenable project and one readable workbook."""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path

from openpyxl import load_workbook
import pytest

from app.io.exporter import ExportError
from app.workbench.figure_schema import FigureSchema
from app.workbench.models import AxisGroup, DataPoint, ExtractionTarget, Panel, Series
from app.workbench.models import WorkbenchProject
from app.workbench.project_store import load_project
from launcher.register_sfeproj import association_command


def test_ground_area_and_plot_replication_keep_distinct_semantics(tmp_path):
    from collections import Counter
    from app.io.exporter import export_paper_workbook
    from app.io.paper_evidence import paper_evidence
    from app.workbench.metric_units import series_metric
    from tests.real_bar_feedback import real_chart

    with real_chart(84, tmp_path) as (project, _):
        path = export_paper_workbook(project, tmp_path / "observations.xlsx")
        notes, point_notes = paper_evidence(project)
    book = load_workbook(path)
    try:
        sheet = book.active
        assert all(cell.comment is None for row in sheet for cell in row)
        for fact in ("Noon median", "SEM", "n = 3 plots", "day number 168", "2004", "2005"):
            assert fact in notes
        assert sheet["C4"].value == "n(leaves)"
        assert all(sheet.cell(r, 3).value is None for r in range(5, sheet.max_row + 1))
        identifiers, series_counts, gs_values = set(), Counter(), []
        marks = Counter()
        ground_axes = []
        for target in project.targets:
            for panel in target.panels:
                for series in panel.series:
                    metric = series_metric(target, panel, series)["name"].casefold()
                    if metric == "gc":
                        ground_axes.extend(g.label for g in panel.axis_groups if g.role == "y")
                    for point in series.points:
                        assert point.point_id not in identifiers
                        identifiers.add(point.point_id)
                        sid = point.extra.get("table_values", {}).get("series", series.name)
                        series_counts[sid] += 1
                        if metric == "gs":
                            gs_values.append(point.y_value * 1e6)
                        if point.point_id in point_notes:
                            tag = point_notes[point.point_id].split("原图标记=")[1].splitlines()[0]
                            marks[metric, sid, tag] += 1
        assert len(identifiers) == 48
        assert series_counts == {name: 12 for name in ("A2004", "AB2004", "A2005", "AB2005")}
        col = next(c.column for c in sheet[4] if str(c.value).startswith("gs("))
        assert sorted(sheet.cell(r, col).value for r in range(5, sheet.max_row + 1)) == pytest.approx(sorted(gs_values))
        assert marks == {("gbs","AB2005","q"):3, ("gbs","AB2005","r"):1,
                         ("gs","AB2004","s"):1, ("gs","AB2004","st"):2, ("gs","AB2004","t"):1,
                         ("gs","AB2005","u"):3, ("gs","AB2005","v"):1}
        assert any("ground" in "".join(title.lower().split()) for title in ground_axes)
    finally:
        book.close()


def test_file_association_uses_installed_app_instead_of_source_interpreter():
    command = association_command()
    assert "ScientificFigureExtractor.exe" in command
    assert "pythonw.exe" not in command.lower()
    assert '"%1"' in command


def test_paper_omits_generated_endpoints_after_column_edits(tmp_path):
    from app.io.exporter import collect_user_columns, export_paper_workbook, preview_user_sheet

    axis = AxisGroup(role="y", label="height", unit="m")
    point = DataPoint(x_value=7, y_value=12, error=2, error_lower=1, error_upper=3,
                      extra={"table_values": {"custom:note": "plot A"}})
    panel = Panel(axis_groups=[axis], series=[Series(name="control", axis_group_id=axis.group_id,
                                                       points=[point])], point_table={
        "custom_columns": [{"id": "custom:note", "name": "upper", "anchor": "series", "side": "left"}],
        "order": ["custom:note", "series", "y_value", "error", "x_value"],
    })
    project = WorkbenchProject(targets=[ExtractionTarget(panels=[panel])])
    preview = preview_user_sheet(project)
    assert preview["header"].count("upper") == 1  # user-added field, regardless of spelling
    # Historical paper2 physically included these generated fields after the error.
    old = list(collect_user_columns(project)["header"])
    at = old.index("height-error (m)") + 1
    old[at:at] = ["height-error-lower (m)", "height-error-upper (m)"]
    for headers, layout in [(old, preview["header_layout"].replace("paper3:", "paper2:")),
                            (preview["header"], preview["header_layout"])]:
        reviewed = ["time" if name == "x" else name for name in headers]
        path = export_paper_workbook(project, tmp_path / "result.xlsx",
                                     {"header": reviewed, "header_layout": layout})
        book = load_workbook(path)
        sheet = book.active
        exported = [cell.value for cell in sheet[4][2:]]
        assert len(exported) == len(preview["header"])
        assert not any("-lower" in name or "-upper" in name for name in exported)
        assert not any(col.hidden for col in sheet.column_dimensions.values())
        assert sheet.cell(5, 3 + exported.index("upper")).value == "plot A"
        assert sheet.cell(5, 3 + exported.index("time")).value == 7
        book.close()


def test_save_project_chooses_path_once_then_reuses_it(monkeypatch, tmp_path):
    from app.gui.workbench_window import WorkbenchWindow
    from PySide6.QtWidgets import QFileDialog

    paper = tmp_path / "paper.pdf"
    paper.write_bytes(b"%PDF-1.4\n")
    destination = tmp_path / "my paper" / "paper.sfeproj"
    chosen = []

    def choose(*args):
        chosen.append(args)
        return str(destination.parent)

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", choose)
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *args: (_ for _ in ()).throw(AssertionError("文件名应直接取PDF名")))

    class Status:
        def showMessage(self, *args):
            pass

    class Window:
        project = WorkbenchProject(document_path=str(paper))
        _project_file_path = None

        def _log_correction_snapshot(self):
            pass

        def _capture_project_view(self):
            pass

        def _busy(self, _text):
            return nullcontext()

        def statusBar(self):
            return Status()

    window = Window()
    assert WorkbenchWindow._save_project(window) is True
    assert destination.exists()
    assert load_project(destination).document_path == str(paper)
    window.project.mode = "MANUAL_ASSISTED"
    assert WorkbenchWindow._save_project(window) is True
    assert load_project(destination).mode == "MANUAL_ASSISTED"
    assert len(chosen) == 1
    assert str(paper.parent) in chosen[0]
    assert sorted(p.name for p in destination.parent.iterdir()) == ["paper.sfeproj", "paper.xlsx"]


def test_one_paper_workbook_uses_its_own_figure_fields_and_reference_layout(tmp_path):
    from app.io.exporter import export_paper_workbook

    def make_paper(factor, x_name, metric, unit):
        schema = FigureSchema(
            a1_semantic=metric,
            experiment_factors=[{"name": factor, "levels": ["control"]}],
            x_var={"name": x_name},
            metrics=[{"name": metric, "unit": unit}],
        )
        panel = Panel(label="a", series=[Series(
            name="control", points=[DataPoint(x_value=2, y_value=3.25)])])
        return WorkbenchProject(targets=[ExtractionTarget(
            figure_schema=schema, panels=[panel])])

    for factor, x_name, metric, unit in [
        ("treatment", "month", "Asat", "umol.m-2.s-1"),
        ("genotype", "day", "gs", "mol.m-2.s-1"),
    ]:
        path = tmp_path / factor / "paper.xlsx"
        export_paper_workbook(make_paper(factor, x_name, metric, unit), path)
        book = load_workbook(path, read_only=True, data_only=True)
        assert book.sheetnames == ["Sheet1"]
        sheet = book["Sheet1"]
        assert sheet["A1"].value == metric
        assert [sheet.cell(4, c).value for c in range(1, 8)] == [
            None, None, "n(leaves)", factor, x_name, f"{metric}(umol.m-2.s-1)", None]
        assert [sheet.cell(5, c).value for c in range(1, 8)] == [
            None, None, None, "control", 2, 3.25 if unit.startswith("umol") else 3250000, None]
        assert list(path.parent.iterdir()) == [path]


def test_optional_chart_columns_follow_observations_and_explicit_edits(tmp_path):
    from app.io.exporter import export_paper_workbook, preview_user_sheet

    axis = AxisGroup(role="y", label="Ahigh", unit="umol.m-2.s-1")
    points = [DataPoint(x_value=1, y_value=0), DataPoint(x_value=2, y_value=3, error=0)]
    panel = Panel(axis_groups=[axis], series=[Series(
        name="control", axis_group_id=axis.group_id, points=points)])
    panel.point_table = {"custom_columns": [{"id": "custom:note", "name": "备注",
                                              "anchor": "error", "side": "right"}]}
    schema = FigureSchema(experiment_factors=[{"name": "cultivar", "levels": ["not bound"]}],
                          replication="3", sources={"replication": "caption"})
    project = WorkbenchProject(targets=[ExtractionTarget(panels=[panel], figure_schema=schema, caption="n = 3")])
    def saved():
        path = export_paper_workbook(project, tmp_path / "paper.xlsx")
        book = load_workbook(path)
        cells = list(book.active.values)
        book.close()
        headers = list(cells[3][2:])
        assert preview_user_sheet(project)["header"] == headers
        assert "cultivar" not in headers and "备注" in headers
        assert headers[0] == "n(leaves)"
        return headers, cells
    headers, rows = saved()
    assert rows[4][2] is None
    err = 2 + headers.index("Ahigh-error")
    assert rows[4][err] is None and rows[5][err] == 0
    assert rows[4][2 + headers.index("Ahigh(umol.m-2.s-1)")] == 0
    points[1].error = None
    project.targets[0].caption = "n = 3 leaves"
    headers, rows = saved()
    assert "Ahigh-error" not in headers and str(rows[4][2]) == "3"


def test_gui_export_creates_only_project_and_workbook(monkeypatch, tmp_path):
    from app.gui.workbench_window import WorkbenchWindow
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    output_dir = tmp_path / "results"
    project_path = output_dir / "paper.sfeproj"
    monkeypatch.setattr(QFileDialog, "getExistingDirectory",
                        lambda *args: str(output_dir))
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    monkeypatch.setattr(QMessageBox, "critical",
                        lambda *args: (_ for _ in ()).throw(AssertionError(str(args[-1]))))

    class Status:
        def showMessage(self, *args):
            pass

    class Flow:
        def set_step(self, *args):
            pass

    class Window:
        _ctx = type("Context", (), {"config": type("Config", (), {
            "get": lambda self, key, default=None: default})()})()
        project = WorkbenchProject(
            document_path=str(pdf), targets=[ExtractionTarget(
                panels=[Panel(series=[Series(
                    name="control", points=[DataPoint(x_value=1, y_value=2)])])])])
        _project_file_path = None
        flow = Flow()

        def _save_project(self):
            return WorkbenchWindow._save_project(self)

        def _log_correction_snapshot(self):
            pass

        def _capture_project_view(self):
            pass

        def _review_export_series(self):
            return True

        def _autofix_counts(self):
            return (0, 0)

        def _busy(self, _text):
            return nullcontext()

        def statusBar(self):
            return Status()

    WorkbenchWindow._export_dialog(Window())
    assert sorted(p.name for p in output_dir.iterdir()) == [
        "paper.sfeproj", "paper.xlsx"]
    assert load_project(project_path).targets[0].panels[0].series[0].points[0].y_value == 2
    book = load_workbook(output_dir / "paper.xlsx", read_only=True, data_only=True)
    assert book["Sheet1"]["F5"].value == 2


def test_shared_x_factor_is_not_duplicated_and_unlabeled_panel_cannot_be_misbound(tmp_path):
    from app.io.exporter import export_paper_workbook

    schema = FigureSchema(
        a1_semantic="Asat & gsw", replication="3",
        experiment_factors=[
            {"name": "O3 treatment", "levels": ["ambient"]},
            {"name": "month", "levels": ["July", "September"]}],
        x_var={"name": "month"},
        metrics=[{"name": "Asat", "unit": "umol.m-2.s-1"}],
    )
    left_y = AxisGroup(role="y", label="Asat")
    right_y = AxisGroup(role="y", label="")
    left = Panel(label="a", axis_groups=[left_y], series=[Series(
        name="ambient", axis_group_id=left_y.group_id,
        points=[DataPoint(x_value=7, y_value=12)])])
    right = Panel(label="b", axis_groups=[right_y], series=[Series(
        name="ambient", axis_group_id=right_y.group_id,
        points=[DataPoint(x_value=9, y_value=0.09)])])
    project = WorkbenchProject(targets=[ExtractionTarget(
        figure_schema=schema, panels=[left, right])])
    path = tmp_path / "paper.xlsx"
    export_paper_workbook(project, path)
    book = load_workbook(path, read_only=True, data_only=True)
    assert book["Sheet1"]["G4"].value == "纵轴名称待确认(umol.m-2.s-1)"
    assert book["Sheet1"]["F5"].value == 12
    assert book["Sheet1"]["G6"].value == 0.09
    assert book["Sheet1"]["F6"].value is None
    book.close()
    assert right_y.label == ""  # 导出中的待确认名称不冒充用户已确认字段

    right_y.label = "gsw"
    right_y.unit = "mol.m-2.s-1"
    export_paper_workbook(project, path)
    sheet = load_workbook(path, read_only=True, data_only=True)["Sheet1"]
    header = [sheet.cell(4, c).value for c in range(3, 10)]
    assert header[:3] == ["n(leaves)", "treatment", "month"]
    assert header.count("month") == 1
    assert "Asat(umol.m-2.s-1)" in header
    assert "Gsw(umol.m-2.s-1)" in header
    assert sheet["F5"].value == 12
    assert sheet["G6"].value == 90000
