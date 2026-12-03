"""All candidate outcomes and manual revisions must survive a real project save."""
import copy
import pytest
from PySide6.QtWidgets import QApplication, QMessageBox
from openpyxl import load_workbook
from app.workbench.models import WorkbenchProject, ExtractionTarget
from app.workbench.history import (
    start_history, transaction, prepare_candidate, verify_history, replay_history, state_of,
)
from app.workbench.project_store import save_project_pair, load_project
from test_project_history_gui import setup_page, make_window


@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])


def complete(win, candidate, kind):
    if kind == 'enhance':
        win._on_vlm_enhance_done(candidate, 'late result', True)
    elif kind == 'propose':
        win._on_vlm_propose_done(candidate, candidate.panels[0], 'late result')
    else:
        win._on_llm_semantics_ready(candidate, {'error_type': 'SE', 'rescues': []})


@pytest.mark.parametrize('kind', ['enhance', 'propose', 'semantics'])
@pytest.mark.parametrize('change', ['manual', 'deleted', 'other_project'])
def test_late_candidate_is_archived_without_overwriting_human_result(qapp, tmp_path, kind, change):
    project, page, panel = setup_page()
    with transaction(project, 'test.document', 'system'):
        project.source_document_bytes = b'contained test source'
        project.source_document_name = 'test.pdf'
    win = make_window(project, tmp_path)
    target = project.targets[0]
    candidate = prepare_candidate(project, target, {'model':'test', 'api_key':'must-not-be-saved'})
    candidate.panels[0].series[0].points[0].y_value = 321
    with transaction(project, 'human.change'):
        if change == 'deleted':
            project.targets.clear()
        else:
            target.extraction_mode = 'manual' if change == 'manual' else 'auto'
            panel.series[0].points[0].y_value = 222
    current = copy.deepcopy(project.to_dict())
    if change == 'other_project':
        win.project = WorkbenchProject()
        new_before = copy.deepcopy(win.project.to_dict())
    complete(win, candidate, kind)
    assert project.to_dict()['targets'] == current['targets']
    events = [e for e in project.operation_history['events'] if 'candidate' in e['details']]
    assert len(events) == 1, 'Late automatic result disappeared instead of being archived'
    event = events[0]
    assert event['details']['candidate']['panels'][0]['series'][0]['points'][0]['y_value'] == 321
    assert event['details']['outcome'].startswith('discarded_')
    assert 'api_key' not in str(event)
    if kind == 'semantics':
        assert event['details']['error_type'] == 'SE'
    assert verify_history(project)['valid']
    if change == 'other_project':
        assert win.project.to_dict() == new_before
    save_project_pair(project, tmp_path / 'late.sfeproj')
    reopened = load_project(tmp_path / 'late.sfeproj')
    assert any(e['details'].get('candidate') == event['details']['candidate']
               for e in reopened.operation_history['events'])
    page.close(); win.close()


def test_failed_semantic_partial_result_is_retained_but_never_applied(qapp, tmp_path):
    project, page, panel = setup_page(); win = make_window(project, tmp_path)
    # No protected user edits: the error flag alone must prevent partial adoption.
    for series in panel.series:
        series.review_state = 'PENDING'
        for point in series.points:
            point.review_state = 'PENDING'; point.source = 'auto'
    target = project.targets[0]
    candidate = copy.deepcopy(target)
    candidate.panels[0].series[0].points[0].y_value = 999
    before = target.to_dict()
    win._on_bg_semantics_ready({'target':target, 'project':project, 'document':win._document,
        'snapshot':copy.deepcopy(before), 'candidate':candidate, 'message':'failed',
        'vlm_epoch':0, 'error':'ValueError'})
    assert target.to_dict() == before
    event = project.operation_history['events'][-1]
    assert event['details']['outcome'] == 'failed'
    assert event['details']['candidate']['panels'][0]['series'][0]['points'][0]['y_value'] == 999
    assert verify_history(project)['valid']
    page.close(); win.close()


