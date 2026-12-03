"""Independent, cumulative acquisitions; no figure-specific recognition rules."""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
import math

from .models import AxisGroup, AxisTick, Panel, Series, ReviewState


def has_points(panel):
    return any(s.points for s in panel.series)


def has_collected_points(panel):
    return any(s.points and (s.review_state == ReviewState.CONFIRMED or any(
        p.extra.get('manual_added') or p.review_state in
        (ReviewState.CONFIRMED, ReviewState.MANUAL_CORRECTED) for p in s.points)) for s in panel.series)


def next_click_order(panel, ticks=False):
    values = ([t.click_order or 0 for g in panel.axis_groups for t in g.ticks] if ticks else
              [p.extra.get('click_order', 0) for s in panel.series for p in s.points])
    return max(values, default=0) + 1


def ordered_ticks(ticks):
    # Legacy manual records retain stored order when no click journal exists.
    return [t for _, t in sorted(enumerate(ticks), key=lambda pair:
        (1, pair[1].click_order if pair[1].click_order is not None else pair[0])
        if pair[1].source == 'manual' else
        (0, pair[1].pixel is None, pair[1].pixel or 0))]


def ordered_point_rows(rows):
    return [row for _, row in sorted(enumerate(rows), key=lambda pair:
        (1, pair[1][1].extra.get('click_order', pair[0]))
        if pair[1][1].extra.get('manual_added') or 'click_order' in pair[1][1].extra else
        (0, pair[1][1].pixel_x, pair[1][1].pixel_y))]


def reset_manual_controls(project, *, keep_scope=None):
    """Opening a project never enables a destructive manual takeover implicitly."""
    for target in project.targets:
        for panel in target.panels:
            if (target.target_id, panel.panel_id) == keep_scope:
                continue
            panel.calibration_mode = panel.point_mode = 'auto'


def _copy_metadata(target, old, new, ids):
    schema = target.figure_schema
    if not schema:
        return
    def remap(value):
        if isinstance(value, dict):
            return {ids.get(k, k): remap(v) for k, v in value.items()}
        if isinstance(value, list):
            return [remap(v) for v in value]
        return ids.get(value, value) if isinstance(value, str) else value
    if old.panel_id in schema.scoped_metadata:
        schema.scoped_metadata[new.panel_id] = remap(deepcopy(schema.scoped_metadata[old.panel_id]))
    for factor in schema.experiment_factors:
        for key in ('panel_id_map', 'series_id_map'):
            mapping = factor.get(key, {})
            if old.panel_id in mapping:
                mapping[new.panel_id] = remap(deepcopy(mapping[old.panel_id]))
    schema.metrics.extend(remap(deepcopy(m)) for m in list(schema.metrics)
                          if m.get('panel_id') == old.panel_id)


def independent_copy(target, panel):
    new = deepcopy(panel)
    ids = {panel.panel_id: Panel().panel_id}
    new.panel_id = ids[panel.panel_id]
    for group in new.axis_groups:
        previous = group.group_id
        group.group_id = AxisGroup().group_id
        ids[previous] = group.group_id
        tick_ids = {}
        for tick in [*group.ticks, *group.draft_ticks]:
            old_id = tick.tick_id
            tick.tick_id = AxisTick().tick_id
            tick_ids[old_id] = tick.tick_id
        group.table_row_order = [tick_ids[k] for k in group.table_row_order if k in tick_ids]
        group.reference_page_ticks = {tick_ids[k]: pos for k, pos in group.reference_page_ticks.items() if k in tick_ids}
    for series in new.series:
        previous = series.series_id
        series.series_id = Series().series_id
        ids[previous] = series.series_id
        series.axis_group_id = ids.get(series.axis_group_id, series.axis_group_id)
    if "header_unit_axis" in new.point_table:
        key = new.point_table.pop("header_unit_axis")
        if key in ids:
            new.point_table["header_unit_axis"] = ids[key]
    for field in ('axis_y_headers', 'header_source_units'):
        if field in new.point_table:
            new.point_table[field] = {ids[key]: value for key, value in new.point_table[field].items()
                                      if key in ids}
    _copy_metadata(target, panel, new, ids)
    new.label = f'{panel.label} · 第{len(target.panels) + 1}组'
    if panel.panel_id in target.selected_panel_ids:
        target.selected_panel_ids.append(new.panel_id)
    return new


def begin_collection(target, panel, clear_roles=(), *, explicit=False):
    """New calibration after collected data forks automatically, retaining old data."""
    from .manual_stages import clear_axis
    if not explicit and not has_points(panel):
        return panel
    new = independent_copy(target, panel)
    new.warnings = []
    new.significance_marks = []
    from .point_rows import ROW_SETTINGS
    for key in ROW_SETTINGS:
        new.point_table.pop(key, None)
    for series in new.series:
        series.points = []
        series.review_state = ReviewState.PENDING
    new.calibration_mode = new.point_mode = 'auto'
    new.collection = {'previous_panel_id': panel.panel_id,
                      'needs_region': True,
                      'copied_axes': [g.group_id for g in new.axis_groups if g.role not in clear_roles]}
    for group in new.axis_groups:
        if group.role in clear_roles:
            clear_axis(group, new_collection=True)
            group.label = group.unit = ''
    headers = new.point_table.get('headers', {})
    if 'x' in clear_roles:
        headers.pop('x_value', None)
    if 'y' in clear_roles:
        headers.pop('y_value', None)
        headers.pop('error', None)
        new.point_table.pop('header_unit_axis', None)
        new.point_table.pop('axis_y_headers', None)
        new.point_table.pop('header_source_units', None)
        if target.figure_schema:
            target.figure_schema.metrics[:] = [m for m in target.figure_schema.metrics
                                               if m.get('panel_id') != new.panel_id]
    new.points_need_reextract = True
    target.panels.append(new)
    return new


def remember_copied_y_model_choice(panel, group):
    """An explicit type chosen here remains valid when replacing the copied ticks."""
    if (group.role != 'y' or group.manual_model_type != 'category'
            or group.group_id not in panel.collection.get('copied_axes', ())):
        return False
    chosen = panel.collection.setdefault('copied_axes_with_local_model', [])
    if group.group_id in chosen:
        return False
    chosen.append(group.group_id)
    return True


def prepare_tick_axis(panel, group, *, preview=False):
    """A copied shared axis is reusable until the user starts its own new ticks."""
    copied = panel.collection.get('copied_axes', [])
    if group.group_id in copied:
        from .manual_stages import clear_axis
        chosen = panel.collection.get('copied_axes_with_local_model', [])
        if preview:
            group = deepcopy(group)
        clear_axis(group, new_collection=group.group_id not in chosen)
        if not preview:
            copied.remove(group.group_id)
            if group.group_id in chosen:
                chosen.remove(group.group_id)
                if not chosen:
                    panel.collection.pop('copied_axes_with_local_model')
    return group


def round_x_values(panel):
    group = panel.group('x')
    if group is None or group.model_type not in ('linear', 'log10', 'ln'):
        raise ValueError('规整适用于数值 X 轴；日期和类别轴不取整。')
    count = 0
    for series in panel.series:
        for point in series.points:
            value = point.x_value
            if value is None or not math.isfinite(value):
                continue
            point.extra.setdefault('x_before_rounding', value)
            point.x_value = float(Decimal(str(value)).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
            point.extra['manual_x_value'] = point.x_value
            point.extra['manual_fields'] = sorted(set(point.extra.get('manual_fields', [])) | {'x_value'})
            point.review_state = ReviewState.MANUAL_CORRECTED
            count += 1
    return count
