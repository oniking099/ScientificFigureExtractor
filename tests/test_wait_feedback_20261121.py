from pathlib import Path
from types import SimpleNamespace
import os
import subprocess
import sys
import pytest

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
OLD_EXE = ROOT/'dist/工程关联/20261121-124643-068014/ScientificFigureExtractor/ScientificFigureExtractor.exe'


def test_real_frozen_worker_uses_local_pipe_only():
    if not os.environ.get('SFE_TEST_EXE'):
        pytest.skip('显式指定SFE_TEST_EXE，才运行实际冻结EXE的本地进程检查')
    exe = Path(os.environ['SFE_TEST_EXE'])
    assert exe.is_file()
    result = subprocess.run([sys.executable, '-B', str(ROOT/'tests/frozen_pipe_probe.py'), str(exe)],
                            cwd=ROOT, capture_output=True, text=True, encoding='utf8',
                            timeout=18, creationflags=subprocess.CREATE_NO_WINDOW)
    assert result.returncode == 0, result.stderr
    assert '"offline_frozen_spawn": true' in result.stdout


def test_wait_display_is_large_central_and_names_the_blocked_action(tmp_path):
    from app.core.config_manager import ConfigManager
    from app.gui.workbench_window import WorkbenchWindow
    from app.workbench.models import ExtractionTarget, Panel
    app = QApplication.instance() or QApplication([])
    cfg = ConfigManager(ROOT/'config/default.yaml', tmp_path/'user.yaml')
    cfg.save_user_section('llm.enabled', False)
    win = WorkbenchWindow(SimpleNamespace(config=cfg, compute=None), automation=True)
    target = ExtractionTarget(figure_no='Fig.1', panels=[Panel(label='b')])
    win.project.targets = [target]
    win._active_target = target
    win._active_panel_index = 0
    win.axis_page._target = target
    win.axis_page._panel = target.panels[0]
    before = target.to_dict()
    win.resize(1200, 820)
    win.show()
    app.processEvents()
    token = win._operation_status.begin('智能定标', target, target.panels[0])
    win._operation_status.phase(token, '等待视觉模型返回；当前组添加刻度暂不可用')
    cancelled = []
    win._operation_status.set_cancel(token, lambda: cancelled.append(True))
    QTest.qWait(2100)
    view = win.operation_status
    assert view.primary_label.font().pixelSize() >= 28
    assert view.height() >= 95
    assert view.overlay.isVisible() and view.overlay.width() >= 600
    assert '智能定标' in view.primary_label.text()
    assert '图 1' in view.detail_label.text() and 'b' in view.detail_label.text()
    assert '添加刻度' in view.phase_label.text()
    assert '已等待' in view.elapsed_label.text()
    assert not win.axis_page.btn_add_tick.isEnabled()
    win.grab().save(str(ROOT/'测试产物/开发回归/20261121_02_智能定标启动与醒目提示/等待提示_开发渲染.png'))
    view.cancel_button.click()
    app.processEvents()
    assert cancelled == [True]
    assert not win._operation_status.is_busy(target, target.panels[0])
    assert not view.overlay.isVisible()
    assert win.axis_page.btn_add_tick.isEnabled()
    assert target.to_dict() == before
    win.hide()
    win.project._session_undo.close()
    win.deleteLater()
    app.processEvents()


def test_cancelled_task_is_removed_before_a_retry():
    from app.gui.operation_status import OperationStatus
    from app.workbench.models import ExtractionTarget, Panel
    app = QApplication.instance() or QApplication([])
    status = OperationStatus()
    target = ExtractionTarget(panels=[Panel(label='b')])
    panel = target.panels[0]
    old = status.begin('智能定标', target, panel)
    status.set_cancel(old, lambda: None)
    assert status.cancel(old)
    new = status.begin('智能定标', target, panel)
    assert new and new != old
    status.finish(old, '旧请求结束')
    assert new in status.tasks and status.is_busy(target, panel)
    status.finish(new)


def test_real_smart_cancel_restores_manual_tick_mode(tmp_path, monkeypatch):
    import threading
    from PySide6.QtTest import QTest
    from PySide6.QtCore import Qt
    from app.core.config_manager import ConfigManager
    from app.gui.workbench_window import WorkbenchWindow
    from app.workbench.project_store import load_project
    app = QApplication.instance() or QApplication([])
    cfg = ConfigManager(ROOT/'config/default.yaml', tmp_path/'user.yaml')
    cfg.save_user_sections({'llm': {'enabled': True, 'base_url': 'https://offline.invalid/v1',
                                   'model': 'offline-local-check', 'api_key': 'not-a-real-key'},
                            'llm_verify': {'enabled': False}})
    win = WorkbenchWindow(SimpleNamespace(config=cfg, compute=None), automation=True)
    win.project._session_undo.close()
    win.project = load_project(ROOT/'测试产物/开发回归/20261121_02_智能定标启动与醒目提示/2026-2 Longxin He et al.2025.sfeproj')
    win._attach_session_undo()
    source = tmp_path/'source.pdf'
    source.write_bytes(win.project.source_document_bytes)
    win._document = win._engine.load_document(source)
    win.doc_page._doc = win._document
    target = next(t for t in win.project.targets if len(t.panels) == 4)
    panel = next(p for p in target.panels if p.label == 'b')
    win._active_target = target
    win._active_panel_index = target.panels.index(panel)
    win._selected_panel_id = panel.panel_id
    win._autosave_suspended = 1
    win._switch_stage('axis')
    win.axis_page.load_panel(target, panel)
    win.show()
    app.processEvents()
    before = target.to_dict()
    # Hold only the network worker. The actual GUI job/session/cancel path runs.
    monkeypatch.setattr(threading.Thread, 'start', lambda self: None)
    win._smart_calibration_requested(target, tuple(panel.bbox_analysis))
    QTest.qWait(2100)
    assert id(target) in win._smart_calibration_jobs.jobs
    assert not win.axis_page.btn_add_tick.isEnabled()
    assert win.operation_status.overlay.isVisible()
    win.operation_status.cancel_button.click()
    app.processEvents()
    assert id(target) not in win._smart_calibration_jobs.jobs
    assert not win._operation_status.is_busy(target, panel)
    assert win.axis_page.btn_add_tick.isEnabled()
    QTest.mouseClick(win.axis_page.btn_add_tick, Qt.LeftButton)
    app.processEvents()
    assert win.axis_page.btn_add_tick.isChecked()
    assert win.axis_page._pending_click == panel.axis_groups[win.axis_page.tabs.currentIndex()].group_id
    assert win.axis_page.image_view._click_mode
    assert target.to_dict() == before
    win.hide()
    win.project._session_undo.close()
    win._document.close()
    win.deleteLater()
    app.processEvents()
