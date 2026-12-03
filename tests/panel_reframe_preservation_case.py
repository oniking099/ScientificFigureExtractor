"""Preserve the user's actual edited Fig. 2 observations through a scope change."""
from copy import deepcopy
from pathlib import Path
import shutil

import pytest

from app.io.document import Document
from app.vlm.model_calibration import source_candidate
from app.workbench.calibration_recovery import apply_calibration_suggestion, review_saved_calibration
from app.workbench.engine import WorkbenchEngine
from app.workbench.history import transaction
from app.workbench.models import ExtractionTarget
from app.workbench.project_store import load_project, save_project_pair
from app.workbench.saved_axis_unit import recover_printed_axis_units
from app.workbench.saved_bar_evidence import repair_saved_bars
from app.workbench.session_undo import SessionUndo


def test_reframe_preserves_manual_data_and_roundtrips(tmp_path):
    source = Path(__file__).resolve().parents[2] / 'ACP文献' / '工程文件' / '高亮标记邓'
    source = next(source.glob('2026-51 *.sfeproj'), None)
    if source is None:
        pytest.skip('工程 51 原件未安装')
    project = load_project(shutil.copyfile(source, tmp_path / 'original.sfeproj'))
    target = project.targets[0]
    panel, sibling = target.panels
    pdf = tmp_path / 'original.pdf'
    pdf.write_bytes(project.source_document_bytes)
    engine = WorkbenchEngine()
    engine.document = Document(pdf)
    try:
        assert target.figure_no == 'Fig. 2' and target.page_no == 8
        points = [p for series in panel.series for p in series.points]
        assert len(points) == 4 and all(p.extra['table_values'] for p in points)
        assert points[-1].extra['manual_error_endpoint']['x'] > 600 > points[-1].pixel_x
        assert all(p.error_pixel_upper is not None or p.error_pixel_lower is not None
                   for p in points)
        # Redrawing exactly on the original inner and outer bounds is a no-op even
        # in a project from before the reframe operation was introduced.
        session = SessionUndo(project, dict, lambda: None)
        initial = deepcopy(target.to_dict())
        event_count = len(project.operation_history['events'])
        assert panel.bbox_analysis == panel.isolation_bbox and 'panel_reframe' not in panel.collection
        with transaction(project, 'panel.reframe', 'human',
                         dict(target_id=target.target_id, panel_id=panel.panel_id)):
            changed = engine.reframe_panel(target, panel, list(panel.bbox_analysis))
        assert not changed and target.to_dict() == initial
        assert not session.can_undo and len(project.operation_history['events']) == event_count
        # Add a declared same-page reference and a real pre-edit source candidate
        # to the copy. The reference is outside the new box in the other dimension.
        axis = panel.group('x')
        shared = axis.ticks[0]
        axis.reference_page_ticks[shared.tick_id] = target.transform.analysis_to_page(shared.pixel, 535)
        last = axis.ticks[-1]
        axis.reference_page_ticks[last.tick_id] = target.transform.analysis_to_page(last.pixel, 535)
        panel.collection['calibration_candidates_v1'] = [source_candidate(target, panel, engine)]
        before = deepcopy(target.to_dict())
        bounds = (100., 145., 600., 520.)

        with transaction(project, 'panel.reframe', 'human',
                         dict(target_id=target.target_id, panel_id=panel.panel_id)):
            assert engine.reframe_panel(target, panel, bounds)
        assert panel.bbox_analysis == panel.isolation_bbox == bounds
        assert panel.plot_bbox_analysis is None
        assert panel.collection['point_region_evidence']['source'] == 'manual'
        assert 'calibration_candidates_v1' not in panel.collection
        assert 'raster_bar_chart' not in panel.collection
        assert panel.collection['panel_reframe']['previous_geometry']['plot_bbox_analysis'] == (
            before['panels'][0]['plot_bbox_analysis'])
        assert target.panels == [panel, sibling] and sibling.to_dict() == before['panels'][1]
        for field in ('series', 'axis_groups', 'point_table', 'label', 'title', 'panel_id'):
            assert panel.to_dict()[field] == before['panels'][0][field], field
        assert target.selected_panel_ids == before['selected_panel_ids']
        assert target.to_dict()['figure_schema'] == before['figure_schema']
        outside_points = [w['point_id'] for w in panel.warnings if w['code'] == 'REFRAME_POINT_OUTSIDE']
        assert outside_points == [points[1].point_id]
        endpoints = {w['point_id']: w['pixel'] for w in panel.warnings
                     if w['code'] == 'REFRAME_ENDPOINT_OUTSIDE'}
        assert endpoints[points[-1].point_id] == [points[-1].extra['manual_error_endpoint']['x'],
                                                  points[-1].error_pixel_upper]
        assert set(endpoints) == {points[1].point_id, points[3].point_id}
        outside_ticks = [w for w in panel.warnings if w['code'] == 'REFRAME_TICK_OUTSIDE']
        assert [w['tick_id'] for w in outside_ticks] == [last.tick_id]
        assert outside_ticks[0]['reference_page_pt'] == list(axis.reference_page_ticks[last.tick_id])
        assert not engine.reframe_panel(target, panel, bounds)
        confirmed = deepcopy(target.to_dict())
        destination, workbook = save_project_pair(project, tmp_path / 'confirmed.sfeproj')
        assert workbook.is_file()
        assert session.undo() is not None and project.targets[0].to_dict() == before
        assert session.redo() is not None and project.targets[0].to_dict() == confirmed
        reopened = load_project(destination)
        assert reopened.targets[0].to_dict() == confirmed
        # These data repairs also run when the workbench opens a saved chart.
        repair_saved_bars(engine, reopened.targets[0], project=reopened)
        recover_printed_axis_units(engine, reopened, reopened.targets[0])
        review_saved_calibration(engine, reopened, auto_titles=True)
        assert reopened.targets[0].panels[0].to_dict() == confirmed['panels'][0]
        # Older producers could keep a selected upper endpoint alongside a saved
        # lower pixel. Completing a narrower ROI to the same blue frame is an edit.
        legacy = ExtractionTarget.from_dict(initial)
        legacy_panel = legacy.panels[0]
        legacy_panel.bbox_analysis = bounds
        legacy_panel.isolation_bbox = (110., 155., 590., 510.)
        double = legacy_panel.series[-1].points[0]
        double.error_pixel_lower = 535.
        saved_double = deepcopy(double.to_dict())
        assert engine.reframe_panel(legacy, legacy_panel, bounds)
        assert legacy_panel.isolation_bbox == bounds and double.to_dict() == saved_double
        both_ends = [w['pixel'] for w in legacy_panel.warnings if w.get('point_id') == double.point_id
                     and w['code'] == 'REFRAME_ENDPOINT_OUTSIDE']
        assert both_ends == [[double.extra['manual_error_endpoint']['x'], double.error_pixel_upper],
                             [double.pixel_x, double.error_pixel_lower]]
        session.close()
    finally:
        engine.document.close()

    # Fig. 1 in project 44 supplies two real, equally supported native cap pixels.
    from tests.test_saved_calibration_evidence import chart
    with chart(44, tmp_path) as (engine, project):
        target = project.targets[0]
        panel = target.panels[0]
        assert review_saved_calibration(engine, project)
        axis_side = next(w for w in panel.warnings if w['code'] == 'PRINTED_RIGHT_Y_ONLY')
        assert apply_calibration_suggestion(panel, axis_side)
        point = panel.series[0].points[0]
        upper, lower = sorted(point.extra['tied_error_endpoints'], key=lambda p: p[1])
        assert upper[1] < point.pixel_y < lower[1] and point.error is None
        assert engine.reframe_panel(target, panel, (0, point.pixel_y, *panel.bbox_analysis[2:]))
        assert point.extra['tied_error_endpoints'] == [upper, lower] and point.error is None
        eligible = next((w for w in panel.warnings if w['code'] == 'TIED_VERTICAL_CAPS'
                         and w['point_id'] == point.point_id), None)
        assert eligible is not None and eligible['endpoints'] == [lower]
        outside = [w['pixel'] for w in panel.warnings if w['code'] == 'REFRAME_CAP_CANDIDATE_OUTSIDE'
                   and w['point_id'] == point.point_id]
        assert outside == [upper]
        assert apply_calibration_suggestion(panel, eligible, 0)
        assert point.error_pixel_lower == pytest.approx(166.5666, abs=.01)
        assert point.error == pytest.approx(.60, abs=.03)

    _verify_first_draft_open(tmp_path)


