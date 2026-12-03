"""Nine bounded offline checks. These are developer checks, not human UI evidence."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import threading
import time
import zipfile

import pytest
from PySide6.QtWidgets import QApplication, QInputDialog

from app.workbench.models import (AxisTick, DataPoint, ExtractionTarget, Panel,
                                  ReviewState, Series, WorkbenchProject)
from app.workbench.collection import (begin_collection, next_click_order, ordered_ticks,
    ordered_point_rows, reset_manual_controls, round_x_values)
from app.workbench.project_store import load_project, save_project_pair
from app.workbench.recalc import RecalcEngine, validate_axis_group

ROOT = Path(__file__).parents[1]
ARTIFACT = ROOT / '测试产物/开发回归/20261030_T1_R5'
SAVED = ARTIFACT / '2026-5 Martins T S et al.2026.sfeproj'


@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    import socket
    def deny(*a, **k):
        raise AssertionError('Network forbidden in these offline checks')
    monkeypatch.setattr(socket.socket, 'connect', deny)
    monkeypatch.setattr(socket, 'getaddrinfo', deny)


@pytest.fixture(scope='module')
def recovered():
    return load_project(SAVED)


def test_saved_history_restores_independent_values_without_writing_original(recovered):
    from app.workbench.history import replay_history, verify_history
    before_hash = hashlib.sha256(SAVED.read_bytes()).hexdigest()
    with zipfile.ZipFile(SAVED) as archive:
        raw = json.loads(archive.read('manifest.json'))
    original = raw['targets'][1]['panels'][0]
    assert len(raw['targets'][1]['panels']) == 1
    assert original['series'][0]['points'][0]['x_value'] < -3  # saved failure
    prior = replay_history(raw['operation_history'], through=103)['targets'][1]['panels'][0]
    expected = {p['point_id']: p for s in prior['series'] for p in s['points']}
    left, right = recovered.targets[1].panels
    left_points = {p.point_id: p for s in left.series for p in s.points}
    right_points = {p.point_id: p for s in right.series for p in s.points}
    assert left_points.keys() == expected.keys()
    assert not left_points.keys() & right_points.keys()
    assert len(left_points) + len(right_points) == sum(len(s['points']) for s in original['series'])
    for key, point in left_points.items():
        assert point.x_value == pytest.approx(expected[key]['x_value'])
        assert (point.pixel_x, point.pixel_y, point.y_value) == pytest.approx(
            (expected[key]['pixel_x'], expected[key]['pixel_y'], expected[key]['y_value']))
    before = deepcopy(left.to_dict())
    right = deepcopy(right)
    right.group('x').ticks[0].value += .1
    RecalcEngine().refit_axis_group(right.group('x')); RecalcEngine().recompute_panel(right)
    assert left.to_dict() == before
    verify_history(recovered)
    assert hashlib.sha256(SAVED.read_bytes()).hexdigest() == before_hash


def test_continuing_calibration_keeps_prior_group_and_explicit_edit_is_local(qapp, recovered, monkeypatch):
    from app.gui.pages.axis_page import AxisPage
    from tests.test_v4_review_b07_manual import make_page
    target = deepcopy(recovered.targets[1]); old = target.panels[0]
    pp = make_page(old); pp._target = target
    page = AxisPage(pp._engine); page.load_panel(target, old)
    prior = deepcopy(old.to_dict()); other = deepcopy(target.panels[1].to_dict())
    page.tabs.setCurrentIndex(0); page._delete_axis()
    new = page._panel
    assert new is not old and old.to_dict() == prior
    assert not new.group('x').ticks and not any(s.points for s in new.series)
    assert new.group('y').model_params == old.group('y').model_params
    monkeypatch.setattr(QInputDialog, 'getText', lambda *a, **k: ('0', True))
    page.btn_add_tick.setChecked(True); page._on_image_click(750, 700)
    assert len(new.group('x').ticks) == 1 and old.to_dict() == prior
    assert target.panels[1].to_dict() == other
    from types import SimpleNamespace
    from app.gui.workbench_window import WorkbenchWindow
    owner = SimpleNamespace(_active_target=target, _active_panel_index=target.panels.index(new),
        _switch_stage=lambda stage: None, flow=SimpleNamespace(set_step=lambda step: None),
        axis_page=page, _current_panel=lambda: target.panels[owner._active_panel_index],
        statusBar=lambda: SimpleNamespace(showMessage=lambda *a: None))
    WorkbenchWindow._enter_panel_stage(owner)
    assert page._panel is new  # returning to calibration must not jump to the first group
    page.load_panel(target, old)
    item = page._group_widgets[old.group('x').group_id]['table'].item(0, 2)
    untouched_new = deepcopy(new.to_dict())
    item.setText('0.1')
    assert old.group('x').ticks[0].value == .1
    assert new.to_dict() == untouched_new and target.panels[1].to_dict() == other
    from PySide6.QtCore import QCoreApplication, QEvent
    from app.gui.widgets.editable_table import EditableTable
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert len(page.tabs.findChildren(EditableTable)) == len(old.axis_groups)


def test_manual_defaults_off_on_new_and_reopen_without_losing_data(qapp, recovered):
    from app.gui.pages.axis_page import AxisPage
    from app.workbench.manual_stages import is_manual
    from tests.test_v4_review_b07_manual import make_page
    project = deepcopy(recovered)
    raw = [(deepcopy(p.axis_groups), deepcopy(p.series)) for t in project.targets for p in t.panels]
    reset_manual_controls(project)
    for index, (target, panel) in enumerate((t,p) for t in project.targets for p in t.panels):
        assert not is_manual(target, panel, 'calibration') and not is_manual(target, panel, 'points')
        assert (panel.axis_groups, panel.series) == raw[index]
    target = project.targets[1]; pp = make_page(target.panels[0]); pp.load_panel(target, target.panels[0])
    page = AxisPage(pp._engine); page.load_panel(target, target.panels[0])
    assert not pp.chk_manual.isChecked() and not page.chk_manual.isChecked()
    assert not page.btn_panel.isHidden()
    new = begin_collection(target, target.panels[0], ('x', 'y'))
    assert new.calibration_mode == new.point_mode == 'auto'


def test_tick_order_uses_pixels_for_auto_and_clicks_for_manual(recovered):
    x = deepcopy(recovered.targets[1].panels[1].group('x'))
    for order, tick in enumerate(reversed(x.ticks), 1):
        tick.click_order = order
    expected = [t.tick_id for t in reversed(x.ticks)]
    assert [t.tick_id for t in ordered_ticks(x.ticks)] == expected
    restored = type(x).from_dict(x.to_dict())
    assert [t.tick_id for t in ordered_ticks(restored.ticks)] == expected
    for tick in restored.ticks:
        tick.source = 'auto'; tick.click_order = None
    assert [t.pixel for t in ordered_ticks(restored.ticks)] == sorted(t.pixel for t in x.ticks)


def test_manual_point_order_in_panel_and_saved_rows(qapp, recovered):
    from tests.test_v4_review_b07_manual import make_page
    target = deepcopy(recovered.targets[1]); panel = begin_collection(target, target.panels[0])
    panel.collection.pop('needs_region', None)
    page = make_page(panel); page.load_panel(target, panel)
    page._add_mode = True
    page._add_data_point(800, 450)
    page._add_data_point(350, 420)
    page._add_data_point(600, 430)
    assert [p.pixel_x for _,p in page._ordered_rows()] == [800,350,600]
    restored = Panel.from_dict(panel.to_dict())
    rows = ordered_point_rows([(s,p) for s in restored.series for p in s.points])
    assert [p.pixel_x for _,p in rows] == [800,350,600]
    for _,p in rows:
        p.extra = {}; p.source = 'auto'
    assert [p.pixel_x for _,p in ordered_point_rows(rows)] == [350,600,800]


def test_real_pdf_new_region_calibrates_and_extracts_without_touching_other_groups(recovered):
    from app.workbench.engine import WorkbenchEngine
    project = deepcopy(recovered); target = project.targets[1]
    before = [deepcopy(p.to_dict()) for p in target.panels]
    from app.core.compute_manager import ComputeManager
    from app.ocr.ocr_engine import get_ocr_engine
    compute = ComputeManager(mode='cpu')
    engine = WorkbenchEngine(ocr_provider=lambda: get_ocr_engine(compute, {}))
    engine._llm_config_provider = lambda: None
    # Reuse the same real OCR evidence if only downstream grouping code changes.
    from app.ocr.ocr_result import OCRPageResult, OCRItem
    from app.models.schemas import BBox
    actual_ocr = engine._ocr_page
    def cached_ocr(image, page_no):
        digest = hashlib.sha256(image.tobytes()).hexdigest()
        cache = ARTIFACT / ('real_ocr_' + digest + '.json')
        if cache.exists():
            data = json.loads(cache.read_text(encoding='utf8'))
            return OCRPageResult(page=page_no, engine=data['engine'], items=[
                OCRItem(text=i['text'],raw_text=i['raw_text'],confidence=i['confidence'],
                        bbox=BBox(*i['bbox']), page=page_no) for i in data['items']])
        result = actual_ocr(image,page_no)
        cache.write_text(json.dumps({'sha256':digest,'engine':result.engine,'items':[
            {'text':i.text,'raw_text':i.raw_text,'confidence':i.confidence,
             'bbox':[i.bbox.x1,i.bbox.y1,i.bbox.x2,i.bbox.y2]} for i in result.items]},
            ensure_ascii=False,indent=2),encoding='utf8')
        return result
    engine._ocr_page = cached_ocr
    engine.load_document(ROOT.parent / 'ACP文献/高亮标记PDF/2026-5 Martins T S et al.2026.pdf')
    try:
        new = engine.add_manual_panel(target, (70, 1180, 1065, 1900), '新框选')
        engine.calibrate_added_panel(target, new)
        (ARTIFACT/'new_region_calibration.json').write_text(json.dumps(new.to_dict(),ensure_ascii=False,indent=2),encoding='utf8')
        assert validate_axis_group(new.group('x'))[0]
        assert validate_axis_group(new.group('y'))[0]
        assert new.calibration_mode == new.point_mode == 'auto'
        result = engine._reextract_panel(target, new, engine.get_analysis_image(target))
        assert result and any(s.points for s in new.series)
        (ARTIFACT/'new_region_result.json').write_text(json.dumps(new.to_dict(),ensure_ascii=False,indent=2),encoding='utf8')
        x1,y1,x2,y2 = new.plot_bbox_analysis
        for series in new.series:
            for point in series.points:
                assert x1 <= point.pixel_x <= x2 and y1 <= point.pixel_y <= y2
                assert -.1 <= point.x_value <= 3.1 and .14 <= point.y_value <= .5
                check = deepcopy(point); engine.recalc.recompute_point(check, new.group('x'), new.group('y'))
                assert point.x_value == pytest.approx(check.x_value)
                assert point.y_value == pytest.approx(check.y_value)
        assert [p.to_dict() for p in target.panels[:-1]] == before
        (ARTIFACT/'new_region_result.json').write_text(json.dumps(new.to_dict(),ensure_ascii=False,indent=2),encoding='utf8')
    finally:
        engine.document.close()


def test_worker_is_off_gui_thread_and_stale_result_cannot_overwrite(qapp, recovered, monkeypatch):
    from app.gui.panel_jobs import PanelJobs, apply_panel_result
    from app.workbench.engine import WorkbenchEngine
    project = deepcopy(recovered); target = project.targets[1]; panel = target.panels[0]
    before = deepcopy(panel.to_dict()); sibling = deepcopy(target.panels[1].to_dict())
    thread_ids = []; entered = threading.Event(); release = threading.Event()
    def work(engine, target, candidate, image):
        thread_ids.append(threading.get_ident()); entered.set(); release.wait(2)
        candidate.label = 'background result'
        candidate.series[0].points.append(DataPoint(review_state=ReviewState.AUTO_PASSED))
        return True
    monkeypatch.setattr(WorkbenchEngine,'_reextract_panel',work)
    monkeypatch.setattr(WorkbenchEngine,'get_analysis_image',lambda *a: None)
    jobs = PanelJobs(); results = []; jobs.finished.connect(results.append)
    engine = WorkbenchEngine()
    start = time.perf_counter(); assert jobs.submit(project,target,panel,engine,'extract')
    assert time.perf_counter()-start < .5 and entered.wait(1)
    panel.label = 'human edit'; release.set()
    deadline = time.monotonic()+3
    while not results and time.monotonic()<deadline:
        qapp.processEvents(); time.sleep(.005)
    assert results[0]['candidate'].series[0].points[-1].review_state == ReviewState.FORCED_REVIEW
    assert results and thread_ids == [thread_ids[0]] and thread_ids[0] != threading.get_ident()
    assert not apply_panel_result(project,results[0]) and panel.label == 'human edit'
    panel.label = before['label']
    original_bbox = target.bbox_pt
    target.bbox_pt = (1,2,3,4)
    assert not apply_panel_result(project,results[0])
    target.bbox_pt = original_bbox
    panel.label = before['label']
    assert apply_panel_result(project,results[0]) and panel.label == 'background result'
    assert target.panels[1].to_dict() == sibling


def test_x_rounding_preserves_pixels_y_other_groups_and_saved_excel(recovered, tmp_path):
    from openpyxl import load_workbook
    project = deepcopy(recovered); panel = project.targets[1].panels[1]
    other = deepcopy(project.targets[1].panels[0].to_dict())
    points = [p for s in panel.series for p in s.points]
    before = [(p.pixel_x,p.pixel_y,p.y_value) for p in points]
    expected = [float(int(p.x_value+.5)) for p in points]
    assert round_x_values(panel) == len(points)
    assert [(p.pixel_x,p.pixel_y,p.y_value) for p in points] == before
    assert [p.x_value for p in points] == expected
    RecalcEngine().recompute_panel(panel)
    assert [p.x_value for p in points] == expected
    assert project.targets[1].panels[0].to_dict() == other
    path = tmp_path/'round.sfeproj'; save_project_pair(project,path)
    restored = load_project(path); actual = [p.x_value for s in restored.targets[1].panels[1].series for p in s.points]
    assert actual == expected
    wb = load_workbook(path.with_suffix('.xlsx'), data_only=True)
    assert wb.sheetnames == ['Sheet1']
    rows = list(wb.active.values); header = rows[3]
    x_column = header.index('x')
    y_column = next(i for i,name in enumerate(header) if name and
                    f'子图 {panel.label} left 待确认指标 (' in name)
    exported = [row[x_column] for row in rows[4:] if row[y_column] is not None]
    ordered = ordered_point_rows([(s,p) for s in panel.series for p in s.points])
    assert exported == [p.x_value for _,p in ordered]


def test_all_targets_panels_and_table_accumulate_in_one_sheet(recovered, tmp_path):
    from openpyxl import load_workbook
    project = deepcopy(recovered)
    table = ExtractionTarget(kind='table',table_cells=[{'row':r,'col':c,'text':value} for r,row in enumerate([['observed-table','measure'],['saved-row','17.25']]) for c,value in enumerate(row)])
    project.targets.append(table)
    before = [(t.target_id, [p.to_dict() for p in t.panels]) for t in project.targets]
    path = tmp_path/'all.sfeproj'; save_project_pair(project,path)
    restored = load_project(path)
    assert len(restored.targets)==len(project.targets)
    assert [[p.panel_id for p in t.panels] for t in restored.targets] == [[p.panel_id for p in t.panels] for t in project.targets]
    assert [(t.target_id,[p.to_dict() for p in t.panels]) for t in project.targets] == before
    wb = load_workbook(path.with_suffix('.xlsx'),data_only=True)
    assert wb.sheetnames==['Sheet1']
    rows=list(wb.active.iter_rows(values_only=True))
    assert any('saved-row' in row for row in rows)
    assert len(rows) >= sum(len(s.points) for t in project.targets for p in t.panels for s in p.series)