def test_failed_initial_analysis_is_saved_as_evidence(qapp, tmp_path, monkeypatch):
    project, page, panel = setup_page(); win = make_window(project, tmp_path)
    target = ExtractionTarget(caption='failed crop')
    target._history_project = project
    target._history_stages = [{'stage':'classification','result':{'kind':'chart'}}]
    monkeypatch.setattr(QMessageBox, 'warning', lambda *a: None)
    win._on_v4_analysis_ready(target, False, '分析失败')
    assert len(project.targets) == 1
    events = [e for e in project.operation_history['events'] if e['action'] == 'analysis.complete']
    assert len(events) == 1
    assert events[0]['details']['outcome'] == 'failed'
    assert events[0]['details']['automatic_result'] == target.to_dict()
    assert events[0]['details']['stages'] == target._history_stages
    assert verify_history(project)['valid']
    page.close(); win.close()


def test_mixed_results_reopen_replay_and_xlsx_values(qapp, tmp_path):
    from scripts.inspect_project_history import inspect
    project, page, panel = setup_page()
    with transaction(project, 'test.document', 'system'):
        project.source_document_bytes = b'contained test source'
        project.source_document_name = 'test.pdf'
        panel.axis_groups[1].label = 'Asat'
        panel.axis_groups[2].label = 'RightMetric'
    page.table.item(0, 2).setText('215')
    page.table.item(0, 2).setText('225')
    page.input_y_axis.setCurrentIndex(page.input_y_axis.findData(panel.series[0].axis_group_id))
    page.btn_add.setChecked(True)
    page._on_image_click(240, 250); page._on_image_click(260, 270)
    deleted_id = panel.series[0].points[-1].point_id
    page.btn_add_error.setChecked(True)
    page._on_image_click(200, 180); page._on_image_click(240, 230)
    page.table.selectRow(2); page._delete_selected()
    path, xlsx = save_project_pair(project, tmp_path / 'mixed.sfeproj')
    reopened = load_project(path)
    report = inspect(path)
    assert report['verification']['valid']
    assert verify_history(reopened)['valid']
    assert replay_history(reopened.operation_history) == state_of(reopened)
    original = replay_history(reopened.operation_history, 0)['targets'][0]['panels'][0]['series'][0]['points'][0]
    assert original['y_value'] == 200 and original['error'] == 2
    edits = [e for e in report['events'] if e['action'] == 'point.edit']
    assert [replay_history(reopened.operation_history, e['seq'])['targets'][0]['panels'][0]['series'][0]['points'][0]['y_value']
            for e in edits] == [215, 225]
    assert deleted_id in str(report['events']) and deleted_id not in {p['point_id'] for p in report['points']}
    assert {(p['x_value'],p['y_value'],p['error']) for p in report['points']} == {
        (200,225,45), (240,250,20), (300,3000,None)}
    book = load_workbook(xlsx, read_only=True, data_only=True)
    try:
        sheet = book['Sheet1']
        headers = [c.value or '' for c in sheet[4]]
        xcol = headers.index('x')
        ycol = next(i for i,h in enumerate(headers) if h.startswith('Asat ('))
        ecol = next(i for i,h in enumerate(headers) if h.startswith('Asat-error ('))
        rcol = next(i for i,h in enumerate(headers) if h.startswith('RightMetric ('))
        rows = list(sheet.iter_rows(min_row=5))
        assert len(rows) == 3
        assert [(r[xcol].value,r[ycol].value,r[ecol].value,r[rcol].value) for r in rows] == [
            (200,225,45,None),(240,250,20,None),(300,None,None,3000)]
        assert all(c.data_type == 'n' for r in rows for c in (r[xcol],r[ycol],r[ecol],r[rcol]) if c.value is not None)
    finally:
        book.close()
    assert reopened.source_document_bytes == project.source_document_bytes
    page.close()


