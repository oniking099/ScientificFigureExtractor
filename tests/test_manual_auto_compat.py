"""Characterize existing automatic routing before adding a separate manual mode.

These are developer contracts, not evidence of human GUI acceptance.
"""
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
import copy
import pytest
from PySide6.QtWidgets import QApplication, QInputDialog

from app.gui.pages.document_page import DocumentPage
from app.gui.workbench_window import WorkbenchWindow
from app.workbench.models import ExtractionTarget, SelectionMethod
from app.workbench.project_store import load_project, save_project
from app.workbench.history import verify_history, state_of


@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])


def test_default_rubber_selection_uses_existing_analysis_dispatch(qapp, monkeypatch):
    created = []; dispatched = []
    def create(page, box, kind):
        target = ExtractionTarget(page_no=page, kind=kind, selection_method=SelectionMethod.MANUAL)
        created.append((page, box, kind, target))
        return target
    page = DocumentPage(SimpleNamespace(create_manual_target=create))
    page._doc = object(); page._page_no = 3; page._view_dpi = 144
    host = SimpleNamespace(_analyze_and_register=lambda target, **kw: dispatched.append((target,kw)))
    page.target_created.connect(lambda target: WorkbenchWindow._on_manual_target(host, target))
    monkeypatch.setattr('app.gui.pages.document_page._ask_crop_identity', lambda *_: ('chart', '2', None))
    page._on_rubber(20, 40, 200, 240)
    assert created[0][:3] == (3, (10,20,100,120), 'chart')
    assert dispatched == [(created[0][3], {'manual': True})]
    assert getattr(created[0][3], 'extraction_mode', 'auto') == 'auto'
    page.close()


@pytest.mark.parametrize('kind', ['chart', 'table'])
def test_auto_discovery_keeps_chart_and_table_dispatch(qapp, monkeypatch, kind):
    target = ExtractionTarget(kind=kind, page_no=4, selection_method=SelectionMethod.AUTO)
    calls = []
    monkeypatch.setattr(QInputDialog, 'getItem', lambda parent,title,label,items,*a: (items[0], True))
    host = SimpleNamespace(_engine=SimpleNamespace(auto_discover=lambda page:[target]),
        _busy=lambda text:nullcontext(), _analyze_and_register=lambda t,**kw:calls.append((t,kw)))
    WorkbenchWindow._on_auto_discover(host, 4)
    assert calls == [(target, {'manual': False})]


def test_real_legacy_history_survives_roundtrip_without_rewriting_events(tmp_path):
    root = Path(__file__).resolve().parents[1]
    source = root / '测试产物/开发回归/20261028_manual_workflow/origin/legacy_engela.sfeproj'
    project = load_project(source)
    assert verify_history(project)['valid']
    before = state_of(project); history = copy.deepcopy(project.operation_history)
    path = save_project(project, tmp_path / 'legacy.sfeproj')
    loaded = load_project(path)
    assert verify_history(loaded)['valid']
    assert state_of(loaded) == before
    assert loaded.operation_history == history
