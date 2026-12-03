"""Ten bounded offline checks. Fixed responses do not prove model accuracy."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import json
import os
import socket
import uuid

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import numpy as np
import pytest
from PySide6.QtCore import QRectF
from PySide6.QtWidgets import QApplication, QMainWindow, QInputDialog

from app.workbench.engine import WorkbenchEngine
from app.workbench.models import WorkbenchProject, ExtractionTarget, Panel, AxisGroup, AxisTick, Series, DataPoint
from app.workbench.project_store import load_project, save_project
from app.gui.pages.axis_page import AxisPage
from app.gui.workbench_window import WorkbenchWindow

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / '测试产物/开发回归/20261106_定标范围与单图救援'
CONFIG = dict(enabled=True, base_url='https://invalid.local', model='offline-vision')


@pytest.fixture
def tmp_path(request):
    path = ROOT / '.tmp/axis_scope_tests' / (request.node.name + '_' + uuid.uuid4().hex[:8])
    path.mkdir(parents=True)
    return path


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(socket.socket, 'connect', lambda *a, **k: pytest.fail('network prohibited'))
    monkeypatch.setattr(QInputDialog, 'getText', lambda *a, **k: ('新子图 1', True))


@pytest.fixture(scope='session')
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def ui(app):
    windows = []
    def make(project):
        target, panel = project.targets[0], project.targets[0].panels[0]
        engine = WorkbenchEngine()
        engine._llm_config_provider = lambda: CONFIG
        # UI/contract checks use a neutral canvas in the real saved coordinate frame.
        target._analysis_image = np.full((int(panel.bbox_analysis[3])+1, int(panel.bbox_analysis[2])+1, 3), 255, np.uint8)
        win = QMainWindow()
        page = AxisPage(engine)
        page._history_project_provider = lambda: project
        win.setCentralWidget(page)
        page.load_panel(target, panel, restore_snapshot=True)
        windows.append(win)
        return page, engine, target, panel
    yield make
    for win in windows:
        win.close()
        win.deleteLater()
    app.processEvents()


def paper(number):
    return load_project(next((EVIDENCE / '原始工程').glob(f'2026-{number} *.sfeproj')))


def scene():
    engine = WorkbenchEngine()
    groups = [AxisGroup(role=r, side=s, ticks=[AxisTick(pixel=p, value=v, text=str(v))
              for p, v in ((20, 0), (100, 10))]) for r, s in [('x', 'bottom'), ('y', 'left')]]
    for group in groups:
        engine.recalc.refit_axis_group(group)
    panel = Panel(bbox_analysis=(0, 0, 120, 120), plot_bbox_analysis=(20, 20, 100, 100),
        isolation_bbox=(20, 20, 100, 100), axis_groups=groups,
        series=[Series(axis_group_id=groups[1].group_id, name='A', points=[
            DataPoint(pixel_x=50, pixel_y=50, x_value=3.75, y_value=3.75)])])
    target = ExtractionTarget(panels=[panel])
    return WorkbenchProject(targets=[target])


def fake_window(project, page, target, panel):
    jobs = []
    shown = []
    win = SimpleNamespace(project=project, axis_page=page, _active_target=target,
        _current_panel=lambda: panel, _engine=page._engine,
        _retire_target_jobs=lambda t: None, _show_points=lambda *args: shown.append(args),
        _panel_jobs=SimpleNamespace(submit=lambda *args, **kwargs: jobs.append(args[4]) or True),
        statusBar=lambda: SimpleNamespace(showMessage=lambda *args: None))
    return win, jobs, shown


def test_01_empty_y_accepts_range_without_recognition_or_data_change(ui, monkeypatch):
    project = paper(2)
    page, engine, target, panel = ui(project)
    before = deepcopy(panel.to_dict())
    monkeypatch.setattr(engine, '_reextract_panel', lambda *a: pytest.fail('confirm must not extract'))
    tasks = []
    page.panel_analysis_requested.connect(lambda *a: tasks.append('ocr'))
    page.model_calibration_requested.connect(lambda *a: tasks.append('model'))
    rect = QRectF(*project.view_state['pending_crop'])
    page.action_isolation.trigger()
    page._on_crop_edited(rect)
    page.btn_confirm_secondary_region.click()
    assert page._pending_crop_rect is None
    assert tuple(panel.isolation_bbox) == (rect.x(), rect.y(), rect.right(), rect.bottom())
    assert panel.collection['range_reextract_pending'] is True
    assert panel.to_dict()['axis_groups'] == before['axis_groups']
    assert panel.to_dict()['series'] == before['series'] and not tasks
    page.btn_model_calibrate.click()
    assert tasks == ['model']


def test_02_restored_draft_is_visible_cancellable_and_blocks_switching(ui):
    project = paper(2)
    page, engine, target, panel = ui(project)
    before = deepcopy(panel.to_dict())
    page.restore_pending_crop(QRectF(*project.view_state['pending_crop']))
    assert not page.btn_confirm_crop.isChecked()
    assert not page.allow_scope_change()
    assert '未' in page.region_status.text()
    assert page.btn_cancel_crop.isEnabled()
    page._set_manual_calibration(True)
    assert page._pending_crop_rect is not None and panel.to_dict() == before
    page.btn_cancel_crop.click()
    assert page.allow_scope_change() and page._pending_crop_rect is None
    assert page.btn_confirm_crop.isEnabled() and not page.btn_confirm_crop.isChecked() and panel.to_dict() == before


def test_03_rescue_only_creates_clean_panel_after_confirmation(ui):
    project = paper(2)
    page, engine, target, original = ui(project)
    before = deepcopy(original.to_dict())
    tasks = []
    page.panel_analysis_requested.connect(lambda *a: tasks.append(a))
    page._start_manual_panel()
    page._on_manual_panel_selected(0, 0, 1000, 650)
    assert target.panels == [original]
    assert page.btn_confirm_secondary_region.text() == '确认新增子图'
    page.chk_labels.click()
    assert page.btn_confirm_secondary_region.isEnabled()
    page.btn_confirm_secondary_region.click()
    new = target.panels[-1]
    assert new is not original and original.to_dict() == before and not tasks
    assert tuple(new.bbox_analysis) == (0, 0, 1000, 650)
    assert not any(s.points for s in new.series)
    assert all(not g.ticks and g.manual_model_type is None for g in new.axis_groups)
    assert new.collection['single_panel_rescue'] and not new.collection.get('needs_region')
    assert new.collection['range_reextract_pending']
    page._request_ocr_calibration()
    assert len(tasks) == 1


def test_04_shared_x_uses_local_tick_positions_and_other_panel_y_is_rejected(ui, monkeypatch):
    import app.vlm.model_calibration as model
    project = paper(2)
    page, engine, target, old = ui(project)
    page._start_manual_panel()
    page._on_manual_panel_selected(0, 0, 1000, 650)
    page.btn_confirm_secondary_region.click()
    panel = target.panels[-1]
    x, y = panel.group('x'), panel.group('y')
    assert model._axis_crop(engine.get_analysis_image(target), panel, y)[0] == (0, 0, 1000, 650)
    captured = []
    labels = ['PC 546', 'RP', 'PC 107', 'FC', 'PO']
    class Resolver:
        def _chat_json(self, prompt, **kwargs):
            captured.append(json.loads(prompt.split('<context>')[1].split('</context>')[0]))
            return dict(axis_id=x.group_id, role='x', side='bottom', complete=True, axis_type='category',
                ticks=[dict(text=label, axis_pixel=px, tick_position=[px, 630]) for px, label in zip((250, 400, 550, 700, 850), labels)])
    monkeypatch.setattr(model, 'build_resolver', lambda *a, **k: Resolver())
    candidate = model.recalibrate_axes(target, panel, engine, CONFIG, [x.group_id])
    assert [t.text for t in candidate.group('x').ticks] == labels
    assert captured[0]['panel_bbox'] == [0, 0, 1000, 650]
    wrong = dict(axis_id=y.group_id, role='y', side='left', complete=True, axis_type='linear',
        ticks=[dict(text=str(v), axis_pixel=px, tick_position=[1400, px]) for v, px in ((0, 600), (25, 60))])
    with pytest.raises(ValueError, match='子图|归属|轴区'):
        model._read_ticks(wrong, y, panel, engine.get_analysis_image(target))
    assert not panel.group('x').ticks
    edge = dict(axis_id=x.group_id, role='x', side='bottom', complete=True, axis_type='category',
        ticks=[dict(text=label, axis_pixel=px, tick_position=[px, 630]) for label, px in (('A', 1), ('B', 500))])
    monkeypatch.setattr(model, '_detect_axis_tick_lines', lambda *args: [-3, 500])
    with pytest.raises(ValueError, match='越界'):
        model._read_ticks(edge, x, panel, engine.get_analysis_image(target))


def test_05_explicit_range_extraction_is_atomic_and_preserves_manual_error(ui, monkeypatch):
    from app.gui.panel_jobs import PanelJobs, apply_panel_result
    import app.gui.panel_jobs as jobs_module
    project = scene()
    page, engine, target, panel = ui(project)
    protected = deepcopy(panel.series[0].points[0])
    protected.point_id += '-manual'
    protected.source = 'manual'
    protected.y_value, protected.error = 88, 7
    protected.manual_fields = ['y_value', 'error']
    panel.series.append(Series(name='人工', axis_group_id=panel.group('y').group_id, points=[protected]))
    page.action_isolation.trigger()
    page._on_crop_edited(QRectF(25, 25, 70, 70))
    page.btn_confirm_secondary_region.click()
    before = deepcopy(panel.to_dict())
    monkeypatch.setattr(engine, '_reextract_panel', lambda *args: False)
    with pytest.raises(ValueError):
        engine.extract_panel_range(target, panel)
    assert panel.to_dict() == before
    # Real merge/history, controlled detector output. It cannot alter the live panel until commit.
    def detected(self, owner, candidate, image):
        candidate.series[0].points[0].pixel_x = 65
        owner.chart_type = 'bar'
        return True
    monkeypatch.setattr(WorkbenchEngine, '_reextract_panel', detected)
    monkeypatch.setattr('app.workbench.v4_pipeline.post_process_panel', lambda candidate, **k: {})
    queue = []
    monkeypatch.setattr(jobs_module.threading, 'Thread', lambda *, target, **k: SimpleNamespace(start=lambda: queue.append(target)))
    jobs = PanelJobs()
    results = []
    jobs.finished.connect(results.append)
    assert jobs.submit(project, target, panel, engine, 'extract_range')
    queue.pop()()
    result = results.pop()
    assert panel.to_dict() == before
    original_type = target.chart_type
    target.chart_type = 'human-edited-type'
    assert not apply_panel_result(project, result)
    assert panel.to_dict() == before
    target.chart_type = original_type
    assert apply_panel_result(project, result)
    assert not panel.collection.get('range_reextract_pending')
    assert panel.series[-1].points[0].to_dict() == protected.to_dict()
    assert target.chart_type == 'bar' and panel.series[0].points[0].pixel_x == 65


def test_06_manual_calibration_still_dispatches_automatic_range_extraction(ui):
    project = scene()
    page, engine, target, panel = ui(project)
    panel.calibration_mode, panel.point_mode = 'manual', 'auto'
    page.action_isolation.trigger()
    page._on_crop_edited(QRectF(25, 25, 70, 70))
    page.btn_confirm_secondary_region.click()
    assert tuple(panel.bbox_analysis) == (0, 0, 120, 120)
    assert page.btn_confirm.text() == '按新范围重新取点'
    win, calls, shown = fake_window(project, page, target, panel)
    WorkbenchWindow._axis_confirmed(win)
    assert calls == ['extract_range'] and not shown


def test_07_manual_and_explicitly_emptied_points_never_regenerate_on_confirm(ui, monkeypatch):
    project = scene()
    page, engine, target, panel = ui(project)
    panel.point_mode = 'manual'
    panel.collection['points_user_emptied'] = True
    panel.series[0].points.clear()
    page.action_isolation.trigger()
    page._on_crop_edited(QRectF(25, 25, 70, 70))
    page.btn_confirm_secondary_region.click()
    assert page.btn_confirm.text() == '进入取点页'
    win, calls, shown = fake_window(project, page, target, panel)
    WorkbenchWindow._axis_confirmed(win)
    assert not calls and shown and not panel.series[0].points
    assert panel.collection['points_user_emptied']
    calibrated = deepcopy(panel.axis_groups)
    old_y_id = panel.group('y').group_id
    panel.group('y').label, panel.group('y').unit = '人工轴标题', '自定单位'
    panel.group('y').manual_model_type = 'linear'
    for group in panel.axis_groups:
        group.ticks.clear()
    monkeypatch.setattr(engine, '_pdf_text_items', lambda *args: [object(), object(), object()])
    monkeypatch.setattr(engine, '_analyze_panel', lambda image, items, box, candidate, *a, **k:
                        candidate.axis_groups.extend(deepcopy(calibrated)))
    engine.calibrate_added_panel(target, panel)
    assert panel.point_mode == 'manual' and not panel.series[0].points
    assert (panel.group('y').group_id, panel.group('y').label, panel.group('y').unit,
            panel.group('y').manual_model_type) == (old_y_id, '人工轴标题', '自定单位', 'linear')


def test_08_draft_invalidates_late_work_and_undo_save_reopen_keep_values(ui, monkeypatch, tmp_path):
    from app.gui.panel_jobs import PanelJobs, apply_panel_result
    import app.gui.panel_jobs as jobs_module
    from app.workbench.session_undo import SessionUndo
    from app.io.exporter import export_paper_workbook
    project = paper(3)
    page, engine, target, panel = ui(project)
    baseline = deepcopy(panel.to_dict())
    context = dict(stage='axis', target_id=target.target_id, panel_id=panel.panel_id)
    undo = SessionUndo(project, lambda: dict(context), lambda: None)
    queue = []
    monkeypatch.setattr(jobs_module.threading, 'Thread', lambda *, target, **k: SimpleNamespace(start=lambda: queue.append(target)))
    jobs = PanelJobs()
    page.region_edit_started.connect(lambda t, p: jobs.invalidate(t, p))
    monkeypatch.setattr(WorkbenchEngine, 'calibrate_added_panel', lambda self, t, p: setattr(p, 'title', 'late'))
    results = []
    jobs.finished.connect(results.append)
    assert jobs.submit(project, target, panel, engine, 'calibrate')
    box = panel.isolation_bbox or panel.plot_bbox_analysis or panel.bbox_analysis
    page.action_isolation.trigger()
    page._on_crop_edited(QRectF(box[0]+1, box[1]+1, box[2]-box[0]-2, box[3]-box[1]-2))
    queue.pop()()
    assert not apply_panel_result(project, results.pop())
    assert page._pending_crop_rect is not None
    page.btn_confirm_secondary_region.click()
    confirmed = deepcopy(panel.to_dict())
    assert confirmed['series'] == baseline['series']
    restored = load_project(save_project(project, tmp_path / 'range.sfeproj'))
    assert restored.targets[0].panels[0].to_dict() == confirmed
    xlsx = tmp_path / 'range.xlsx'
    export_paper_workbook(restored, xlsx)
    assert xlsx.exists()
    from openpyxl import load_workbook
    baseline_project = deepcopy(project)
    baseline_project.targets[0].panels[0] = Panel.from_dict(baseline)
    reference_xlsx = tmp_path / 'baseline.xlsx'
    export_paper_workbook(baseline_project, reference_xlsx)
    current_book, baseline_book = load_workbook(xlsx, data_only=True), load_workbook(reference_xlsx, data_only=True)
    assert list(current_book.worksheets[0].values) == list(baseline_book.worksheets[0].values)
    current_book.close()
    baseline_book.close()
    page._start_manual_panel()
    page._on_manual_panel_selected(1, 1, 80, 80)
    page.btn_confirm_secondary_region.click()
    undo.undo()
    assert len(target.panels) == len(restored.targets[0].panels)
    undo.undo()
    assert target.panels[0].to_dict() == baseline


def normal_project(number, ui, tmp_path):
    project = paper(number)
    page, engine, target, panel = ui(project)
    baseline = [t.to_dict() for t in project.targets]
    win, calls, shown = fake_window(project, page, target, panel)
    WorkbenchWindow._axis_confirmed(win)
    assert shown and not calls
    assert [t.to_dict() for t in project.targets] == baseline
    restored = load_project(save_project(project, tmp_path / f'normal{number}.sfeproj'))
    assert [t.to_dict() for t in restored.targets] == baseline


def test_09_project_three_normal_entry_and_measurements_unchanged(ui, tmp_path):
    normal_project(3, ui, tmp_path)


def test_10_project_four_normal_entry_and_measurements_unchanged(ui, tmp_path):
    normal_project(4, ui, tmp_path)
