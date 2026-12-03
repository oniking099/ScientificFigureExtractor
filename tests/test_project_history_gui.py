"""Production GUI handlers must record committed operations, not only saved end state."""
import copy
import pytest
from PySide6.QtWidgets import QApplication
from app.workbench.models import WorkbenchProject
from app.workbench.history import start_history, replay_history, state_of, verify_history
from test_v4_review_b07_manual import panel_with_series, make_page

@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])

def setup_page():
    panel = panel_with_series()
    page = make_page(panel)
    project = WorkbenchProject(targets=[page._target])
    page._history_project_provider = lambda: project
    start_history(project, 'new_document')
    return project, page, panel


def test_reload_point_table_skips_edit_checkpoints(qapp, monkeypatch):
    from app.workbench import history

    project, page, panel = setup_page()
    before = copy.deepcopy(panel.to_dict())
    events = copy.deepcopy(project.operation_history)
    calls = []
    checkpoint = history.checkpoint

    def count(project, action, *args, **kwargs):
        calls.append(action)
        return checkpoint(project, action, *args, **kwargs)

    monkeypatch.setattr(history, "checkpoint", count)
    page._reload_table()
    assert "point.edit" not in calls
    assert panel.to_dict() == before and project.operation_history == events


def test_every_repeated_value_edit_is_recorded(qapp):
    project, page, panel = setup_page()
    page.table.item(0, 2).setText('210')
    page.table.item(0, 2).setText('220')
    page.table.item(0, 3).setText('5')
    events = [e for e in project.operation_history['events'] if e['actor'] == 'human']
    assert [e['action'] for e in events] == ['point.edit', 'point.edit', 'point.edit']
    for event, expected in zip(events, (210, 220, 220)):
        at = replay_history(project.operation_history, event['seq'])
        assert at['targets'][0]['panels'][0]['series'][0]['points'][0]['y_value'] == expected
    assert verify_history(project)['valid']

def test_delete_retains_object_and_move_retains_original_position(qapp):
    project, page, panel = setup_page()
    original = copy.deepcopy(panel.series[0].points[0].to_dict())
    page._point_moved(panel.series[0], panel.series[0].points[0], 250, 260)
    page.table.selectRow(0)
    page._delete_selected()
    events = [e for e in project.operation_history['events'] if e['actor'] == 'human']
    assert [e['action'] for e in events] == ['point.move', 'point.delete']
    assert replay_history(project.operation_history, 0)['targets'][0]['panels'][0]['series'][0]['points'][0] == original
    after_move = replay_history(project.operation_history, events[0]['seq'])
    assert after_move['targets'][0]['panels'][0]['series'][0]['points'][0]['pixel_x'] == 250
    assert panel.series[0].points == []
    assert verify_history(project)['valid']

def test_added_point_records_axis_membership_and_source(qapp):
    project, page, panel = setup_page()
    page.input_y_axis.setCurrentIndex(1)
    page._add_mode = True
    page._on_image_click(240, 250)
    events = [e for e in project.operation_history['events'] if e['actor'] == 'human']
    assert [e['action'] for e in events] == ['point.add']
    assert panel.series[0].points[-1].source == 'manual'
    assert replay_history(project.operation_history) == state_of(project)

def test_axis_edit_captures_calibration_and_derived_values_in_same_event(qapp):
    from app.gui.pages.axis_page import AxisPage
    project, point_page, panel = setup_page()
    page = AxisPage(point_page._engine)
    page._history_project_provider = lambda: project
    page.load_panel(point_page._target, panel)
    group = panel.group('y')
    page._tick_dragged(group, group.ticks[0], 100, 150)
    events = [e for e in project.operation_history['events'] if e['actor'] == 'human']
    assert [e['action'] for e in events] == ['axis.tick.move']
    changed_paths = [c['path'] for c in events[0]['changes']]
    assert any('axis_groups' in path for path in changed_paths)
    assert any('points' in path for path in changed_paths)
    assert verify_history(project)['valid']

