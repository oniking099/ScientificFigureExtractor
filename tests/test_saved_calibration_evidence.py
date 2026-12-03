"""Use original saved coordinates and embedded source. Never write the acceptance inputs."""
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path

import pytest

from app.workbench.engine import WorkbenchEngine
from app.workbench.project_store import load_project, materialize_project_source


@contextmanager
def chart(number, tmp_path, ocr=None):
    path = next(Path(r'D:\project\ACP文献\工程文件\高亮标记邓').glob(f'2026-{number} *.sfeproj'), None)
    if path is None:
        pytest.skip('需要原始高亮工程')
    project = load_project(path)
    engine = WorkbenchEngine(ocr_provider=(lambda: ocr) if ocr else None)
    engine.load_document(materialize_project_source(project, tmp_path))
    try:
        yield engine, project
    finally:
        engine.document.close()


def test_printed_strokes_correct_category_y_only_on_confirmation(tmp_path):
    from app.workbench.calibration_recovery import review_saved_calibration, apply_calibration_suggestion
    with chart(41, tmp_path) as (engine, project):
        panel = project.targets[0].panels[0]
        group = panel.group('y')
        before = deepcopy(group.to_dict())
        points = panel.series[0].points
        assert review_saved_calibration(engine, project)
        warning = next(w for w in panel.warnings if w['code'] == 'PRINTED_CONTINUOUS_Y')
        assert group.to_dict() == before and points[0].y_value == pytest.approx(1.41246, abs=.00001)
        assert review_saved_calibration(engine, project) == 0
        assert apply_calibration_suggestion(panel, warning)
        assert group.group_id == before['group_id'] and group.model_type == 'linear'
        assert {t.value for t in group.ticks} == set(range(0,21,2))
        assert points[0].y_value == pytest.approx(17, abs=.25)
        assert points[-1].y_value == pytest.approx(7.5, abs=.25)
        assert points[0].error == pytest.approx(.9, abs=.04)
        assert not apply_calibration_suggestion(panel, warning)


def test_cross_category_manual_endpoint_remains_locatable(tmp_path):
    from app.workbench.calibration_recovery import review_saved_calibration
    with chart(29, tmp_path) as (engine, project):
        panel = project.targets[0].panels[2]
        point = panel.series[-1].points[5]
        before = deepcopy(point.to_dict())
        review_saved_calibration(engine, project)
        warnings = [w for p in project.targets[0].panels for w in p.warnings if w['code']=='ENDPOINT_OTHER_CATEGORY']
        assert len(warnings) == 1 and warnings[0]['point_id'] == point.point_id
        assert 'CF' in warnings[0]['message'] and 'NF' in warnings[0]['message']
        assert point.to_dict() == before


def test_real_right_axis_and_tied_caps_preserve_selection(tmp_path, offline_ocr):
    from app.workbench.calibration_recovery import review_saved_calibration, apply_calibration_suggestion
    from app.workbench.models import Panel
    from app.workbench.engine import _items_to_text
    from app.models.schemas import BBox
    with chart(44, tmp_path, offline_ocr) as (engine, project):
        panel = project.targets[0].panels[0]
        point = panel.series[0].points[0]
        review_saved_calibration(engine, project)
        axes = next(w for w in panel.warnings if w['code']=='PRINTED_RIGHT_Y_ONLY')
        caps = [w for w in panel.warnings if w['code']=='TIED_VERTICAL_CAPS']
        assert len(caps) == 4 and all(len(w['calibration_choices']) == 2 for w in caps)
        assert point.error is None
        previous = panel.group('y', 'left')
        assert apply_calibration_suggestion(panel, axes)
        assert panel.group('y', 'right') is previous and len(panel.axis_groups)==2
        first = next(w for w in caps if w['point_id']==point.point_id)
        assert apply_calibration_suggestion(panel, first, 1)
        assert point.error_pixel_lower == pytest.approx(166.5666, abs=.01)
        assert point.error == pytest.approx(.60, abs=.03)
        target = project.targets[0]
        fresh = Panel(bbox_analysis=panel.bbox_analysis)
        image = engine.get_analysis_image(target)
        items = _items_to_text(engine._ocr_page(image,target.page_no))
        engine._analyze_panel(image, items, BBox(*fresh.bbox_analysis),fresh,None,target=target,extract_points=False)
        assert [g.side for g in fresh.axis_groups if g.role=='y']==['right']


@pytest.fixture(scope='module')
def offline_ocr():
    from app.core.compute_manager import ComputeManager, GPUCapabilities
    from app.ocr.ocr_engine import get_ocr_engine
    return get_ocr_engine(ComputeManager('cpu', capabilities=GPUCapabilities()), {})


def test_local_plot_does_not_use_printed_bar_values_as_x(tmp_path, offline_ocr):
    from app.models.schemas import BBox
    from app.workbench.engine import _items_to_text
    from app.workbench.models import Panel
    with chart(24, tmp_path,offline_ocr) as (engine, project):
        target = project.targets[-1]
        panel = Panel(bbox_analysis=target.panels[0].bbox_analysis)
        image = engine.get_analysis_image(target)
        items = _items_to_text(engine._ocr_page(image,target.page_no))
        engine._analyze_panel(image, items, BBox(*panel.bbox_analysis),panel,None,target=target,extract_points=False)
        axis = panel.group('x')
        assert axis is None or not ({'15.08','12.47','16.89'} & {t.text for t in axis.ticks})


def test_distinct_scales_kept_with_printed_local_y_labels(tmp_path,offline_ocr):
    from app.workbench.calibration_recovery import review_saved_calibration, apply_calibration_suggestion
    from app.workbench.models import ExtractionTarget
    from app.workbench.printed_conditions import prepare_printed_conditions
    with chart(36,tmp_path,offline_ocr) as (engine,project):
        target = project.targets[0]
        before = [deepcopy(p.group('y').to_dict()) for p in target.panels]
        prepare_printed_conditions(project)
        review_saved_calibration(engine,project)
        assert before == [p.group('y').to_dict() for p in target.panels]
        for panel, expected in zip(target.panels,[('A','PNsat'),('D','GsH2O')]):
            values = [p.y_value for s in panel.series for p in s.points]
            warning = next(w for w in panel.warnings if w['code']=='PRINTED_PANEL_METRIC')
            assert apply_calibration_suggestion(panel,warning)
            assert (panel.label,panel.group('y').label) == expected
            assert [p.y_value for s in panel.series for p in s.points] == values
        fresh = ExtractionTarget.from_dict(target.to_dict())
        fresh.panels = []
        engine.analyze_target(fresh)
        left,right = sorted(fresh.panels,key=lambda p:p.bbox_analysis[0])
        assert max(t.value for t in left.group('y').ticks) == 20
        assert max(t.value for t in right.group('y').ticks) == pytest.approx(.4)
        assert not any(t.source.startswith('inherited') for t in right.group('y').ticks)
