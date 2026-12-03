"""B07: explicit manual values, series ownership and re-extraction protection."""

from __future__ import annotations

import math

import pytest

from app.gui.pages.points_page import PointEditorDialog, PointsPage
from app.workbench.models import AxisGroup, AxisTick, DataPoint, ExtractionTarget, Panel, ReviewState, Series
from app.workbench.recalc import RecalcEngine


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def panel_with_series():
    panel = Panel(label="a", bbox_analysis=(0, 0, 1000, 800))
    x = AxisGroup(role="x")
    left = AxisGroup(role="y", side="left")
    right = AxisGroup(role="y", side="right")
    for group, values in ((x, (100, 500)), (left, (100, 500)), (right, (1000, 5000))):
        group.ticks = [AxisTick(pixel=p, value=v) for p, v in zip((100, 500), values)]
        RecalcEngine().refit_axis_group(group)
    panel.axis_groups = [x, left, right]
    a = Series(name="A", axis_group_id=left.group_id)
    b = Series(name="B", axis_group_id=right.group_id)
    a.points = [DataPoint(pixel_x=200, pixel_y=200, x_value=200, y_value=200,
                          error=2, error_upper=2, error_lower=2,
                          error_pixel_upper=198, error_pixel_lower=202)]
    b.points = [DataPoint(pixel_x=300, pixel_y=300, x_value=300, y_value=3000)]
    panel.series = [a, b]
    return panel


def make_page(panel):
    from app.workbench.engine import WorkbenchEngine

    class Engine(WorkbenchEngine):
        caption_registry = None
        highlight_texts = []

        @staticmethod
        def get_analysis_image(target):
            import numpy as np
            return np.full((800, 1000, 3), 255, dtype=np.uint8)

    page = PointsPage(Engine())
    target = ExtractionTarget(kind="chart")
    target.panels = [panel]
    page.load_panel(target, panel)
    return page


def test_small_manual_xy_values_survive_recalculation_and_roundtrip(qapp):
    panel = panel_with_series()
    page = make_page(panel)
    point = panel.series[0].points[0]
    page.table.item(0, 1).setText("200.0001")
    page.table.item(0, 2).setText("200.0002")
    assert point.x_value == pytest.approx(200.0001)
    assert point.y_value == pytest.approx(200.0002)
    assert point.extra["original_x_value"] == 200
    assert page.table.item(0, 1).text() == "200.0001"
    assert page.table.item(0, 2).text() == "200.0002"
    RecalcEngine().recompute_panel(panel)
    restored = Panel.from_dict(panel.to_dict())
    RecalcEngine().recompute_panel(restored)
    assert restored.series[0].points[0].x_value == pytest.approx(200.0001)
    assert restored.series[0].points[0].y_value == pytest.approx(200.0002)
    reopened = make_page(restored)
    assert reopened.table.item(0, 1).text() == "200.0001"
    assert reopened.table.item(0, 2).text() == "200.0002"


def test_outside_manual_value_is_visible_and_never_silently_reverted(qapp):
    panel = panel_with_series()
    page = make_page(panel)
    point = panel.series[0].points[0]
    page.table.item(0, 1).setText("2000")
    assert point.x_value == 2000
    assert math.isclose(point.pixel_x, 2000)
    assert all(marker.pos().x() != point.pixel_x for marker in page._point_markers)
    assert point.extra.get("manual_value_outside_plot")
    row = next(r for r in range(page.table.rowCount())
               if page.table.item(r, 0).data(256)[1] == point.point_id)
    assert "超出当前图像" in page.table.item(row, 1).toolTip()
    RecalcEngine().recompute_panel(panel)
    assert point.x_value == 2000


def test_scalar_error_edit_with_endpoints_survives_recompute(qapp):
    panel = panel_with_series()
    page = make_page(panel)
    point = panel.series[0].points[0]
    page.table.item(0, 3).setText("9")
    assert point.error == 9
    assert point.error_upper is point.error_lower is None
    assert point.extra["original_error"]["pixel_upper"] == 198
    RecalcEngine().recompute_panel(panel)
    assert point.error == 9
    assert point.error_upper is point.error_lower is None


def test_dialog_applies_x_y_error(qapp):
    panel = panel_with_series()
    series = panel.series[0]
    point = series.points[0]
    dialog = PointEditorDialog(point, series)
    dialog.x_value.setValue(200.1)
    dialog.y_value.setValue(200.2)
    dialog.error.setValue(9)

    class Engine:
        recalc = RecalcEngine()

    dialog.apply_to(point, series, Engine(), panel)
    assert (point.x_value, point.y_value, point.error) == pytest.approx((200.1, 200.2, 9))


def test_dialog_noop_does_not_round_existing_precise_values(qapp):
    panel = panel_with_series()
    series = panel.series[0]
    point = series.points[0]
    point.x_value = 200.1234567890123
    point.y_value = 200.1234567890123
    point.error = 0.1234567890123
    before = point.to_dict()
    dialog = PointEditorDialog(point, series)

    class Engine:
        recalc = RecalcEngine()

    dialog.apply_to(point, series, Engine(), panel)
    assert point.to_dict() == before