def test_point_dialog_tracks_error_type(qapp):
    from app.gui.pages.points_page import PointEditorDialog
    project, page, panel = setup_page()
    series, point = panel.series[0], panel.series[0].points[0]
    dialog = PointEditorDialog(point, series, page)
    dialog._history_project_provider = lambda: project
    dialog.error.setValue(9)
    dialog.error_type.setText('SE')
    dialog.apply_to(point, series, page._engine, panel)
    assert project.operation_history['events'][-1]['action'] == 'point.dialog.edit'
    assert verify_history(project)['valid']

def test_axis_add_edit_delete_and_model_history(qapp, monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    from app.gui.pages.axis_page import AxisPage
    project, point_page, panel = setup_page()
    page = AxisPage(point_page._engine)
    page._history_project_provider = lambda: project
    page.load_panel(point_page._target, panel)
    group = panel.group('x')
    monkeypatch.setattr(QInputDialog, 'getText', lambda *a, **kw: ('300', True))
    page._pending_click = group.group_id
    page._on_image_click(300, 400)
    added = next(t for t in group.ticks if t.source == "manual")
    assert added.value == 300
    page._remove_tick(group, added)
    page._set_model_type(group, 'log10')
    assert [e['action'] for e in project.operation_history['events'] if e['actor']=='human'] == [
        'axis.tick.add', 'axis.tick.delete', 'axis.model.edit']
    assert verify_history(project)['valid']


def make_window(project, tmp_path):
    from types import SimpleNamespace
    from app.gui.workbench_window import WorkbenchWindow
    class Config:
        def get(self, key, default=None):
            if key in ('llm.enabled','llm_verify.enabled'): return False
            return default
        def resolve_path(self, value): return tmp_path / 'work'
    window=WorkbenchWindow(SimpleNamespace(config=Config(),compute=None),automation=True)
    window.project=project
    window._active_target=project.targets[0] if project.targets else None
    return window


def test_vlm_callback_records_even_when_user_is_viewing_other_target(qapp,tmp_path):
    from app.workbench.history import prepare_candidate
    project, page, panel = setup_page()
    win=make_window(project,tmp_path)
    target=project.targets[0]
    candidate=prepare_candidate(project,target)
    candidate.panels[0].series[0].points[0].y_value=123
    win._active_target=None
    win._on_vlm_enhance_done(candidate,'completed',True)
    assert target.panels[0].series[0].points[0].y_value==123
    assert project.operation_history['events'][-1]['action']=='vlm.enhance'
    assert verify_history(project)['valid']


def test_delayed_calibration_result_does_not_overwrite_changed_tick(qapp,tmp_path):
    project,page,panel=setup_page()
    win=make_window(project,tmp_path)
    group=panel.group('x')
    original=copy.deepcopy(group.to_dict())
    group.ticks[0].value=111
    from app.workbench.history import checkpoint
    checkpoint(project,'axis.tick.edit','human')
    win._on_llm_semantics_ready(project.targets[0],{'rescues':[(0,[50,150],'numeric',2,original)]})
    assert group.ticks[0].value==111
    assert verify_history(project)['valid']

def test_save_captures_pending_callback_before_freezing_snapshot(qapp,tmp_path,monkeypatch):
    from contextlib import contextmanager
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    from app.workbench.project_store import load_project
    from app.workbench.history import checkpoint
    project,page,panel=setup_page()
    project.document_path=str(tmp_path / 'paper.pdf')
    project.source_document_name='paper.pdf'
    project.source_document_bytes=b'contained test source'
    checkpoint(project,'document.import','system')
    win=make_window(project,tmp_path)
    monkeypatch.setattr(QFileDialog,'getExistingDirectory',lambda *args: str(tmp_path))
    monkeypatch.setattr(QMessageBox,'critical',lambda *args: pytest.fail(str(args[-1])))
    @contextmanager
    def pending_callback(message):
        panel.series[0].points[0].y_value=333
        checkpoint(project,'semantic.apply','algorithm')
        yield
    monkeypatch.setattr(win,'_busy',pending_callback)
    assert win._save_project()
    reopened=load_project(tmp_path / 'paper.sfeproj')
    assert reopened.targets[0].panels[0].series[0].points[0].y_value==333
    assert verify_history(project)['valid']
    assert verify_history(reopened)['valid']


def test_invalid_axis_pixel_does_not_poison_later_edit(qapp):
    from app.gui.pages.axis_page import AxisPage
    import math
    project, points, panel = setup_page()
    page = AxisPage(points._engine)
    page._history_project_provider = lambda: project
    page.load_panel(points._target, panel)
    group = panel.group('x')
    table = page._group_widgets[group.group_id]['table']
    item = table.item(0, 1)
    item.setText('nan')
    assert math.isfinite(group.ticks[0].pixel)
    item.setText('10')
    assert verify_history(project)['valid']


def test_reextract_without_changes_is_still_recorded(qapp,tmp_path,monkeypatch):
    import app.workbench.v4_pipeline as module
    project,page,panel=setup_page(); win=make_window(project,tmp_path)
    monkeypatch.setattr(win._engine, 're_extract', lambda target: 'unchanged')
    monkeypatch.setattr(module, 'post_process_target', lambda *args, **kwargs: 'no changes')
    win._reextract_with_history(project.targets[0])
    event = project.operation_history['events'][-1]
    assert event['action']=='analysis.reextract'
    assert event['details']['message']=='unchanged'
    assert verify_history(project)['valid']


def test_semantic_callback_records_actual_target_not_selected(qapp,tmp_path):
    project,page,panel=setup_page(); win=make_window(project,tmp_path)
    target=project.targets[0]
    other=copy.deepcopy(target); other.target_id='other-target'
    project.targets.append(other)
    win._active_target=other
    win._on_llm_semantics_ready(target, {'error_type':'SD'})
    event=project.operation_history['events'][-1]
    assert event['details']['target_id']==target.target_id


def test_refit_button_records_an_explicit_operation(qapp):
    from app.gui.pages.axis_page import AxisPage
    from PySide6.QtWidgets import QPushButton
    project, points, panel = setup_page()
    page = AxisPage(points._engine); page._history_project_provider=lambda:project
    page.load_panel(points._target,panel)
    button=next(b for b in page.findChildren(QPushButton) if '重新拟合' in b.text())
    button.click()
    assert any(e['action']=='axis.refit' for e in project.operation_history['events'])


from test_audit_semantic_regressions import semantic_gui

def test_background_semantics_does_not_copy_pdf_engine_references(semantic_gui):
    import fitz
    gui = semantic_gui
    with fitz.open() as pdf:
        gui.target._history_engine = pdf
        gui.target._history_project = gui.window.project
        assert gui.window._start_bg_semantics(gui.target)
        gui.finish()
        assert gui.controls.calls


def test_delayed_error_type_keeps_explicit_manual_choice(qapp,tmp_path):
    from app.gui.pages.points_page import PointEditorDialog
    project,page,panel=setup_page(); win=make_window(project,tmp_path)
    point=panel.series[0].points[0]
    dialog=PointEditorDialog(point,panel.series[0],page)
    dialog._history_project_provider=lambda:project
    dialog.error_type.setText('SE')
    dialog.apply_to(point,panel.series[0],page._engine,panel)
    win._on_llm_semantics_ready(project.targets[0],{'error_type':'SD'})
    assert point.extra['error_type']=='SE'
    assert verify_history(project)['valid']


def test_background_unchanged_result_is_retained_as_evidence(qapp,tmp_path):
    project,page,panel=setup_page();win=make_window(project,tmp_path)
    target=project.targets[0]
    win._on_bg_semantics_ready({'target':target,'project':project,'document':win._document,
        'candidate':copy.deepcopy(target),'snapshot':target.to_dict(),'message':'no changes','vlm_epoch':0})
    assert any(e['action']=='semantic.complete' and e['details']['outcome']=='unchanged'
               for e in project.operation_history['events'])


def test_point_editor_records_changes_without_renaming_series(qapp,monkeypatch):
    from app.gui.pages.points_page import PointEditorDialog
    from PySide6.QtWidgets import QDialog
    project,page,panel=setup_page()
    def edit(dialog):
        dialog.error_type.setText('SD')
        dialog.error.setValue(.25)
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(PointEditorDialog,'exec',edit)
    name = panel.series[0].name
    page.table.setCurrentCell(0,0)
    page.edit_point_dialog()
    assert panel.series[0].name == name
    assert panel.series[0].points[0].extra['error_type']=='SD'
    assert panel.series[0].points[0].error==.25
    assert any(e['action']=='point.dialog.edit' for e in project.operation_history['events'])
    assert verify_history(project)['valid']
