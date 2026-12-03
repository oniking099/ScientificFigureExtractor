"""Stage reviewed calibration for one fixed panel until the user adopts it."""
from copy import deepcopy
import hashlib
from math import isfinite
from pathlib import Path
import re
import uuid

from .calibration_adoption import invalidate
from .history import transaction, _merge_revision
from .undo_job import PendingEdit


STATE = 'smart_calibration_v1'


def smart_state(panel):
    return panel.collection.get(STATE, {})


def set_manual_axis_label(target, panel, group, label):
    """Record human selection even when confirming an already blank label."""
    from .figure_schema import FigureSchema
    if target.figure_schema is None:
        target.figure_schema = FigureSchema(figure_no=target.figure_no)
    fields = target.figure_schema.sources.setdefault('axis_manual_fields', {})
    fields.setdefault(panel.panel_id, {}).setdefault(group.group_id, {})['label'] = label
    group.label = label


def _manual_labels(project, target, panel):
    from .history import undone_event_ids
    sources = target.figure_schema.sources if target.figure_schema else {}
    fields = sources.get('axis_manual_fields', {}).get(panel.panel_id, {})
    protected = {axis_id for axis_id, values in fields.items() if 'label' in values}
    for record in sources.get('semantic_capture', {}).values():
        if (isinstance(record, dict) and record.get('field') == 'axis_label'
                and record.get('panel_id') == panel.panel_id
                and record.get('source') != 'semantic_capture_automatic'):
            protected.add(record.get('axis_group_id'))
    # Previous versions recorded direct label edits only in the journal.
    history = project.operation_history
    undone = undone_event_ids(history)
    for event in history.get('events', ()):
        details = event['details']
        if (event['action'] == 'axis.label.edit' and event['actor'] == 'human'
                and event['event_id'] not in undone and details.get('outcome') != 'error'
                and details.get('target_id') in (None, target.target_id)
                and details.get('panel_id') in (None, panel.panel_id)):
            protected.add(details.get('axis_id'))
    return protected


def calibration_digest(panel):
    from .calibration_adoption import calibration_axis_data, digest
    axes = [calibration_axis_data(g) for g in panel.axis_groups]
    for axis in axes:
        axis.pop('review_state', None)
        axis.pop('confidence', None)
    return digest(dict(panel_id=panel.panel_id, bbox=panel.bbox_analysis,
                       layout=panel.collection.get('smart_layout'),
                       axes=axes))


def _failure_trace_path(run, call, request_id):
    from app.vlm.calibration_client import _trace_root
    if (not request_id or not re.fullmatch(re.escape(request_id) + '-[0-9a-f]{12}', run)
            or not re.fullmatch('[0-9a-f]{32}', call)):
        return None
    root = _trace_root.resolve()
    folder = (root / run / call).resolve()
    return folder if folder.parent.parent == root and folder.parent.name == run and folder.name == call else None


def _failure_detail(panel, detail, request_id):
    from app.vlm.axis_evidence import safe_text
    keys = ('kind', 'stage', 'panel_id', 'panel', 'axis_id', 'axis', 'role', 'side',
            'marker_id', 'text_id', 'raw_text', 'candidate_digest', 'prompt_sha256')
    result = {key: safe_text(detail[key]) for key in keys if detail.get(key)}
    result['passed_axes'] = [safe_text(row['axis']) for row in detail.get('passed_axes', [])
                             if row.get('panel') == panel.label and row.get('axis')]
    result['panel_digest'] = calibration_digest(panel)
    if detail.get('trace_dir'):
        folder = Path(detail['trace_dir']).resolve()
        hashes = detail.get('image_sha256') or []
        roles = detail.get('image_roles') or []
        if (folder == _failure_trace_path(folder.parent.name, folder.name, request_id)
                and roles and len(roles) == len(hashes)
                and all(re.fullmatch('[0-9a-f]{64}', h) for h in hashes)):
            result['images'] = dict(run=folder.parent.name, call=folder.name,
                                    roles=list(roles), sha256=list(hashes))
    return result


def failed_evidence_image(panel, image_id, index):
    """Load one actual sent PNG, bound to this failed task and its panel."""
    state = smart_state(panel)
    detail = state.get('failure', {})
    images = detail.get('images', {})
    if (state.get('status') != 'failed' or state.get('image_id') != image_id
            or detail.get('panel_id') != panel.panel_id or detail.get('panel_digest') != calibration_digest(panel)):
        raise ValueError('当前图像或定标已改变，本次争议图已失效。')
    folder = _failure_trace_path(images.get('run', ''), images.get('call', ''), state.get('request_id', ''))
    hashes = images.get('sha256', [])
    if folder is None or not 0 <= index < len(hashes):
        raise ValueError('本次实发复核图未保留。')
    file = (folder / f'image_{index + 1}.png').resolve()
    if file.parent != folder or not file.is_file():
        raise ValueError('本次实发复核图未保留。')
    try:
        data = file.read_bytes()
    except OSError as exc:
        raise ValueError('本次实发复核图无法读取。') from exc
    if hashlib.sha256(data).hexdigest() != hashes[index]:
        raise ValueError('本次实发复核图摘要不符。')
    return data


