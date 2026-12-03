"""In-memory user actions. The durable, chronological journal remains append-only."""
from contextlib import contextmanager
from dataclasses import dataclass, field

from .history import _merge_revision, checkpoint, start_history
from .models import WorkbenchProject


_MISSING = object()
# The source, view, journal, usage ledger, and model cache have independent lifetimes.
_EDITABLE = ("targets", "mode", "export_overrides", "corrections_log")
_IDENTITY = {
    "targets": ("target_id",), "panels": ("panel_id",), "axis_groups": ("group_id",),
    "ticks": ("tick_id",), "series": ("series_id",), "points": ("point_id",),
    "semantic_attachments": ("id",), "table_cells": ("row", "col"),
    "corrections_log": ("timestamp", "point_id", "field"),
    "selected_panel_ids": (), "confirmed_excluded_series_ids": (),
}
# These optional containers disappear from to_dict() when their last entry is removed.
_OPTIONAL_EMPTY = {
    "point_table": dict, "collection": dict, "manual_tick_fields": dict,
    "reference_page_ticks": dict, "semantic_attachments": list,
}


def _editable(state):
    return {name: state[name] for name in _EDITABLE}


def _target_scopes(current, restored):
    change = _difference(current["targets"], restored["targets"], "targets")
    if change is None:
        return {}
    if not isinstance(change, _Members):
        return {t["target_id"]: None for t in current["targets"] + restored["targets"]}
    scopes = {}
    for (target_id,), target in change.edits.changed.items():
        if isinstance(target, _Fields) and target.changed.keys() <= {"panels", "selected_panel_ids"}:
            affected = set()
            for field_name, members in target.changed.items():
                if not isinstance(members, _Members):
                    break
                if field_name == "panels":
                    affected.update(key[0] for key in members.edits.changed)
                else:
                    affected.update(members.edits.changed)
            else:
                scopes[target_id] = affected
                continue
        scopes[target_id] = None
    return scopes


def _by_id(items, keys):
    result = {}
    try:
        for item in items:
            identity = tuple(item[k] for k in keys) if keys else item
            if identity in result:
                return None
            result[identity] = item
    except (TypeError, KeyError):
        return None
    return result


def _conflict(path):
    return ValueError(f"无法应用历史修改，{' / '.join(map(str, path))} 已被其他操作修改。")


@dataclass
class _Value:
    before: object
    after: object

    def restore(self, live, path):
        if live != self.after:
            raise _conflict(path)
        return self.before


@dataclass
class _Fields:
    changed: dict

    def restore(self, live, path):
        if not isinstance(live, dict):
            raise _conflict(path)
        result = live.copy()
        for key, change in self.changed.items():
            value = change.restore(result.get(key, _MISSING), (*path, key))
            if value is _MISSING:
                del result[key]
            else:
                result[key] = value
        return result


@dataclass
class _Optional:
    factory: type
    absent_before: bool
    edits: object

    def restore(self, live, path):
        result = self.edits.restore(self.factory() if live is _MISSING else live, path)
        return _MISSING if self.absent_before and not result else result


@dataclass
class _Members:
    keys: tuple
    edits: _Fields
    # Orders are only needed for insert, delete, or move.
    before: tuple
    after: tuple

    def restore(self, live, path):
        members = _by_id(live, self.keys) if isinstance(live, list) else None
        if members is None:
            raise _conflict(path)
        restored = self.edits.restore(members, path)
        order = [key for key in members if key in restored]
        if self.before != self.after:
            common = set(self.before).intersection(self.after)
            original = [k for k in self.before if k in common]
            expected = [k for k in self.after if k in common]
            if original != expected:
                if [k for k in order if k in common] != expected:
                    raise _conflict(path)
                remaining = iter(original)
                order = [next(remaining) if k in common else k for k in order]
            # Insert restored objects next to their nearest surviving original neighbour.
            # Unrelated insertions and their relative order remain intact.
            for index, key in enumerate(self.before):
                if key in members or key not in restored:
                    continue
                following = next((k for k in self.before[index + 1:] if k in order), None)
                preceding = next((k for k in reversed(self.before[:index]) if k in order), None)
                if following is not None:
                    position = order.index(following)
                elif preceding is not None:
                    position = order.index(preceding) + 1
                else:
                    position = 0
                order.insert(position, key)
        return [restored[k] for k in order]


