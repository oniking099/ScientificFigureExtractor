"""Explicit intelligent-calibration jobs; never started by the automatic pipeline."""
from copy import deepcopy
import hashlib
import threading
from math import isfinite

from PySide6.QtCore import QObject, Signal, QTimer

from app.workbench.models import ExtractionTarget
from app.workbench.smart_calibration import SmartCalibrationEdit, review_scope_text


class SmartCalibrationJobs(QObject):
    changed = Signal(object, str)
    delivered = Signal(object, str, object)
    review_ready = Signal(object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.jobs = {}
        self.delivered.connect(self._receive)
        self.timer = QTimer(self)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self._expire)

    def start(self, project, target, scope, engine, config, verify_config, *, panel_id=None, before_reset=None):
        from app.vlm.model_calibration import smart_configuration_error
        from app.workbench.smart_calibration import resolve_panel
        settings = deepcopy(config), deepcopy(verify_config)
        reason = smart_configuration_error(*settings)
        if reason:
            raise ValueError(reason)
        # Rendering can initialize a crop transform. Even preflight runs on a copy.
        candidate = ExtractionTarget.from_dict(deepcopy(target.to_dict()))
        if getattr(target, '_analysis_image', None) is not None:
            candidate._analysis_image = target._analysis_image.copy()
        image = engine.get_analysis_image(candidate)
        if (image is None or not getattr(image, 'size', 0)
                or getattr(image, 'ndim', 0) not in (2, 3) or engine.document is None):
            raise ValueError('当前原图无法读取，未清空数据。')
        try:
            scope = tuple(float(value) for value in scope)
            valid_scope = (len(scope) == 4 and all(isfinite(value) for value in scope)
                           and 0 <= scope[0] < scope[2] <= image.shape[1]
                           and 0 <= scope[1] < scope[3] <= image.shape[0])
        except (TypeError, ValueError, OverflowError):
            valid_scope = False
        if not valid_scope:
            raise ValueError('框选范围超出当前原图，未清空数据。')
        panel = resolve_panel(target, scope, panel_id)
        if before_reset is not None:
            before_reset()
        self.cancel(target)
        edit = SmartCalibrationEdit(project, target, scope, panel_id=panel.panel_id,
                                    image_id=hashlib.sha256(image.tobytes()).hexdigest())
        candidate._analysis_image = image
        path = engine.document.path
        self.jobs[id(target)] = edit
        self._audit(edit, 'start', '已保留当前定标和取点，正在读取当前子图。')
        self.changed.emit(target, f'子图 {panel.label}：正在读取坐标轴与共享来源。')

        def work():
            from app.workbench.engine import WorkbenchEngine
            from app.io.document import Document
            worker = WorkbenchEngine()
            try:
                from app.vlm.model_calibration import run_smart_calibration
                worker.document = Document(path)
                for stage, result in run_smart_calibration(candidate, worker, settings[0], settings[1],
                                                          edit.scope, edit.image_id, edit.request_id,
                                                          lambda: edit.closed, panel_id=edit.panel_id):
                    if edit.closed:
                        return
                    self.delivered.emit(edit, stage, result)
                self.delivered.emit(edit, 'done', '')
            except Exception as exc:
                from app.vlm.axis_evidence import safe_text
                from app.vlm.calibration_candidates import SmartReviewIssue
                message = safe_text(exc) if isinstance(exc, ValueError) else '智能定标处理失败，原定标和取点已保留。'
                payload = SmartReviewIssue(exc.kind, message, exc.detail) if isinstance(exc, SmartReviewIssue) else message
                self.delivered.emit(edit, 'error', payload)
            finally:
                if worker.document is not None:
                    worker.document.close()
        try:
            threading.Thread(target=work, daemon=True).start()
            self.timer.start()
        except Exception:
            edit.finish('后台任务无法启动。')
            self.jobs.pop(id(target), None)
            raise
        return edit

    def _receive(self, edit, stage, payload):
        if self.jobs.get(id(edit.target)) is not edit:
            return
        if not edit.valid():
            self.cancel(edit.target, '当前数据已改变，智能定标任务已结束，迟到结果不写入。')
            return
        try:
            if stage == 'layout':
                edit.install_units(payload)
                message = f'子图 {edit.panel.label}：正在读取各轴并复核定标。'
            elif stage == 'unit':
                edit.publish_unit(payload)
                message = f'子图 {edit.panel.label}：{review_scope_text(payload)}等待采用。'
            elif stage == 'done':
                if edit.candidate is None:
                    raise ValueError('本次任务没有完整复核候选。')
                self._audit(edit, stage, '复核候选已就绪，待人工选择。')
                self.review_ready.emit(edit.target, edit)
                return
            else:
                edit.finish(payload if stage == 'error' else '')
                self.jobs.pop(id(edit.target), None)
                message = '智能定标停止：' + str(payload)
            self.changed.emit(edit.target, message)
            self._audit(edit, stage, message)
        except ValueError as exc:
            edit.finish(str(exc))
            self.jobs.pop(id(edit.target), None)
            self.changed.emit(edit.target, '智能定标停止：' + str(exc))
            self._audit(edit, 'rejected', str(exc))

    def _audit(self, edit, stage, message):
        from app.workbench.history import checkpoint
        checkpoint(edit.project, 'smart.calibration.attempt', 'algorithm',
                   dict(target_id=edit.target.target_id, panel_id=edit.panel_id, request_id=edit.request_id,
                        stage=stage, message=message, scope=list(edit.scope), image_id=edit.image_id,
                        **({'failure': edit.failure} if edit.failure else {})), force=True)

    def adopt(self, edit):
        if self.jobs.get(id(edit.target)) is not edit:
            raise ValueError('智能定标候选已过期。')
        self.jobs.pop(id(edit.target))
        try:
            panel = edit.adopt()
        except ValueError as exc:
            edit.finish(str(exc))
            self._audit(edit, 'rejected', str(exc))
            self.changed.emit(edit.target, '智能定标未采用：' + str(exc))
            raise
        self._audit(edit, 'adopted', review_scope_text(panel))
        self.changed.emit(edit.target, f'子图 {panel.label} 已采用智能定标。')
        return panel

    def cancel(self, target, message='智能定标已取消，原定标和取点保留。'):
        edit = self.jobs.pop(id(target), None)
        if edit:
            edit.cancel()
            self._audit(edit, 'cancelled', message)
            self.changed.emit(target, message)

    def _expire(self):
        for edit in list(self.jobs.values()):
            if not edit.valid():
                self.cancel(edit.target, '智能定标已结束；已有人工修改保留，迟到结果不写入。')
        if not self.jobs:
            self.timer.stop()
