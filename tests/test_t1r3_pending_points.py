"""Developer regressions: keep human pixel evidence when old calibration is invalid."""
import copy
import json
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from app.workbench.models import AxisTick, Panel, WorkbenchProject
from app.workbench.project_store import load_project, save_project
from app.workbench.recalc import RecalcEngine
from test_v4_review_b07_manual import make_page, panel_with_series


@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize('invalid_role', ['x', 'y', 'both', 'missing'])
def test_add_preserves_pixel_and_only_converts_valid_axes(qapp, invalid_role, tmp_path):
    panel = panel_with_series()
    panel.series = panel.series[:1]
    panel.series[0].points = []
    if invalid_role == 'missing':
        panel.axis_groups = []
    else:
        for axis in panel.axis_groups:
            if invalid_role in (axis.role, 'both'):
                axis.ticks = []
    page = make_page(panel)
    page.btn_add.setChecked(True)
    page._on_image_click(250, 275)
    assert len(panel.series[0].points) == 1
    point = panel.series[0].points[0]
    assert (point.pixel_x, point.pixel_y) == (250, 275)
    assert point.x_value == (250 if invalid_role == 'y' else None)
    assert point.y_value == (275 if invalid_role == 'x' else None)
    assert point.extra['calibration_pending']
    restored = load_project(save_project(WorkbenchProject(targets=[page._target]), tmp_path/'pending.sfeproj'))
    rp = restored.targets[0].panels[0].series[0].points[0]
    assert rp.to_dict() == point.to_dict()


def test_repaired_calibration_converts_pending_point_without_reclick(qapp):
    panel = panel_with_series(); panel.series = panel.series[:1]
    panel.series[0].points = []
    y = panel.group('y'); saved = copy.deepcopy(y.ticks); y.ticks = []
    page = make_page(panel); page.btn_add.setChecked(True); page._on_image_click(250, 275)
    assert len(panel.series[0].points) == 1
    point = panel.series[0].points[0]
    y.ticks = saved
    RecalcEngine().refit_axis_group(y); RecalcEngine().recompute_panel(panel)
    assert (point.x_value, point.y_value) == pytest.approx((250, 275))
    assert 'calibration_pending' not in point.extra
    assert (point.pixel_x, point.pixel_y) == (250, 275)


def test_saved_36_active_panel_can_add_after_all_points_deleted(qapp):
    manifest = Path(__file__).resolve().parents[1]/'测试产物/开发回归/20261030_T1_R3/paper36_manifest.json'
    if not manifest.exists():
        pytest.skip('local original project evidence unavailable')
    data = json.loads(manifest.read_text(encoding='utf-8'))
    # Exact saved target/panel from the user's failed project; never modify the archive.
    target = next(t for t in data['targets'] if t['target_id'] == 'tgt-35468ac1')
    panel = Panel.from_dict(target['panels'][1])
    for series in panel.series:
        series.points = []
    page = make_page(panel)
    import numpy as np
    page.image_view.set_image(np.full((1800, 1200, 3), 255, dtype=np.uint8))
    page.btn_add.setChecked(True); page._on_image_click(500, 800)
    points = [p for s in panel.series for p in s.points]
    assert len(points) == 1
    assert (points[0].pixel_x, points[0].pixel_y) == (500, 800)
    assert points[0].y_value is None
    assert 'Y' in points[0].extra['calibration_pending']