def test_add_on_dual_axis_uses_explicit_right_axis(qapp):
    panel = panel_with_series()
    page = make_page(panel)
    assert not page.input_y_axis.isHidden()
    page.btn_add.setChecked(True)
    page._on_image_click(350, 350)
    assert [len(s.points) for s in panel.series] == [1, 1]
    page.input_y_axis.setCurrentIndex(page.input_y_axis.findData(panel.series[1].axis_group_id))
    page._on_image_click(350, 350)
    assert [len(s.points) for s in panel.series] == [1, 2]
    assert panel.series[1].points[-1].y_value == pytest.approx(3500)


def test_same_name_series_do_not_ambiguate_axis_selection(qapp):
    panel = panel_with_series()
    panel.series[1].name = panel.series[0].name
    page = make_page(panel)
    page.input_y_axis.setCurrentIndex(page.input_y_axis.findData(panel.series[1].axis_group_id))
    page.btn_add.setChecked(True)
    page._on_image_click(350, 350)
    assert [len(s.points) for s in panel.series] == [1, 2]
    assert panel.series[1].points[-1].y_value == pytest.approx(3500)


def test_invalid_numeric_input_does_not_pollute_point(qapp):
    panel = panel_with_series()
    page = make_page(panel)
    point = panel.series[0].points[0]
    before = point.to_dict()
    for column, invalid in ((1, "nan"), (2, "inf"), (3, "-1")):
        page.table.item(0, column).setText(invalid)
        assert point.to_dict() == before


def test_delete_marks_series_for_reextract_preservation(qapp):
    panel = panel_with_series()
    page = make_page(panel)
    page.table.setCurrentCell(0, 1)
    page._delete_selected()
    assert len(panel.series[0].points) == 0
    assert panel.series[0].review_state == ReviewState.MANUAL_CORRECTED
    assert len(panel.series[1].points) == 1


def test_drag_clears_only_explicit_xy_override(qapp):
    panel = panel_with_series()
    page = make_page(panel)
    point = panel.series[0].points[0]
    page.table.item(0, 1).setText("200.1")
    page.table.item(0, 2).setText("200.2")
    page.table.item(0, 3).setText("9")
    page._point_moved(panel.series[0], point, 250, 250)
    assert (point.x_value, point.y_value) == pytest.approx((250, 250))
    assert point.error == 9


def test_deleted_point_stays_deleted_after_reextract(qapp, monkeypatch):
    import numpy as np

    from app.workbench.engine import WorkbenchEngine

    panel = panel_with_series()
    page = make_page(panel)
    deleted = panel.series[0].points[0].point_id
    page.table.setCurrentCell(0, 1)
    page._delete_selected()
    engine = WorkbenchEngine()
    monkeypatch.setattr(engine, "_pdf_text_items", lambda *args: [object()] * 3)
    monkeypatch.setattr(engine._axis_detector, "detect", lambda *args: None)

    def fake_parse(crop, candidate, target, items, detection):
        candidate.series = [Series(name="A", axis_group_id=panel.series[0].axis_group_id,
                                   points=[DataPoint(point_id=deleted, pixel_x=200, pixel_y=200)]),
                            Series(name="B", axis_group_id=panel.series[1].axis_group_id,
                                   points=[DataPoint(pixel_x=300, pixel_y=300)])]
        return True

    monkeypatch.setattr(engine, "_parse_panel_points", fake_parse)
    target = ExtractionTarget(page_no=1)
    assert engine._reextract_panel(target, panel, np.zeros((800, 1000, 3), np.uint8))
    assert len(panel.series) == 2
    assert not next(s for s in panel.series if s.name == "A").points
    assert all(p.point_id != deleted for s in panel.series for p in s.points)


def test_manual_add_edit_delete_survive_actual_project_save(qapp, tmp_path):
    from app.workbench.models import WorkbenchProject
    from app.workbench.project_store import load_project, save_project

    panel = panel_with_series()
    target = ExtractionTarget(kind="chart")
    target.panels = [panel]
    page = make_page(panel)
    page.table.item(0, 1).setText("200.1")
    page.table.item(0, 2).setText("200.2")
    page.table.item(0, 3).setText("9")
    page.input_y_axis.setCurrentIndex(page.input_y_axis.findData(panel.series[1].axis_group_id))
    page.btn_add.setChecked(True)
    page._on_image_click(350, 350)
    page.table.setCurrentCell(1, 1)
    page._delete_selected()
    path = save_project(WorkbenchProject(targets=[target]), tmp_path / "b07.sfeproj")
    saved = load_project(path).targets[0].panels[0]
    assert len(saved.series[0].points) == 1
    assert saved.series[0].points[0].x_value == pytest.approx(200.1)
    assert saved.series[0].points[0].y_value == pytest.approx(200.2)
    assert saved.series[0].points[0].error == 9
    assert len(saved.series[1].points) == 1
    assert saved.series[1].points[-1].y_value == pytest.approx(3500)
    RecalcEngine().recompute_panel(saved)
    assert saved.series[0].points[0].error == 9