@pytest.mark.parametrize('change', ['manual', 'deleted', 'other_project', 'manual_other_project', 'automatic_metadata'])
def test_real_semantic_dispatch_keeps_origin_and_response(qapp, tmp_path, monkeypatch, change):
    import threading
    from test_manual_mode_entry import EnabledConfig
    project, page, panel = setup_page(); win = make_window(project, tmp_path)
    class Config(EnabledConfig):
        def resolve_path(self, value): return tmp_path / 'work'
    win._ctx.config = Config()
    target = project.targets[0]; target.caption = 'Fig. 1 Mean and SE.'
    project.source_document_bytes = b'contained test source'; project.source_document_name = 'test.pdf'
    jobs = []
    class ThreadCapture:
        def __init__(self, **kwargs): self.args = kwargs['args']
        def start(self): jobs.append(self.args)
    monkeypatch.setattr(threading, 'Thread', ThreadCapture)
    win._apply_llm_semantics(target)
    assert len(jobs) == 1
    dispatched, resolver, rescues, audit = jobs[0]
    assert dispatched is not target, 'Production worker still received the live target'
    assert dispatched._history_job['project'] is project
    with transaction(project, 'human.change'):
        if change in ('manual', 'manual_other_project'): target.extraction_mode = 'manual'
        if change == 'deleted': project.targets.clear()
        if change == 'automatic_metadata': target.figure_no = 'Fig. 2'
    if 'other_project' in change:
        win.project = WorkbenchProject(); before = copy.deepcopy(win.project.to_dict())
    class Audit:
        def audit(self, resolver, method, *args, **kwargs):
            return 'SE' if method == 'resolve_error_type' else ['unit']
    win._llm_semantics_worker(dispatched, resolver, rescues, Audit())
    events = [e for e in project.operation_history['events'] if e['details'].get('error_type') == 'SE']
    assert len(events) == 1
    assert verify_history(project)['valid']
    if 'other_project' in change:
        assert win.project.to_dict() == before
    if change == 'automatic_metadata':
        assert target.figure_no == 'Fig. 2'
        assert panel.series[1].points[0].extra['error_type'] == 'SE'
    else:
        assert events[0]['details']['outcome'].startswith('discarded_')
    page.close(); win.close()


@pytest.mark.parametrize('kind', ['enhance', 'propose', 'semantics', 'background', 'initial'])
def test_switched_project_result_is_durably_recoverable(qapp, tmp_path, kind):
    project, page, panel = setup_page(); win = make_window(project, tmp_path)
    target = project.targets[0]
    project.source_document_bytes = b'contained test source'; project.source_document_name = 'old.pdf'
    original_path, _ = save_project_pair(project, tmp_path / 'original.sfeproj')
    original_bytes = original_path.read_bytes()
    candidate = prepare_candidate(project, target)
    candidate.panels[0].series[0].points[0].y_value = 321
    win.project = WorkbenchProject(); new_before = copy.deepcopy(win.project.to_dict())
    if kind == 'background':
        win._on_bg_semantics_ready({'target':target,'project':project,'document':win._document,
            'candidate':candidate,'snapshot':target.to_dict(),'message':'late','vlm_epoch':0})
    elif kind == 'initial':
        candidate._history_project = project
        win._on_v4_analysis_ready(candidate, False, 'completed')
    else:
        complete(win, candidate, kind)
    recovered_files = list((tmp_path / 'work').rglob('*.sfeproj'))
    assert len(recovered_files) == 1, 'Old project has no user-accessible persisted late result'
    recovered = load_project(recovered_files[0])
    assert verify_history(recovered)['valid']
    assert recovered.source_document_bytes == b'contained test source'
    assert any((e['details'].get('candidate') or e['details'].get('automatic_result') or {})
               .get('panels',[{}])[0].get('series',[{}])[0].get('points',[{}])[0].get('y_value') == 321
               for e in recovered.operation_history['events'])
    assert original_path.read_bytes() == original_bytes
    assert win.project.to_dict() == new_before
    assert str(recovered_files[0]) in win.statusBar().currentMessage()
    page.close(); win.close()
