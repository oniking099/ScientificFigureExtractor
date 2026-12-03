"""Development checks on the archived project and an offscreen editing dialog."""
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from app.workbench.history import checkpoint, transaction, undone_event_ids, verify_history
from app.workbench.models import WorkbenchProject
from app.workbench.project_store import load_project, save_project
from app.workbench.session_undo import SessionUndo
from app.workbench.undo_job import PendingEdit


ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / '测试产物/开发回归/20261121_01_子图隔离自动保存/原始工程/2026-2 Longxin He et al.2025.sfeproj'


def test_history_global_undo_redo_and_branch(tmp_path):
    # Start a fresh editing session from the actual archived figures and source PDF.
    with ZipFile(ARCHIVE) as archive:
        state = json.loads(archive.read('manifest.json'))
        state.pop('operation_history')
        project = WorkbenchProject.from_dict(state)
        project.source_document_bytes = archive.read('source.pdf')
    target = next(t for t in project.targets if t.target_id == 'tgt-8225d166')
    a, b = target.panels[:2]
    assert (a.label, b.label) == ('a', 'b')
    first, second = a.title, b.title
    context = dict(target_id=target.target_id, panel_id=a.panel_id, stage='axis')
    session = SessionUndo(project, context.copy, lambda: None)
    with transaction(project, 'axis.label.edit'):
        a.title = '定标修改 A'
    context.update(panel_id=b.panel_id, stage='points')
    with transaction(project, 'point.edit'):
        b.title = '取点修改 B'
    edit_ids = {event['event_id'] for event in project.operation_history['events']}
    assert session.undo() == context and b.title == second and a.title == '定标修改 A'
    assert session.undo()['panel_id'] == a.panel_id and a.title == first
    assert undone_event_ids(project.operation_history) == edit_ids
    project.view_state['page'] = 1
    checkpoint(project, 'target.select', 'human')
    with transaction(project, 'point.edit'):
        pass
    save_project(project, tmp_path / 'history.sfeproj')
    assert session.can_redo and not session.can_undo
    assert session.redo()['panel_id'] == a.panel_id
    with transaction(project, 'analysis.panel.extract', 'algorithm'):
        b.title = '独立更新'
    with pytest.raises(ValueError):
        session.redo()
    assert b.title == '独立更新' and a.title == '定标修改 A' and session.can_redo
    with transaction(project, 'analysis.panel.extract', 'algorithm'):
        b.title = second
    assert session.redo() == context
    assert target.panels[0] is a and target.panels[1] is b and b.title == '取点修改 B'
    assert not undone_event_ids(project.operation_history) and not session.can_redo
    reopened = load_project(save_project(project, tmp_path / 'history.sfeproj'))
    assert verify_history(reopened)['valid'] and not undone_event_ids(reopened.operation_history)
    session.undo()
    with transaction(project, 'point.edit'):
        b.title = '新分支'
    assert not session.can_redo
    with transaction(project, 'calibration.smart'):
        pending = PendingEdit(project, 'calibration.smart')
        b.title = ''  # Legacy destructive startup before any completed result.
    session.undo()
    with pending.completing() as accepted:
        assert not accepted
    assert b.title == '新分支' and not session.can_redo
    with transaction(project, 'calibration.smart'):
        abandoned = PendingEdit(project, 'calibration.smart')
        b.title = ''
    abandoned.finish()
    session.undo()
    assert b.title == '新分支' and not session.can_redo
    finished = PendingEdit(project, 'analysis.panel.extract')
    with finished.completing() as accepted:
        assert accepted
        b.title = '已取得的结果'
    session.undo()
    session.redo()
    assert b.title == '已取得的结果' and not session.is_live(finished.token)
    setting = {'enabled': True}

    def change_setting(expected, desired):
        if setting['enabled'] != expected:
            raise ValueError('设置与该历史步的前值不同')
        setting['enabled'] = desired

    with transaction(project, 'settings.llm.edit', force=True):
        session.push_external('settings.llm.edit', lambda: change_setting(True, False),
                              lambda: change_setting(False, True))
    setting_event = project.operation_history['events'][-1]['event_id']
    setting['enabled'] = False
    with pytest.raises(ValueError):
        session.undo()
    assert session.can_undo and setting_event not in undone_event_ids(project.operation_history)
    setting['enabled'] = True
    session.undo()
    assert not setting['enabled'] and setting_event in undone_event_ids(project.operation_history)
    session.redo()
    assert setting['enabled'] and setting_event not in undone_event_ids(project.operation_history)
    # Target registration starts these optional tasks before publishing its main result.
    with transaction(project, 'state.sync', 'system'):
        project.targets.remove(target)
    expected = target.to_dict()
    context.update(target_id='', panel_id='', stage='document')
    source_view = context.copy()
    registration = PendingEdit(project, 'target.select')
    cancelled = []
    with registration.completing() as accepted:
        assert accepted
        schema = PendingEdit(project, 'semantic.schema', followup=True, cancel=lambda: cancelled.append('schema'))
        metadata = PendingEdit(project, 'semantic.metadata.apply', followup=True, cancel=lambda: cancelled.append('metadata'))
        project.targets.append(target)
        registered = checkpoint(project, 'analysis.complete', 'algorithm', {'target_id': target.target_id})
        context.update(target_id=target.target_id, panel_id=a.panel_id, stage='axis')
    registered_view = context.copy()
    context.update(panel_id=b.panel_id, stage='points')
    # A later, optional result can arrive while the user is browsing another panel.
    with schema.completing() as accepted:
        assert accepted
        target.caption = '已收到的语义字段'
    expected['caption'] = target.caption
    assert not session.is_live(registration.token) and not session.is_live(schema.token) and session.is_live(metadata.token)
    assert session.top_step.after_context == registered_view
    assert session.undo() == source_view
    assert all(t.target_id != target.target_id for t in project.targets)
    assert registered['event_id'] in undone_event_ids(project.operation_history)
    assert cancelled == ['metadata'] and session.can_redo
    assert session.redo() == registered_view
    assert next(t for t in project.targets if t.target_id == target.target_id).to_dict() == expected
    for edit in (schema, metadata):
        with edit.completing() as accepted:
            assert not accepted
    assert cancelled == ['metadata'] and registered['event_id'] not in undone_event_ids(project.operation_history)
    session.close()
    assert not session.can_undo and not session.can_redo


