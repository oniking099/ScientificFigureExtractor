"""A saved numeric category choice, then a corrected calibration and a physical unit."""
from copy import deepcopy
import json
from pathlib import Path
from shutil import copyfile
from zipfile import ZipFile

from openpyxl import load_workbook
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QInputDialog
import pytest

from app.workbench.project_store import load_project, save_project
from tests.test_workbench_recovery_20261121 import qt, window


FROZEN = (Path(__file__).resolve().parents[1] / '测试产物/人工验收'
          / '20261202_01_表格保留小数与工程125纵轴/原始证据')

# Read independently on p.5 Fig.2, second physical graph, at the saved 300 DPI.
# In each row the first eight are circles, the next eight are inverted triangles.
# The second location is the cap the operator actually selected on that marker.
FIG2B_MARKERS = [
    (474, 702, 667), (586, 872, 908), (664, 960, 997), (752, 958, 991),
    (863, 1010, 1036), (1081, 997, 1024), (1191, 965, 987), (1302, 970, 995),
    (474, 719, 753), (584, 727, 647), (663, 854, 801), (752, 928, 888),
    (862, 969, 935), (1081, 944, 902), (1191, 861, 810), (1302, 932, 908),
]


def open_copy(window, tmp_path):
    path = tmp_path / '125.sfeproj'
    copyfile(next(FROZEN.glob('*.sfeproj')), path)
    with ZipFile(path) as archive:
        raw = json.loads(archive.read('manifest.json'))['targets'][0]['panels'][1]
    window.load_project_file(path)
    assert window._project_file_path == path
    panel = window.project.targets[0].panels[1]
    assert window.points_page._panel is panel
    return path, panel, raw


def test_open_recovers_source_y_and_selected_caps_through_save(window, tmp_path):
    path, panel, raw = open_copy(window, tmp_path)
    axis = panel.group('y')
    assert raw['axis_groups'][1]['manual_model_type'] == 'category'
    assert raw['series'][0]['points'][0]['y_value'] == pytest.approx(-.15226742802133852)
    assert axis.manual_model_type == axis.model_type == 'linear'
    assert [(t.tick_id, t.text, t.pixel, t.value) for t in axis.ticks] == [
        (t['tick_id'], t['text'], t['pixel'], float(t['text'])) for t in raw['axis_groups'][1]['ticks']]
    assert [s.series_id for s in panel.series] == [s['series_id'] for s in raw['series']]
    points = panel.series[0].points
    assert len(points) == len(FIG2B_MARKERS)
    assert panel.series[0].axis_group_id == raw['series'][0]['axis_group_id'] == axis.group_id
    # Printed 0.3 and 0.1 tick stripe centres at x=371..379, midway at 0.2.
    source_slope = (.1 - .3) / (1014.5 - 724.5)
    expected_excel = []
    for point, old, (cx, cy, cap_y) in zip(points, raw['series'][0]['points'], FIG2B_MARKERS):
        assert point.point_id == old['point_id']
        assert (point.pixel_x, point.pixel_y, point.x_value) == (old['pixel_x'], old['pixel_y'], old['x_value'])
        assert (point.pixel_x, point.pixel_y) == pytest.approx((cx, cy), abs=5)
        assert point.extra['manual_error_endpoint'] == old['extra']['manual_error_endpoint']
        endpoint = point.extra['manual_error_endpoint']['y']
        assert endpoint == pytest.approx(cap_y, abs=5)
        assert point.error_pixel_upper == old['error_pixel_upper']
        assert point.error_pixel_lower == old['error_pixel_lower']
        assert point.original_y_value == old['original_y_value']
        assert point.review_state == old['review_state']
        assert point.y_value == pytest.approx(.3 + (point.pixel_y - 724.5)*source_slope, abs=.001)
        assert point.error == pytest.approx(abs((endpoint - point.pixel_y)*source_slope), abs=.0001)
        expected_excel.append((point.x_value, point.y_value*1e6, point.error*1e6))
    window.btn_save.click()
    saved = load_project(path).targets[0].panels[1]
    assert saved.group('y').to_dict() == axis.to_dict()
    assert saved.series[0].to_dict() == panel.series[0].to_dict()
    workbook = load_workbook(path.with_suffix('.xlsx'), data_only=True, read_only=True)
    try:
        rows = list(workbook.active.values)
        columns = rows[3]
        x, y, error = [columns.index(h) for h in ('time(GMT+1)', 'Gs(umol.m-2.s-1)', 'Gs-error')]
        actual = [(r[x], r[y], r[error]) for r in rows[4:] if r[y] is not None]
        assert len(actual) == len(expected_excel)
        for found, expected in zip(sorted(actual), sorted(expected_excel)):
            assert found == pytest.approx(expected)
    finally:
        workbook.close()
    page = window.points_page
    page.table.clearSelection()
    ids = {p.point_id for s in panel.series for p in s.points}
    page.btn_add.click()
    page.image_view.clicked.emit(625., 942.)
    [added] = [p for s in panel.series for p in s.points if p.point_id not in ids]
    assert added.y_value == pytest.approx(.3 + (942. - 724.5)*source_slope, abs=.001)


