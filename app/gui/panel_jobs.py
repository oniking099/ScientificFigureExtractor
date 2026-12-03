"""Background panel work with detached state and panel-specific commits."""
from copy import deepcopy
import threading
import time
import uuid
import hashlib

from PySide6.QtCore import QObject, Signal, Slot

from app.workbench.models import ExtractionTarget
from app.workbench.history import _merge_revision, transaction
from app.workbench.undo_job import PendingEdit


def calibration_dependencies(target):
    """Shared-label tasks depend on reference axes as well as their edited panel."""
    return {p.panel_id: {'bbox_analysis': list(p.bbox_analysis),
        'axis_groups': [deepcopy(g.to_dict()) for g in p.axis_groups],
        'calibration_source_overrides': deepcopy(p.collection.get('calibration_source_overrides', {}))}
        for p in target.panels}


def latest_model_status(project, target, panel):
    if project is None or target is None or panel is None:
        return ''
    events = [e['details'] for e in (project.operation_history or {}).get('events', [])
              if e['action'] == 'model.calibration.attempt'
              and e['details'].get('target_id') == target.target_id
              and e['details'].get('panel_id') == panel.panel_id]
    starts = [e for e in events if e.get('status') == 'running']
    if not starts:
        return ''
    latest_id = starts[-1]['task_id']
    latest = next(e for e in reversed(events) if e['task_id'] == latest_id)
    if latest['status'] == 'running' and latest_id not in getattr(project, '_live_model_tasks', set()):
        return '上次模型任务未完成；已有定标保留，可重新发起。'
    return latest.get('message', '')


def record_model_attempt(result, status, message):
    """GUI-thread audit only. No panel fields and no data-undo operation."""
    if result['operation'] != 'model_calibrate':
        return
    from app.workbench.history import checkpoint
    from app.vlm.axis_evidence import safe_text
    project = result['project']
    checkpoint(project, 'state.sync', 'system')
    details = deepcopy(result.get('attempt', {}))
    details.update(task_id=result['task_id'], target_id=result['target'].target_id,
                   panel_id=result['panel'].panel_id, axis_ids=result['axis_ids'],
                   started_at=result['started_at'], recorded_at=time.time(), status=status,
                   message=safe_text(message, 500))
    checkpoint(project, 'model.calibration.attempt', 'algorithm', details, force=True)
    project._model_audit_dirty = True


def model_outcome(result, applied):
    if result.get('invalidated'):
        return 'cancelled', '模型任务已取消，迟到响应不会写入；已有定标保留。'
    target, panel = result['target'], result['panel']
    if (result.get('save_revision', 0) != getattr(target, '_save_revision', 0)
            or result.get('extract_revision', 0) != getattr(panel, '_extract_revision', 0)
            or not any(t is target for t in result['project'].targets)
            or not any(p is panel for p in target.panels)
            or (not applied and not result.get('error'))):
        return 'expired', '模型响应已过期，工程或当前数据已改变；已有定标保留，请重新发起。'
    if not applied:
        kind = result.get('attempt', {}).get('failure_type', 'geometry')
        return kind, '模型定标未提交：' + result.get('error', '校验未通过，已有定标保留。')
    from app.workbench.recalc import validate_axis_group
    names = lambda g: g.role.upper() + ('（右）' if g.side == 'right' else '')
    updated = '、'.join(names(g) for g in panel.axis_groups if g.group_id in result['axis_ids'])
    missing = [names(g) for g in panel.axis_groups if not validate_axis_group(g)[0]]
    suffix = '；' + '、'.join(missing) + ' 待定标' if missing else '；各轴定标有效'
    shared = [names(g) for g in panel.axis_groups if g.group_id in result['axis_ids']
              and any(s.get('kind')=='shared' for s in g.calibration_evidence.get('sources',[]))]
    if shared:
        suffix += '；' + '、'.join(shared) + ' 使用共享文字，位置取自本图'
    return 'completed', updated + ' 已更新' + suffix + '。主模型读图及同模型复读、验证模型文本审核已完成；不是两次独立验图。请对照原图核对，可一次撤回；未自动取点。'