def test_history_controls_drafts_and_hidden_entries(tmp_path):
    from PySide6.QtGui import QIntValidator
    from PySide6.QtWidgets import QApplication, QDialog, QFormLayout, QLineEdit
    from app.core.config_manager import ConfigManager
    from app.gui.workbench_window import WorkbenchWindow

    app = QApplication.instance() or QApplication([])
    config = ConfigManager(ROOT / 'config/default.yaml', tmp_path / 'user.yaml')
    config.save_user_section('llm.enabled', False)
    win = WorkbenchWindow(SimpleNamespace(config=config, compute=None), automation=True)
    win.show()
    try:
        app.processEvents()
        controls = win._undo_controls
        assert controls.button.text() == '← 撤回' and controls.redo_button.text() == '→ 重做'
        win._switch_stage('axis')
        assert controls.redo_button.shortcut().isEmpty()
        with transaction(win.project, 'settings.export.edit'):
            win.project.export_overrides['test'] = '原修改'
        dialog = QDialog(win)
        layout = QFormLayout(dialog)
        number = QLineEdit('5', dialog)
        number.setValidator(QIntValidator(1, 99, number))
        layout.addRow('数量', number)
        dialog.show()
        dialog.activateWindow()
        number.setFocus()
        app.processEvents()
        number.setText('8')
        app.processEvents()
        dialog.btn_undo.click()
        assert number.text() == '5' and dialog.btn_redo.isVisible() and dialog.btn_redo.isEnabled()
        dialog.btn_redo.click()
        assert number.text() == '8'
        number.setText('')
        app.processEvents()
        dialog.btn_undo.click()
        assert number.text() == '' and win.project.export_overrides['test'] == '原修改'
        number.setText('9')
        app.processEvents()
        dialog.btn_undo.click()
        number.setText('7')
        app.processEvents()
        assert not dialog.btn_redo.isEnabled()
        dialog.reject()
        controls.button.click()
        assert win.project.export_overrides == {}
        controls.redo_button.click()
        assert win.project.export_overrides['test'] == '原修改'
        for stage in ('axis', 'points', 'table', 'document'):
            win._switch_stage(stage)
            assert controls.button.isVisible() and controls.redo_button.isVisible()
        hidden = ('核对 PDF 类别刻度…', '查看智能定标复核图…', '重新计算全部数据')
        actions = {act.text(): act for act in win.axis_page.btn_axis.menu().actions()}
        for name in hidden:
            assert name in actions and not actions[name].isVisible(), name
        assert win.axis_page.btn_ocr.isHidden()
    finally:
        win.hide()
        win.deleteLater()
        app.processEvents()
