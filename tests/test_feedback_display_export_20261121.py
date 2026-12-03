"""Targeted checks of the 2026-11-21 point display and confirmed workbook."""
from copy import deepcopy
from pathlib import Path

import pytest
from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication, QInputDialog

from app.gui.pages.points_page import PointsPage
from app.io.exporter import export_paper_workbook
from app.workbench.engine import WorkbenchEngine
from app.workbench.history import replay_history, transaction
from app.workbench.metric_units import series_metric, set_manual_axis_unit
from app.workbench.models import (
    AxisGroup, AxisTick, CropTransform, DataPoint, ExtractionTarget, Panel, ReviewState, Series,
    WorkbenchProject,
)
from app.workbench.point_rows import freeze_rows, initial_sort, table_rows
from app.workbench.project_store import load_project, save_project_pair


ARCHIVE = (Path(__file__).resolve().parents[1] /
           "测试产物/开发回归/20261121_01_子图隔离自动保存/原始工程")


def test_display_default_y_and_manual_override(monkeypatch):
    app = QApplication.instance() or QApplication([])
    project = load_project(next(ARCHIVE.glob("2026-1 *.sfeproj")))
    page = PointsPage(WorkbenchEngine())
    target = project.targets[0]
    try:
        page._target = target
        page._panel = target.panels[0]
        page._reload_table()
        y_column = page._table_fields.index("y_value")
        assert page.table.horizontalHeaderItem(y_column).text() == "Asat(umol.m-2.s-1)"

        left = AxisGroup(role="y", label="Response", unit="mg")
        right = AxisGroup(role="y", side="right")
        panel = Panel(axis_groups=[left, right], series=[
            Series(axis_group_id=left.group_id, points=[DataPoint(y_value=1.5, error=.125)]),
            Series(axis_group_id=right.group_id, points=[DataPoint(y_value=2.5, error=.25)]),
        ])
        page._target, page._panel = ExtractionTarget(panels=[panel]), panel
        before = deepcopy(panel.to_dict())
        page._reload_table()
        y_column = page._table_fields.index("y_value")
        label = page.table.horizontalHeaderItem(y_column)
        assert label.text() == "Response(umol.m-2.s-1) / 纵轴名称待确认(umol.m-2.s-1)"
        assert [series_metric(page._target, panel, s)["unit"] for s in panel.series] == ["mg", ""]
        assert panel.to_dict() == before

        monkeypatch.setattr(QInputDialog, "getItem", lambda *args: (args[3][1], True))
        def accept_unchanged(*args, text):
            assert text == "纵轴名称待确认(umol.m-2.s-1)"
            return text, True
        monkeypatch.setattr(QInputDialog, "getText", accept_unchanged)
        page._rename_table_header(y_column)
        assert panel.to_dict() == before

        set_manual_axis_unit(page._target, panel, left, "mg")
        set_manual_axis_unit(page._target, panel, right, "")
        monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kw: ("人工纵轴", True))
        page._rename_table_header(y_column)
        assert panel.point_table["axis_y_headers"] == {right.group_id: "人工纵轴"}
        page._reload_table()
        assert page.table.horizontalHeaderItem(y_column).text() == "Response(mg) / 人工纵轴"
        assert [s.points[0].to_dict() for s in panel.series] == [s["points"][0] for s in before["series"]]
    finally:
        page.close()


def test_display_x_first_preserves_manual_rows():
    confirmed = load_project(next(ARCHIVE.glob("2026-1 *.sfeproj"))).targets[0].panels[0]
    original = deepcopy(confirmed.to_dict())
    initial_sort(confirmed)
    assert confirmed.to_dict() == original
    assert [p.point_id for _, p in table_rows(confirmed)] == original["point_table"]["row_order"]

    x = AxisGroup(role="x", model_type="category", ticks=[
        AxisTick(pixel=200, value=0, text="A", kind="category"),
        AxisTick(pixel=100, value=1, text="Z", kind="category"),
    ])
    left, right = AxisGroup(role="y"), AxisGroup(role="y", side="right")
    panel = Panel(axis_groups=[x, left, right], series=[
        Series(name="Treatment B", axis_group_id=left.group_id, points=[
            DataPoint(point_id="B-A", pixel_x=200, x_value=0, y_value=1, error=.1),
            DataPoint(point_id="B-Z", pixel_x=100, x_value=1, y_value=2, error=.2)]),
        Series(name="Treatment A", axis_group_id=right.group_id, points=[
            DataPoint(point_id="A-A", pixel_x=200, x_value=0, y_value=3, error=.3),
            DataPoint(point_id="A-Z", pixel_x=100, x_value=1, y_value=4, error=.4)]),
    ])
    before = deepcopy([s.to_dict() for s in panel.series])
    initial_sort(panel)
    assert [p.point_id for _, p in table_rows(panel)] == ["B-Z", "A-Z", "B-A", "A-A"]
    assert [s.to_dict() for s in panel.series] == before
    freeze_rows(panel)
    panel.point_table["row_order"].reverse()
    initial_sort(panel)
    assert [p.point_id for _, p in table_rows(panel)] == ["A-A", "B-A", "A-Z", "B-Z"]

    panel.point_table.clear()
    panel.series[0].points[0].pixel_x = 150  # Equidistant between the two printed ticks.
    initial_sort(panel)
    assert len(table_rows(panel)) == 4
    assert "缺少明确的 X 类别位置" in panel.point_table["sort_notice"]


