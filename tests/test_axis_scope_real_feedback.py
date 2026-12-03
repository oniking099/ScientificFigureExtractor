"""Six bounded developer checks on the user's failed PDF; not human/model acceptance.

Only the external model transport is replaced. Qt mouse events, full workbench,
PDF rendering/geometry, worker, history, saving and numerical fitting stay real.
"""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from copy import deepcopy
import json
from pathlib import Path
import socket
import threading
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QMessageBox
from app.core.config_manager import ConfigManager
from app.gui.workbench_window import WorkbenchWindow
from app.io.document import Document
from app.workbench.project_store import load_project, save_project
from app.workbench.history import checkpoint
from app.semantics.llm_resolver import LLMResolver

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / '测试产物/问题分析/20261106_范围救援人工失败复核'
ARTIFACTS = ROOT / '测试产物/开发回归/20261107_范围与模型定标二次修复'
# Independent coordinates read from original PDF stroke paths, not this adapter.
XS = [271.870, 426.108, 580.068, 733.742, 887.984]
YS = [618.637, 511.768, 404.619, 297.753, 190.319, 83.452]
LABELS = ['PC 546', 'RP', 'PC 107', 'FC', 'PO']


def pump_until(predicate):
    deadline = time.monotonic() + 8
    while not predicate() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(.01)
    assert predicate(), 'local worker did not complete'


@pytest.fixture
def win(tmp_path, monkeypatch):
    monkeypatch.setattr(socket.socket, 'connect', lambda *a, **k: pytest.fail('network prohibited'))
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('offline')))
    monkeypatch.setattr(LLMResolver, '_chat', lambda *a, **k: None)
    app = QApplication.instance() or QApplication([])
    config = ConfigManager(ROOT / 'config/default.yaml', tmp_path / 'user.yaml')
    config.save_user_section('llm', dict(enabled=True, base_url='https://offline.invalid',
        model='offline-fixture', api_key='NEVER_ARCHIVE_THIS_KEY', supports_vision=True))
    window = WorkbenchWindow(SimpleNamespace(config=config, compute=None), automation=True)
    window.project._session_undo.close()
    window.project = load_project(next(EVIDENCE.glob('*.sfeproj')))
    pdf = tmp_path / 'original.pdf'
    pdf.write_bytes(window.project.source_document_bytes)
    window.project.document_path = str(pdf)
    checkpoint(window.project, 'developer.fixture.source', 'system')
    window._document = window._engine.document = Document(pdf)
    window._project_file_path = tmp_path / 'working.sfeproj'
    window._attach_session_undo()
    target = window.project.targets[0]
    window._select_panel(target, 0)
    window._switch_stage('axis')
    window.axis_page.load_panel(target, target.panels[0], restore_snapshot=True)
    window.resize(1500, 950)
    window.show()
    app.processEvents()
    yield window
    window.project._session_undo.close()
    window._document.close()
    window.hide()
    window.deleteLater()
    app.processEvents()


def mouse(page, kind, scene, button, buttons):
    pos = QPointF(page.image_view.mapFromScene(QPointF(*scene)))
    QApplication.sendEvent(page.image_view.viewport(), QMouseEvent(
        kind, pos, pos, button, buttons, Qt.NoModifier))
    QApplication.processEvents()


def press(page, scene):
    mouse(page, QEvent.MouseButtonPress, scene, Qt.LeftButton, Qt.LeftButton)


def move(page, scene):
    mouse(page, QEvent.MouseMove, scene, Qt.NoButton, Qt.LeftButton)


def release(page, scene):
    mouse(page, QEvent.MouseButtonRelease, scene, Qt.LeftButton, Qt.NoButton)


def rescue(win):
    page = win.axis_page
    page.btn_new_panel.click()
    press(page, (20, 10)); move(page, (995, 638)); release(page, (995, 638))
    assert page.btn_confirm_secondary_region.isEnabled()
    page.btn_confirm_secondary_region.click()
    QApplication.processEvents()
    return win._current_panel()


