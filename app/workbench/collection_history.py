"""Recover acquisition boundaries from verified journals, never from paper identity."""
from copy import deepcopy

from .collection import independent_copy, has_collected_points
from .history import _apply, checkpoint, undone_event_ids
from .models import Panel
from .recalc import RecalcEngine


def _objects(value, key):
    if isinstance(value, dict):
        if key in value:
            yield value
        else:
            for child in value.values():
                yield from _objects(child, key)
    elif isinstance(value, list):
        for child in value:
            yield from _objects(child, key)


def restore_collections(project):
    """Called after journal verification. Original .sfeproj is never written here."""
    history = project.operation_history
    if not history:
        return 0
    state = deepcopy(history['baseline'])
    boundaries, point_order, tick_order = [], {}, {}
    undone = undone_event_ids(history)
    for event in history['events']:
        effective = event.get('event_id') not in undone
        details = event.get('details') or {}
        if effective and event['action'] in ('axis.delete', 'axis.manual.takeover'):
            target = next((t for t in state.get('targets', [])
                           if t['target_id'] == details.get('target_id')), None)
            panel = next((p for p in target['panels']
                          if p['panel_id'] == details.get('panel_id')), None) if target else None
            if panel and has_collected_points(Panel.from_dict(deepcopy(panel))):
                boundaries.append((target['target_id'], deepcopy(panel), event['seq']))
        if effective and event['action'] in ('point.add', 'axis.tick.add'):
            key = 'point_id' if event['action'] == 'point.add' else 'tick_id'
            order = point_order if key == 'point_id' else tick_order
            for change in event['changes']:
                before = {v[key] for v in _objects(change.get('before'), key)}
                for value in _objects(change.get('after'), key):
                    if value[key] not in before:
                        order.setdefault(value[key], event['seq'])
        for change in event['changes']:
            state = _apply(state, change)

    changed = False
    def restore_order(panel):
        nonlocal changed
        for series in panel.series:
            for point in series.points:
                if point.point_id in point_order and 'click_order' not in point.extra:
                    point.extra['click_order'] = point_order[point.point_id]
                    changed = True
        for group in panel.axis_groups:
            for tick in group.ticks:
                if tick.tick_id in tick_order and tick.click_order is None:
                    tick.click_order = tick_order[tick.tick_id]
                    changed = True
    for target in project.targets:
        for panel in target.panels:
            restore_order(panel)

    recovered = 0
    for target_id, previous, seq in reversed(boundaries):
        target = next((t for t in project.targets if t.target_id == target_id), None)
        panel = next((p for p in target.panels if p.panel_id == previous['panel_id']), None) if target else None
        if panel is None:
            continue
        old_points = {p['point_id']: p for s in previous['series'] for p in s['points']}
        current = {p.point_id: p for s in panel.series for p in s.points}
        kept = old_points.keys() & current.keys()
        added = current.keys() - old_points.keys()
        if not kept or not added or any(
                (current[k].pixel_x, current[k].pixel_y) != (old_points[k]['pixel_x'], old_points[k]['pixel_y'])
                for k in kept):
            continue
        # The old axis must actually have been replaced, not just re-confirmed.
        before_axes = [(g['role'], [(t['pixel'], t['value']) for t in g['ticks']]) for g in previous['axis_groups']]
        after_axes = [(g.role, [(t.pixel, t.value) for t in g.ticks]) for g in panel.axis_groups]
        if before_axes == after_axes:
            continue
        new = independent_copy(target, panel)
        for series in new.series:
            series.points = [p for p in series.points if p.point_id in added]
        new.collection.update(previous_panel_id=panel.panel_id, recovered_boundary=seq, needs_region=True)
        new.points_need_reextract = False
        old = Panel.from_dict(deepcopy(previous))
        restore_order(old)
        panel.axis_groups = old.axis_groups
        old_bindings = {s.series_id: s.axis_group_id for s in old.series}
        # Retain subsequent explicit point/column edits; only correct axis ownership.
        for series in panel.series:
            series.points = [p for p in series.points if p.point_id in kept]
            if series.series_id in old_bindings:
                series.axis_group_id = old_bindings[series.series_id]
        panel.collection.update(recovered_boundary=seq)
        panel.points_need_reextract = False
        RecalcEngine().recompute_panel(panel)
        target.panels.insert(target.panels.index(panel) + 1, new)
        recovered += 1
        changed = True
    if changed:
        checkpoint(project, 'collection.history.restore', 'system',
                   {'recovered_groups': recovered, 'source': 'verified_operation_history'})
    return recovered
def discard_inherited_warnings(project):
    """Only remove a prefix proved to have been cloned when a saved group was created."""
    from .history import transaction
    from .panel_reframe import defer_open_repair
    live = {p.panel_id:p for t in project.targets for p in t.panels
            if p.collection.get('previous_panel_id') and not defer_open_repair(project, t, p)}
    if not live:
        return
    copies, handled = {}, set()
    for event in project.operation_history.get('events',()):
        if event['action']=='collection.warning_origin.recover':
            handled.update(event['details'].get('panel_ids',()))
        for change in event['changes']:
            if change['path'][-1:]!=['panels'] or not isinstance(change.get('after'),list):
                continue
            before = {p['panel_id']:p for p in change.get('before') or []}
            for panel in change['after']:
                key = panel['panel_id']
                parent = before.get(panel.get('collection',{}).get('previous_panel_id'))
                if (key in live and key not in before and parent and panel['warnings']
                        and panel['warnings']==parent['warnings']):
                    copies.setdefault(key,panel['warnings'])
    affected = [key for key,prefix in copies.items() if key not in handled
                and live[key].warnings[:len(prefix)]==prefix]
    if affected:
        with transaction(project,'collection.warning_origin.recover','system',{'panel_ids':affected}):
            for key in affected:
                live[key].warnings = live[key].warnings[len(copies[key]):]
