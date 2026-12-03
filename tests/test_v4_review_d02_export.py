"""D02: model suspicion must never silently remove measured points from Sheet1."""

from openpyxl import Workbook, load_workbook

from app.io.exporter import build_user_sheet, export_workbench
from app.workbench.models import DataPoint, ExtractionTarget, Panel, Series, WorkbenchProject


def _sheet(target):
    return build_user_sheet(Workbook(), type("Project", (), {"targets": [target]})())


def _data_rows(sheet):
    return [row for row in sheet.iter_rows(min_row=5, values_only=True)
            if any(value is not None for value in row)]


def test_model_suspicion_keeps_five_measured_points():
    series = Series(name="Series 1", points=[
        DataPoint(x_value=float(x), y_value=float(y))
        for x, y in [(1, 1), (2, 2), (3, 3), (4, 4), (5, 5)]])
    target = ExtractionTarget(non_metric_series=["Series 1"],
                              panels=[Panel(label="A", series=[series])])
    rows = _data_rows(_sheet(target))
    assert len(rows) == 5
    assert [row[2] for row in rows] == [1, 2, 3, 4, 5]
    assert [row[3] for row in rows] == [1, 2, 3, 4, 5]


def test_confirmed_exclusion_uses_series_id_and_survives_roundtrip():
    keep = Series(name="Series 1", points=[DataPoint(x_value=1, y_value=2)])
    omit = Series(name="Series 1", points=[DataPoint(x_value=2, y_value=9)])
    target = ExtractionTarget(non_metric_series=["Series 1"],
                              confirmed_excluded_series_ids=[omit.series_id],
                              panels=[Panel(label="A", series=[keep, omit])])
    restored = ExtractionTarget.from_dict(target.to_dict())
    assert restored.confirmed_excluded_series_ids == [omit.series_id]
    rows = _data_rows(_sheet(restored))
    assert len(rows) == 1
    assert rows[0][2:4] == (1, 2)


def test_legacy_warning_explains_that_points_are_kept():
    target = ExtractionTarget(panels=[Panel(warnings=[{
        "code": "NON_METRIC_SERIES", "level": "WARNING",
        "message": "系列 'Series 1' 判定为非目标参数——已标注，导出长表将跳过",
    }])])
    restored = ExtractionTarget.from_dict(target.to_dict())
    message = restored.panels[0].warnings[0]["message"]
    assert "默认仍导出长表" in message
    assert "将跳过" not in message


def test_confirmed_exclusion_keeps_reference_and_trace_rows(tmp_path):
    keep = Series(name="metric", points=[DataPoint(x_value=1, y_value=2)])
    omit = Series(name="decorative", points=[DataPoint(x_value=2, y_value=9)])
    target = ExtractionTarget(
        confirmed_excluded_series_ids=[omit.series_id],
        panels=[Panel(label="A", series=[keep, omit])])
    project = WorkbenchProject(targets=[target])
    engine = type("Engine", (), {"get_analysis_image": lambda self, target: None})()
    outputs = export_workbench(project, engine, tmp_path)
    book = load_workbook(outputs["xlsx"], read_only=True, data_only=True)
    assert len(_data_rows(book["Sheet1"])) == 1
    assert book["Final_Confirmed_Result"].max_row == 3
    assert book["Raw_Auto_Result"].max_row == 3
    assert book["Traceability"].max_row == 3