def response(context, role=None):
    role = role or context['role']
    ox, oy = context['crop_box'][:2]
    rows = []
    for pixel, label in zip(XS if role == 'x' else YS, LABELS if role == 'x' else map(str, range(0, 30, 5))):
        position = [pixel-ox, 618.637-oy] if role == 'x' else [194.891-ox, pixel-oy]
        label_box = [pixel-55, 1234, pixel+55, 1270] if role == 'x' else [145-ox, pixel-16-oy, 185-ox, pixel+16-oy]
        rows.append(dict(text=label, axis_pixel=position[0 if role == 'x' else 1],
            tick_position=position, label_bbox=label_box, label_space='context' if role == 'x' else 'axis_crop'))
    return dict(axis_id=context['axis_id'], role=role, side=context['side'], complete=True,
        coordinate_space='axis_crop', axis_type='category' if role == 'x' else 'linear',
        axis_line=([[194.891-ox, 618.637-oy], [964.962-ox, 618.637-oy]] if role == 'x' else
                   [[194.891-ox, 40.875-oy], [194.891-ox, 618.637-oy]]), ticks=rows, conflict='', reason='')


def transport(monkeypatch, transform=lambda data: data, entered=None, release_event=None):
    def chat(self, prompt, **kwargs):
        context = json.loads(prompt.split('<context>')[1].split('</context>')[0])
        assert len(kwargs['image_png']) == 2
        if entered:
            entered.set()
            assert release_event.wait(8), 'test did not release transport'
        return transform(response(context))
    monkeypatch.setattr(LLMResolver, '_chat_json', chat)


def run_job(win):
    results = []
    win._panel_jobs.finished.connect(results.append)
    win.axis_page.btn_model_calibrate.click()
    pump_until(lambda: bool(results))
    QApplication.processEvents()
    return results[-1]


def test_01_real_range_confirm_cancel_save_preserves_measurements(win, tmp_path):
    page, panel = win.axis_page, win._current_panel()
    before = deepcopy(panel.to_dict())
    assert page.scope_boundary.rect().width() == pytest.approx(1948)
    corner = page._crop_rect_item.rect().bottomRight()
    start, end = (corner.x(), corner.y()), (corner.x()-80, corner.y()-60)
    page.action_isolation.trigger()
    press(page, start); move(page, end); release(page, end)
    assert page.has_pending_region() and '定标对象' in page.region_status.text()
    page.btn_cancel_crop.click()
    assert panel.to_dict() == before and not win.project._session_undo.can_undo
    page.action_isolation.trigger()
    press(page, start); move(page, end); release(page, end)
    expected = page._pending_crop_rect
    page.btn_confirm_secondary_region.click()
    assert tuple(panel.isolation_bbox) == pytest.approx((expected.x(), expected.y(), expected.right(), expected.bottom()))
    assert panel.to_dict()['axis_groups'] == before['axis_groups']
    assert panel.to_dict()['series'] == before['series']
    saved = load_project(save_project(win.project, tmp_path / 'scope.sfeproj'))
    assert saved.targets[0].panels[0].to_dict() == panel.to_dict()


def test_02_full_window_scope_guard_and_clean_rescue(win, monkeypatch):
    page, target, original = win.axis_page, win._active_target, win._current_panel()
    before = deepcopy(original.to_dict())
    monkeypatch.setattr(LLMResolver, '_chat_json', lambda *a, **k: pytest.fail('merged scope must not call model'))
    page.btn_model_calibrate.click()
    assert '多个坐标系' in page.model_calibration_status.text()
    assert page.btn_view_existing.isEnabled()
    page.btn_view_existing.click()
    assert win.stack.currentWidget() is win.points_page and original.to_dict() == before
    win._switch_stage('axis')
    page.btn_new_panel.click(); page.btn_cancel_crop.click()
    assert len(target.panels) == 1 and original.to_dict() == before
    panel = rescue(win)
    assert win.axis_page._panel is panel and len(target.panels) == 2
    assert original.to_dict() == before and not any(s.points for s in panel.series)
    assert all(not g.ticks and g.manual_model_type is None for g in panel.axis_groups)
    assert page.btn_ocr.isVisible() and page.btn_ocr.isEnabled()
    assert page.scope_boundary.rect().width() < 1000