def apply_panel_result(project, result):
    target, panel = result['target'], result['panel']
    if result.get('smart_calibration_digest'):
        from app.workbench.smart_calibration import calibration_digest
        if result['smart_calibration_digest'] != calibration_digest(panel):
            return False
    from app.workbench.calibration_adoption import dependencies_valid, panel_revision
    if not dependencies_valid(project,target,result.get('adoption_dependencies')):
        return False
    if not result.get('config_valid',lambda:True)():
        return False
    if result.get('reference_dependencies') is not None and calibration_dependencies(target) != result['reference_dependencies']:
        return False
    edit = result.get('pending_edit')
    if edit and edit.token is not None and not edit.session.is_live(edit.token):
        return False
    if result.get('invalidated'):
        return False
    if (result.get('scope_revision') is not None and
            result['scope_revision'] != getattr(target, '_scope_revision', 0)):
        return False
    if (result['operation'].startswith('model_') or result['operation'] == 'extract_range') and not result.get('success'):
        return False
    if any(target.to_dict()[name] != before for name, before in result.get('target_before', {}).items()):
        return False
    if (project is not result['project'] or not any(t is target for t in project.targets)
            or not any(p is panel for p in target.panels)
            or result.get('save_revision', 0) != getattr(target, '_save_revision', 0)
            or result.get('extract_revision', 0) != getattr(panel, '_extract_revision', 0)
            or {k: target.to_dict()[k] for k in result['context']} != result['context']
            or panel.to_dict() != result['before'] or result.get('error')):
        return False
    if not result.get('success'):
        return False
    try:
        revision=panel_revision(panel,result['candidate'],result['operation'],result.get('axis_ids',[]),target=target)
    except ValueError as exc:
        result['error']=str(exc)
        result.setdefault('attempt',{})['failure_type']='review_required'
        return False
    details = {'target_id': target.target_id, 'panel_id': panel.panel_id}
    if result.get('_operation_token'):
        details['operation_id'] = result['_operation_token']
    if result['operation'] in ('extract', 'extract_range'):
        report = revision.collection.get('last_point_extraction')
        if report is not None:
            result['extraction_report'] = deepcopy(report)
            details.update({k: report[k] for k in ('detected','adopted','retained','conflicts')})
    with transaction(project, 'analysis.panel.' + result['operation'], 'algorithm', details):
        if result['operation'] in ('extract', 'extract_range') and panel.collection.get('points_user_emptied'):
            if not result.get('success'):
                return False
            revision.collection.pop('points_user_emptied', None)
        _merge_revision(panel, revision)
    return True


