"""Match model hints to independently located bar bodies in this panel."""
from copy import copy, deepcopy
from math import isfinite

from app.workbench.calibration_adoption import protected_series
from app.workbench.point_rows import initial_sort
from app.workbench.recalc import validate_axis_group


def saved_bar_proposals(panel, crop_box=None):
    for warning in reversed(panel.warnings):
        if warning.get('code') != 'VLM_BAR_CANDIDATES':
            continue
        box = warning.get('crop_bbox', ())
        if len(box) != 4 or box[2] <= box[0] or box[3] <= box[1]:
            continue
        if crop_box is None or list(box) == list(crop_box):
            return warning
    return None


def pending_bar_positions(warning):
    if not warning:
        return []
    x1, y1, x2, y2 = warning['crop_bbox']
    resolved = warning.get('resolved', {})
    pending = []
    for number, candidate in enumerate(warning.get('candidates', ()), 1):
        if str(number) in resolved:
            continue
        try:
            x, y = float(candidate['x']), float(candidate['y'])
        except (KeyError, TypeError, ValueError):
            continue
        if 0 <= x <= 1 and 0 <= y <= 1:
            pending.append((number, x1 + x*(x2-x1), y1 + y*(y2-y1)))
    return pending


def update_bar_notice(warning):
    count = len(pending_bar_positions(warning))
    warning.update(level='WARNING' if count else 'INFO', message=(
        f'{count} 个柱顶候选待核对。在取点页逐个确认位置、在原图重选或忽略。'
        if count else '本组柱顶候选已核对。'))
    return count


def _bar_box(point, target, *, verified_only=False):
    if verified_only and point.extra.get('layer') != 'bar':
        return None
    if point.extra.get('bar_evidence') == 'raster_baseline_body':
        return point.extra.get('bar_bbox')
    native = point.extra.get('bar_body_bbox_pt')
    if point.extra.get('vector') and native and target.transform:
        return [*target.transform.page_to_analysis(*native[:2]),
                *target.transform.page_to_analysis(*native[2:])]
    return None if verified_only else point.extra.get('bar_bbox')


def is_bar_panel(target, panel):
    if target is None or panel is None:
        return False
    return (target.chart_type == 'bar' or panel.collection.get('raster_bar_chart') is True
            or any(point_kind(s, p) == 'bar' for s in panel.series for p in s.points))


def point_kind(series, point):
    layer = point.extra.get('layer')
    shape = point.extra.get('marker_shape') or series.marker_shape
    body = point.extra.get('bar_bbox') or point.extra.get('bar_body_bbox_pt')
    if point.extra.get('confirmed_bar_top') or (body and (layer == 'bar' or (not layer and shape == 'bar'))):
        return 'bar'
    if layer in ('line', 'scatter', 'marker') or (shape and shape.lower() not in ('unknown', 'bar')):
        return 'other'
    return 'unknown'


def near_bar_top(point, box, x, y):
    width = box[2] - box[0]
    return (width > 0 and box[0] <= x <= box[2]
            and abs(y - point.pixel_y) <= .5 * width)


def supplement_bar_bodies(target, panel, engine, image, warning):
    """Append independently verified bodies, leaving live measurements and axes intact."""
    axes = [g for g in panel.axis_groups if g.role == 'y']
    x_axis = panel.group('x')
    # Shared geometry alone cannot choose one of two Y calibrations.
    if (len(axes) != 1 or not x_axis or not validate_axis_group(x_axis)[0]
            or not validate_axis_group(axes[0])[0]):
        return 0, 0
    detected = deepcopy(panel)
    detected.series = []
    scope = copy(target)
    scope.chart_type = 'bar'
    scope.panels = [detected if p.panel_id == panel.panel_id else p for p in target.panels]
    if not copy(engine)._reextract_panel(scope, detected, image, allow_emptied=True):
        return 0, 0
    if detected.collection.get('raster_bar_chart'):
        panel.collection['raster_bar_chart'] = True
    existing = [(s, p) for s in panel.series for p in s.points]
    panel.warnings[:] = [w for w in panel.warnings if w.get('code') != 'SMART_BAR_POINT_CONFLICT']
    measured = []
    added = 0
    for proposal in detected.series:
        matches = [s for s in panel.series if s.axis_group_id == proposal.axis_group_id
                   and s.marker_shape == proposal.marker_shape and s.color_bgr == proposal.color_bgr
                   and s.name == proposal.name]
        if any(s.series_id in target.confirmed_excluded_series_ids for s in matches):
            continue
        owner = matches[0] if len(matches) == 1 and not protected_series(matches[0]) else None
        additions = []
        for point in proposal.points:
            box = _bar_box(point, target, verified_only=True)
            if not box or point.y_value is None or not isfinite(point.y_value):
                continue
            overlaps = []
            conflicts = []
            for old_series, old in existing:
                kind = point_kind(old_series, old)
                if kind == 'other' or not box[0] <= old.pixel_x <= box[2]:
                    continue
                near = near_bar_top(point, box, old.pixel_x, old.pixel_y)
                if near and kind == 'bar':
                    overlaps.append(old)
                elif near or protected_series(old_series):
                    conflicts.append(old)
            if conflicts or len(overlaps) > 1:
                panel.warnings.append(dict(code='SMART_BAR_POINT_CONFLICT', level='WARNING',
                    message=f'原图柱顶 ({point.pixel_x:.1f}, {point.pixel_y:.1f}) 与已有点归属冲突，请核对。',
                    point_ids=[p.point_id for p in [*conflicts, *overlaps]], bar_bbox=list(box)))
                continue
            if overlaps:
                measured.append((point, box, overlaps[0].point_id))
                continue
            additions.append(point)
            measured.append((point, box, point.point_id))
        if additions:
            if owner is None:
                proposal.points = additions
                panel.series.append(proposal)
            else:
                owner.points.extend(additions)
            added += len(additions)
    if warning:
        by_point = {}
        resolved = warning.get('resolved', {})
        used = {record.get('point_id') for record in resolved.values()}
        for number, x, y in pending_bar_positions(warning):
            # Shared edges of touching bars do not establish which body the
            # model meant. Only associate hints near the centre of one top.
            ids = [pid for point, box, pid in measured if near_bar_top(point, box, x, y)
                   and abs(point.pixel_x-x) <= .3 * (box[2]-box[0])]
            if len(ids) == 1 and ids[0] not in used:
                by_point.setdefault(ids[0], []).append(number)
        for point_id, numbers in by_point.items():
            if len(numbers) == 1:
                warning.setdefault('resolved', {})[str(numbers[0])] = dict(source='bar_geometry', point_id=point_id)
        update_bar_notice(warning)
    if added:
        panel.collection.pop('points_user_emptied', None)
        if not existing:
            initial_sort(panel, target=target)
    return added, len(measured)