def _field_changes(before, after):
    edits = {}
    for key in before.keys() | after.keys():
        change = _difference(before.get(key, _MISSING), after.get(key, _MISSING), key)
        if change is not None:
            edits[key] = change
    return _Fields(edits)


def _difference(before, after, name=None):
    if before == after:
        return None
    factory = _OPTIONAL_EMPTY.get(name)
    if factory and (before is _MISSING or after is _MISSING):
        old = factory() if before is _MISSING else before
        new = factory() if after is _MISSING else after
        if isinstance(old, factory) and isinstance(new, factory) and old != new:
            return _Optional(factory, before is _MISSING, _difference(old, new, name))
    if isinstance(before, dict) and isinstance(after, dict):
        return _field_changes(before, after)
    if name in _IDENTITY and isinstance(before, list) and isinstance(after, list):
        keys = _IDENTITY[name]
        old, new = _by_id(before, keys), _by_id(after, keys)
        if old is not None and new is not None:
            original, updated = tuple(old), tuple(new)
            if original == updated:
                original = updated = ()
            return _Members(keys, _field_changes(old, new), original, updated)
    # Old unkeyed data is a single checked value; never guess an object's identity.
    return _Value(before, after)


def _native(value):
    """The journal encodes non-finite floats as JSON objects for portable digests."""
    if isinstance(value, dict):
        if value.keys() == {"__sfe_nonfinite__"}:
            return float(value["__sfe_nonfinite__"])
        return {k: _native(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_native(v) for v in value]
    return value


@dataclass(eq=False)
class _Reservation:
    cancel: object
    owns_step: bool
    action: str
    followup: bool
    has_result: bool = False


@dataclass(eq=False)
class _Step:
    action: str
    context: dict
    changes: list = field(default_factory=list)
    callbacks: list = field(default_factory=list)
    pending: dict = field(default_factory=dict)
    event_ids: list = field(default_factory=list)
    after_context: dict | None = None
    branch_point: object = None
    cancelled_without_result: bool = False

    @property
    def effective(self):
        return bool(self.changes or self.callbacks or self.pending)


class SessionUndo:
    def __init__(self, project, context, changed):
        self.project = project
        self._context = context
        self._changed = changed
        self._steps = []
        self._redo_steps = []
        self._tokens = {}
        self._active = None
        self._background = False
        self._worker_token = None
        self.last_touched = {}
        start_history(project)
        project._session_undo = self

    def __deepcopy__(self, memo):
        # Detached worker/project copies must never inherit GUI callbacks or secrets.
        return None

    def close(self):
        for step in [*self._steps, *self._redo_steps]:
            self._invalidate(step)
            step.callbacks.clear()
            step.branch_point = None
        self._steps.clear()
        self._redo_steps.clear()
        self._active = None
        self._context = dict
        self._changed = lambda: None
        if getattr(self.project, "_session_undo", None) is self:
            self.project._session_undo = None

    @property
    def in_action(self):
        return self._active is not None

    @property
    def top_step(self):
        return next((s for s in reversed(self._steps) if s.effective), None)

    @property
    def can_undo(self):
        return self.top_step is not None

    @property
    def top_redo_step(self):
        return self._redo_steps[-1] if self._redo_steps else None

    @property
    def can_redo(self):
        return bool(self._redo_steps)

    def _commit_branch(self, step):
        # A result belongs to the gesture that started it. Later steps undone
        # while the worker was running stay available for redo.
        if step.cancelled_without_result or any(r.owns_step and not r.has_result for r in step.pending.values()):
            return
        if step.branch_point is not None and (step.changes or step.callbacks):
            if step.branch_point in self._redo_steps:
                del self._redo_steps[:self._redo_steps.index(step.branch_point) + 1]
            step.branch_point = None

    def _new(self, action, context=None):
        if self.project._session_undo is not self:
            raise ValueError("此工程的撤回会话已关闭。")
        step = _Step(action, dict(self._context() if context is None else context))
        step.branch_point = self.top_redo_step
        self._steps.append(step)
        return step

    def _location(self, action, details):
        location = dict(self._context())
        # New objects disappear on undo. Navigate back to the pre-action position.
        if action not in ("target.manual.create", "panel.manual.add"):
            for key in ("target_id", "panel_id"):
                value = (details or {}).get(key)
                if value and value != location.get(key):
                    location.pop("position", None)
                    if key == "target_id":
                        location.pop("panel_id", None)
                    location[key] = value
        return location

    def _prune(self, step):
        if len(step.changes) > 1:
            # Nested transactions may touch and then restore a field. Keep only
            # their net contribution, provided later independent work permits it.
            current = _editable(self.project._history_head)
            restored = current
            try:
                for change in reversed(step.changes):
                    restored = change.restore(restored, ())
            except ValueError:
                pass  # Retain the original preconditions for the conflict report.
            else:
                net = _difference(restored, current)
                step.changes = [net] if net is not None else []
        if not step.effective and step in self._steps and self._active is not step:
            self._steps.remove(step)

    @contextmanager
    def tracking(self, action, actor, details):
        if self.in_action or self._background or actor != "human":
            yield
            return
        step = self._new(action, self._location(action, details))
        self._active = step
        try:
            yield
            after = self._context()
            if (action in ("target.manual.create", "panel.manual.add", "target.delete", "panel.manual.delete")
                    or all(after.get(k) == step.context.get(k) for k in ("target_id", "panel_id"))):
                step.after_context = dict(after)
        except Exception:
            self._invalidate(step)
            step.branch_point = None
            if step in self._steps:
                self._steps.remove(step)
            raise
        finally:
            self._active = None
            self._prune(step)
            self._commit_branch(step)
            self._changed()

    def record(self, event, before, after):
        action, actor, details = event["action"], event["actor"], event["details"]
        if (self._background or action in ("session.undo", "session.redo", "target.select") or action.startswith("project.save")
                or (details or {}).get("outcome") == "error"):
            return
        step = self._active
        if step is None and actor != "human":
            return
        diff = _difference(_editable(before), _editable(after))
        if diff is None:
            if step is not None and step.callbacks and actor == "human" and action == step.action:
                step.event_ids.append(event["event_id"])
            return
        if step is None:
            step = self._new(action, self._location(action, details))
        step.changes.append(diff)
        step.event_ids.append(event["event_id"])
        reservation = step.pending.get(self._worker_token)
        if reservation is not None and actor != "system" and not action.endswith(".start"):
            reservation.has_result = True
        if self._active is None:
            self._commit_branch(step)
            self._changed()

    def push_external(self, action, undo, redo=None, context=None, *, check_undo=None, check_redo=None):
        # The previous third positional argument was an optional context dictionary.
        if isinstance(redo, dict) and context is None:
            context, redo = redo, None
        step = self._active or self._new(action, context)
        step.callbacks.append((undo, redo, check_undo, check_redo))
        if self._active is None:
            self._commit_branch(step)
        self._changed()

    def reserve(self, action, context=None, cancel=None, *, followup=False):
        step = self._active or self._new(action, context)
        token = object()
        self._tokens[token] = step
        step.pending[token] = _Reservation(cancel, step.action == action and not followup, action, followup)
        self._changed()
        return token

    def is_live(self, token):
        return token in self._tokens

    def capture(self, token):
        if not self.is_live(token):
            raise ValueError("此任务已结束或已撤回，无法应用迟到结果。")
        return self._worker_scope(token)

    def independent(self):
        """Automatic work arriving in another action's nested GUI event loop."""
        return self._worker_scope(None)

    @contextmanager
    def _worker_scope(self, token):
        if getattr(self.project, '_session_undo', None) is not self:
            raise ValueError("此工程的编辑会话已关闭，无法应用迟到结果。")
        step = self._tokens.get(token)
        if token is not None and step is None:
            raise ValueError("此任务已结束或已撤回，无法应用迟到结果。")
        # A callback can run inside a Qt modal event loop during another action.
        # Flush that action before transferring ownership of subsequent changes.
        stack = getattr(self.project, "_history_stack", [])
        if stack and self.in_action:
            checkpoint(self.project, *stack[-1])
        else:
            checkpoint(self.project, "state.sync", "system")
        previous, background, previous_token = self._active, self._background, self._worker_token
        reservation = step.pending[token] if step is not None else None
        original_event_count = len(step.event_ids) if step is not None else 0
        self._active, self._background = step, step is None
        self._worker_token = token
        try:
            yield
        finally:
            try:
                checkpoint(self.project, reservation.action if reservation else "state.sync", "algorithm")
                if (reservation is not None and reservation.owns_step and reservation.has_result
                        and len(step.event_ids) > original_event_count and self.is_live(token)):
                    # Registration selects the newly created chart before returning.
                    # Later metadata callbacks must never replace its destination view.
                    location = self._context()
                    if step.action == "target.select" or all(
                            location.get(k) == step.context.get(k) for k in ("target_id", "panel_id")):
                        step.after_context = dict(location)
            finally:
                self._active, self._background = previous, background
                self._worker_token = previous_token

    def finish(self, token):
        step = self._tokens.pop(token, None)
        if step is not None:
            reservation = step.pending.pop(token)
            if reservation.owns_step and not reservation.has_result:
                step.cancelled_without_result = True
                step.branch_point = None
            self._prune(step)
            if self._active is not step:
                self._commit_branch(step)
            self._changed()

    def _invalidate(self, step):
        pending = list(step.pending.items())
        for token, _ in pending:
            del self._tokens[token]
        step.pending.clear()
        for _, reservation in pending:
            if reservation.cancel is not None:
                reservation.cancel()

    def undo(self):
        return self._replay(False)

    def redo(self):
        return self._replay(True)

    def _replay(self, forward):
        self.last_touched = {}
        checkpoint(self.project, "state.sync", "system")
        step = self.top_redo_step if forward else self.top_step
        if step is None:
            return None
        current = _editable(self.project._history_head)
        restored = current
        for change in reversed(step.changes):
            restored = change.restore(restored, ())
        touched = [name for name in current if current[name] != restored[name]]
        # Parse all changed objects before changing anything on the live project.
        revision = WorkbenchProject.from_dict(_native({k: restored[k] for k in touched}))
        # Store just the verified inverse of this application. Independent, later
        # edits included in 'current' and 'restored' cancel out of the difference.
        inverse = _difference(current, restored)
        callbacks = step.callbacks if forward else list(reversed(step.callbacks))
        for undo, redo, check_undo, check_redo in callbacks:
            check = check_redo if forward else check_undo
            if check is not None:
                check()
        applied = []
        try:
            for undo, redo, _, _ in callbacks:
                (redo if forward else undo)()
                applied.append(undo if forward else redo)
        except Exception:
            for rollback in reversed(applied):
                if rollback is not None:
                    rollback()
            raise
        _merge_revision(self.project, revision, only_fields=touched, skip_equal=True)
        # Completed content can outlive optional background work. Only replay the
        # recorded difference, after invalidating all unfinished callback tokens.
        replayable = (all(r.followup for r in step.pending.values()) and not step.cancelled_without_result
                      and all(redo is not None for _, redo, _, _ in callbacks))
        self._invalidate(step)
        action, ids = ("session.redo", "redone_event_ids") if forward else ("session.undo", "undone_event_ids")
        checkpoint(self.project, action, "human", {"action": step.action, ids: step.event_ids}, force=True)
        self.last_touched = _target_scopes(current, restored)
        stack = self._redo_steps if forward else self._steps
        if stack[-1] is step:
            stack.pop()
        else:
            stack.remove(step)  # Another action can own an open, empty dialog.
        if replayable and (inverse is not None or callbacks):
            step.changes = [inverse] if inverse is not None else []
            (self._steps if forward else self._redo_steps).append(step)
        self._changed()
        return dict((step.after_context if forward else None) or step.context)