class PanelJobs(QObject):
    finished = Signal(object)
    status_changed = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pending = {}
        self._lock = threading.Lock()
        self.finished.connect(self._release)

    @Slot(object)
    def _release(self, result):
        if self._pending.get(result['key']) is result:
            self._pending.pop(result['key'])
        getattr(result['project'], '_live_model_tasks', set()).discard(result.get('task_id'))

    def invalidate(self, target, panel):
        """A draft has no serialized diff yet, but still retires older responses."""
        result = self._pending.get((id(target), panel.panel_id))
        if result is not None:
            self._cancel(result)
            result['pending_edit'].finish()

    def _cancel(self, result):
        result['invalidated'] = True
        status = getattr(self.parent(), '_operation_status', None)
        if status:
            operation = status.tasks.get(result.get('_operation_token'))
            if operation:
                operation.control.cancel()
            status.finish(result.get('_operation_token'), '取消', '旧任务结果不再写入')
        self._release(result)
        if result['operation'] == 'model_calibrate':
            record_model_attempt(result, 'cancelled', '模型任务已取消，已有定标保留；迟到响应不会写入。')
            self.status_changed.emit(result)

    from app.gui.operation_status import named_panel_task as _named_panel_task

    @_named_panel_task
    def submit(self, project, target, panel, engine, operation, *, axis_ids=None, task_token=None):
        from app.workbench.smart_calibration import smart_state, calibration_digest
        if smart_state(panel) and (operation == 'model_calibrate' or
                (operation == 'calibrate' and smart_state(panel).get('status') != 'ocr_takeover')):
            return False
        if smart_state(panel) and operation in ('extract', 'extract_range'):
            from app.workbench.recalc import point_calibration_error
            if point_calibration_error(panel):
                return False
        key = (id(target), panel.panel_id)
        if key in self._pending:
            return False
        from app.workbench.engine import NoPointCandidates, PointExtractionUnavailable, WorkbenchEngine
        from app.io.document import Document
        # Freeze the image before recording dependencies; lazy image population is not an edit.
        image = engine.get_analysis_image(target)
        before = deepcopy(panel.to_dict())
        snapshot = deepcopy(target.to_dict())
        snapshot['panels'] = [before]
        candidate_target = ExtractionTarget.from_dict(deepcopy(snapshot))
        candidate_target._model_axis_context = [
            dict(label=p.label, bbox=list(p.bbox_analysis)) for p in target.panels]
        if hasattr(target, '_analysis_image'):
            candidate_target._analysis_image = target._analysis_image
        candidate = candidate_target.panels[0]
        pdf_path = getattr(engine.document, 'path', None) or getattr(engine.document, '_pdf_path', None)
        provider = engine._ocr_provider
        config_provider = getattr(engine, '_llm_config_provider', None)
        config = deepcopy(config_provider()) if config_provider else None
        verify_provider = getattr(engine,'_verify_config_provider',None)
        verify_config = deepcopy(verify_provider()) if verify_provider else None
        result = dict(project=project, target=target, panel=panel, before=before,
                      candidate=candidate, operation=operation, key=key,
                      save_revision=getattr(target, '_save_revision', 0),
                      extract_revision=getattr(panel, '_extract_revision', 0),
                      context={k: deepcopy(snapshot[k]) for k in ('page_no', 'bbox_pt', 'analysis_dpi', 'transform')})
        selected_axes = list(axis_ids or [])
        result.update(task_id=uuid.uuid4().hex, started_at=time.time(), axis_ids=selected_axes)
        if operation in ('extract','extract_range'):
            from app.workbench.calibration_adoption import protected_series
            locked_ids = {s.series_id for s in candidate.series if protected_series(s)}
            result['scope_revision'] = getattr(target, '_scope_revision', 0)
        if smart_state(panel) and operation in ('extract', 'extract_range'):
            result['smart_calibration_digest'] = calibration_digest(panel)
        from app.workbench.calibration_adoption import dependencies, dependencies_valid, digest
        # These workers receive only their own panel and its target image.
        # A saved shared calibration can additionally depend on another panel's axis.
        local = (operation in ('extract', 'extract_range', 'calibrate')
                 and not smart_state(panel) and not panel.collection.get('calibration_source_overrides')
                 and not any(t.source.startswith('inherited:') for g in panel.axis_groups for t in g.ticks))
        result['adoption_dependencies'] = dependencies(project, target, local_panel=panel if local else None)
        config_signature=digest([config,verify_config])
        def config_valid():
            return config_signature==digest([config_provider() if config_provider else None,
                                             verify_provider() if verify_provider else None])
        result['config_valid']=config_valid
        if operation == 'model_calibrate':
            result['reference_dependencies'] = calibration_dependencies(target)
            from app.vlm.prompt_loader import load_prompt
            from app.vlm.propose import to_png
            from app.vlm.axis_evidence import safe_text
            image = engine.get_analysis_image(target)
            result['attempt'] = dict(model=safe_text((config or {}).get('model'), 100),
                prompt_version=load_prompt('P1R-主动重新定标.md')[1],
                image_sha256=hashlib.sha256(to_png(image)).hexdigest(),
                image_size=[image.shape[1],image.shape[0]], panel_bbox=list(panel.bbox_analysis),
                source='fresh_model_response')
            from app.vlm.model_calibration import source_candidate
            result['previous_source']=source_candidate(target,panel,engine,selected_axes,source='before_model')

        def calibration_cancelled():
            return (result.get('invalidated', False)
                or not dependencies_valid(project,target,result['adoption_dependencies']) or not config_valid()
                or getattr(target,'_save_revision',0)!=result['save_revision']
                or getattr(panel,'_extract_revision',0)!=result['extract_revision']
                or not any(t is target for t in project.targets)
                or not any(p is panel for p in target.panels)
                or panel.to_dict()!=before
                or calibration_dependencies(target)!=result.get('reference_dependencies'))

        def work():
            worker = WorkbenchEngine(ocr_provider=provider)
            worker._llm_config_provider = lambda: config
            worker._verify_config_provider = lambda: verify_config
            attempt = deepcopy(result.get('attempt', {}))
            try:
                # Document handles and detector scratch state belong to this worker.
                with self._lock:
                    from app.core.task_feedback import check_stop
                    check_stop()
                    if pdf_path:
                        worker.document = Document(pdf_path)
                    from app.workbench.isolated_analysis import isolated_crop
                    used_process, isolated_result = (False, None)
                    if operation != 'model_calibrate':
                        used_process, isolated_result = isolated_crop(
                            worker, candidate_target, operation, candidate,
                            allow_emptied=bool(candidate.collection.get('points_user_emptied')))
                    if operation == 'layout':
                        from app.vlm.calibration_layout import recognize_layout
                        result['layout'] = isolated_result if used_process else recognize_layout(candidate_target,worker,config)
                        result['success']=True
                    elif operation == 'calibrate':
                        if not used_process:
                            worker.calibrate_added_panel(candidate_target, candidate)
                        result['success'] = True
                    elif operation == 'model_calibrate':
                        from app.vlm.model_calibration import recalibrate_axes
                        result['candidate'] = recalibrate_axes(
                            candidate_target, candidate, worker, config, selected_axes, attempt=attempt,
                            cancelled=calibration_cancelled)
                        proposed=deepcopy(result['previous_source'])
                        proposed.update(source='model_candidate',axes=[deepcopy(g.to_dict()) for g in result['candidate'].axis_groups if g.group_id in selected_axes],
                                        review=deepcopy(result['candidate'].collection['calibration_state_v1']['review']))
                        attempt['candidate_source']=proposed
                        result['candidate'].collection['calibration_candidates_v1']=deepcopy(before.get('collection',{}).get('calibration_candidates_v1',[]))+[deepcopy(result['previous_source'])]
                        result['success'] = True
                    elif operation == 'extract_range':
                        if used_process:
                            parsed = isolated_result
                            if isinstance(parsed, dict) and 'start_reason' in parsed:
                                result['start_reason'] = parsed['start_reason']
                                parsed = None
                        else:
                            try:
                                worker.extract_panel_range(candidate_target, candidate)
                                parsed = True
                            except PointExtractionUnavailable as exc:
                                parsed = None
                                result["start_reason"] = str(exc)
                            except NoPointCandidates:
                                parsed = False
                        result['success'] = bool(parsed)
                        after = candidate_target.to_dict()
                        changed = [name for name in ('chart_type', 'figure_schema') if after[name] != snapshot[name]]
                        result['target_before'] = {name: deepcopy(snapshot[name]) for name in changed}
                        result['target_changes'] = {name: deepcopy(getattr(candidate_target, name)) for name in changed}
                    else:
                        image = worker.get_analysis_image(candidate_target)
                        explicit = {'allow_emptied': True} if candidate.collection.get('points_user_emptied') else {}
                        parsed = isolated_result if used_process else worker._reextract_panel(candidate_target, candidate, image, **explicit)
                        result['success'] = bool(parsed)
                        if result['success']:
                            candidate.points_need_reextract = False
                            from app.workbench.models import ReviewState
                            for series in candidate.series:
                                if series.series_id in locked_ids:
                                    continue
                                for point in series.points:
                                    point.review_state = ReviewState.FORCED_REVIEW
                    if operation in ('extract', 'extract_range'):
                        if parsed is None:
                            result['not_started'] = True
                        if parsed is False:
                            result['extraction_report'] = dict(detected=0, adopted=0, conflicts=0,
                                retained=sum(len(s['points']) for s in before['series']), review_candidates=[])
            except Exception as exc:
                if operation == 'model_calibrate':
                    from app.vlm.axis_evidence import safe_text
                    result['error'] = safe_text(exc) if isinstance(exc, ValueError) else '模型任务处理失败，已有定标保留。'
                    attempt.setdefault('failure_type', 'internal')
                else:
                    result['error'] = str(exc)
            finally:
                if operation == 'model_calibrate':
                    result['attempt'] = attempt
                if worker.document is not None:
                    worker.document.close()
                self.finished.emit(result)

        self._pending[key] = result
        edit = PendingEdit(project, 'analysis.panel.' + operation, cancel=lambda: self._cancel(result))
        result['pending_edit'] = edit
        if operation == 'model_calibrate':
            project._live_model_tasks = getattr(project, '_live_model_tasks', set())
            project._live_model_tasks.add(result['task_id'])
            names = '、'.join(g.role.upper() + ('（右）' if g.side == 'right' else '')
                             for g in panel.axis_groups if g.group_id in selected_axes)
            record_model_attempt(result, 'running', f'正在重新定标：{names}；点位保留。撤回可取消此次提交。')
            self.status_changed.emit(result)
        try:
            status = getattr(self.parent(), '_operation_status', None)
            threaded = status.worker(task_token, work) if status and task_token else work
            threading.Thread(target=threaded, daemon=True).start()
        except Exception:
            self._release(result)
            edit.finish()
            raise
        return True