def test_03_real_pdf_rejects_saved_wrong_accepts_independent_ticks_and_shared_x(win, monkeypatch):
    from app.vlm.model_calibration import _read_ticks, recalibrate_axes
    from app.vlm.axis_evidence import AxisEvidence
    target, old, engine = win._active_target, win._current_panel(), win._engine
    image = engine.get_analysis_image(target)
    bad = deepcopy(old.collection['model_calibration']['axes'][0]['response'])
    with pytest.raises(ValueError, match='坐标系|证据|短线|轴线|坐标'):
        _read_ticks(bad, old.group('x'), old, image, evidence=AxisEvidence(target, old, image, engine.document))
    panel = rescue(win)
    transport(monkeypatch)
    before = deepcopy(panel.to_dict())
    out = recalibrate_axes(target, panel, engine, win._ctx.config.get('llm'), [g.group_id for g in panel.axis_groups])
    assert panel.to_dict() == before

    # Real plot annotation at the same height is not a left-axis tick label.
    def wrong_label_side(data):
        if data['role'] == 'y':
            box = panel.bbox_analysis
            ox, oy = int(box[0]), int(box[1])
            data['ticks'][-1]['label_bbox'] = [650-ox, 65-oy, 800-ox, 100-oy]
        return data
    review_gaps = []
    transport(monkeypatch, wrong_label_side)
    try:
        recalibrate_axes(target, panel, engine, win._ctx.config.get('llm'), [panel.group('y').group_id])
    except ValueError:
        pass
    else:
        review_gaps.append('wrong-side plot annotation accepted as left tick label')
    def tight_zero(data):
        if data['role'] == 'y':
            import cv2
            import numpy as np
            gray = cv2.cvtColor(image[602:635,145:185], cv2.COLOR_BGR2GRAY)
            yy,xx = np.where(gray < 160)
            ox,oy = int(panel.bbox_analysis[0]),int(panel.bbox_analysis[1])
            data['ticks'][0]['label_bbox'] = [145+int(xx.min())-ox,602+int(yy.min())-oy,
                146+int(xx.max())-ox,603+int(yy.max())-oy]
        return data
    transport(monkeypatch, tight_zero)
    try:
        recalibrate_axes(target, panel, engine, win._ctx.config.get('llm'), [panel.group('y').group_id])
    except ValueError as exc:
        review_gaps.append('correct tight zero rejected: ' + str(exc))
    assert not review_gaps, review_gaps
    assert panel.to_dict() == before
    assert [t.pixel for t in out.group('x').ticks] == pytest.approx(XS, abs=.02)
    assert [t.text for t in out.group('x').ticks] == LABELS
    assert sorted(t.pixel for t in out.group('y').ticks) == pytest.approx(sorted(YS), abs=.02)
    assert out.group('y').fit_error['r2'] >= .999
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    (ARTIFACTS / '真实PDF刻度证据.json').write_text(json.dumps(dict(
        evidence_kind='developer fixed-response contract, NOT online-model or human acceptance',
        source=str(next(EVIDENCE.glob('*.sfeproj'))), page=4, figure='Fig.1(a)',
        panel_bbox=list(panel.bbox_analysis), independent_x=XS, independent_y=YS,
        accepted_axes=[g.to_dict() for g in out.axis_groups],
        original_wrong_response=bad, model_report=out.collection['model_calibration'],
        original_panel_unchanged=panel.to_dict() == before), ensure_ascii=False, indent=2), encoding='utf8')
    def wrong_y(data):
        if data['role'] == 'y':
            for tick in data['ticks']:
                tick['tick_position'][0] += 920
        return data
    transport(monkeypatch, wrong_y)
    with pytest.raises(ValueError, match='子图|证据|短线|轴线'):
        recalibrate_axes(target, panel, engine, win._ctx.config.get('llm'), [panel.group('y').group_id])
    assert panel.to_dict() == before


