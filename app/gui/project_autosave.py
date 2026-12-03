"""Serialize a frozen project before navigation, without exporting or cancelling work."""
from copy import deepcopy
from functools import wraps
from pathlib import Path

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from app.workbench.history import adopt_history_tail, checkpoint, project_content_digest
from app.workbench.models import WorkbenchProject
from app.workbench.project_store import save_project


def before_navigation(method):
    @wraps(method)
    def wrapped(window, *args, **kwargs):
        if getattr(window, '_autosave_suspended', 0) or getattr(window, '_navigation_depth', 0):
            return method(window, *args, **kwargs)
        autosave = getattr(window, '_autosave', None)
        if autosave is not None and not autosave.save():
            window._sync_target_selection()
            if window._active_target is not None and not window.stack.isHidden():
                window.stack.currentWidget().panel_selector.refresh()
            return False
        window._navigation_depth = 1
        try:
            return method(window, *args, **kwargs)
        finally:
            window._navigation_depth = 0
    return wrapped


def suspend_autosave(method):
    @wraps(method)
    def wrapped(window, *args, **kwargs):
        window._autosave_suspended = getattr(window, '_autosave_suspended', 0) + 1
        try:
            return method(window, *args, **kwargs)
        finally:
            window._autosave_suspended -= 1
    return wrapped


class ProjectAutosave:
    def __init__(self, window):
        self.window = window
        self.writing = False
        self.last_view = None

    def save(self):
        from app.gui.command_log import logger
        from uuid import uuid4
        win = self.window
        project = win.project
        if (not project.document_path or getattr(win, '_autosave_suspended', 0)
                or (not project.targets and win._project_file_path is None)):
            return True
        if self.writing:
            logger.info('project.autosave blocked busy project=%s',win._project_file_path)
            win.statusBar().showMessage('工程自动保存正在写入，请等待完成后再切换。', 8000)
            return False
        self.writing = True
        operation_id = None
        try:
            focused = QApplication.focusWidget()
            if focused is not None and focused.window() is win:
                focused.clearFocus()
            if any(t.kind == 'table' for t in project.targets):
                from app.tables.blank_dimensions import compact_project_tables
                if win._active_target is not None and win._active_target is win.table_page.target:
                    win.table_page.finish_blank_edits()
                compact_project_tables(project)
            win._capture_project_view()
            digest = project_content_digest(project)
            if (win._project_file_path is not None and not win._migration_copy
                    and digest == win._saved_content_digest
                    and project.view_state.get("image_views", {}) == (self.last_view or {}).get("image_views", {})
                    and project.view_state.get("pending_collection_region") == (self.last_view or {}).get("pending_collection_region")
                    and project.view_state.get("pending_reframe") == (self.last_view or {}).get("pending_reframe")
                    and not getattr(project, '_model_audit_dirty', False)):
                return True
            path = win._project_file_path
            operation_id = uuid4().hex
            if path is None or win._migration_copy:
                name = Path(project.source_document_name or project.document_path).stem
                if win._migration_copy:
                    name += '（迁移）'
                chosen = QFileDialog.getExistingDirectory(win, '选择工程自动保存位置（仅保存工程）',
                                                         str(Path(project.document_path).parent))
                if not chosen:
                    logger.info('project.autosave id=%s outcome=directory_cancelled',operation_id)
                    win.statusBar().showMessage('工程自动保存已取消，保留当前页面和编辑。', 8000)
                    return False
                path = Path(chosen)/f'{name}.sfeproj'
                if path.exists() and QMessageBox.question(
                        win, '替换已有工程？', f'自动保存将更新：\n{path}\nExcel不会更新。',
                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    logger.info('project.autosave id=%s outcome=overwrite_cancelled',operation_id)
                    return False
            checkpoint(project, 'project.autosave.prepare', 'system',{'operation_id':operation_id})
            snapshot = WorkbenchProject.from_dict(deepcopy(project.to_dict()))
            snapshot.source_document_bytes = project.source_document_bytes
            snapshot.rendered_pdf_bytes = project.rendered_pdf_bytes
            # No event-loop pumping after freezing: no later GUI edit can be overwritten.
            win.statusBar().showMessage('工程自动保存｜正在写入完整工程；Excel暂不更新')
            save_project(snapshot, path)
            project.source_document_bytes = snapshot.source_document_bytes
            project.source_document_name = snapshot.source_document_name
            project.updated_at = snapshot.updated_at
            adopt_history_tail(project, snapshot)
            project._model_audit_dirty = False
            win._project_file_path = Path(path)
            win._saved_content_digest = project_content_digest(snapshot)
            win._migration_copy = False
            self.last_view = deepcopy(project.view_state)
            win.autosave_status.setText('工程已自动保存；Excel待点击“保存”更新')
            win.statusBar().showMessage(f'工程已自动保存：{path}；Excel未更新。', 8000)
            logger.info('project.autosave id=%s outcome=project_saved xlsx=not_requested path=%s',operation_id,path)
            return True
        except Exception as exc:
            logger.warning('project.autosave id=%s outcome=failed error=%s',operation_id,type(exc).__name__)
            win.statusBar().showMessage(f'工程自动保存失败：{exc}。当前页面和编辑已保留，请重试切换或另存为。', 15000)
            return False
        finally:
            self.writing = False