def _verify_first_draft_open(tmp_path):
    """The old b and d bounds in project 27 both qualify for automatic repair."""
    import os
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtWidgets import QApplication
    from tests.test_document_target_delete import open_copy
    from app.workbench.project_store import save_project

    app = QApplication.instance() or QApplication([])
    window = open_copy(27, tmp_path / 'pending')
    window.show()
    try:
        target = window.project.targets[0]
        panel, sibling = target.panels[1], next(p for p in target.panels if p.label == 'd')
        assert 'panel_reframe' not in panel.collection and (panel.label, sibling.label) == ('b', 'd')
        old_box, old_sibling = panel.bbox_analysis, sibling.bbox_analysis
        panel.point_mode = 'manual'
        window._select_panel(target, 1)
        window._switch_stage('axis')
        page = window.axis_page
        page.load_panel(target, panel, restore_snapshot=True)
        app.processEvents()
        page.btn_confirm_crop.click()
        assert page.is_panel_reframing() and window._autosave.save()
        path = window._project_file_path
        stale = load_project(path)
        stale.view_state['pending_reframe']['owner']['dpi'] += 1
        stale_path = save_project(stale, tmp_path / 'stale.sfeproj')
        window.load_project_file(path)
        target = window.project.targets[0]
        restored = target.panels[1]
        assert page.is_panel_reframing() and restored.bbox_analysis == old_box
        assert restored.point_mode == 'manual' and 'panel_reframe' not in restored.collection
        assert next(p for p in target.panels if p.panel_id == sibling.panel_id).bbox_analysis != old_sibling
        page.btn_cancel_crop.click()
        window.load_project_file(stale_path)
        assert not page.is_panel_reframing()
        assert window.project.targets[0].panels[1].bbox_analysis != old_box
        assert window.project.targets[0].panels[1].point_mode == 'auto'
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