def test_04_visible_scope_single_axis_feedback_and_atomic_all_axes(win, monkeypatch):
    panel = rescue(win)
    page = win.axis_page
    assert '当前轴' in page.model_scope.currentText() and 'X' in page.model_scope.currentText()
    transport(monkeypatch)
    result = run_job(win)
    assert result.get('success') and panel.group('x').ticks and not panel.group('y').ticks
    assert 'X' in page.model_calibration_status.text() and 'Y' in page.model_calibration_status.text()
    assert '待定标' in page.model_calibration_status.text()
    win.grab().save(str(ARTIFACTS / '离屏开发预览_单轴完成.png'))
    win.resize(1100,800)
    QApplication.processEvents()
    win.grab().save(str(ARTIFACTS / '离屏开发预览_窄窗口.png'))
    win.resize(1500,950)
    QApplication.processEvents()
    before = deepcopy(panel.to_dict())
    page.model_scope.setCurrentIndex(1)
    assert '全部轴' in page.btn_model_calibrate.text()
    def partial(data):
        if data['role'] == 'y':
            data['complete'] = False
        return data
    transport(monkeypatch, partial)
    result = run_job(win)
    assert not result.get('success') and panel.to_dict() == before


def test_05_running_worker_allows_reframe_and_save_preserves_draft_and_undo(win, monkeypatch, tmp_path):
    panel = rescue(win)
    page = win.axis_page
    before = deepcopy(panel.to_dict())
    entered, release_read, finished = threading.Event(), threading.Event(), threading.Event()

    def delayed_read(*args, **kwargs):
        entered.set()
        try:
            assert release_read.wait(15)
            raise ValueError('离线慢任务已返回')
        finally:
            finished.set()
        yield  # the real worker consumes a sequence of stages

    monkeypatch.setattr('app.vlm.model_calibration.run_smart_calibration', delayed_read)
    results = []
    win._smart_calibration_jobs.delivered.connect(lambda *args: results.append(args))
    target = win._active_target
    win._project_file_path = tmp_path / 'pending.sfeproj'

    def begin():
        entered.clear()
        release_read.clear()
        finished.clear()
        results.clear()
        page.btn_model_calibrate.click()
        pump_until(entered.is_set)
        return win._smart_calibration_jobs.jobs[id(target)]

    try:
        pending = begin()
        assert page.btn_confirm_crop.isEnabled()
        page.btn_confirm_crop.click()
        assert pending.closed and page.has_pending_region() and page.image_view.isEnabled()
        drag_start, drag_end = (840., 502.), (120., 76.)
        press(page, drag_start)
        move(page, drag_end)
        release(page, drag_end)
        assert win._save_project()
        saved = load_project(win._project_file_path)
        assert saved.view_state['pending_reframe']['edited']
        assert next(p for p in saved.targets[0].panels if p.panel_id == panel.panel_id).to_dict() == before
        release_read.set()
        pump_until(lambda: finished.is_set() and bool(results))
        assert panel.to_dict() == before and page.has_pending_region()
        page.btn_cancel_crop.click()
        assert not page.has_pending_region() and panel.to_dict() == before
        # A pending attempt has its own undo reservation; the existing group survives.
        pending = begin()
        win.btn_undo.click()
        assert pending.closed and any(p is panel for p in target.panels)
        release_read.set()
        pump_until(lambda: finished.is_set() and bool(results))
        assert panel.to_dict() == before
    finally:
        release_read.set()