def _assert_ambiguous_gutter_unit_is_not_inferred(tmp_path):
    import pymupdf as fitz

    region = (0, 0, 740, 350)
    with fitz.open() as doc:
        page = doc.new_page(width=region[2], height=region[3])
        # The unit in the shared gutter can describe the left panel's right Y
        # or the right panel's left Y. Filtering the left panel cannot settle it.
        page.insert_text((336, 150), "gs(mmol.m-2.s-1)", fontsize=6)
        pdf = doc.tobytes()
    left_axis = AxisGroup(role="y", side="right", label="gs")
    right_axis = AxisGroup(role="y", side="left", label="gs")
    pending = DataPoint(point_id="pt-gutter-pending", x_value=1, y_value=99,
                        review_state=ReviewState.PENDING)
    confirmed = DataPoint(point_id="pt-gutter-confirmed", x_value=1, y_value=2.5, error=.125,
                          review_state=ReviewState.CONFIRMED)
    panels = [
        Panel(label="left", plot_bbox_analysis=(30, 90, 330, 260), axis_groups=[left_axis],
              series=[Series(name="Control", axis_group_id=left_axis.group_id, points=[pending])]),
        Panel(label="right", plot_bbox_analysis=(400, 90, 700, 260), axis_groups=[right_axis],
              series=[Series(name="Control", axis_group_id=right_axis.group_id, points=[confirmed])]),
    ]
    target = ExtractionTarget(bbox_pt=region, transform=CropTransform(1, region, 72), panels=panels)
    project = WorkbenchProject(targets=[target], source_document_bytes=pdf)
    path = export_paper_workbook(project, tmp_path / "gutter.xlsx")
    book = load_workbook(path)
    try:
        sheet = book["Sheet1"]
        assert all(cell.comment is None for row in sheet for cell in row)
        col = next(cell.column for cell in sheet[4] if cell.value == "gs")
        assert sheet.cell(4, col + 1).value == "gs-error"
        assert [(sheet.cell(r, col).value, sheet.cell(r, col + 1).value)
                for r in range(5, sheet.max_row + 1)] == [(99, None), (2.5, .125)]
    finally:
        book.close()
    assert left_axis.unit == right_axis.unit == ""


