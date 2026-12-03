from copy import deepcopy
from pathlib import Path
from shutil import copyfile
from threading import Lock
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from app.core.config_manager import ConfigManager
from app.gui.pages.table_page import TablePage
from app.gui.workbench_window import WorkbenchWindow
from app.workbench.history import replay_history
from app.workbench.project_store import load_project
from app.workbench.session_undo import SessionUndo


def test_reread_restores_saved_marra_crop_and_undo_restores_edits(tmp_path, monkeypatch):
    archive = Path(__file__).resolve().parents[1] / '测试产物/人工验收/20261123_05_表格取数页编辑/原始副本'
    saved_file = archive / '2026-8 Marra, E.et al.2026.sfeproj'
    test_file = tmp_path / saved_file.name
    copyfile(saved_file, test_file)
    before_open = test_file.read_bytes()
    original = load_project(saved_file)
    app = QApplication.instance() or QApplication([])
    config = ConfigManager(Path(__file__).resolve().parents[1] / 'config/default.yaml', tmp_path/'user.yaml')
    config.set('tasks.work_root', str(tmp_path))
    config.set('llm.enabled', False)
    window = WorkbenchWindow(SimpleNamespace(config=config, compute=None), automation=True)
    window._engine.table_structure_reviewer = None
    window.show()
    window.activateWindow()
    app.processEvents()
    window.load_project_file(test_file)
    assert test_file.read_bytes() == before_open
    project = window.project
    edited, reference = project.targets
    assert edited.target_id == 'tgt-ccdd908c' and reference.target_id == 'tgt-47eece08'
    document = window._engine.document
    crops = []
    render = document.render_crop

    def record_crop(page_no, bounds, dpi):
        crops.append((page_no, tuple(bounds), dpi))
        return render(page_no, bounds, dpi)

    monkeypatch.setattr(document, 'render_crop', record_crop)
    history = project._session_undo
    page = window.table_page
    button = next(b for b in page.findChildren(QPushButton) if b.text() == '重新读取框内表格')
    old, other = (t.to_dict() for t in original.targets)
    assert old['table_cells'] == [] and old['empty_table_rows'] == 1
    source = original.source_document_bytes
    try:
        assert page.target is reference
        target_item = window.target_list.item(0)
        QTest.mouseClick(window.target_list.viewport(), Qt.LeftButton,
                         pos=window.target_list.visualItemRect(target_item).center())
        assert page.target is edited and edited.to_dict() == old and not crops
        QTest.mouseClick(button, Qt.LeftButton)
        saved = deepcopy(edited.to_dict())
        data = {(c['row'], c['col']): c['text'] for c in edited.table_cells}
        expected = {(c['row'], c['col']): c['text'] for c in reference.table_cells}
        assert len(expected) == 156 and data == expected, page.hint.text()
        assert sum(isinstance(data[row, col], (float, int)) for row in range(1, 10)
                   for col in range(2, 12)) == 90
        assert not any(c.get('manual_edit') for c in edited.table_cells)
        assert '13' in page.hint.text() and '12' in page.hint.text()
        assert crops == [(9, edited.bbox_pt, edited.analysis_dpi)]
        assert history.top_step.action == 'table.reread'
        page.grid.setFocus()
        QTest.keyClick(page.grid, Qt.Key_Z, Qt.ControlModifier)
        app.processEvents()
        assert edited.to_dict() == old and not history.can_undo
        QTest.mouseClick(window.btn_redo, Qt.LeftButton)
        app.processEvents()
        assert edited.to_dict() == saved
        assert reference.to_dict() == other and project.source_document_bytes == source
        assert replay_history(project.operation_history)['targets'] == [saved, other]

        # Explicit save and navigation autosave both end an unused insertion.
        page.insert_rows(page.grid.rowCount())
        assert page.grid.rowCount() == 14
        QTest.mouseClick(window.btn_save, Qt.LeftButton)
        assert page.grid.rowCount() == 13 and test_file.with_suffix('.xlsx').exists()
        assert load_project(test_file).targets[0].to_dict() == edited.to_dict()
        page.insert_column(page.grid.columnCount())
        assert page.grid.columnCount() == 13
        QTest.mouseClick(window.target_list.viewport(), Qt.LeftButton,
                         pos=window.target_list.visualItemRect(window.target_list.item(1)).center())
        assert page.target is reference and page.grid.columnCount() == 12
        assert load_project(test_file).targets[0].to_dict() == edited.to_dict()
        assert len(edited.table_cells) == 156
    finally:
        window.hide()
        window.deleteLater()
        app.processEvents()
        document.close()


def test_reread_empty_table_is_undoable_and_reports_identical_or_failed_reads():
    from app.workbench.models import ExtractionTarget, WorkbenchProject

    app = QApplication.instance() or QApplication([])
    target = ExtractionTarget(kind='table', empty_table_rows=1)
    project = WorkbenchProject(targets=[target])
    history = SessionUndo(project, dict, lambda: None)
    target._history_project = project
    project._runtime_lock = Lock()
    fresh = [dict(row=0, col=0, text='Label', table_role='identifier'),
             dict(row=1, col=0, text='A')]

    class Source:
        document = SimpleNamespace(page_count=1)

        def _extract_table_cells(self, candidate):
            assert candidate.table_cells == [] and not candidate.empty_table_rows
            candidate.table_cells = deepcopy(fresh)
            return len(fresh)

    page = TablePage(Source(), lambda: project)
    page.load_target(target)
    button = next(b for b in page.findChildren(QPushButton) if b.text() == '重新读取框内表格')
    try:
        button.click()
        assert target.table_cells == fresh and target.empty_table_rows == 0
        button.click()
        assert '一致' in page.hint.text() and '1' in page.hint.text()
        history.undo()
        assert target.table_cells == [] and target.empty_table_rows == 1
        history.redo()
        assert target.table_cells == fresh
        page.engine._extract_table_cells = lambda candidate: 0
        button.click()
        assert '未读出' in page.hint.text() and target.table_cells == fresh
    finally:
        page.close()