def test_06_failure_timeout_audit_persists_without_data_undo(win, monkeypatch, tmp_path):
    panel = rescue(win); page = win.axis_page
    win._project_file_path = tmp_path / 'before_failure.sfeproj'
    assert win._save_project()
    before = deepcopy(panel.to_dict())
    top = win.project._session_undo.top_step
    def timeout(*a, **k):
        raise TimeoutError('https://secret:NEVER_ARCHIVE_THIS_KEY@private.invalid')
    monkeypatch.setattr(LLMResolver, '_chat_json', timeout)
    run_job(win)
    assert panel.to_dict() == before and win.project._session_undo.top_step is top
    # This only supplies the answer to the local Qt leave-project dialog.
    leave_questions = []
    monkeypatch.setattr(QMessageBox, 'question', lambda *a, **k: leave_questions.append(a) or QMessageBox.Cancel)
    assert not win._confirm_leaving_project() and leave_questions
    assert '超时' in page.model_calibration_status.text()
    message = page.model_calibration_status.text()
    page.load_panel(win._active_target, panel, restore_snapshot=True)
    assert page.model_calibration_status.text() == message
    events = [e for e in win.project.operation_history['events'] if e['action'] == 'model.calibration.attempt']
    assert events and all(not e['changes'] for e in events)
    last = events[-1]['details']
    assert last['status'] == 'timeout' and last['task_id'] and last['image_sha256'] and last['axis_ids']
    assert 'NEVER_ARCHIVE_THIS_KEY' not in json.dumps(events) and 'private.invalid' not in json.dumps(events)
    reopened = load_project(save_project(win.project, tmp_path / 'failed.sfeproj'))
    from app.gui.panel_jobs import latest_model_status
    assert latest_model_status(reopened, reopened.targets[0], reopened.targets[0].panels[-1]) == message
    assert panel.to_dict() == before
def test_resolved_roi_survives_normal_worker_commit_and_reopen(tmp_path):
    from copy import deepcopy
    from app.gui.panel_jobs import apply_panel_result
    from app.workbench.project_store import load_project, save_project
    from tests.real_bar_feedback import real_chart, extract_result

    with real_chart(81, tmp_path) as (project, engine):
        target = project.targets[0]
        frames = [(221.9, 709.8, 970.9, 1352.7), (970.9, 709.8, 1720.2, 1352.7)]
        for index, (panel, frame) in enumerate(zip(target.panels, frames)):
            points = [deepcopy(s.to_dict()) for s in panel.series]
            assert sum(len(s['points']) for s in points) == 30
            neighbour = deepcopy(target.panels[1-index].to_dict())
            result = extract_result(project, target, panel, engine)
            assert result['success'], result.get('error')
            assert apply_panel_result(project, result)
            assert not panel.collection.get('needs_region')
            for box in (panel.bbox_analysis, panel.plot_bbox_analysis, panel.isolation_bbox):
                assert box == pytest.approx(frame, abs=.15)
            assert [s.to_dict() for s in panel.series] == points
            assert target.panels[1-index].to_dict() == neighbour
        path = save_project(project, tmp_path/'region.sfeproj')
        reopened = load_project(path)
        assert [p.to_dict() for p in reopened.targets[0].panels] == [p.to_dict() for p in target.panels]


def test_first_native_grid_keeps_the_two_measured_middle_panels(tmp_path):
    from tests.real_bar_feedback import automatic_charts
    with automatic_charts(81,[2],tmp_path) as (engine,targets):
        target = targets[0]
        target.panels.clear()
        engine.analyze_target(target)
        middle = [p for p in target.panels if p.isolation_bbox and
                  abs(p.isolation_bbox[1]-709.8) < 1]
        assert len(target.panels) == 5 and len(middle) == 2
        drawings = engine.document._doc[target.page_no-1].get_drawings()
        for panel in middle:
            left,top,right,base = panel.isolation_bbox
            bodies = [d['rect'] for d in drawings if d['type']=='s' and 4.3<d['rect'].width<5.1
                      and abs(d['rect'].y1-539)<.3 and d['rect'].height>10
                      and left<target.transform.page_to_analysis(d['rect'].x0,0)[0]<right]
            points = sorted((pt.pixel_x,pt.pixel_y) for s in panel.series for pt in s.points)
            expected = sorted(target.transform.page_to_analysis((r.x0+r.x1)/2,r.y0) for r in bodies)
            assert len(expected) == len(points) == 30
            for measured, real in zip(points,expected):
                assert measured == pytest.approx(real,abs=.15)
            assert all(pt.x_value is None and 'X' in pt.extra.get('calibration_pending', [])
                       for s in panel.series for pt in s.points)
            if left>900:
                assert all(pt.y_value is None and pt.error is None and 'Y' in pt.extra['calibration_pending']
                           for s in panel.series for pt in s.points)
            else:
                assert all(pt.y_value is not None for s in panel.series for pt in s.points)


