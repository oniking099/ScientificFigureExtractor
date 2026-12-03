"""Explicit, panel-local ownership of calibration and extraction stages."""
from .models import AxisGroup, Panel, ReviewState, Series


def is_manual(target, panel, stage):
    mode = panel.calibration_mode if stage == 'calibration' else panel.point_mode
    return mode == 'manual'


def ensure_axes(panel):
    """Restore editable empty axis slots, never infer missing calibration values."""
    removed = panel.collection.get('removed_axis_slots', {})
    if panel.group('x') is None and 'x' not in removed:
        panel.axis_groups.insert(0, AxisGroup(role='x', side='bottom',
            manual_model_type='linear', calibration_cleared=True))
    if panel.group('y') is None and not any(slot.startswith('y:') for slot in removed):
        group = AxisGroup(role='y', side='left', manual_model_type='linear', calibration_cleared=True)
        missing_ids = {s.axis_group_id for s in panel.series if s.axis_group_id}
        if len(missing_ids) == 1:
            group.group_id = missing_ids.pop()
        panel.axis_groups.append(group)
        for series in panel.series:
            if not series.axis_group_id:
                series.axis_group_id = group.group_id


def axis_slot(role, side):
    return 'x' if role == 'x' else f'{role}:{side}'


def remove_panel_axis(panel, group):
    from .category_axis import remember_deleted_category_ticks
    from .recalc import series_y_group

    role = group.role.upper()
    affected = [s for s in panel.series if
                (panel.group('x') is group or series_y_group(panel, s) is group)]
    remember_deleted_category_ticks(panel, group, {t.tick_id for t in group.ticks})

    def mark_pending(extra):
        for key in ('preserved_calibration_roles', 'calibration_pending'):
            extra[key] = sorted(set(extra.get(key, ())) | {role})

    for series in affected:
        if group.role == 'y' and not series.axis_group_id:
            series.axis_group_id = group.group_id
        for point in series.points:
            mark_pending(point.extra)
            point.review_state = ReviewState.FORCED_REVIEW
    affected_ids = {s.series_id for s in affected}
    for row in panel.point_table.get('draft_rows', {}).values():
        if group.role == 'x' or row.get('axis_group_id') == group.group_id or row.get('series_id') in affected_ids:
            if group.role == 'y':
                row['axis_group_id'] = group.group_id
            point = row['point']
            if not point.get('extra', {}).get('table_new_blank'):
                mark_pending(point.setdefault('extra', {}))
                point['review_state'] = ReviewState.FORCED_REVIEW

    panel.axis_groups.remove(group)
    panel.collection.setdefault('removed_axis_slots', {})[axis_slot(group.role, group.side)] = group.group_id
    panel.collection.get('calibration_state_v1', {}).get('axes', {}).pop(group.group_id, None)
    panel.collection.get('calibration_source_overrides', {}).pop(group.group_id, None)
    for key in ('copied_axes', 'copied_axes_with_local_model'):
        if group.group_id in panel.collection.get(key, ()):
            panel.collection[key].remove(group.group_id)
    panel.points_need_reextract = True


def ensure_editable_target(target, image):
    """A failed automatic chart still has an editable stage, without fake results."""
    if target.kind != 'chart' or target.panels or image is None:
        return False
    height, width = image.shape[:2]
    panel = Panel(label='a', bbox_analysis=(0, 0, width, height),
                  plot_bbox_analysis=(0, 0, width, height))
    ensure_axes(panel)
    panel.series = [Series(name='系列 1', axis_group_id=panel.group('y').group_id)]
    panel.warnings.append({'code': 'EMPTY_AXIS_TEMPLATE', 'level': 'WARNING',
                          'message': '自动分析未得到子图；当前为空表，请人工确定子图范围并定标。'})
    target.panels.append(panel)
    return True


def clear_axis(group, *, new_collection=False):
    group.ticks.clear()
    group.draft_ticks.clear()
    group.table_row_order.clear()
    group.model_params.clear()
    group.pixel_to_value_cache.clear()
    group.fit_error = {}
    group.confidence = 0.0
    group.calibration_cleared = True
    group.review_state = ReviewState.PENDING
    model_type = group.manual_model_type or group.model_type
    if new_collection and group.role == 'y' and model_type == 'category':
        # The parent's ordinals belong to its own categories. A fresh Y must
        # fit its newly entered values unless the user chooses a type here.
        group.model_type = 'linear'
        group.manual_model_type = ''
    else:
        group.manual_model_type = model_type


def set_manual_calibration(target, panel, enabled):
    was_manual = is_manual(target, panel, 'calibration')
    panel.calibration_mode = 'manual' if enabled else 'auto'
    if enabled and not was_manual:
        ensure_axes(panel)
        for group in panel.axis_groups:
            clear_axis(group)
        panel.points_need_reextract = True
        from .recalc import RecalcEngine
        RecalcEngine().recompute_panel(panel)


def set_manual_points(target, panel, enabled):
    was_manual = is_manual(target, panel, 'points')
    panel.point_mode = 'manual' if enabled else 'auto'
    if enabled and not was_manual:
        from .point_rows import ROW_SETTINGS
        if any(s.points for s in panel.series) or panel.point_table.get('draft_rows'):
            panel.collection['points_user_emptied'] = True
        for series in panel.series:
            series.points.clear()
            series.review_state = ReviewState.PENDING
        for key in ROW_SETTINGS:
            panel.point_table.pop(key, None)
        panel.collection.pop('last_point_extraction', None)
        panel.collection.pop('range_reextract_pending', None)
        panel.warnings[:] = [w for w in panel.warnings
                             if not (w.get('point_id') or w.get('point_ids')
                                     or w.get('code') in ('POINT_SLOT_MULTIPLE', 'POINT_MISSING_SUSPECT',
                                                          'POINT_MISSING_ALTERNATING', 'POINT_MISSING_EDGE',
                                                          'REEXTRACT_MANUAL_SERIES_PRESERVED'))]
        panel.points_need_reextract = False
    elif not enabled and was_manual:
        # Leaving manual ownership does not restore or overwrite deleted records.
        panel.points_need_reextract = True
