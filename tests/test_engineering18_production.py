"""Reported workbench actions on the saved Wang project, with independent image truth."""
from copy import deepcopy
import json
from math import floor
from pathlib import Path
import socket
from time import monotonic, sleep
from zipfile import ZipFile

import cv2
import numpy as np
import pytest
from PySide6.QtWidgets import QApplication
from scipy.optimize import linear_sum_assignment

from app.core.compute_manager import ComputeManager
from app.ocr.ocr_engine import PaddleOCREngine
from app.workbench.history import replay_history
from app.workbench.models import WorkbenchProject
from app.workbench.project_store import load_project, save_project
from app.workbench.recalc import axis_model_of
from tests.test_workbench_recovery_20261121 import qt, window


ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / '测试产物/人工验收/20261125_04_工程18通用柱体与智能补点'
IMAGES = EVIDENCE / '开发核验/验证图像'


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def reject_connection(*args, **kwargs):
        raise AssertionError('测试使用本地 OCR 和现场已存候选')
    monkeypatch.setattr(socket.socket, 'connect', reject_connection)


def recorded_project():
    path = next((EVIDENCE / '原始证据').glob('2026-18 *.sfeproj'), None)
    if path is None:
        pytest.skip('需要工程 18 的真实人工反馈副本')
    with ZipFile(path) as archive:
        return path, json.loads(archive.read('manifest.json')), archive.read('source.pdf')


def restore_case(window, tmp_path, through, *, stage='points', target_index=0):
    source, manifest, embedded = recorded_project()
    history = manifest['operation_history']
    record = WorkbenchProject.from_dict(replay_history(history, through))
    record.operation_history = dict(history, events=history['events'][:through])
    record.source_document_bytes = embedded
    record.source_document_name = manifest['_source']['name']
    path = tmp_path / source.name
    save_project(record, path)
    window.load_project_file(path)
    window._engine._ocr_provider = lambda: PaddleOCREngine(ComputeManager('cpu'))
    window._engine._ocr_engine = None
    target = window.project.targets[target_index]
    window._select_panel(target, 0)
    if stage == 'points':
        window._show_points()
    else:
        window._enter_panel_stage()
    QApplication.processEvents()
    return target, target.panels[0], path


def truth_for(case, folder='fixtures'):
    data = json.loads((IMAGES / folder / 'truth.json').read_text('utf-8'))
    return data[case]['bars']


def assert_bodies(predictions, expected):
    costs = np.full((len(predictions), len(expected)), 1e6)
    for i, (x, y) in enumerate(predictions):
        for j, bar in enumerate(expected):
            dx = abs(bar['x']-x) / (.25*bar['width'])
            dy = abs(bar['y']-y) / max(1., .10*bar['width'])
            if max(dx, dy) <= 1:
                costs[i, j] = dx + dy
    rows, columns = linear_sum_assignment(costs)
    pairs = [(int(i), int(j)) for i,j in zip(rows, columns) if costs[i,j] < 1e6]
    assert len(pairs) == len(predictions) == len(expected), (
        f'匹配 {len(pairs)}/{len(expected)}，假点 {len(predictions)-len(pairs)}，'
        f'漏点 {len(expected)-len(pairs)}；' + repr(predictions))
    return pairs


def wait_for(check, timeout=40):
    deadline = monotonic() + timeout
    while not check() and monotonic() < deadline:
        QApplication.processEvents()
        sleep(.02)
    assert check(), '工作台后台任务未结束'
    QApplication.processEvents()


def run_panel_task(window, by):
    completed = []
    receive = completed.append
    window._panel_jobs.finished.connect(receive)
    try:
        by()
        wait_for(lambda: bool(completed))
    finally:
        window._panel_jobs.finished.disconnect(receive)
    assert completed[0].get('outcome_status') == '完成', completed[0].get('outcome_detail')
    return completed[0]['outcome_detail']