def resolve_panel(target, scope, panel_id=None):
    """Older callers may identify a panel by its unambiguous saved bounds."""
    matches = [p for p in target.panels if (p.panel_id == panel_id if panel_id else
               tuple(scope) == tuple(p.bbox_analysis))]
    if len(matches) != 1 or tuple(matches[0].bbox_analysis) != tuple(scope):
        raise ValueError('当前子图或范围已改变，请重新选择子图。')
    return matches[0]


class SmartCalibrationEdit:
    """A cancellable request plus a detached, reviewed candidate for one panel."""

    def __init__(self, project, target, scope, *, image_id, panel_id=None):
        scope = tuple(float(v) for v in scope)
        if (len(scope) != 4 or not all(isfinite(v) for v in scope)
                or scope[0] >= scope[2] or scope[1] >= scope[3]
                or not any(t is target for t in project.targets)):
            raise ValueError('当前图或子图范围无效。')
        self.panel = resolve_panel(target, scope, panel_id)
        self.panel_id = self.panel.panel_id
        self.project, self.target, self.scope = project, target, scope
        self.image_id, self.request_id = image_id, uuid.uuid4().hex
        self.closed = False
        self.candidate = None
        self.failure = None
        self.before = deepcopy(target.to_dict())
        self.generations = self._generations()
        details = {'target_id': target.target_id, 'panel_id': self.panel_id}
        with transaction(project, 'calibration.smart', 'human', details):
            self.pending = PendingEdit(project, 'calibration.smart', cancel=self.cancel)

    def _generations(self):
        return (getattr(self.project, '_calibration_generation', 0),
                getattr(self.target, '_calibration_generation', 0),
                getattr(self.target, '_scope_revision', 0), getattr(self.panel, '_range_epoch', 0),
                self.project.document_hash)

    def valid(self):
        return (not self.closed and any(t is self.target for t in self.project.targets)
                and any(p is self.panel for p in self.target.panels)
                and (self.pending.token is None or self.pending.session.is_live(self.pending.token))
                and self.generations == self._generations()
                and self.target.to_dict() == self.before)

    def _fixed_geometry(self, candidate):
        original = self.panel
        return (candidate.panel_id == self.panel_id and candidate.bbox_analysis == original.bbox_analysis
                and candidate.isolation_bbox == original.isolation_bbox
                and candidate.plot_bbox_analysis == original.plot_bbox_analysis
                and [(g.group_id, g.role, g.side) for g in candidate.axis_groups]
                == [(g.group_id, g.role, g.side) for g in original.axis_groups])

    def install_units(self, panels):
        if not self.valid():
            return False
        if len(panels) != 1 or not self._fixed_geometry(panels[0]):
            raise ValueError('本次智能定标仅可读取当前子图已有的坐标轴。')
        return True

    def _check_review(self, candidate):
        from .recalc import validate_axis_group
        state = smart_state(candidate)
        review = state.get('review') or {}
        visual = review.get('visual') or {}
        identity = calibration_digest(candidate)
        ids = [g.group_id for g in candidate.axis_groups]
        if (not self._fixed_geometry(candidate) or state.get('request_id') != self.request_id
                or state.get('image_id') != self.image_id or tuple(state.get('scope', ())) != self.scope
                or not candidate.collection.get('smart_layout', {}).get('unit')
                or state.get('status') != 'reviewed' or any(s.points for s in candidate.series)
                or state.get('candidate_digest') != identity or review.get('candidate_digest') != identity
                or visual.get('status') != 'passed' or not ids or len(set(ids)) != len(ids)
                or sorted(row.get('axis_id', '') for row in visual.get('passed_axes', [])) != sorted(ids)
                or not all(validate_axis_group(g)[0] for g in candidate.axis_groups)):
            raise ValueError('当前子图的轴、范围或复核证据不完整，旧定标保留。')

    def publish_unit(self, candidate):
        if not self.valid():
            return False
        self._check_review(candidate)
        self.candidate = deepcopy(candidate)
        return True

    def adopt(self):
        """Only an explicit GUI adoption may cross the live-state boundary."""
        from app.vlm.model_calibration import _recompute_selected
        from .figure_schema import FigureSchema
        from .calibration_adoption import smart_axis_digest
        from .metric_units import axis_unit_is_manual
        from .recalc import series_y_group
        if not self.valid() or self.candidate is None:
            raise ValueError('候选已过期或尚未完成，未采用。')
        candidate = self.candidate
        self._check_review(candidate)
        revision = deepcopy(self.panel)
        manual_labels = _manual_labels(self.project, self.target, self.panel)
        for group, other in zip(revision.axis_groups, candidate.axis_groups):
            if group.group_id in manual_labels and group.label != other.label:
                raise ValueError('候选与当前人工轴名冲突，原定标和人工轴名保留。')
            locked = [t for t in group.ticks if t.source == 'manual' or t.manual_fields or t.inputs
                      or t.tick_id in group.reference_page_ticks]
            ticks = {t.tick_id: t.to_dict() for t in other.ticks}
            if (any(ticks.get(t.tick_id) != t.to_dict() for t in locked) or group.draft_ticks
                    or (axis_unit_is_manual(self.target, self.panel, group) and group.unit != other.unit)):
                raise ValueError('候选与当前人工刻度、草稿或人工单位冲突，原定标保留。')
            _merge_revision(group, other, only_fields={'ticks', 'label', 'unit', 'manual_model_type',
                'calibration_cleared', 'model_type', 'model_params', 'fit_error', 'confidence',
                'calibration_evidence', 'pixel_to_value_cache', 'review_state'}, skip_equal=True)
        revision.collection['smart_layout'] = deepcopy(candidate.collection['smart_layout'])
        if calibration_digest(revision) != calibration_digest(candidate):
            raise ValueError('候选与当前子图的人工轴设置不一致，旧定标保留。')
        revision.collection[STATE] = deepcopy(smart_state(candidate))
        revision.collection['calibration_state_v1'] = dict(axes={g.group_id: dict(
            source='smart_model', adopted_by='human_selected', review_current=True,
            human_check='pending', effective_digest=smart_axis_digest(g)) for g in revision.axis_groups})
        revision.calibration_mode = 'auto'
        if any(s.points and series_y_group(revision, s) is None for s in revision.series):
            raise ValueError('现有取点系列缺少明确的纵轴归属，原定标保留。')
        _recompute_selected(revision, {g.group_id for g in revision.axis_groups})
        schema = deepcopy(self.target.figure_schema) or FigureSchema(figure_no=self.target.figure_no)
        for group in revision.axis_groups:
            if group.role != 'y':
                continue
            metric = next((m for m in schema.metrics if m.get('panel_id') == self.panel_id
                           and m.get('axis_group_id') == group.group_id), None)
            if metric is None:
                metric = dict(panel_id=self.panel_id, axis_group_id=group.group_id)
                schema.metrics.append(metric)
            metric.update(name=group.label, unit=group.unit, axis=f'Y({group.side})')
        with self.pending.completing() as live:
            if not live:
                raise ValueError('本次智能定标已撤回，未采用。')
            details = dict(target_id=self.target.target_id, panel_id=self.panel_id, request_id=self.request_id)
            with transaction(self.project, 'calibration.smart', 'human', details):
                _merge_revision(self.panel, revision, skip_equal=True)
                if self.target.figure_schema is None:
                    self.target.figure_schema = schema
                else:
                    self.target.figure_schema.metrics = schema.metrics
                invalidate(self.project, self.target)
        self.closed = True
        return self.panel

    def finish(self, error=''):
        if error and getattr(error, 'detail', {}).get('panel_id') == self.panel_id:
            self.failure = _failure_detail(self.panel, error.detail, self.request_id)
        self.cancel()

    def cancel(self):
        self.closed = True
        self.candidate = None
        if hasattr(self, 'pending'):
            self.pending.finish()


