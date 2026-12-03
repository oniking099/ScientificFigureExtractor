"""Mode isolation with AI enabled; no model request or human GUI acceptance."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

from app.gui.workbench_window import WorkbenchWindow
from app.workbench.engine import WorkbenchEngine
from app.workbench.history import prepare_candidate, start_history, verify_history
from app.workbench.models import DataPoint, ExtractionTarget, Panel, Series, WorkbenchProject
from app.workbench.project_store import load_project, save_project
from test_project_history_gui import make_window
from test_v4_review_b07_manual import panel_with_series


@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])


class EnabledConfig:
    def get(self, key, default=None):
        llm = dict(enabled=True, api_key='offline-test-only', model='offline-model',
                   base_url='https://invalid.example/v1')
        if key in ('llm', 'llm_verify'): return llm
        if key.startswith('llm.'): return llm.get(key[4:], default)
        return default


def window(tmp_path, mode='manual'):
    target = ExtractionTarget(caption='Fig. 1. Example caption.', figure_no='Fig. 1',
                              panels=[Panel(series=[Series(points=[DataPoint(y_value=4)])])])
    target.extraction_mode = mode
    project = WorkbenchProject(targets=[target])
    start_history(project, 'test_start')
    win = make_window(project, tmp_path)
    win._ctx.config = EnabledConfig()
    return win, target


def test_mode_roundtrip_preserves_default_wire_shape_and_history(tmp_path):
    automatic = ExtractionTarget(selection_method='MANUAL')
    assert getattr(automatic, 'extraction_mode', None) == 'auto'
    assert 'extraction_mode' not in automatic.to_dict()
    manual = ExtractionTarget()
    manual.extraction_mode = 'manual'
    assert manual.to_dict().get('extraction_mode') == 'manual'
    project = WorkbenchProject(targets=[automatic, manual])
    start_history(project, 'test_start')
    loaded = load_project(save_project(project, tmp_path/'mixed.sfeproj'))
    assert [t.extraction_mode for t in loaded.targets] == ['auto', 'manual']
    assert verify_history(loaded)['valid']
    assert loaded.operation_history == project.operation_history


@pytest.mark.parametrize('method', ['_analyze_and_register', '_start_bg_semantics',
    '_start_pending_vlm_enhance', '_apply_llm_semantics', '_build_target_schema',
    '_on_vlm_propose_requested'])
@pytest.mark.parametrize('mode', ['manual', 'auto'])
def test_task_dispatch_depends_on_target_mode_not_global_ai_switch(qapp,tmp_path,monkeypatch,method,mode):
    win, target = window(tmp_path, mode)
    assert win._ctx.config.get('llm.enabled') is True
    started = []
    class ThreadSpy:
        def __init__(self, *args, **kwargs): self.job = kwargs.get('target')
        def start(self): started.append(self.job)
    monkeypatch.setattr(threading, 'Thread', ThreadSpy)
    win._pending_vlm_enhance[id(target)] = (win._ctx.config.get('llm'), win.project, win._document)
    before = copy.deepcopy(target.to_dict())
    args = [target]
    kwargs = {}
    if method == '_analyze_and_register': kwargs['manual'] = True
    if method == '_on_vlm_propose_requested': args.append(target.panels[0])
    getattr(win, method)(*args, **kwargs)
    assert len(started) == (0 if mode == 'manual' else 1), method
    if mode == 'manual':
        assert target.to_dict() == before
    win._dismiss_analysis_banner()
    win.deleteLater()


@pytest.mark.parametrize('method', ['analyze_target', 're_extract', '_reextract_panel'])
def test_manual_engine_entry_never_reaches_detection(monkeypatch, method):
    engine = WorkbenchEngine()
    target = ExtractionTarget(panels=[panel_with_series()]); target.extraction_mode = 'manual'
    before = copy.deepcopy(target.to_dict())
    def forbidden(*args, **kwargs):
        raise AssertionError('manual target reached automatic image/OCR/detection boundary')
    monkeypatch.setattr(engine, '_build_analysis_image', forbidden)
    monkeypatch.setattr(engine, 'get_analysis_image', forbidden)
    monkeypatch.setattr(engine, '_pdf_text_items', forbidden)
    if method == '_reextract_panel':
        engine._reextract_panel(target, target.panels[0], np.zeros((600,600,3),dtype=np.uint8))
    else:
        getattr(engine, method)(target)
    assert target.to_dict() == before


def test_manual_a_does_not_disable_automatic_b_in_same_project(qapp,tmp_path,monkeypatch):
    win, manual = window(tmp_path)
    automatic=ExtractionTarget(caption='Automatic B',panels=[Panel()])
    win.project.targets.append(automatic)
    started=[]
    class ThreadSpy:
        def __init__(self,*args,**kwargs): pass
        def start(self): started.append(True)
    monkeypatch.setattr(threading,'Thread',ThreadSpy)
    assert win._start_bg_semantics(manual) is False
    win._active_target=automatic
    assert win._start_bg_semantics(automatic) is True
    assert len(started)==1 and win._ctx.config.get('llm.enabled') is True
    win.deleteLater()


@pytest.mark.parametrize('callback', ['_on_vlm_enhance_done', '_on_vlm_propose_done',
                                    '_on_llm_semantics_ready', '_on_bg_semantics_ready'])
def test_late_automatic_candidate_cannot_replace_manual_target(qapp,tmp_path,monkeypatch,callback):
    win, target = window(tmp_path)
    snapshot = copy.deepcopy(target.to_dict())
    candidate = prepare_candidate(win.project, target)
    candidate.figure_no = 'automatic replacement'
    candidate.panels[0].series[0].points[0].y_value = 999
    monkeypatch.setattr(win, '_enter_panel_stage', lambda: None)
    if callback == '_on_vlm_enhance_done':
        win._on_vlm_enhance_done(candidate, 'complete', True)
    elif callback == '_on_vlm_propose_done':
        win._on_vlm_propose_done(candidate, candidate.panels[0], 'complete')
    elif callback == '_on_llm_semantics_ready':
        win._on_llm_semantics_ready(candidate, {})
    else:
        win._on_bg_semantics_ready(dict(target=target,candidate=candidate,snapshot=snapshot,
            project=win.project,document=win._document,vlm_epoch=0,message='complete'))
    assert target.to_dict() == snapshot
    assert verify_history(win.project)['valid']
    win.deleteLater()


def test_manual_reextract_request_does_not_postprocess(qapp,tmp_path,monkeypatch):
    import app.workbench.v4_pipeline as pipeline
    win, target = window(tmp_path)
    calls = []
    monkeypatch.setattr(win._engine, 're_extract', lambda *a:calls.append('reextract'))
    monkeypatch.setattr(pipeline, 'post_process_target', lambda *a,**kw:calls.append('postprocess'))
    win._reextract_with_history(target)
    assert calls == []
    win.deleteLater()


def test_manual_analysis_completion_is_not_registered_as_automatic(qapp,tmp_path,monkeypatch):
    win, target = window(tmp_path)
    calls = []
    for method in ('_apply_llm_semantics','_build_target_schema','_start_bg_semantics',
                   '_start_pending_vlm_enhance','_enter_panel_stage','_maybe_prompt_manual_calibration'):
        monkeypatch.setattr(win, method, lambda *a, _name=method:calls.append(_name))
    win._on_v4_analysis_ready(target, True, 'complete')
    assert calls == []
    assert len(win.project.targets) == 1
    win.deleteLater()


def test_existing_bat_runs_workspace_module_and_forwards_document_without_desktop(tmp_path):
    # Run a copied launcher against a tiny stand-in app, not the user's GUI.
    root = Path(__file__).resolve().parents[1]
    workspace = tmp_path/'workspace with spaces'; workspace.mkdir()
    scripts = workspace/'.venv/Scripts'; scripts.mkdir(parents=True)
    shutil.copy2(root/'.venv/Scripts/pythonw.exe', scripts/'pythonw.exe')
    shutil.copy2(root/'.venv/pyvenv.cfg', workspace/'.venv/pyvenv.cfg')
    bat = workspace/'启动V4.bat'; shutil.copy2(root/'启动V4.bat', bat)
    app = workspace/'app'; app.mkdir(); (app/'__init__.py').write_text('')
    (app/'main.py').write_text('import json,os,sys\nfrom pathlib import Path\n'
        'Path("launch.json").write_text(json.dumps({"cwd":os.getcwd(),"argv":sys.argv[1:]}),encoding="utf-8")\n',encoding='utf-8')
    document = tmp_path/'中文 文献.sfeproj'
    # cmd /s /c strips its outer pair; keep an inner pair around each path.
    command = f'cmd.exe /d /s /c ""{bat}" "{document}""'
    result = subprocess.run(command, cwd=tmp_path,
        env=dict(os.environ,PYTHONUTF8='1'), stdin=subprocess.DEVNULL, capture_output=True,
        timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
    evidence = workspace/'launch.json'
    assert evidence.exists(), (f'Launcher did not run the workspace module: exit={result.returncode}; '
                               f'stderr={result.stderr!r}')
    assert json.loads(evidence.read_text(encoding='utf-8')) == dict(cwd=str(workspace),argv=[str(document)])