def check_panel(window, target, panel, by, output):
    from unicodedata import normalize
    before = [g.to_dict() for g in panel.axis_groups]
    others = {p.panel_id:deepcopy(p.to_dict()) for p in target.panels if p is not panel}
    message = run_panel_task(window, by)
    assert before == [g.to_dict() for g in panel.axis_groups]
    assert others == {p.panel_id:p.to_dict() for p in target.panels if p is not panel}
    expected = deepcopy(truth_for('case18'))
    source = json.loads((IMAGES/'fixtures/sources.json').read_text('utf-8'))['case18']
    ox, oy = source['render_origin_page_px']
    # The second crop uses the identical page bitmap. PDF raster clip origins
    # round down to device pixels before the chart image is delivered.
    dx = ox-floor(target.bbox_pt[0]*target.analysis_dpi/72)
    dy = oy-floor(target.bbox_pt[1]*target.analysis_dpi/72)
    for bar in expected:
        bar['x'] += dx
        bar['y'] += dy
    records = [(s,p) for s in panel.series for p in s.points]
    pairs = assert_bodies([(p.pixel_x,p.pixel_y) for s,p in records], expected)
    model = axis_model_of(panel.group('y'))
    proof = []
    for i, j in pairs:
        s, p = records[i]
        bar = expected[j]
        assert normalize('NFKC',s.name).replace(' ','') == normalize('NFKC',bar['series']).replace(' ','')
        assert p.x_value == bar['group_index']
        assert p.y_value == pytest.approx(model.pixel_to_value(p.pixel_y),abs=1e-8)
        if bar['group_index'] == 1 and bar['series_index'] == 3:
            # This endpoint was independently correct in the original six points.
            # A solid filled rectangle ends at its transition, not inside its ink.
            assert abs(p.pixel_y-bar['y']) <= 1.0
            assert p.error_pixel_upper == pytest.approx(225.5 + dy, abs=.9)
            assert p.error == pytest.approx(abs(model.pixel_to_value(p.error_pixel_upper)-p.y_value))
        proof.append(dict(stage=bar['group'], treatment=bar['series'], assigned_series=s.name,
                          x=p.pixel_x, y=p.pixel_y, dx=p.pixel_x-bar['x'], dy=p.pixel_y-bar['y'],
                          value=p.y_value, error=p.error, upper=p.error_pixel_upper, lower=p.error_pixel_lower))
    output.write_text(json.dumps({'status':message, 'bars':proof}, ensure_ascii=False, indent=2),'utf-8')


def test_existing_points_rerun_from_button(window, tmp_path):
    target, panel, _ = restore_case(window, tmp_path, 28)
    assert sum(len(s.points) for s in panel.series) == 6
    check_panel(window,target,panel,window.points_page.btn_reextract.click,
                tmp_path/'已有点重取.json')


def test_cleared_points_rerun_from_button(window, tmp_path):
    target, panel, _ = restore_case(window, tmp_path, 34)
    assert panel.collection['points_user_emptied'] and not any(s.points for s in panel.series)
    check_panel(window,target,panel,window.points_page.btn_reextract.click,
                tmp_path/'清空后重取.json')


def test_new_crop_manual_axes_confirm(window, tmp_path):
    target, panel, path = restore_case(window, tmp_path, 56, stage='axis', target_index=1)
    assert not any(s.points for s in panel.series) and window.axis_page.btn_confirm.isEnabled()
    check_panel(window,target,panel,window.axis_page.btn_confirm.click,tmp_path/'新选框人工定标.json')
    assert window._save_project()
    reopened = load_project(path).targets[1].panels[0]
    assert [(p.pixel_x,p.pixel_y,p.y_value) for s in panel.series for p in s.points] == [
        (p.pixel_x,p.pixel_y,p.y_value) for s in reopened.series for p in s.points]


def image_case(case, folder='fixtures'):
    from app.charts.raster_bar_bodies import detect_raster_bars
    data = json.loads((IMAGES/folder/'inputs.json').read_text('utf-8'))[case]
    pixels = np.frombuffer((IMAGES/folder/data['image']).read_bytes(),dtype=np.uint8)
    image = cv2.imdecode(pixels,cv2.IMREAD_COLOR)
    detected = detect_raster_bars(image, data['plot_ltrb'], data['baseline_y'], data['group_centers'])
    return [((box[0]+box[2])/2,box[1]) for box,color in detected], truth_for(case,folder)


def test_hatched_real_bars(window, tmp_path):
    from tests.test_project12_13_feedback import open_feedback_case
    open_feedback_case(window, tmp_path, 12)
    window._engine._ocr_provider = lambda: PaddleOCREngine(ComputeManager('cpu'))
    window._engine._ocr_engine = None
    page = window.points_page
    panel = window._current_panel()
    assert window._active_target.chart_type == 'unknown'
    axes = [g.to_dict() for g in panel.axis_groups]
    page._delete_table_selection('row', list(range(page.table.rowCount())))
    assert panel.collection['points_user_emptied'] and not any(s.points for s in panel.series)
    message = run_panel_task(window, page.btn_reextract.click)
    rows = [(s, p) for s in panel.series for p in s.points]
    truth = truth_for('case12')
    pairs = assert_bodies([(p.pixel_x,p.pixel_y) for s,p in rows], truth)
    assert axes == [g.to_dict() for g in panel.axis_groups]
    model = axis_model_of(panel.group('y'))
    proof = []
    for i,j in pairs:
        series,pt = rows[i]
        bar = truth[j]
        assert series.name.replace(' ', '').casefold() == bar['series'].replace(' ', '').casefold()
        assert pt.x_value == pytest.approx(bar['group_index'])
        assert pt.y_value == pytest.approx(model.pixel_to_value(pt.pixel_y),abs=1e-8)
        proof.append(dict(group=bar['group'], expected_series=bar['series'], assigned_series=series.name,
                          dx=pt.pixel_x-bar['x'], dy=pt.pixel_y-bar['y'], value=pt.y_value))
    (tmp_path/'工程12真实菜单.json').write_text(json.dumps({'status':message, 'bars':proof},
                                                    ensure_ascii=False, indent=2), 'utf-8')


