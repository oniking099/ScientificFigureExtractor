"""Recover a failed numeric Y calibration superseded by a later physical-unit edit."""
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from math import isclose, isfinite

from .axis_type import manual_tick_value
from .history import _apply, _merge_revision, transaction, undone_event_ids
from .metric_units import split_metric_label
from .recalc import RecalcEngine, axis_model_of, locate_manual_value, series_y_group, validate_axis_group
from .vertical_error import error_location, recompute as recompute_error


ACTION = 'axis.quantitative_y.recover'


def bound_unit_heading(settings, axis_id):
    if 'y_value' not in settings.get('manual_headers', ()):
        return ''
    heading = settings.get('axis_y_headers', {}).get(axis_id)
    if heading is None and settings.get('header_unit_axis') == axis_id:
        heading = settings.get('headers', {}).get('y_value')
    name, unit = split_metric_label(heading or '')
    return heading if name and unit else ''


def _saved_panel(state, target_id, panel_id):
    return next((p for t in state.get('targets', ()) if t['target_id'] == target_id
                 for p in t['panels'] if p['panel_id'] == panel_id), {})


def _saved_axis(panel, group_id):
    return next((a for a in panel.get('axis_groups', ()) if a['group_id'] == group_id), {})


def _numeric_history(history, target_id, panel, axis, controls, heading):
    """Identify edits by persistent object IDs even if an earlier axis/panel was removed."""
    undone = undone_event_ids(history)
    relevant = {e['event_id'] for e in history.get('events', ())
                if e['action'] in ('axis.model.edit', 'point.table.header.rename')
                and e['actor'] == 'human' and e['event_id'] not in undone
                and e['details'].get('target_id') == target_id
                and e['details'].get('panel_id') == panel.panel_id}
    if not relevant:
        return None
    state = deepcopy(history['baseline'])
    model_event = unit_event = None
    for event in history['events']:
        inspect = event['event_id'] in relevant
        if inspect:
            before = _saved_panel(state, target_id, panel.panel_id)
            old_heading = bound_unit_heading(before.get('point_table', {}), axis.group_id)
            old_axis = _saved_axis(before, axis.group_id)
            old_type = old_axis.get('manual_model_type')
            failed_linear = (old_type == 'linear' and old_axis.get('fit_error', {}).get('invalid_reason')
                             and controls < {(t['tick_id'], t['pixel'], t['text'], t['value'])
                                             for t in old_axis['ticks'] if t.get('kind') == 'numeric'})
        for change in event['changes']:
            state = _apply(state, change)
        if inspect:
            after = _saved_panel(state, target_id, panel.panel_id)
            if event['action'] == 'axis.model.edit':
                chosen = _saved_axis(after, axis.group_id).get('manual_model_type')
                if chosen != old_type:
                    model_event = event['event_id'] if chosen == 'category' and failed_linear else None
                    unit_event = None
            elif (model_event and not old_heading
                  and bound_unit_heading(after.get('point_table', {}), axis.group_id) == heading):
                unit_event = event['event_id']
    if not unit_event or any(e['action'] == ACTION and e['event_id'] in undone
                             and e['details'].get('axis_id') == axis.group_id
                             and e['details'].get('unit_event') == unit_event for e in history['events']):
        return None
    return dict(model_event=model_event, unit_event=unit_event)


def _printed_rows(image, ticks):
    """The operator's surviving ticks must each land on an original horizontal stroke."""
    import cv2
    from ..axes.raster_ticks import _outward_marks

    if image is None or any(not t.image_position or len(t.image_position) != 2
                            or not all(isfinite(v) for v in t.image_position) for t in ticks):
        return {}
    spacing = min(b.pixel - a.pixel for a, b in zip(ticks, ticks[1:]))
    depth = round(.08 * spacing)
    tolerance = .025 * spacing
    xs = [t.image_position[0] for t in ticks]
    if depth < 2 or max(xs) - min(xs) > .15 * spacing:
        return {}
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    ink = gray < 160
    # An inward or outward tick is equally good. All must belong to the same side.
    for direction in (1, -1):
        found = {}
        for tick in ticks:
            x, y = tick.image_position
            if abs(y - tick.pixel) > tolerance:
                break
            rows = [row for row in _outward_marks(ink, x, y-tolerance, y+tolerance, direction*depth)
                    if abs(row - tick.pixel) <= tolerance]
            if len(rows) != 1:
                break
            found[tick.tick_id] = rows[0]
        if len(found) == len(ticks):
            return found
    return {}


