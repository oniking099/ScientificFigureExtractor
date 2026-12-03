"""Named, origin-bound operation state independent of transient status messages."""
from dataclasses import dataclass, field
import time
from functools import wraps
from uuid import uuid4
from PySide6.QtCore import QObject, Signal
from app.core.task_feedback import TaskCancelled, TaskControl
from app.workbench.caption_registry import display_identity


@dataclass
class Operation:
    name: str
    target_id: str
    panel_id: str
    origin: str
    phase: str = '正在准备'
    exclusive: bool = True
    started_at: float = field(default_factory=time.monotonic)
    cancel_callback: object = None
    synchronous: bool = False
    cancel_for_range: bool = False
    control: TaskControl = field(default_factory=TaskControl)


class OperationStatus(QObject):
    changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tasks = {}
        self.text = ''
        self.terminal = ''

    def _publish(self, terminal=''):
        self.terminal = terminal
        active = ['｜'.join((task.name, task.origin, task.phase)) for task in self.tasks.values()]
        self.text = '\n'.join([*active, *([terminal] if terminal else [])])
        self.changed.emit(self.text)

    def is_busy(self, target=None, panel=None):
        target_id = getattr(target, 'target_id', '')
        panel_id = getattr(panel, 'panel_id', '')
        return any(task.exclusive and (not task.target_id or not target_id or task.target_id == target_id)
                   and (not task.panel_id or not panel_id or task.panel_id == panel_id)
                   for task in self.tasks.values())

    def for_panel(self, target, panel):
        return [(token, task) for token, task in self.tasks.items()
                if task.target_id in ('', target.target_id) and task.panel_id in ('', panel.panel_id)]

    def retire_panel_writers(self, target, panel):
        """Detach obsolete callbacks without cancelling a sibling's shared worker control."""
        matching = self.for_panel(target, panel)
        tokens = {token for token, _ in matching}
        for token, task in matching:
            if token not in self.tasks or task.synchronous or task.control.committed:
                continue
            if any(other.control is task.control for key, other in self.tasks.items() if key not in tokens):
                if callable(task.cancel_callback):
                    task.cancel_callback()
                self.finish(token, '已取消', '当前子图已进入范围编辑')
            else:
                self.cancel(token)

    def begin(self, name, target=None, panel=None, *, exclusive=True, synchronous=False, control=None):
        if control is not None and control.stopped.is_set():
            return None
        if exclusive and self.is_busy(target, panel):
            self._publish(f'{name}未启动：请等待上列任务结束。')
            return None
        token = uuid4().hex
        figure = display_identity(target) if target is not None else '当前文献'
        label = f'子图 {panel.label}' if panel is not None else '当前选图'
        self.tasks[token] = Operation(name, getattr(target, 'target_id', ''),
                                      getattr(panel, 'panel_id', ''), f'{figure} · {label}',
                                      exclusive=exclusive, synchronous=synchronous, control=control or TaskControl())
        self._publish()
        return token

    def phase(self, token, message):
        if token in self.tasks:
            self.tasks[token].phase = message
            self._publish()

    def set_cancel(self, token, callback):
        if token in self.tasks:
            self.tasks[token].cancel_callback = callback
            self._publish()

    def worker(self, token, work, *args):
        """Capture the control before starting the thread, including a pre-start cancel."""
        task = self.tasks.get(token)
        def run():
            if task is None:
                return
            try:
                with task.control.active():
                    work(*args)
            except TaskCancelled:
                pass
        return run

    def cancel(self, token):
        task = self.tasks.get(token)
        if task is None:
            return False
        if not task.control.cancel():
            task.phase = '正在提交已完成的结果，即将结束'
            self._publish()
            return False
        for key, item in tuple(self.tasks.items()):
            if item.control is not task.control:
                continue
            detail = '已停止当前任务及其后续步骤'
            try:
                if callable(item.cancel_callback):
                    item.cancel_callback()
            except Exception as exc:
                detail = f'工作已中止，界面清理时出现问题：{exc}'
            self.finish(key, '已取消', detail)
        return True

    def finish(self, token, status='完成', detail=''):
        task = self.tasks.pop(token, None)
        if task is not None:
            self._publish('｜'.join(x for x in (task.name, task.origin, status, detail) if x))

    def cancel_all(self, detail='工程已切换'):
        for token in list(self.tasks):
            self.cancel(token)