def commit_smart_points(project, candidate):
    """The existing explicit VLM point action may write points, never calibration."""
    from .calibration_adoption import dependencies_valid, panel_revision
    job = getattr(candidate, '_history_job', {})
    target = job.get('target')
    panel_id = job.get('smart_points_panel')
    pending = getattr(candidate, '_pending_edit', None)
    from .history import _outside_panel_scope
    if (not panel_id or pending is None or project is not job.get('project')
            or job.get('panel_id') not in (None, panel_id)
            or job.get('scope_revision', 0) != getattr(target, '_scope_revision', 0)
            or _outside_panel_scope({**job, 'panel_id': panel_id}, candidate)
            or target is None or not dependencies_valid(project, target, job.get('calibration_dependencies'))
            or target.to_dict() != job.get('before')):
        if pending:
            pending.finish()
        return None
    panel = next((p for p in target.panels if p.panel_id == panel_id), None)
    revised = next((p for p in candidate.panels if p.panel_id == panel_id), None)
    if panel is None or revised is None:
        pending.finish()
        return None
    try:
        revision = panel_revision(panel, revised, 'extract', target=target)
    except ValueError:
        pending.finish()
        return None
    with pending.completing() as live:
        if not live:
            return None
        with transaction(project, 'vlm.propose', 'algorithm', {'target_id':target.target_id, 'panel_id':panel_id}):
            _merge_revision(panel, revision)
    return target