def test_old_roi_crossing_manual_ticks_requires_review_until_explicit_confirmation(tmp_path):
    from app.workbench.calibration_adoption import needs_point_region
    from tests.real_bar_feedback import real_chart
    with real_chart(79,tmp_path) as (project,engine):
        target = project.targets[0]
        panel = next(p for p in target.panels if p.panel_id == 'pan-7543e211')
        roi = panel.isolation_bbox
        points = [p for s in panel.series for p in s.points]
        assert sum(roi[0]<=p.pixel_x<=roi[2] and roi[1]<=p.pixel_y<=roi[3] for p in points)==5
        assert needs_point_region(panel)
        candidate = deepcopy(panel)
        resolved = engine.resolve_point_region(target,candidate,engine.get_analysis_image(target))
        if resolved:
            x1,y1,x2,y2 = candidate.isolation_bbox
            assert all(x1<=p.pixel_x<=x2 and y1<=p.pixel_y<=y2 for p in points)
        else:
            assert candidate.to_dict() == panel.to_dict()
        engine.confirm_panel_region(target,panel,roi)
        assert panel.collection['point_region_evidence']['source']=='manual'
        assert not needs_point_region(panel)


def test_ambiguous_ocr_letter_in_numeric_tick_row_needs_review():
    from app.workbench.engine import WorkbenchEngine
    from app.workbench.models import AxisGroup, AxisTick, Panel, ReviewState
    axis = AxisGroup(role='x', model_type='category', ticks=[
        AxisTick(pixel=p, value=i, text=text, source='auto', kind='category')
        for i, (p, text) in enumerate([(1537.5, 'O'), (1822, '30'), (2106.5, '90')])])
    panel = Panel(isolation_bbox=(1380, 215, 2250, 660), axis_groups=[axis])
    WorkbenchEngine()._review_native_grid_axes(panel)
    assert axis.review_state == ReviewState.FORCED_REVIEW
    assert axis.model_type == 'unknown'
    assert [tick.text for tick in axis.ticks] == ['O', '30', '90']


def test_first_separate_bar_axes_do_not_mix_legend_or_neighbour_ticks(tmp_path):
    from tests.real_bar_feedback import automatic_charts
    with automatic_charts(79,[2],tmp_path) as (engine,targets):
        target = targets[0]
        target.panels.clear()
        engine.analyze_target(target)
        assert len(target.panels)==5
        drawings = engine.document._doc[target.page_no-1].get_drawings()
        for panel in target.panels:
            points = [p for s in panel.series for p in s.points]
            assert len(points)==12 and all(p.extra.get('layer')=='bar' for p in points)
            # An isolated letter O on a row otherwise printed as exposure times
            # cannot be published as a verified treatment.
            if any(t.text == 'O' for t in panel.group('x').ticks):
                assert all(q.x_value is None for q in points)
            left,top,right,bottom = panel.isolation_bbox
            assert all(left<=p.pixel_x<=right and top<=p.pixel_y<=bottom for p in points)
            ref = []
            for d in drawings:
                r = d['rect']
                if d['type']!='s' or not 10<r.width<15 or r.height<5:
                    continue
                x,y = target.transform.page_to_analysis((r.x0+r.x1)/2,r.y0)
                _,base = target.transform.page_to_analysis(r.x0,r.y1)
                if left<x<right and abs(base-bottom)<1:
                    ref.append((x,y))
            assert len(ref)==12
            for expected,got in zip(sorted(ref),sorted((p.pixel_x,p.pixel_y) for p in points)):
                assert got == pytest.approx(expected,abs=.15)
            assert all(top-2<=t.pixel<=bottom+2 for g in panel.axis_groups if g.role=='y' for t in g.ticks
                       if g.model_params)