def test_export_confirmed_panels_single_sheet_roundtrip(tmp_path):
    source = load_project(next(ARCHIVE.glob("2026-2 *.sfeproj")))
    history = source.operation_history
    earlier = WorkbenchProject.from_dict(replay_history(history, through=128))
    project = WorkbenchProject.from_dict(replay_history(history, through=175))
    project.source_document_bytes = source.source_document_bytes
    project.operation_history = {**deepcopy(history), "events": deepcopy(history["events"][:175])}
    target = project.targets[1]
    pending = earlier.targets[1].panels[0]
    target.panels[0] = pending
    b = target.panels[1]
    categories = ("PC 546", "RP", "PC 107", "FC", "PO")
    original = {p.point_id: (s.series_id, categories[int(p.x_value)], p.extra["table_values"]["series"],
                             p.y_value, p.error)
                for s in b.series for p in s.points}
    assert len(original) == 25
    assert all(p.review_state == ReviewState.MANUAL_CORRECTED for s in b.series for p in s.points)
    order = b.point_table["row_order"][:]
    b.series[0].review_state = ReviewState.MANUAL_CORRECTED
    new_point = DataPoint(x_value=1, y_value=8675, source="manual",
                          review_state=ReviewState.MANUAL_CORRECTED)
    b.series[0].points.append(new_point)

    x = AxisGroup(role="x", label="species")
    y = AxisGroup(role="y", label="Repeat response")
    repeat = Series(name="CF", axis_group_id=y.group_id, review_state=ReviewState.CONFIRMED, points=[
        DataPoint(point_id="pt-zero-error", x_value=2, y_value=0, error=0,
                  review_state=ReviewState.AUTO_PASSED),
        DataPoint(point_id="pt-missing-error", x_value=2, y_value=4,
                  review_state=ReviewState.CONFIRMED)])
    c = Panel(label="c", axis_groups=[x, y], series=[repeat])
    c.point_table = {"row_order": ["pt-missing-error", "pt-zero-error"], "row_sort": "manual",
                     "headers": {"y_value": "人工响应"}, "manual_headers": ["y_value"],
                     "custom_columns": [{"id": "custom:sample", "name": "样本", "anchor": "x_value",
                                         "side": "left"}],
                     "order": ["series", "custom:sample", "x_value", "y_value", "error"]}
    repeat.points[0].extra["table_values"] = {"custom:sample": "zero"}
    target.panels[2] = c
    qt = QApplication.instance() or QApplication([])
    page = PointsPage(WorkbenchEngine())
    try:
        page._target, page._panel = target, c
        page._history_project_provider = lambda: project
        page._reload_table()
        page._confirm()
    finally:
        page.close()
    later_c = DataPoint(point_id="pt-auto-after-confirm", x_value=2, y_value=900,
                        review_state=ReviewState.AUTO_PASSED)
    repeat.points.append(later_c)

    legacy_axis = AxisGroup(role="y", label="Legacy response")
    legacy_point = DataPoint(point_id="pt-legacy-auto-confirmed", x_value=2, y_value=7, error=.2,
                             review_state=ReviewState.AUTO_PASSED)
    legacy_series = Series(name="CF", axis_group_id=legacy_axis.group_id, points=[legacy_point])
    d = Panel(label="d", axis_groups=[AxisGroup(role="x", label="species"), legacy_axis],
              series=[legacy_series])
    target.panels[3] = d
    # The earlier confirmation path changed the series state and left AUTO_PASSED points alone.
    with transaction(project, "points.confirm", "human",
                     {"target_id": target.target_id, "panel_id": d.panel_id}):
        legacy_series.review_state = ReviewState.CONFIRMED
    later_d = DataPoint(point_id="pt-auto-after-legacy-confirm", x_value=2, y_value=901,
                        review_state=ReviewState.AUTO_PASSED)
    legacy_series.points.append(later_d)
    before = deepcopy([t.to_dict() for t in project.targets])

    # Save Project takes a snapshot before compacting legacy empty tick slots.
    snapshot = WorkbenchProject.from_dict(deepcopy(project.to_dict()))
    snapshot.source_document_bytes = project.source_document_bytes
    path, output = save_project_pair(snapshot, tmp_path / "confirmed.sfeproj")
    workbook = load_workbook(output)
    try:
        assert workbook.sheetnames == ["Sheet1"]
        sheet = workbook.active
        headers = [cell.value for cell in sheet[4]]
        assert all(cell.comment is None for row in sheet for cell in row)
        assert "人工响应" not in headers and "Legacy response" not in headers
        gs = headers.index("gs(umol.m-2.s-1)")
        species, group = headers.index("species"), headers.index("treatment")
        readings = [row for row in sheet.iter_rows(min_row=5, values_only=True) if row[gs] is not None]
        assert len(readings) == len(original) + 1
        matched = set()
        for pid, (_, x_value, treatment, value, error) in original.items():
            matches = [i for i, row in enumerate(readings) if (row[species], row[group]) == (x_value, treatment)
                       and row[gs] == pytest.approx(value * 1e6) and row[gs + 1] == pytest.approx(error * 1e6)]
            assert len(matches) == 1 and matches[0] not in matched, pid
            matched.add(matches[0])
        remaining, = [row for i, row in enumerate(readings) if i not in matched]
        assert remaining[gs:gs + 2] == (new_point.y_value * 1e6, None)
    finally:
        workbook.close()

    reopened = load_project(path)
    restored = reopened.targets[1]
    stored = {p.point_id: p for panel in restored.panels for series in panel.series for p in series.points}
    assert restored.panels[1].point_table["row_order"][:len(order)] == order
    assert (stored["pt-zero-error"].y_value, stored["pt-zero-error"].error) == (0, 0)
    assert (stored["pt-missing-error"].y_value, stored["pt-missing-error"].error) == (4, None)
    assert (stored[legacy_point.point_id].y_value, stored[legacy_point.point_id].error) == (7, .2)
    assert len([p for s in restored.panels[0].series for p in s.points]) == 25
    assert restored.panels[1].series[0].points[-1].to_dict() == new_point.to_dict()
    assert restored.panels[2].point_table == c.point_table
    assert restored.panels[2].series[0].points[-1].to_dict() == later_c.to_dict()
    assert restored.panels[3].series[0].points[-1].to_dict() == later_d.to_dict()
    assert [t.to_dict() for t in project.targets] == before
    _assert_ambiguous_gutter_unit_is_not_inferred(tmp_path)
