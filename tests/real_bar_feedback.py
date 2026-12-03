"""Detached inputs from the read-only 79–84 acceptance copies."""
from contextlib import contextmanager
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from app.workbench.engine import WorkbenchEngine
from app.workbench.history import replay_history
from app.workbench.models import WorkbenchProject
from app.workbench.project_store import load_project


EVIDENCE = Path(__file__).resolve().parents[1] / '测试产物/人工验收/20261119_01_人工编辑联动与单误差/原始副本'


@contextmanager
def real_chart(number, tmp_path, event=None):
    path = next(EVIDENCE.glob(f'2026-{number} *.sfeproj'), None)
    if path is None:
        pytest.skip(f'缺少工程 {number} 的只读验收副本')
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        source = archive.read('source.pdf')
    if event is None:
        project = load_project(path)
    else:
        manifest.update(replay_history(manifest['operation_history'], through=event))
        manifest.pop('operation_history', None)
        project = WorkbenchProject.from_dict(manifest)
    project.source_document_bytes = source
    pdf = tmp_path / f'{number}.pdf'
    pdf.write_bytes(source)
    engine = WorkbenchEngine()
    engine.load_document(pdf)
    try:
        yield project, engine
    finally:
        engine.document.close()


def extract_result(project, target, panel, engine):
    import time
    from PySide6.QtWidgets import QApplication
    from app.gui.panel_jobs import PanelJobs

    app = QApplication.instance() or QApplication([])
    jobs = PanelJobs()
    results = []
    jobs.finished.connect(results.append)
    assert jobs.submit(project, target, panel, engine, 'extract')
    deadline = time.monotonic() + 30
    while not results and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    assert results, '取点线程超时'
    return results[0]


@contextmanager
def automatic_charts(number, events, tmp_path):
    from app.workbench.models import ExtractionTarget
    path = next(EVIDENCE.glob(f'2026-{number} *.sfeproj'), None)
    if path is None:
        pytest.skip(f'缺少工程 {number} 的只读验收副本')
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        pdf = tmp_path / f'{number}.pdf'
        pdf.write_bytes(archive.read('source.pdf'))
    engine = WorkbenchEngine()
    engine.load_document(pdf)
    try:
        history = manifest['operation_history']['events']
        yield engine, [ExtractionTarget.from_dict(history[n-1]['details']['automatic_result']) for n in events]
    finally:
        engine.document.close()
