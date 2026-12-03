"""Project 89: horizontal editing cannot invalidate this row's vertical measurement."""
from copy import deepcopy
import json
from pathlib import Path
from zipfile import ZipFile

from openpyxl import load_workbook
import pytest
from PySide6.QtWidgets import QApplication

from app.gui.pages.points_page import PointEditorDialog, PointsPage
from app.workbench.engine import WorkbenchEngine
from app.workbench.history import replay_history, start_history
from app.workbench.models import WorkbenchProject
from app.workbench.project_store import load_project, materialize_project_source, save_project_pair
from app.workbench.reference_axis import apply_reference_x
from app.workbench.recalc import axis_model_of, recompute_y_error
from app.workbench.session_undo import SessionUndo

ARCHIVE = Path(__file__).resolve().parents[1] / '测试产物/人工验收/20261120_02_工程89取点联动/原始副本'


@pytest.fixture
def real_page(tmp_path):
    application = QApplication.instance() or QApplication([])
    path = next(ARCHIVE.glob('2026-89 *.sfeproj'))
    with ZipFile(path) as archive:
        data = json.loads(archive.read('manifest.json'))
        history = data.pop('operation_history')
        data.update(replay_history(history, through=156))
        project = WorkbenchProject.from_dict(data)
        project.source_document_bytes = archive.read('source.pdf')
    start_history(project)
    engine = WorkbenchEngine()
    engine.load_document(materialize_project_source(project, tmp_path/'pdf'))
    page = PointsPage(engine)
    page._history_project_provider = lambda: project
    page.load_panel(project.targets[0], project.targets[0].panels[0])
    yield project, page, history
    page.close()
    engine.document.close()


def measured(point):
    fields = ('pixel_y','y_value','error','error_pixel_upper','error_pixel_lower')
    return (tuple(getattr(point, f) for f in fields),
            deepcopy({k:v for k,v in point.extra.items() if k in (
                'error_endpoint_evidence','manual_error_endpoint','manual_error_value',
                'error_projection_direction','error_review_reason','errorbar_source')}))


def test_real_89_x_edit_paste_save_and_undo(real_page, tmp_path):
    project, page, history = real_page
    target = project.targets[0]
    snapshots = {p.point_id:measured(p) for panel in target.panels for s in panel.series for p in s.points}
    assert len(snapshots) == 24 and all(state[0][2] is not None for state in snapshots.values())
    undo = SessionUndo(project, dict, lambda: None)
    for event in history['events'][156:162]:
        changes = [c for c in event['changes'] if c['path'][-1:] == ['x_value']]
        panel = target.panels[changes[0]['path'][3]]
        page.load_panel(target, panel)
        rows = {p.point_id:i for i, (_,p) in enumerate(page._ordered_rows())}
        col = page._table_fields.index('x_value')
        updates = []
        for change in changes:
            path = change['path']
            point = panel.series[path[5]].points[path[7]]
            updates.append((rows[point.point_id], col, str(change['after'])))
        if event['action'] == 'point.edit':
            row, col, text = updates[0]
            page.table.item(row, col).setText(text)
        else:
            page._paste_point_cells(updates)
        for series in panel.series:
            for point in series.points:
                assert measured(point) == snapshots[point.point_id]
                y = next(v for v in (point.error_pixel_upper, point.error_pixel_lower) if v is not None)
                assert page._error_locations(series, point) == [(point.pixel_x, y)]
    undo.undo()
    assert all(measured(p) == snapshots[p.point_id] for panel in target.panels for s in panel.series for p in s.points)
    archive, xlsx = save_project_pair(project, tmp_path/'89-reviewed.sfeproj')
    reopened = load_project(archive)
    assert all(measured(p) == snapshots[p.point_id] for panel in reopened.targets[0].panels for s in panel.series for p in s.points)
    def exported_measurements(path):
        book = load_workbook(path)
        try:
            return {c.comment.text.split('point_id=')[1].splitlines()[0]:
                    (c.value, book.active.cell(c.row, c.column + 1).value)
                    for cells in book.active.iter_rows(min_row=5) for c in cells
                    if c.comment and 'point_id=' in c.comment.text}
        finally:
            book.close()
    exported = exported_measurements(xlsx)
    expected = exported_measurements(next(ARCHIVE.glob('2026-89 *.xlsx')))
    assert len(expected) == len(snapshots) and exported.keys() == expected.keys()
    for point_id, measurement in expected.items():
        assert exported[point_id] == pytest.approx(measurement)
    assert exported['pt-1b21ed5e'] == pytest.approx((19.04926798131249, 2.417041286397218))