def _measurement_changes(panel, group, model, ticks, tolerance):
    """Prepare values without mutating any saved anchor, typed cell, draft or review flag."""
    previous = axis_model_of(group)
    changes = []
    measured_between_levels = False
    for series in panel.series:
        if series_y_group(panel, series) is not group:
            continue
        for point in series.points:
            if (point.error_upper is not None or point.error_lower is not None or
                    (point.error_pixel_upper is not None and point.error_pixel_lower is not None)):
                return None  # An unresolved pair of legacy endpoints has no unique chosen error.
            if point.y_value is None:
                continue
            if point.pixel_y is None or not isfinite(point.pixel_y) or not isfinite(point.y_value):
                return None
            trial = deepcopy(point)
            if 'manual_y_value' not in point.extra:
                if not isclose(point.y_value, previous.pixel_to_value(point.pixel_y), abs_tol=1e-8):
                    return None  # A value with no matching pixel provenance may be an old override.
                trial.y_value = float(model.pixel_to_value(point.pixel_y))
            elif 'original_pixel_y' in point.extra:
                # The point editor stores the original measurement separately when a
                # typed value takes ownership. Only its display projection may move.
                locate_manual_value(trial, 'y', model, panel.plot_bbox_analysis or panel.bbox_analysis)
            elif not isclose(point.y_value, model.pixel_to_value(point.pixel_y), abs_tol=1e-8):
                return None
            endpoint = error_location(point)
            has_cap = point.error_pixel_upper is not None or point.error_pixel_lower is not None
            if 'manual_error_value' in point.extra:
                if has_cap or point.extra.get('manual_error_endpoint'):
                    return None
                direction = point.extra.get('error_projection_direction')
                if direction in (-1, 1) and previous.a * model.a < 0:
                    trial.extra['error_projection_direction'] = -direction
            elif endpoint is not None:
                recompute_error(trial, model)
                if error_location(trial) != endpoint or trial.error is None:
                    return None
                if (ticks[0].pixel < point.pixel_y < ticks[-1].pixel
                        and min(abs(t.pixel-point.pixel_y) for t in ticks) > tolerance
                        and abs(endpoint[1]-point.pixel_y) > tolerance):
                    measured_between_levels = True
            elif point.error is not None or has_cap:
                return None
            changes.append((point, trial))
    # Numbered levels with units can still denote categories. Independent measured Y
    # positions and vertical caps between the printed levels also support a quantity.
    return changes if measured_between_levels else None


def _candidate(engine, project, target, panel, group):
    heading = bound_unit_heading(panel.point_table, group.group_id)
    if (not heading or group.manual_model_type != 'category' or group.model_type != 'category'
            or group.calibration_cleared or group.draft_ticks or len(group.ticks) < 3
            or group.model_params.get('broken') or not validate_axis_group(group)[0]
            or any(w.get('code') == 'PRINTED_CONTINUOUS_Y' and w.get('axis_group_id') == group.group_id
                   for w in panel.warnings)
            or group.calibration_evidence.get('manual_category_heading') == heading):
        return None
    axis = deepcopy(group)
    axis.manual_model_type = 'linear'
    try:
        for tick in axis.ticks:
            if (tick.pixel is None or not isfinite(tick.pixel)
                    or tick.kind != 'category' or not tick.field_is_manual('value')):
                return None
            tick.kind, tick.value, _ = manual_tick_value(axis, tick.text)
    except (TypeError, ValueError, OverflowError):
        return None
    if all(a.value == b.value for a, b in zip(axis.ticks, group.ticks)):
        return None
    controls = {(t.tick_id, t.pixel, t.text, t.value) for t in axis.ticks}
    provenance = _numeric_history(project.operation_history, target.target_id, panel, group, controls, heading)
    if not provenance:
        return None
    RecalcEngine().refit_axis_group(axis)
    if not validate_axis_group(axis)[0]:
        return None
    ticks = sorted(axis.ticks, key=lambda t: t.pixel)
    strokes = _printed_rows(engine.get_analysis_image(target), ticks)
    if not strokes:
        return None
    model = axis_model_of(axis)
    pixel_tolerance = .025 * min(b.pixel-a.pixel for a, b in zip(ticks, ticks[1:]))
    if any(abs(model.value_to_pixel(t.value)-strokes[t.tick_id]) > pixel_tolerance for t in ticks):
        return None
    measurements = _measurement_changes(panel, group, model, ticks, pixel_tolerance)
    if not measurements:
        return None
    axis.review_state = group.review_state
    axis.pixel_to_value_cache = {}
    proof = dict(**provenance, heading=heading, printed_tick_pixels=strokes)
    axis.calibration_evidence['quantitative_y_recovery'] = proof
    return axis, proof, measurements


@contextmanager
def _recovery_transaction(project, details, target):
    session = getattr(project, '_session_undo', None)
    context = dict(stage='points', page=target.page_no, target_id=target.target_id,
                   panel_id=details['panel_id'])
    token = session.reserve(ACTION, context) if session else None
    try:
        with (session.capture(token) if session else nullcontext()), transaction(project, ACTION, 'algorithm', details):
            yield
    finally:
        if session:
            session.finish(token)


def recover_unit_axis(engine, project, target, panel, group):
    """Accept evidence only on the exact source and axis that the operator named."""
    from .panel_reframe import defer_open_repair

    if (group.role != 'y' or group.model_type != 'category' or project is None or not target.transform
            or not project.document_hash or getattr(engine.document, 'file_hash', '') != project.document_hash
            or defer_open_repair(project, target, panel) or panel.collection.get('smart_calibration_v1')):
        return False
    result = _candidate(engine, project, target, panel, group)
    if result is None:
        return False
    axis, proof, measurements = result
    details = dict(target_id=target.target_id, panel_id=panel.panel_id, axis_id=group.group_id, **proof)
    with _recovery_transaction(project, details, target):
        _merge_revision(group, axis, skip_equal=True)
        for point, trial in measurements:
            _merge_revision(point, trial, only_fields={'pixel_y', 'y_value', 'error',
                            'error_pixel_upper', 'error_pixel_lower', 'extra'}, skip_equal=True)
    return True


def recover_quantitative_y(engine, project, draft_scope=None):
    """Apply each uniquely sourced correction once. A deliberate undo survives reopening."""
    return sum(recover_unit_axis(engine, project, target, panel, group)
               for target in project.targets if target.kind == 'chart'
               for panel in target.panels if draft_scope != (target.target_id, panel.panel_id)
               for group in panel.axis_groups)