def test_real_line_and_errors_are_not_bars(window, tmp_path):
    assert image_case('case13') == ([],[])
    from tests.test_project12_13_feedback import open_feedback_case
    open_feedback_case(window, tmp_path, 13, through=18)
    target, panel = window._active_target, window._current_panel()
    window._engine._ocr_provider = lambda: PaddleOCREngine(ComputeManager('cpu'))
    window._engine._ocr_engine = None
    # Use the exact human scope from the previous release's verified acquisition.
    previous = ROOT/'测试产物/人工验收/20261125_03_工程12与13/开发核验/工程13源码复取.json'
    expected = json.loads(previous.read_text('utf-8'))
    window._engine.confirm_panel_region(target, panel, expected['confirmed_frame'])
    window._engine.extract_panel_range(target, panel)
    points = [p for s in panel.series for p in s.points]
    assert all(p.extra.get('layer') != 'bar' for p in points)
    locations = sorted((p.pixel_x, p.pixel_y) for p in points)
    reference = sorted((p['x_px'], p['y_px']) for p in expected['points'])
    np.testing.assert_allclose(locations, reference, rtol=0, atol=1e-8)


def test_real_gap_in_a_group_stays_empty():
    assert_bodies(*image_case('gap','gap'))


def test_engineering18_explicit_smart_bar_output(window, tmp_path, monkeypatch):
    from app.vlm import propose
    from app.vlm.bar_proposals import pending_bar_positions, saved_bar_proposals
    from app.workbench.project_store import load_project
    from unicodedata import normalize

    _, manifest, _ = recorded_project()
    target, panel, path = restore_case(window, tmp_path, len(manifest['operation_history']['events']))
    page = window.points_page
    others = deepcopy([t.to_dict() for t in window.project.targets if t is not target])
    axes = deepcopy([g.to_dict() for g in panel.axis_groups])
    assert panel.collection['points_user_emptied'] and page.table.rowCount() == 0
    assert page.bar_candidates.count() == 16 and page.bar_review_toggle.isChecked()
    monkeypatch.setattr(window, '_v4_llm_cfg', lambda: None)
    monkeypatch.setattr(propose, 'vlm_call', lambda *a, **k: pytest.fail('unexpected model call'))
    page.btn_vlm.click()
    wait_for(lambda: not window._operation_status.tasks)
    assert '新增 16 个' in window._operation_status.terminal, window._operation_status.terminal
    records = [(series, point) for series in panel.series for point in series.points]
    truth = truth_for('case18')
    pairs = assert_bodies([(point.pixel_x, point.pixel_y) for _, point in records], truth)
    proof = []
    for i, j in pairs:
        series, point = records[i]
        item = truth[j]
        assert point.extra['bar_evidence'] == 'raster_baseline_body'
        assert normalize('NFKC', series.name).replace(' ','') == normalize('NFKC', item['series']).replace(' ','')
        assert point.x_value == item['group_index']
        assert point.y_value == pytest.approx(-.029707977516725218*point.pixel_y + 13.725490196078445)
        proof.append(dict(series=series.name, group=item['group'], x=point.pixel_x, y=point.pixel_y,
                          y_value=point.y_value, dx=point.pixel_x-item['x'], dy=point.pixel_y-item['y']))
    assert page.table.rowCount() == len(page._point_markers) == 16
    assert page.bar_candidates.count() == 16 and not page.bar_review_toggle.isChecked()
    assert len(pending_bar_positions(saved_bar_proposals(panel))) == 16
    assert not panel.collection.get('points_user_emptied')
    assert [g.to_dict() for g in panel.axis_groups] == axes
    assert [t.to_dict() for t in window.project.targets if t is not target] == others
    before = [point.to_dict() for _, point in records]
    page.btn_vlm.click()
    wait_for(lambda: not window._operation_status.tasks)
    repeat = window._operation_status.terminal
    assert '新增 0 个，已有 16 个' in repeat
    assert [p.to_dict() for s in panel.series for p in s.points] == before
    assert window._save_project()
    reopened = load_project(path).targets[0].panels[0]
    assert [p.to_dict() for s in reopened.series for p in s.points] == before
    (tmp_path/'智能补点.json').write_text(json.dumps(dict(points=proof, suggestions_pending=16,
                                                repeat=repeat),
                                                ensure_ascii=False, indent=2), encoding='utf-8')