PANEL_OPERATIONS = {'calibrate': '自动识别刻度', 'model_calibrate': '模型重新定标',
                    'extract': '自动取点', 'extract_range': '按当前范围取点', 'layout': '识别子图结构'}


def named_panel_task(method):
    @wraps(method)
    def wrapped(jobs, project, target, panel, engine, operation, **kwargs):
        status = getattr(jobs.parent(), '_operation_status', None)
        token = status.begin(PANEL_OPERATIONS.get(operation, operation), target, panel) if status else None
        from app.gui.command_log import logger
        logger.info('panel.request op=%s id=%s target=%s panel=%s', operation, token or 'busy',
                    target.target_id,panel.panel_id)
        if status and token is None:
            return False
        try:
            accepted = method(jobs, project, target, panel, engine, operation, task_token=token, **kwargs)
        except Exception as exc:
            if status:
                status.finish(token, '失败', str(exc))
            raise
        if accepted:
            jobs._pending[(id(target), panel.panel_id)]['_operation_token'] = token
            if status:
                status.set_cancel(token, lambda: jobs.invalidate(target, panel))
        elif status:
            status.finish(token, '未启动', '当前状态不满足操作条件；已有数据保留')
        return accepted
    return wrapped


def finish_panel_task(method):
    @wraps(method)
    def wrapped(window, result):
        if result.get('invalidated'):
            from app.gui.command_log import logger
            logger.info('panel.result id=%s outcome=invalidated',result.get('_operation_token'))
            return
        try:
            return method(window, result)
        finally:
            outcome = ('取消/过期' if result.get('invalidated') or result.get('project') is not window.project
                       else '失败' if result.get('error') or not result.get('success') else '完成')
            window._operation_status.finish(result.get('_operation_token'), result.get('outcome_status', outcome),
                                            result.get('outcome_detail') or result.get('error') or '请核对处理结果')
            from app.gui.command_log import logger
            report = result.get('extraction_report') or {}
            logger.info('panel.result id=%s outcome=%s counts=%s',result.get('_operation_token'),
                        result.get('outcome_status',outcome),{k:report[k] for k in
                        ('detected','adopted','retained','conflicts') if k in report})
    return wrapped


def finish_candidate_task(method):
    @wraps(method)
    def wrapped(window, result, *args, **kwargs):
        candidate = result.get('candidate') if isinstance(result, dict) else result
        token = getattr(candidate, '_operation_token', None)
        if token is not None and token not in window._operation_status.tasks:
            return
        try:
            if token and token not in window._operation_status.tasks:
                return
            return method(window, result, *args, **kwargs)
        finally:
            message = (result.get('message', '') if isinstance(result, dict) else
                       args[-1] if args and isinstance(args[-1], str) else '')
            state = '失败' if any(word in message for word in ('失败', '未生效')) else '已结束'
            window._operation_status.finish(token, state, message or '结果已核对；过期结果不写入')
    return wrapped


def manual_save(method):
    """A save dialog may run an event loop; block competing navigation/writers."""
    @wraps(method)
    def wrapped(window, *args, **kwargs):
        if window._autosave.writing:
            window.statusBar().showMessage('工程正在保存，请等待完成后再操作。', 8000)
            return False
        window._autosave.writing = True
        try:
            return method(window, *args, **kwargs)
        finally:
            window._autosave.writing = False
    return wrapped


def finish_semantic_capture(method):
    @wraps(method)
    def wrapped(controller, payload):
        token = payload.get('_operation_token')
        key = (id(payload['project']), payload['attachment_id'])
        try:
            return method(controller, payload)
        finally:
            status = controller.window._operation_status
            if key in controller._deferred:
                status.phase(token, '已收到结果，等待当前单元格编辑完成')
            else:
                if controller._job_tokens.get(key) == token:
                    controller._job_tokens.pop(key, None)
                status.finish(token, '失败' if payload.get('error') else '已结束',
                              payload.get('error') or '截图及结果已保留；过期结果不写入')
    return wrapped


def overlay_operation_lock(method):
    @wraps(method)
    def wrapped(page, *args, **kwargs):
        try:
            return method(page, *args, **kwargs)
        finally:
            window = page.window()
            if hasattr(window, '_refresh_operation_controls'):
                window._refresh_operation_controls()
    return wrapped