def test_reverting_or_explicitly_selecting_numeric_categories_survives_open(window, tmp_path, monkeypatch):
    path, panel, raw = open_copy(window, tmp_path)
    assert panel.group('y').model_type == 'linear'
    assert window.btn_undo.isEnabled()
    window.btn_undo.click()
    assert panel.group('y').model_type == 'category'
    assert [p.y_value for p in panel.series[0].points] == [p['y_value'] for p in raw['series'][0]['points']]
    window.btn_redo.click()
    assert panel.group('y').model_type == 'linear'
    window.btn_undo.click()
    window.btn_save.click()
    window.load_project_file(path)
    panel = window.project.targets[0].panels[1]
    assert panel.group('y').model_type == 'category'
    page = window.points_page
    column = page._table_fields.index('y_value')
    # Typed numeric overrides and a deliberately blank Y have different
    # provenance from an operator-selected pixel; both survive the recovery.
    manual_id = page.table.item(0, column).data(Qt.UserRole)[1]
    blank_id = page.table.item(1, column).data(Qt.UserRole)[1]
    page.table.item(0, column).setText('0.185')
    page.table.item(0, page._table_fields.index('error')).setText('0.0105')
    page.table.item(1, column).setText('')
    by_id = {p.point_id: p for s in panel.series for p in s.points}
    typed = deepcopy(by_id[manual_id].to_dict())
    blank = deepcopy(panel.point_table['draft_rows'][blank_id])
    assert typed['y_value'] == .185 and typed['error'] == .0105 and blank['point']['y_value'] is None
    # Enter a new unit using the ordinary editable Y heading, in this session.
    for heading in ('原有纵轴', 'Gs(mol.m-2.s-1)'):
        monkeypatch.setattr(QInputDialog, 'getText', lambda *a, **kw: (heading, True))
        page._rename_table_header(column)
    assert panel.group('y').model_type == 'linear'
    manual = by_id[manual_id]
    assert (manual.y_value, manual.error) == (typed['y_value'], typed['error'])
    assert manual.extra['input_text'] == typed['extra']['input_text']
    assert manual.extra['original_pixel_y'] == typed['extra']['original_pixel_y']
    assert manual.pixel_y == pytest.approx(724.5 + (.185-.3)*290/(-.2), abs=2)
    assert manual.extra['error_projection_direction'] == -typed['extra']['error_projection_direction']
    assert panel.point_table['draft_rows'][blank_id] == blank
    window._enter_panel_stage()
    axis = panel.group('y')
    window.axis_page._group_widgets[axis.group_id]['model_combo'].textActivated.emit('category')
    assert axis.model_type == axis.manual_model_type == 'category'
    categorical = deepcopy(panel.series[0].to_dict())
    save_project(window.project, path)
    window.load_project_file(path)
    reopened = window.project.targets[0].panels[1]
    assert reopened.group('y').model_type == 'category'
    assert reopened.series[0].to_dict() == categorical
