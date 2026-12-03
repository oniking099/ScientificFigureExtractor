"""Route a range edit to the selected panel and back to the invoking page."""
from copy import deepcopy

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QApplication

from app.gui.workbench_view import restore_position


class PanelReframeNavigation(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.origin = None
        self.queued = None
        self.retry = QTimer(self)
        self.retry.setSingleShot(True)
        self.retry.setInterval(40)
        self.retry.timeout.connect(self._enter)
        window.btn_reframe.clicked.connect(self.request)
        window.axis_page.panel_reframe_requested.connect(self.request)
        window.axis_page.panel_reframe_finished.connect(self.finish)
        window.operation_status.reframe_button.clicked.connect(self.request)

    def reset(self):
        self.origin = self.queued = None
        self.retry.stop()

    def request(self):
        win = self.window
        target, panel = win._active_target, win._current_panel()
        if (panel is None or not any(t is target for t in win.project.targets)
                or (win._document is None and getattr(target, '_analysis_image', None) is None)):
            return
        if self.queued is not None or (win._current_stage() == 'axis' and win.axis_page.is_panel_reframing()):
            return
        context = win._undo_context()
        context.update(chart_stage=win._chart_stage, references_visible=not win.doc_page.isHidden())
        self.queued = (win.project, target, panel, context)
        # Even a request queued during disk I/O fences earlier measurements.
        # This monotonic number is runtime-only, so a frozen save stays coherent.
        panel._range_epoch = getattr(panel, '_range_epoch', 0) + 1
        self._enter()

    def _enter(self):
        if self.queued is None:
            return
        win = self.window
        project, target, panel, context = self.queued
        if (project is not win.project or target is not win._active_target or panel is not win._current_panel()
                or not any(t is target for t in project.targets)):
            self.reset()
            return
        # Preserve the original owner across a save dialog or a short atomic
        # commit. Never reenter either writer or replay the click on the next item.
        tasks = win._operation_status.for_panel(target, panel)
        if win._autosave.writing or any(op.synchronous or op.control.committed for _, op in tasks):
            for _, op in tasks:
                if op.cancel_for_range and not op.control.committed:
                    op.control.cancel()
            self.retry.start()
            return
        self.queued = None
        focus = QApplication.focusWidget()
        if focus is not None and focus.window() is win:
            focus.clearFocus()
        self.origin = context
        win._open_reframe_editor(target, panel)
        if not win.axis_page.is_panel_reframing():
            self.origin = None
        win._refresh_operation_controls()
        win._update_undo_controls()

    def draft(self):
        draft = self.window.axis_page.panel_reframe_draft()
        if draft is not None and self.origin is not None:
            draft['return_view'] = deepcopy(self.origin)
        return draft

    def restore(self, draft):
        win = self.window
        if win.axis_page.restore_panel_reframe_draft(draft):
            origin = draft.get('return_view') or {}
            if (origin.get('target_id') == win._active_target.target_id
                    and origin.get('panel_id') == win._current_panel().panel_id
                    and origin.get('stage') in ('document', 'axis', 'points')):
                self.origin = deepcopy(origin)
            win._refresh_operation_controls()
            win._update_undo_controls()

    def finish(self, changed):
        win = self.window
        context, self.origin = self.origin, None
        panel = win._current_panel()
        if (context and panel is not None and panel.panel_id == context.get('panel_id')
                and win._active_target.target_id == context.get('target_id')):
            panel._range_epoch = getattr(panel, '_range_epoch', 0) + 1
            if context['stage'] != 'axis':
                win._return_from_reframe(context)
                restore_position(win, context['stage'], context.get('position', {}))
            if changed:
                win.statusBar().showMessage('已原位更新当前子图范围，原数据保留，可撤回。', 8000)
        if changed:
            win._refresh_target_list()
            win._refresh_problems(prepare_conditions=False)
        win._refresh_operation_controls()
        win._update_undo_controls()