def test_x_recalibration_drag_and_invalid_x_keep_measured_y_end(real_page):
    project, page, _ = real_page
    panel = page._panel
    series = panel.series[0]
    point = series.points[1]
    before = measured(point)
    xc, yc, ec = [page._table_fields.index(key) for key in ('x_value','y_value','error')]
    row = next(i for i, (_,p) in enumerate(page._ordered_rows()) if p.point_id == point.point_id)
    page._paste_point_cells([(row, xc, '8'), (row, yc, str(point.y_value)), (row, ec, str(point.error))])
    assert measured(point) == before
    page._point_moved(series, point, panel.series[0].points[-1].pixel_x, point.pixel_y)
    assert measured(point) == before
    page._paste_point_cells([(row, xc, '8')])
    x = deepcopy(panel.group('x'))
    x.model_params['b'] += 1
    old_x = point.pixel_x
    apply_reference_x(panel, x)
    assert point.pixel_x != old_x and measured(point) == before
    x.model_params['b'] += .5
    page._engine.recalc.recompute_panel(panel, changed_axis=x)
    assert measured(point) == before
    page._paste_point_cells([(row, xc, 'unfinished X')])
    draft = next(p for _,p in page._ordered_rows() if p.point_id == point.point_id)
    assert draft.extra.get('table_draft') and measured(draft) == before
    page._paste_point_cells([(row, xc, '8.00')])
    recovered = next(p for p in series.points if p.point_id == point.point_id)
    assert measured(recovered) == before
    assert page._error_locations(series, recovered) == [(recovered.pixel_x, before[0][3])]
    # The dialog and cell editor both keep an incomplete X as a draft with its Y/SE.
    x.manual_model_type = 'category'
    page._engine.recalc.refit_axis_group(x)
    dialog = PointEditorDialog(recovered, series, page)
    dialog._category_edit.clear()
    dialog.apply_to(recovered, series, page._engine, panel)
    draft = next(p for _,p in page._ordered_rows() if p.point_id == point.point_id)
    assert draft.extra.get('table_draft') and draft.x_value is None and measured(draft) == before
    dialog.close()


def test_vertical_measurement_uses_row_y_and_keeps_manual_scalar_clear_zero(real_page):
    _, page, _ = real_page
    panel = page._panel
    series = panel.series[0]
    point = series.points[1]
    model = axis_model_of(panel.group('y'))
    # Legacy manually anchored values can differ from the value at the old
    # recorded pixel. A picked endpoint must be compared to the effective row Y.
    point.y_value = point.extra['manual_y_value'] = 20.
    recompute_y_error(point, model)
    assert point.error == pytest.approx(abs(model.pixel_to_value(point.error_pixel_upper) - 20))
    row = next(i for i, (_,p) in enumerate(page._ordered_rows()) if p.point_id == point.point_id)
    xc, ec = [page._table_fields.index(key) for key in ('x_value','error')]
    for text, value in [('0.000', 0), ('', None), ('1.75', 1.75)]:
        page._paste_point_cells([(row, ec, text)])
        page._paste_point_cells([(row, xc, '12')])
        assert point.error == value and point.extra['manual_error_value'] == value
        assert point.extra['input_text']['error'] == text
    # A new Y/error pair with no matching observation has the same default
    # positive-value direction in the dialog and in a rectangular paste.
    first = series.points[0]
    assert page._error_locations(series, first)
    dialog = PointEditorDialog(first, series, page)
    dialog.y_value.setText('25')
    dialog.error.setText('1')
    dialog.apply_to(first, series, page._engine, panel)
    assert page._error_locations(series, first) == [pytest.approx((first.pixel_x,model.value_to_pixel(26)))]
    dialog.close()
