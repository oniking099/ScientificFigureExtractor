"""One inline crop confirmation; background semantic understanding and application."""
from __future__ import annotations

from copy import deepcopy
from contextlib import nullcontext
import hashlib
import json
import threading
from PySide6.QtCore import QObject, Signal, Slot, QTimer, Qt
from PySide6.QtWidgets import QAbstractItemView, QPushButton
from app.workbench.history import transaction, safe_model_config
from app.workbench.undo_job import PendingEdit
from app.workbench.models import ExtractionTarget
from app.gui.operation_status import finish_semantic_capture


def target_digest(target):
    state = target.to_dict()
    state.pop('semantic_attachments', None)
    return hashlib.sha256(json.dumps(state, ensure_ascii=False, sort_keys=True,
                                    default=str).encode('utf-8')).hexdigest()


class SemanticCaptureController(QObject):
    recognized = Signal(object)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.dialog = None  # Legacy review drafts remain readable; no dialog opens.
        self._capture = None
        self._jobs = set()
        self._job_tokens = {}
        self._deferred = {}
        self._retry = None
        self._deferred_timer = QTimer(self)
        self._deferred_timer.setInterval(250)
        self._deferred_timer.timeout.connect(self._flush_deferred)
        self.retry_button = QPushButton('重试补充信息', window)
        self.retry_button.clicked.connect(self._retry_recognition)
        window.statusBar().addPermanentWidget(self.retry_button)
        self.retry_button.hide()
        self.recognized.connect(self._recognized)
        window.doc_page.information_selected.connect(self._captured)
        window.doc_page.information_cancelled.connect(self._cancel_capture)

    def _current(self, project, target):
        return self.window.project is project and any(t is target for t in project.targets)

    def _message(self, text):
        self.window.statusBar().showMessage(text)

    def open(self):
        win = self.window
        if not win._autosave.save():
            return False
        if self._capture is not None:
            return
        if win._document is None or not win.project.targets:
            self._message('请先打开文献并框选一个图表，再补充信息。')
            return
        target = win._active_target
        if target is None or not any(t is target for t in win.project.targets):
            if len(win.project.targets) != 1:
                self._message('请先进入要补充信息的图表，再点击“框选补充信息”。')
                return
            target = win.project.targets[0]
        self._project, self._target = win.project, target
        panel = win._current_panel() if win._active_target is target else None
        if target.kind == 'chart' and len(target.panels) > 1 and panel is None:
            self._message('请先在定标或取点页选择当前子图，再补充信息。')
            return
        stage = win._current_stage()
        self._capture = {
            'project': win.project, 'target': target, 'document': win._document,
            'panel_id': panel.panel_id if panel else '', 'return_stage': stage,
            'refs': not win.stack.isHidden() and not win.doc_page.isHidden(),
        }
        win._switch_stage('document')
        win.doc_page.enter_information_mode()
        self._message('选页并框选要补充的文字，点击“确认补充”即可返回。')

    def _restore(self, job):
        win = self.window
        if not self._current(job['project'], job['target']) or win._document is not job['document']:
            return
        win._active_target = job['target']
        win._active_panel_index = next((i for i, p in enumerate(job['target'].panels)
                                        if p.panel_id == job['panel_id']), 0)
        panel = win._current_panel()
        win._selected_panel_id = panel.panel_id if panel else None
        win._sync_target_selection()
        page = {'axis': win.axis_page, 'points': win.points_page}.get(job['return_stage'])
        if page is not None and panel is not None and (page._panel is not panel or page._target is not job['target']):
            page.load_panel(job['target'], panel)
        # Keep existing widgets, selected cells and point/error crosshairs.
        win._switch_stage(job['return_stage'])
        if job['return_stage'] != 'document':
            win._toggle_refs(job['refs'])

    def _cancel_capture(self):
        job, self._capture = self._capture, None
        if job:
            self._restore(job)
            self._message('已取消补充信息。')

    def _captured(self, page_no, bbox_pt):
        job, self._capture = self._capture, None
        if not job or not self._current(job['project'], job['target']) or self.window._document is not job['document']:
            return
        from app.workbench.semantic_capture import capture_attachment
        try:
            attachment = capture_attachment(job['document'], job['target'], page_no, bbox_pt,
                                            '自动识别补充信息', job['panel_id'])
            with transaction(job['project'], 'semantic.attachment.capture', 'human',
                             {'target_id': job['target'].target_id, 'panel_id': job['panel_id'], 'page_no': page_no}):
                job['target'].semantic_attachments.append(attachment)
                self._recognize(attachment['id'], project=job['project'], target=job['target'])
        except Exception:
            self._message('截图未保存，请重新框选。')
        finally:
            self._restore(job)

    def _offer_retry(self, project, target, attachment_id, text):
        self._retry = (project, target, attachment_id)
        self.retry_button.show()
        self._message(text)

    def recover_pending(self):
        """Expose saved unfinished evidence without recropping or automatic network calls."""
        self._retry = None
        self.retry_button.hide()
        project = self.window.project
        for target in project.targets:
            if target is not self.window._active_target:
                continue
            for attachment in target.semantic_attachments:
                panel = self.window._current_panel()
                if attachment.get('panel_id') and (panel is None or attachment['panel_id'] != panel.panel_id):
                    continue
                if (attachment.get('status') in {'captured', 'recognizing', 'recognized', 'failed', 'stale'}
                        and attachment.get('image_png_b64') and attachment.get('id')
                        and (id(project), attachment['id']) not in self._jobs):
                    self._retry = (project, target, attachment['id'])
                    self.retry_button.show()
                    return

    def _retry_recognition(self):
        if self._retry is None:
            return
        project, target, attachment_id = self._retry
        if not self._current(project, target):
            self.retry_button.hide()
            self._retry = None
            return
        attachment = next((a for a in target.semantic_attachments if a['id'] == attachment_id), None)
        if target.kind == 'chart' and len(target.panels) > 1:
            current_panel = self.window._current_panel()
            if (self.window._active_target is not target or current_panel is None or not attachment
                    or attachment.get('panel_id') != current_panel.panel_id):
                self._message('请切回截图所属子图重试。未记录子图的旧截图请在当前子图重新框选。')
                return
        self._recognize(attachment_id, project=project, target=target)

    def _recognize(self, attachment_id, *, project=None, target=None):
        project = project if project is not None else self._project
        target = target if target is not None else self._target
        if not self._current(project, target):
            return
        attachment = next((a for a in target.semantic_attachments if a['id'] == attachment_id), None)
        key = (id(project), attachment_id)
        if attachment is None or key in self._jobs:
            return
        config = dict(self.window._ctx.config.get('llm') or {})
        if not config.get('enabled', False) or not config.get('base_url') or not config.get('model'):
            self._offer_retry(project, target, attachment_id,
                              '截图已保存在工程中；请在“LLM 设置”中启用模型后重试。')
            return
        self.retry_button.hide()
        panel = next((p for p in target.panels if p.panel_id == attachment.get('panel_id')), None)
        operation = self.window._operation_status.begin('读取补充截图信息', target, panel)
        if operation is None:
            self._offer_retry(project, target, attachment_id, '当前子图有任务正在运行，截图已保存，可稍后重试。')
            return
        def cancel():
            if self._job_tokens.get(key) == operation:
                self._jobs.discard(key)
                self._deferred.pop(key, None)
                self._job_tokens.pop(key, None)
            self.window._operation_status.finish(operation, '取消', '截图保留，可在原子图重试')
        session = getattr(project, '_session_undo', None)
        edit = PendingEdit(project, 'semantic.attachment.recognize',
                           followup=bool(session and session.in_action), cancel=cancel)
        def stop():
            cancel()
            edit.finish()
            with transaction(project, 'semantic.attachment.cancel', 'human',
                             {'target_id': target.target_id, 'attachment_id': attachment_id}):
                attachment['status'] = 'captured'
            self._offer_retry(project, target, attachment_id, '已取消本次识别。截图已保留，可重试。')
        self.window._operation_status.set_cancel(operation, stop)
        with edit.capture():
            with transaction(project, 'semantic.attachment.recognize.start', 'system', {'attachment_id': attachment_id}):
                attachment['status'] = 'recognizing'
        payload = {'project': project, 'target': target, 'attachment_id': attachment_id, 'pending_edit': edit,
                   '_operation_token': operation,
                   'scope_revision': getattr(target, '_scope_revision', 0),
                   'before': target_digest(target), 'cache': deepcopy(project.vlm_cache),
                   'model': safe_model_config(config)}
        snapshot = ExtractionTarget.from_dict(deepcopy(target.to_dict()))
        from app.workbench.calibration_adoption import dependencies
        payload['calibration_dependencies']=dependencies(project,target)
        screenshot = deepcopy(attachment)
        self._jobs.add(key)
        self._job_tokens[key] = operation
        self._message('正在自动读取补充信息，可继续取点；结果和截图会随工程保存。')

        def worker():
            from app.workbench.semantic_capture import recognize_attachment
            try:
                payload['result'] = recognize_attachment(screenshot, snapshot, config, payload['cache'])
            except Exception as exc:
                payload['error'] = f'识别未完成（{type(exc).__name__}），截图已保留，可重试。'
            try:
                self.recognized.emit(payload)
            except RuntimeError:
                pass
        try:
            threading.Thread(target=self.window._operation_status.worker(operation, worker),
                             daemon=True, name='semantic-screenshot').start()
        except RuntimeError:
            self._jobs.discard(key)
            self.window._operation_status.finish(operation, '未启动', '截图已保留，可重试')
            with edit.completing():
                with transaction(project, 'semantic.attachment.start.failed', 'system'):
                    attachment['status'] = 'failed'
            self._offer_retry(project, target, attachment_id, '未能启动识别；截图已保存，可重试。')

    def _editing_target(self, target):
        if self.window._active_target is not target:
            return False
        return any(view.state() == QAbstractItemView.State.EditingState
                   for page in (self.window.axis_page, self.window.points_page)
                   for view in page.findChildren(QAbstractItemView))

    def _flush_deferred(self):
        for key, payload in list(self._deferred.items()):
            if not self._editing_target(payload['target']):
                self._deferred.pop(key, None)
                self._recognized(payload)
        if not self._deferred:
            self._deferred_timer.stop()

    @Slot(object)
    @finish_semantic_capture
    def _recognized(self, payload):
        project, target = payload['project'], payload['target']
        key = (id(project), payload['attachment_id'])
        if self._job_tokens.get(key) != payload.get('_operation_token'):
            return
        edit = payload.get('pending_edit')
        if not self._current(project, target):
            self._jobs.discard(key)
            if edit:
                edit.finish()
            return
        if self._editing_target(target):
            self._deferred[key] = payload
            self._deferred_timer.start()
            return
        self._jobs.discard(key)
        with edit.completing() if edit else nullcontext(True) as live:
            if live:
                self._apply_recognition(payload, project, target)
            else:
                self.recover_pending()

    def _apply_recognition(self, payload, project, target):
        from app.workbench.calibration_adoption import dependencies_valid
        attachment = next((a for a in target.semantic_attachments if a['id'] == payload['attachment_id']), None)
        if attachment is None:
            return
        stale = (not dependencies_valid(project,target,payload.get('calibration_dependencies')) or
                 target_digest(target) != payload['before'] or
                 getattr(target, '_scope_revision', 0) != payload.get('scope_revision', 0))
        with transaction(project, 'semantic.attachment.recognize', 'model',
                         {'attachment_id': attachment['id'], 'model': payload.get('model', {}), 'stale': stale}):
            result = payload.get('result')
            if not isinstance(result, dict):
                result = {'text': '', 'proposals': [], 'warnings': [payload.get('error') or '未收到有效识别结果。']}
                attachment['status'] = 'failed'
            elif 'raw_output' in result and result['raw_output'] is None:
                attachment['status'] = 'failed'
            else:
                attachment['status'] = 'stale' if stale else 'recognized'
            attachment['result'] = result
            attachment['model'] = payload.get('model', {})
            project.vlm_cache.update(payload.get('cache', {}))
        if attachment['status'] in ('failed', 'stale'):
            reason = '识别期间图表已修改，未覆盖现有信息' if stale else '本次识别未完成'
            self._offer_retry(project, target, attachment['id'], f'{reason}；截图已保存，可重试。')
            return
        from app.workbench.semantic_capture import apply_automatic_proposals
        try:
            with transaction(project, 'semantic.attachment.apply', 'model',
                             {'attachment_id': attachment['id'], 'target_id': target.target_id, 'automatic': True}):
                applied = apply_automatic_proposals(target, attachment)
        except (ValueError, KeyError, TypeError):
            self._offer_retry(project, target, attachment['id'], '截图已保存，但信息未能应用，可重试。')
            return
        if applied and self.window._active_target is target:
            self._refresh_metadata(target)
        self.recover_pending()
        self.window._refresh_problems()
        self._message(f'已自动补充 {len(applied)} 项信息，截图和记录随工程保存。'
                      ' 未确定或与已有信息冲突的内容已保留原文。')

    def _refresh_metadata(self, target):
        win = self.window
        panel = win._current_panel()
        if panel is None:
            return
        page, table = win.points_page, win.points_page.table
        def identity(item):
            if item is None:
                return None
            field = page._field_at(item.column())
            if not field:
                header = table.horizontalHeaderItem(item.column())
                field = ('metadata', header.text() if header else item.column())
            return (item.data(Qt.ItemDataRole.UserRole), field)
        selected = [identity(item) for item in table.selectedItems()]
        current = identity(table.currentItem())
        scroll = table.verticalScrollBar().value()
        if win.axis_page._panel is panel:
            win.axis_page.title.setText(f'XY 轴定标 — {target.caption[:40] or target.target_id} / Panel {panel.label}')
        if page._panel is not panel or page._target is not target:
            return
        # Refresh text only. load_panel would cancel point/error picking, reset
        # image zoom and discard pending calibration crop edits.
        table.blockSignals(True)
        try:
            page._reload_table(defer_selection=True)
            for row in range(table.rowCount()):
                for col in range(table.columnCount()):
                    item = table.item(row, col)
                    key = identity(item)
                    if current is not None and key == current:
                        from PySide6.QtCore import QItemSelectionModel
                        table.setCurrentItem(item, QItemSelectionModel.SelectionFlag.NoUpdate)
                    if key in selected:
                        item.setSelected(True)
            table.verticalScrollBar().setValue(scroll)
        finally:
            table.blockSignals(False)
        page._on_table_selection()

