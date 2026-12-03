"""Development checks against archived user projects; never desktop acceptance."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
INPUTS = ROOT / '测试产物/开发回归/20261121_01_子图隔离自动保存/原始工程'


@pytest.fixture
def autosave_window(tmp_path):
    from app.core.config_manager import ConfigManager
    from app.gui.workbench_window import WorkbenchWindow
    from app.workbench.project_store import load_project, save_project
    from app.workbench.history import project_content_digest
    app = QApplication.instance() or QApplication([])
    cfg = ConfigManager(ROOT/'config/default.yaml', tmp_path/'user.yaml')
    cfg.save_user_section('llm.enabled', False)
    win = WorkbenchWindow(SimpleNamespace(config=cfg, compute=None), automation=True)
    win.project._session_undo.close()
    win.project = load_project(INPUTS/'2026-1 Engela_STE_2021.sfeproj')
    win._attach_session_undo()
    win._active_target = win.project.targets[0]
    win._active_panel_index = 0
    win._selected_panel_id = win._current_panel().panel_id
    win._project_file_path = tmp_path/'保存核验.sfeproj'
    save_project(win.project, win._project_file_path)
    win._saved_content_digest = project_content_digest(win.project)
    win._project_file_path.with_suffix('.xlsx').write_bytes(
        (INPUTS/'2026-1 Engela_STE_2021.xlsx').read_bytes())
    yield win
    win.project._session_undo.close()
    win.hide()
    win.deleteLater()
    app.processEvents()


def test_busy_named_operation_blocks_conflicts():
    from app.gui.operation_status import OperationStatus
    from app.workbench.models import ExtractionTarget, Panel
    app = QApplication.instance() or QApplication([])
    target = ExtractionTarget(figure_no='Fig.1', panels=[Panel(label='a'), Panel(label='b')])
    status = OperationStatus()
    token = status.begin('智能定标', target, target.panels[0])
    assert token is not None
    assert all(word in status.text for word in ('智能定标', 'Fig.1', 'a', '正在'))
    assert status.begin('自动识别刻度', target, target.panels[0]) is None
    assert '智能定标' in status.text and status.is_busy(target, target.panels[0])
    other = status.begin('自动取点', target, target.panels[1])
    assert other is not None
    status.phase(token, '等待模型复核')
    assert '等待模型复核' in status.text and '自动取点' in status.text
    status.finish(other, '失败', '未检测到有效结果')
    assert '智能定标' in status.text and status.is_busy(target, target.panels[0])
    status.finish(token, '取消', '保留原数据')
    assert not status.is_busy(target, target.panels[0])
    assert all(word in status.text for word in ('智能定标', '取消', '保留原数据'))


def test_autosave_unconfirmed_navigation_reopen(autosave_window):
    from app.workbench.history import transaction
    from app.workbench.project_store import load_project
    from app.workbench.models import ReviewState
    win = autosave_window
    target = win._active_target
    before_other = deepcopy(target.panels[1].to_dict())
    xlsx = win._project_file_path.with_suffix('.xlsx').read_bytes()
    with transaction(win.project, 'point.edit', 'human', {'panel_id': target.panels[0].panel_id}):
        point = target.panels[0].series[0].points[0]
        point.extra.setdefault('table_values', {})['series'] = '未确认的人工修改'
        target.panels[0].series[0].review_state = ReviewState.PENDING
    steps = len(win.project._session_undo._steps)
    assert win._select_panel(target, 1) is not False
    saved = load_project(win._project_file_path)
    assert saved.targets[0].panels[0].series[0].points[0].extra['table_values']['series'] == '未确认的人工修改'
    assert saved.targets[0].panels[0].series[0].review_state == ReviewState.PENDING
    assert target.panels[1].to_dict() == before_other
    assert win._project_file_path.with_suffix('.xlsx').read_bytes() == xlsx
    assert len(win.project._session_undo._steps) == steps
    assert win._active_panel_index == 1
    with transaction(win.project, 'target.delete', 'human'):
        win.project.targets.clear()
    win._active_target = win._selected_panel_id = None
    win._active_panel_index = 0
    assert win._autosave.save()
    assert load_project(win._project_file_path).targets == []


def test_autosave_failure_and_snapshot_order(autosave_window, monkeypatch):
    from app.gui import project_autosave
    from app.workbench.history import transaction
    from app.workbench.project_store import load_project
    win = autosave_window
    original = win._project_file_path.read_bytes()
    target = win._active_target
    with transaction(win.project, 'panel.rename', 'human'):
        target.panels[0].title = '最新人工标题'
    writer = project_autosave.save_project
    def fail(*args, **kwargs):
        raise OSError('磁盘写入失败')
    monkeypatch.setattr(project_autosave, 'save_project', fail)
    assert win._select_panel(target, 1) is False
    assert win._active_panel_index == 0
    assert win._project_file_path.read_bytes() == original
    assert target.panels[0].title == '最新人工标题'
    assert '自动保存' in win.statusBar().currentMessage()
    loaded = []
    monkeypatch.setattr(win.axis_page, 'load_panel', lambda *args, **kwargs: loaded.append(args))
    problem = SimpleNamespace(target_id=target.target_id, panel_id=target.panels[1].panel_id, point_id='')
    assert win._locate_problem(problem) is False
    assert loaded == [] and win._active_panel_index == 0
    monkeypatch.setattr(project_autosave, 'save_project', writer)
    assert win._select_panel(target, 1) is not False
    assert load_project(win._project_file_path).targets[0].panels[0].title == '最新人工标题'
    assert win.project._session_undo.can_undo
