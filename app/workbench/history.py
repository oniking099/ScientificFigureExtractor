"""Self-contained, replayable project changes. No analysis or network during replay."""
from __future__ import annotations

import copy
from dataclasses import fields, is_dataclass
import functools
import hashlib
import json
import platform
import sys
import time
import uuid
from contextlib import contextmanager, nullcontext
from pathlib import Path

SCHEMA_VERSION = 1


def _canonical(value):
    # Preserve undefined legacy/algorithm values explicitly, without inventing numbers.
    safe = json.loads(json.dumps(value, ensure_ascii=False),
                      parse_constant=lambda token: {"__sfe_nonfinite__": token})
    return json.dumps(safe, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _copy(value):
    return json.loads(_canonical(value))


def _digest(value):
    return hashlib.sha256(_canonical(value).encode("utf8")).hexdigest()


def project_content_digest(project):
    """Compare saved work independently of browsing position and journal bookkeeping."""
    data = project.to_dict()
    for key in ("operation_history", "updated_at", "view_state"):
        data.pop(key, None)
    return _digest(data)


def state_of(project):
    """Persisted state excluding the journal itself and save wall-clock time."""
    data = project.to_dict()
    data.pop("operation_history", None)
    data.pop("updated_at", None)
    if project.source_document_bytes is not None:
        data["embedded_source_sha256"] = hashlib.sha256(project.source_document_bytes).hexdigest()
    else:
        data["embedded_source_sha256"] = project.document_hash or ""
    return _copy(data)


@functools.lru_cache(maxsize=1)
def runtime_identity():
    from app import APP_VERSION, APP_BUILD_DATE
    info = {"version": APP_VERSION, "build_date": APP_BUILD_DATE, "python": platform.python_version()}
    if getattr(sys, "frozen", False):
        info["executable_sha256"] = hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest()
    else:
        root = Path(__file__).resolve().parents[2]
        digest = hashlib.sha256()
        for path in sorted((root / "app").rglob("*.py")):
            digest.update(path.relative_to(root).as_posix().encode("utf8"))
            digest.update(path.read_bytes())
        info["source_sha256"] = digest.hexdigest()
    return info


def safe_model_config(config):
    """Explicit allowlist: never retain keys, authorization headers or URLs."""
    if not config:
        return {}
    return {key: config[key] for key in ("provider", "model", "enabled", "temperature", "max_tokens")
            if key in config and isinstance(config[key], (str, int, float, bool, type(None)))}


def start_history(project, origin="legacy_import"):
    if project.operation_history:
        return
    state = state_of(project)
    project.operation_history = {
        "schema_version": SCHEMA_VERSION, "origin": origin,
        "started_at": time.time(), "runtime": _copy(runtime_identity()),
        "baseline": state, "baseline_sha256": _digest(state), "events": [],
    }
    project._history_head = copy.deepcopy(state)
    project._history_count = 0


def _changes(before, after, path=()):
    if not isinstance(before, (dict, list)) and _canonical(before) == _canonical(after):
        return []
    if isinstance(before, dict) and isinstance(after, dict):
        result = []
        for key in sorted(before.keys() | after.keys()):
            if key in before and key in after:
                result.extend(_changes(before[key], after[key], (*path, key)))
            else:
                result.append({"path": [*path, key], "before_present": key in before,
                               "after_present": key in after, "before": before.get(key), "after": after.get(key)})
        return result
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        return [change for i, (a, b) in enumerate(zip(before, after)) for change in _changes(a, b, (*path, i))]
    return [{"path": list(path), "before_present": True, "after_present": True, "before": before, "after": after}]


def _apply(state, change):
    path = change["path"]
    if not path:
        if not change["before_present"] or _canonical(state) != _canonical(change["before"]) or not change["after_present"]:
            raise ValueError("历史根状态不一致")
        return copy.deepcopy(change["after"])
    parent = state
    for key in path[:-1]:
        parent = parent[key]
    key = path[-1]
    exists = (key in parent if isinstance(parent, dict)
              else isinstance(key, int) and 0 <= key < len(parent))
    if exists != change["before_present"] or (exists and _canonical(parent[key]) != _canonical(change["before"])):
        raise ValueError("历史变更前值不一致")
    if change["after_present"]:
        parent[key] = copy.deepcopy(change["after"])
    else:
        del parent[key]
    return state


def replay_history(history, through=None):
    """Rebuild state up to an event sequence; 0 returns the automatic/import base."""
    from app.core.task_feedback import check_stop
    try:
        if history.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("历史版本不支持，请使用支持该版本的软件打开")
        state = copy.deepcopy(history["baseline"])
        previous = history["baseline_sha256"]
        state_sha256 = _digest(state)
        if state_sha256 != previous:
            raise ValueError("历史起点校验失败")
        events = history["events"]
        if through is not None and (type(through) is not int or not 0 <= through <= len(events)):
            raise ValueError("历史步骤超出范围")
        for expected_seq, event in enumerate(events[:through] if through is not None else events, 1):
            check_stop()
            content = {k: v for k, v in event.items() if k != "event_sha256"}
            if (event["seq"] != expected_seq or event["previous_sha256"] != previous
                    or _digest(content) != event["event_sha256"] or state_sha256 != event["before_sha256"]):
                raise ValueError("历史事件顺序或校验失败")
            for change in event["changes"]:
                state = _apply(state, change)
            # state is only touched by the lines above, so its digest is reused as the next event's "before".
            state_sha256 = _digest(state)
            if state_sha256 != event["after_sha256"]:
                raise ValueError("历史事件结果校验失败")
            previous = event["event_sha256"]
        return state
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        raise ValueError("历史结构损坏，不能可靠追溯") from exc


def checkpoint(project, action, actor="system", details=None, *, force=False):
    start_history(project)
    history = project.operation_history
    if getattr(project, "_history_count", -1) != len(history["events"]):
        project._history_head = replay_history(history)
        project._history_count = len(history["events"])
    before, after = project._history_head, state_of(project)
    changes = _changes(before, after)
    if not changes and not force:
        return None
    events = history["events"]
    event = {"seq": len(events) + 1, "event_id": uuid.uuid4().hex, "at": time.time(),
             "action": action, "actor": actor, "runtime": _copy(runtime_identity()),
             "details": _copy(details or {}), "changes": changes,
             "before_sha256": _digest(before), "after_sha256": _digest(after),
             "previous_sha256": events[-1]["event_sha256"] if events else history["baseline_sha256"]}
    event["event_sha256"] = _digest(event)
    events.append(event)
    project._history_head = after
    project._history_count = len(events)
    session = getattr(project, "_session_undo", None)
    if session is not None:
        session.record(event, before, after)
    return event


def verified_tail(project):
    """Replay the journal and check it against the project; return the tail state it was checked against."""
    history = project.operation_history
    replayed = replay_history(history)
    if _digest(replayed) != _digest(state_of(project)):
        raise ValueError("历史重放结果与工程最终状态不一致")
    return replayed, history


def _remember_tail(project, state, history):
    """Record the tail a replay just produced, so the next checkpoint starts from it instead of replaying again."""
    project._history_head = state
    project._history_count = len(history["events"])


def adopt_history_tail(project, saved):
    """Take over the journal just written for `saved`, whose save verified it."""
    history = saved.operation_history
    project.operation_history = history
    tail = getattr(saved, "_history_head", None)
    if tail is not None and getattr(saved, "_history_count", -1) == len(history["events"]):
        project._history_head, project._history_count = tail, len(history["events"])
    else:
        project._history_count = -1  # nothing verified to reuse: the next checkpoint replays, as before


def verify_history(project):
    replayed, history = verified_tail(project)
    return {"valid": True, "events": len(history["events"]), "origin": history["origin"],
            "state_sha256": _digest(replayed)}


def undone_event_ids(history):
    """Consumers of active manual evidence skip these; replay still uses every event."""
    undone = set()
    for event in history.get("events", ()):
        if event["action"] == "session.undo":
            undone.update(event["details"].get("undone_event_ids", ()))
        elif event["action"] == "session.redo":
            undone.difference_update(event["details"].get("redone_event_ids", ()))
    return undone


def project_for(owner):
    provider = getattr(owner, "_history_project_provider", None)
    return provider() if provider else getattr(owner, "project", None)


@contextmanager
def transaction(project, action, actor="human", details=None, *, force=False):
    if project is None:
        yield
        return
    stack = getattr(project, "_history_stack", [])
    project._history_stack = stack
    if stack and stack[-1][1] == actor:
        # UI repaint signals nested inside a committed edit belong to that edit.
        yield
        return
    if stack:
        checkpoint(project, *stack[-1])
    else:
        checkpoint(project, "state.sync", "system")
    session = getattr(project, "_session_undo", None)
    scope = session.tracking(action, actor, details) if session is not None else nullcontext()
    with scope:
        stack.append((action, actor, details))
        try:
            yield
        except Exception as exc:
            checkpoint(project, action, actor, {**(details or {}), "outcome": "error", "error_type": type(exc).__name__}, force=True)
            raise
        else:
            checkpoint(project, action, actor, details, force=force)
        finally:
            stack.pop()


def tracked_action(action, actor="human", *, force=False):
    def decorate(function):
        @functools.wraps(function)
        def wrapped(self, *args, **kwargs):
            target = (args[0] if args and hasattr(args[0], "target_id") else
                      getattr(self, "_target", None) or getattr(self, "_active_target", None))
            panel = getattr(self, "_panel", None)
            details = {"target_id": getattr(target, "target_id", None), "panel_id": getattr(panel, "panel_id", None)}
            with transaction(project_for(self), action, actor, details, force=force):
                return function(self, *args, **kwargs)
        return wrapped
    return decorate

def prepare_candidate(project, target, config=None, *, panel_id=None):
    """Workers own a detached target/cache; only the GUI thread may commit them."""
    from .models import ExtractionTarget
    before = copy.deepcopy(target.to_dict())
    candidate = ExtractionTarget.from_dict(copy.deepcopy(before))
    if hasattr(target, '_analysis_image'):
        image = target._analysis_image
        candidate._analysis_image = image.copy() if image is not None else None
    if panel_id is None and len(target.panels) == 1:
        panel_id = target.panels[0].panel_id
    candidate._history_job = {'project': project, 'target': target, 'before': before,
                              'scope_revision': getattr(target, '_scope_revision', 0), 'panel_id': panel_id,
                              'cache': copy.deepcopy(project.vlm_cache),
                              'cache_before': copy.deepcopy(project.vlm_cache),
                              'model': safe_model_config(config)}
    from .calibration_adoption import dependencies
    candidate._history_job['calibration_dependencies'] = dependencies(project,target)
    return candidate


def _merge_revision(live, revision, *, only_fields=None, skip_equal=False):
    """Retain stable objects already referenced by Qt pages and pending callbacks."""
    for field in fields(revision):
        if only_fields is not None and field.name not in only_fields:
            continue
        new = getattr(revision, field.name)
        old = getattr(live, field.name)
        if skip_equal and old == new:
            continue
        if (is_dataclass(new) and type(old) is type(new)
                and not new.__dataclass_params__.frozen):
            _merge_revision(old, new, skip_equal=skip_equal)
        elif isinstance(new, list) and new and all(is_dataclass(item) for item in new):
            identity = next((key for key in ("target_id", "panel_id", "group_id", "series_id", "point_id", "tick_id")
                             if hasattr(new[0], key)), None)
            existing = {getattr(item, identity): item for item in old} if identity and isinstance(old, list) else {}
            merged = []
            for item in new:
                current = existing.get(getattr(item, identity)) if identity else None
                if (current is not None and type(current) is type(item)
                        and not item.__dataclass_params__.frozen):
                    _merge_revision(current, item, skip_equal=skip_equal)
                    merged.append(current)
                else:
                    merged.append(copy.deepcopy(item))
            setattr(live, field.name, merged)
        else:
            setattr(live, field.name, copy.deepcopy(new))


def _other_schema_fields(schema, panel_id, figure_no):
    """Exclude only metadata with an explicit receiver binding."""
    from .figure_schema import FigureSchema
    data = copy.deepcopy(schema) if schema else FigureSchema(figure_no=figure_no).to_dict()
    data['metrics'] = [row for row in data['metrics'] if row.get('panel_id') != panel_id]
    local = data.get('scoped_metadata', {})
    local.pop(panel_id, None)
    if not local:
        data.pop('scoped_metadata', None)
    sources = data['sources']
    manual = sources.get('axis_manual_fields', {})
    manual.pop(panel_id, None)
    if not manual:
        sources.pop('axis_manual_fields', None)
    if 'semantic_capture' in sources:
        captures = {key: row for key, row in sources['semantic_capture'].items()
                    if not isinstance(row, dict) or row.get('panel_id') != panel_id}
        if captures:
            sources['semantic_capture'] = captures
        else:
            sources.pop('semantic_capture')
    return data


def _outside_panel_scope(job, candidate):
    """Compare with launch state, independently of any concurrent live edit."""
    before = job['before']
    original = before['panels']
    panel_id = job.get('panel_id')
    if not original:
        return bool(panel_id)
    if not panel_id:
        return len(original) > 1
    proposed = candidate.to_dict()
    ids = [p['panel_id'] for p in original]
    if ids.count(panel_id) != 1 or ids != [p['panel_id'] for p in proposed['panels']]:
        return True
    if any(old != new for old, new in zip(original, proposed['panels']) if old['panel_id'] != panel_id):
        return True
    if len(ids) == 1:
        return False
    # A new series pointing at a neighbour's axis is also a cross-panel write,
    # even though the neighbour's serialized panel still looks identical.
    owner = proposed['panels'][ids.index(panel_id)]
    original_owner = original[ids.index(panel_id)]

    def object_ids(panel):
        return {g['group_id'] for g in panel['axis_groups']} | {
            t['tick_id'] for g in panel['axis_groups'] for t in g['ticks']} | {
            s['series_id'] for s in panel['series']} | {
            p['point_id'] for s in panel['series'] for p in s['points']}

    sibling_ids = {identity for other in original if other['panel_id'] != panel_id for identity in object_ids(other)}
    if (object_ids(owner) - object_ids(original_owner)) & sibling_ids:
        return True

    def foreign_bindings(panel):
        axes = {g['group_id'] for g in panel['axis_groups'] if g['role'] == 'y'}
        return {(s['series_id'], s.get('axis_group_id')) for s in panel['series']
                if s.get('axis_group_id') and s['axis_group_id'] not in axes}

    if foreign_bindings(owner) - foreign_bindings(original_owner):
        return True
    # Figure-wide defaults, factor bindings, and selection affect sibling panels.
    # Ordinary jobs may propose them, but only exclusively local results can commit.
    if any(proposed[key] != value for key, value in before.items() if key not in ('panels', 'figure_schema')):
        return True
    return (_other_schema_fields(proposed['figure_schema'], panel_id, before['figure_no'])
            != _other_schema_fields(before['figure_schema'], panel_id, before['figure_no']))


def merge_panel_candidate(target, candidate):
    """Publish a local target revision after checking its origin and full write set."""
    job = candidate._history_job
    if (job['target'] is not target or target.to_dict() != job['before']
            or job.get('scope_revision', 0) != getattr(target, '_scope_revision', 0)
            or _outside_panel_scope(job, candidate)):
        raise ValueError('候选与当前子图的范围或版本不一致，未采用。')
    index = next(i for i, p in enumerate(target.panels) if p.panel_id == job['panel_id'])
    _merge_revision(target.panels[index], candidate.panels[index], skip_equal=True)
    _merge_revision(target, candidate, only_fields={'figure_schema'}, skip_equal=True)


def _commit_worker_cache(project, job):
    # A detached cache includes the other panels' old entries. Only publish
    # this worker's additions/updates when their live value still matches.
    before = job['cache_before']
    missing = object()
    for key, value in job['cache'].items():
        old = before.get(key, missing)
        if value != old and project.vlm_cache.get(key, missing) == old:
            project.vlm_cache[key] = copy.deepcopy(value)


def commit_candidate(project, candidate, action, details=None, *, reject_reason=None):
    job = getattr(candidate, '_history_job', None)
    if job is None:
        if reject_reason:
            checkpoint(project, action, 'algorithm', {
                **(details or {}), 'target_id': candidate.target_id,
                'candidate': candidate.to_dict(), 'outcome': reject_reason,
            }, force=True)
            return None
        return candidate
    if project is not job['project']:
        # Retain the result in its originating project, never in the newly opened one.
        project = job['project']
        reject_reason = 'discarded_context'
    target = job['target']
    present = any(item is target for item in project.targets)
    if not reject_reason and job.get('scope_revision', 0) != getattr(target, '_scope_revision', 0):
        reject_reason = 'discarded_scope'
    if not reject_reason and _outside_panel_scope(job, candidate):
        reject_reason = 'discarded_panel_scope'
    accepted = not reject_reason and present and _canonical(target.to_dict()) == _canonical(job['before'])
    from .calibration_adoption import dependencies_valid, background_allowed
    if accepted and (not dependencies_valid(project,target,job.get('calibration_dependencies')) or not background_allowed(target,candidate)):
        accepted=False
        reject_reason='discarded_calibration_authority'
    result = _copy(candidate.to_dict())
    checkpoint(project, 'state.sync', 'system')
    if accepted:
        if len(job['before']['panels']) > 1:
            merge_panel_candidate(target, candidate)
        else:
            _merge_revision(target, candidate, skip_equal=True)
        _commit_worker_cache(project, job)
    checkpoint(project, action, 'algorithm', {
        **(details or {}), 'target_id': target.target_id, 'panel_id': job.get('panel_id'),
        'model': job['model'], 'candidate': result,
        'outcome': reject_reason or ('applied' if accepted else ('discarded_conflict' if present else 'discarded_deleted')),
    }, force=True)
    return target if accepted else None


def commit_schema_candidate(project, candidate, details):
    """Three-way commit of schema fields and series names, never numeric results."""
    from .models import ExtractionTarget, ReviewState
    from .figure_schema import FigureSchema
    job = candidate._history_job
    target = job['target']
    reason = None
    from .calibration_adoption import dependencies_valid, background_allowed
    if not dependencies_valid(project,target,job.get('calibration_dependencies')) or not background_allowed(target,candidate):
        reason='discarded_calibration_authority'
    if project is not job['project']:
        reason = 'discarded_context'
    elif job.get('scope_revision', 0) != getattr(target, '_scope_revision', 0):
        reason = 'discarded_scope'
    elif _outside_panel_scope(job, candidate):
        reason = 'discarded_panel_scope'
    elif not any(t is target for t in project.targets):
        reason = 'discarded_deleted'
    elif target.extraction_mode == 'manual':
        reason = 'discarded_manual'
    before = ExtractionTarget.from_dict(copy.deepcopy(job['before']))
    old_panels = {p.panel_id: p for p in before.panels}
    if reason is None and (any(getattr(target, f) != getattr(before, f)
            for f in ('bbox_pt', 'page_no', 'analysis_dpi', 'kind', 'no_split'))
            or set(old_panels) != {p.panel_id for p in target.panels}
            or any(getattr(p, field) != getattr(old_panels[p.panel_id], field)
                   for p in target.panels
                   for field in ('bbox_analysis', 'isolation_bbox', 'plot_bbox_analysis'))):
        reason = 'discarded_geometry'
    if reason:
        return commit_candidate(project, candidate, 'semantic.schema', details, reject_reason=reason)
    revision = ExtractionTarget.from_dict(copy.deepcopy(target.to_dict()))
    changed, conflicts = [], []
    old_schema = before.figure_schema or FigureSchema()
    live_schema = revision.figure_schema or FigureSchema()
    confirmed_series = {
        (record.get('panel_id'), record.get('series_id'))
        for record in live_schema.sources.get('semantic_capture', {}).values()
        if record.get('source') != 'semantic_capture_automatic'
        and record.get('field') == 'series_name'
    }
    proposed = candidate.figure_schema
    if proposed is not None:
        for field in fields(proposed):
            key = field.name
            if key in ('sources', 'scoped_metadata', 'figure_no'):
                continue
            old, new, live = getattr(old_schema,key), getattr(proposed,key), getattr(live_schema,key)
            if _canonical(new) == _canonical(old):
                continue
            layout_protected = key == 'experiment_factors' and any(
                f.startswith('factor:') for p in target.panels
                for f in p.point_table.get('deleted', []))
            if _canonical(live) == _canonical(old) and not layout_protected:
                setattr(live_schema,key,copy.deepcopy(new))
                changed.append(key)
            else:
                conflicts.append(key)
        if changed:
            for key,value in proposed.sources.items():
                if (key in changed or key == 'metric_units' and 'metrics' in changed) and (
                        live_schema.sources.get(key) == old_schema.sources.get(key)):
                    live_schema.sources[key] = copy.deepcopy(value)
            revision.figure_schema = live_schema
    proposed_panels = {p.panel_id:p for p in candidate.panels}
    for panel in revision.panels:
        if panel.panel_id not in proposed_panels:
            continue
        originals = {s.series_id:s for s in old_panels[panel.panel_id].series}
        proposed_series = {s.series_id:s for s in proposed_panels[panel.panel_id].series}
        for series in panel.series:
            old,new = originals.get(series.series_id),proposed_series.get(series.series_id)
            if old is None or new is None or new.name == old.name:
                continue
            if (series.name == old.name
                    and series.review_state not in (ReviewState.CONFIRMED, ReviewState.MANUAL_CORRECTED)
                    and (panel.panel_id, series.series_id) not in confirmed_series
                    and not any('series' in point.extra.get('manual_fields', []) for point in series.points)):
                series.name = new.name
                changed.append(f'series:{series.series_id}')
            else:
                conflicts.append(f'series:{series.series_id}')
    concurrent = _canonical(target.to_dict()) != _canonical(job['before'])
    checkpoint(project, 'state.sync', 'system')
    if changed:
        _merge_revision(target, revision, skip_equal=True)
    _commit_worker_cache(project, job)
    checkpoint(project, 'semantic.schema', 'algorithm', {
        **details, 'target_id': target.target_id, 'model':job['model'],
        'candidate':candidate.to_dict(), 'applied_fields':changed, 'protected_fields':conflicts,
        'outcome': ('applied_partial' if concurrent else 'applied') if changed else
                   ('discarded_conflict' if conflicts else 'unchanged'),
    }, force=True)
    return target if changed else None
