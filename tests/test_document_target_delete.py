"""Document-stage deletion against the saved Nov 27 work, using temporary copies."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from app.io.document import Document
from app.workbench.history import replay_history
from app.workbench.models import WorkbenchProject
from app.workbench.project_store import load_project, save_project
from app.gui.workbench_window import WorkbenchWindow


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def open_copy(number, tmp_path, through=None, *, directory=Path(r"D:\project\ACP文献\工程文件\高亮标记邓")):
    source = next(directory.glob(f"2026-{number} *.sfeproj"), None)
    if source is None:
        pytest.skip(f"工程 {number} 原件未安装")
    with zipfile.ZipFile(source) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        payload = archive.read("source.pdf")
    if through is not None:
        history = manifest["operation_history"]
        manifest = replay_history(history, through)
        history["events"] = history["events"][:through]
        manifest["operation_history"] = history
    project = WorkbenchProject.from_dict(manifest)
    project.source_document_bytes = payload
    destination = tmp_path / source.name
    save_project(project, destination)
    project = load_project(destination)
    class OfflineConfig:
        def get(self, key, default=None):
            return False if key in ("llm.enabled", "llm_verify.enabled") else default

        def resolve_path(self, value):
            return tmp_path / "work"

    win = WorkbenchWindow(SimpleNamespace(config=OfflineConfig(), compute=None), automation=True)
    win.project = project
    win._active_target = project.targets[0]
    win._project_file_path = destination
    pdf = tmp_path / "source.pdf"
    pdf.write_bytes(payload)
    win._engine.document = win._document = Document(pdf)
    win.doc_page.load_document(win._document)
    win._attach_session_undo()
    win._switch_stage("document")
    win._refresh_target_list()
    return win


def test_whole_figure_undo_and_empty_roundtrip(qapp, tmp_path, monkeypatch):
    win = open_copy(36, tmp_path)
    target = win.project.targets[0]
    before = copy.deepcopy(target.to_dict())
    assert [sum(len(s.points) for s in p.series) for p in target.panels] == [6, 6]
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    win._delete_target(whole=True)
    assert win.project.targets == []
    assert win.target_list.count() == 0
    assert win._active_target is None
    assert win._save_project()
    assert load_project(win._project_file_path).targets == []
    assert win._project_file_path.with_suffix(".xlsx").is_file()
    win.btn_undo.click()
    assert [t.to_dict() for t in win.project.targets] == [before]
    win.close()


def test_list_selection_owns_deletion(qapp, tmp_path, monkeypatch):
    win = open_copy(31, tmp_path, through=42)
    first, second = win.project.targets
    before = copy.deepcopy(first.to_dict())
    win.target_list.setCurrentRow(1)
    assert win._active_target is second
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    win.btn_del_target.click()
    assert [t.to_dict() for t in win.project.targets] == [before]
    assert win._active_target is first
    win.close()


def test_table_cancel_then_delete(qapp, tmp_path, monkeypatch):
    win = open_copy(33, tmp_path)
    target = win.project.targets[0]
    before = copy.deepcopy(target.to_dict())
    dialogs = []
    win.target_list.clearSelection()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: dialogs.append(args) or QMessageBox.No)
    win.btn_del_target.click()
    assert not dialogs and win.project.targets == [target]
    win.target_list.currentItem().setSelected(True)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.No)
    win.btn_del_target.click()
    assert [t.to_dict() for t in win.project.targets] == [before]
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    win.btn_del_target.click()
    assert win.project.targets == []
    win.close()


def test_adjacent_selection_follows_pdf_page(qapp, tmp_path, monkeypatch):
    win = open_copy(24, tmp_path)
    earlier = copy.deepcopy([t.to_dict() for t in win.project.targets[:-1]])
    win.target_list.setCurrentRow(2)
    assert win.doc_page._current_page == 5
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    win.btn_del_target.click()
    assert [t.to_dict() for t in win.project.targets] == earlier
    assert win.doc_page._current_page == win._active_target.page_no == 4
    win.close()


def test_check_all_panels_and_recheck_before_delete(qapp, tmp_path, monkeypatch):
    win = open_copy(36, tmp_path)
    target = win.project.targets[0]
    token = win._operation_status.begin("验证其他子图忙", target, target.panels[1])
    dialogs = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: dialogs.append(args) or QMessageBox.No)
    win._delete_target(whole=True)
    assert not dialogs
    assert win.project.targets == [target] and len(target.panels) == 2
    win._operation_status.finish(token)
    def edit_during_confirmation(*args):
        target.panels[1].title = "确认期间的新编辑"
        return QMessageBox.Yes
    monkeypatch.setattr(QMessageBox, "question", edit_during_confirmation)
    win._delete_target(whole=True)
    assert win.project.targets == [target] and len(target.panels) == 2
    assert target.panels[1].title == "确认期间的新编辑"
    win.close()


def test_document_delete_preserves_sibling_and_undoes_exact_group(qapp, tmp_path, monkeypatch):
    win = open_copy(36, tmp_path)
    target = win.project.targets[0]
    first, second = target.panels
    before = copy.deepcopy(target.to_dict())
    win.target_list.setCurrentRow(1)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    win.btn_del_target.click()
    assert [p.panel_id for p in target.panels] == [first.panel_id]
    assert win.project.targets == [target] and win.target_list.count() == 1
    assert target.panels[0].to_dict() == before["panels"][0]
    win.btn_undo.click()
    assert win.project.targets[0].to_dict() == before
    assert win.target_list.currentItem().data(Qt.UserRole + 1) == second.panel_id
    win.close()


def test_points_delete_last_group_and_restore_same_named_selection(qapp, tmp_path, monkeypatch):
    # The archived project has both same-named panels, before later user deletions.
    archive = Path(__file__).resolve().parents[1] / "测试产物/人工验收/20261128_07_工程48三页联动与填充柄/规定步骤"
    win = open_copy(48, tmp_path, directory=archive)
    target = win.project.targets[3]
    panel = target.panels[0]
    assert panel.label == win.project.targets[4].panels[0].label == "b"
    win._open_work_item(target.target_id, panel.panel_id)
    before = copy.deepcopy([t.to_dict() for t in win.project.targets])
    messages = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: messages.append(args[2]) or QMessageBox.Yes)
    win.points_page.btn_delete_panel.click()
    assert messages and "最后" in messages[0]
    assert [t.to_dict() for t in win.project.targets] == before[:3] + before[4:]
    assert win.points_page._target is win.project.targets[3]
    assert win._save_project()
    assert [t.to_dict() for t in load_project(win._project_file_path).targets] == before[:3] + before[4:]
    win.btn_undo.click()
    assert [t.to_dict() for t in win.project.targets] == before
    assert win.points_page._panel.panel_id == panel.panel_id
    assert win.target_list.currentItem().data(Qt.UserRole + 1) == panel.panel_id
    win.close()


def test_axis_delete_refreshes_document_and_points_lists(qapp, tmp_path):
    win = open_copy(36, tmp_path)
    target = win.project.targets[0]
    first, second = target.panels
    win._chart_stage = 'axis'
    win._open_work_item(target.target_id, second.panel_id)
    before = copy.deepcopy(target.to_dict())
    def confirm():
        box = QApplication.activeModalWidget()
        next(button for button in box.buttons() if button.text() == '确认删除').click()
    QTimer.singleShot(0, confirm)
    win.axis_page.btn_delete_panel.trigger()
    assert win.axis_page._panel.panel_id == first.panel_id
    assert win.target_list.currentItem().data(Qt.UserRole + 1) == first.panel_id
    win._goto_step(6)
    assert win.points_page.panel_selector.findData(second.panel_id) == -1
    win.btn_undo.click()
    assert win.project.targets[0].to_dict() == before
    assert win.axis_page._panel.panel_id == second.panel_id
    win.close()
