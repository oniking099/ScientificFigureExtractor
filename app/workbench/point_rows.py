"""Panel-local row slots. Sorting changes the table order, never the measurements."""
from collections import defaultdict
from copy import deepcopy
from math import isfinite
from operator import itemgetter
import re

from .category_axis import bound_tick, is_category_axis
from .collection import ordered_point_rows
from .models import DataPoint, ReviewState, Series


ROW_SETTINGS = ('row_order','row_sort','row_group_field','row_sort_keys','draft_rows','sort_notice','pending_first_sort')


def column_settings(panel):
    """Only changes to a column layout invalidate the workbook's reviewed headings."""
    return {k: v for k, v in panel.point_table.items() if k not in ROW_SETTINGS}


def table_rows(panel):
    """Project live measurements and separately persisted drafts into the visible row sequence."""
    live = ordered_point_rows([(s, p) for s in panel.series for p in s.points])
    rows = {p.point_id: (s, p) for s, p in live}
    owners = {s.series_id: s for s in panel.series}
    drafts = panel.point_table.get('draft_rows', {})
    for key, item in drafts.items():
        s = owners.get(item['series_id'])
        if s is None:
            s = Series(series_id=item['series_id'], name='', axis_group_id=item.get('axis_group_id', ''))
        rows[key] = (s, DataPoint.from_dict(deepcopy(item['point'])))
    order = panel.point_table.get('row_order', ())
    keys = [i for i in dict.fromkeys([*order, *rows]) if i in rows]
    for key, item in drafts.items():
        anchor = item.get('insert_before')
        if key not in order and anchor in rows:
            keys.remove(key)
            keys.insert(keys.index(anchor), key)
    return [rows[i] for i in keys]


def row_owners(panel):
    return {(s.series_id, p.point_id): (s, p) for s, p in table_rows(panel)}


def freeze_rows(panel, *, keep_pending=False):
    panel.point_table['row_order'] = [p.point_id for _, p in table_rows(panel)]
    if not keep_pending or not panel.point_table.get('pending_first_sort'):
        panel.point_table['row_sort'] = 'manual'
        panel.point_table.pop('pending_first_sort', None)
    panel.point_table.pop('sort_notice', None)
    panel.point_table.pop('row_sort_keys', None)


def _draft(point_id):
    return DataPoint(point_id=point_id, source='manual', review_state=ReviewState.MANUAL_CORRECTED,
                     extra={'table_draft': True, 'table_new_blank': True})


def insert_row(panel, row, series):
    rows = table_rows(panel)
    anchor = rows[row][1].point_id if 0 <= row < len(rows) else None
    p = _draft(DataPoint().point_id)
    panel.point_table.setdefault('draft_rows', {})[p.point_id] = {
        'series_id': series.series_id, 'axis_group_id': series.axis_group_id, 'point': p.to_dict(),
        'insert_before': anchor}
    return p.point_id


def sync_edited_row(panel, series, point, *, empty=False, draft=False, ready=False):
    """Commit an edited row in its existing slot, including a whole-row clear."""
    drafts = panel.point_table.get('draft_rows', {})
    pid = point.point_id
    if 'insert_before' in drafts.get(pid, {}) and pid not in panel.point_table.get('row_order', ()):
        freeze_rows(panel)
    series = next((s for s in panel.series if s.series_id == series.series_id),series)
    if empty or draft or (point.extra.get('table_draft') and not ready):
        remaining = [p for p in series.points if p.point_id != pid]
        if len(remaining) < len(series.points):
            series.points[:] = remaining
            series.review_state = ReviewState.MANUAL_CORRECTED
        saved = _draft(pid) if empty else point
        if not empty and not point.extra.get('table_draft'):
            saved.extra['draft_from_observation'] = True
        saved.extra['table_draft'] = True
        panel.point_table.setdefault('draft_rows', {})[pid] = {
            'series_id': series.series_id, 'axis_group_id': series.axis_group_id,
            'point': saved.to_dict()}
        if not any(s.points for s in panel.series):
            panel.collection['points_user_emptied'] = True
    elif ready and point.extra.pop('table_draft', False):
        point.extra.pop('draft_from_observation', None)
        point.extra.pop('table_new_blank', None)
        if all(s.series_id != series.series_id for s in panel.series):
            panel.series.append(series)
        series.points[:] = [p for p in series.points if p.point_id != pid]
        series.points.append(point)
        series.review_state = ReviewState.MANUAL_CORRECTED
        drafts.pop(pid, None)
        panel.collection.pop('points_user_emptied', None)


def remove_slots(panel, point_ids):
    drafts = panel.point_table.get('draft_rows', {})
    removed = any(key in drafts for key in point_ids)
    for key in point_ids:
        drafts.pop(key, None)
    if 'row_order' in panel.point_table:
        panel.point_table['row_order'] = [key for key in panel.point_table['row_order'] if key not in point_ids]
    return removed


def delete_point_fields(panel, fields, *, target=None, keep_ids=()):
    """Drop the editable values for these columns while keeping other measurements and image anchors."""
    from .point_cells import forget_input
    from .recalc import set_off_plot
    from .vertical_error import clear_active
    fields = set(fields)
    settings = panel.point_table
    if fields & {'series', 'x_value', 'y_value'}:
        settings['row_order'] = [p.point_id for _, p in table_rows(panel)]
    if fields & {field for field, _ in settings.get('row_sort_keys', ())}:
        settings.pop('row_sort_keys', None)
    settings['deleted'] = list(dict.fromkeys([*settings.get('deleted', ()), *sorted(fields)]))
    for field in fields:
        settings.get('headers', {}).pop(field, None)
    for key in ('order', 'manual_headers', 'edited_factors', 'cleared_fields'):
        if key in settings:
            settings[key] = [f for f in settings[key] if f not in fields]
    if 'custom_columns' in settings:
        settings['custom_columns'] = [c for c in settings['custom_columns'] if c['id'] not in fields]
    if 'y_value' in fields:
        for key in ('header_unit_axis', 'axis_y_headers', 'header_source_units', 'custom_error_for_metric'):
            settings.pop(key, None)

    def remove(point):
        for field in fields:
            forget_input(point, field)
            point.extra.get('table_values', {}).pop(field, None)
            if field == 'series' or field.startswith('factor:'):
                # The same group name can still be evidence for a different
                # column. Suppress its fallback only in the deleted field.
                point.extra.setdefault('table_values', {})[field] = ''
            if field in ('x_value', 'y_value'):
                setattr(point, field, None)
                point.extra['manual_' + field] = None
                set_off_plot(point, field[0].upper(), False)
            elif field == 'error':
                clear_active(point)
                point.extra['manual_error_value'] = None
                point.extra.pop('manual_error_endpoint', None)
                point.extra.pop('error_projection_direction', None)
        if 'x_value' in fields:
            for key in ('category_binding', 'category_measured_at', 'category_needs_pixel', 'x_before_rounding'):
                point.extra.pop(key, None)
        if 'manual_fields' in point.extra:
            point.extra['manual_fields'] = [f for f in point.extra['manual_fields'] if f not in fields]

    for series in panel.series:
        for point in series.points:
            remove(point)
    for draft in settings.get('draft_rows', {}).values():
        point = DataPoint.from_dict(draft['point'])
        remove(point)
        draft['point'] = point.to_dict()
    compact_point_drafts(panel, target=target, keep_ids=keep_ids)


def _named_group(label):
    return label not in (None, '') and bool(str(label).strip()) and not re.fullmatch(
        r'(?:Unknown Series|(?:Bar|Series|Scatter|系列)\s*\d+)', str(label).strip(), re.IGNORECASE)


def _style(series, point):
    shape = point.extra.get('marker_shape') or series.marker_shape
    color = point.extra.get('marker_color') or series.color_bgr
    pattern = point.extra.get('bar_pattern')
    if shape or color or pattern:
        return (shape or '', tuple(color or ()), pattern or '')
    return None


def _groups(panel, rows, field, target):
    factor = None
    if target and field.startswith('factor:') and target.figure_schema:
        from .figure_schema import point_table_factors
        factor = next((f for f in point_table_factors(target.figure_schema, panel)
                       if 'factor:'+f.get('name', '') == field), None)
    labels = []
    for s, p in rows:
        label = s.name if field == 'series' else None
        if factor:
            from .figure_schema import bound_factor_value
            bound, value = bound_factor_value(factor, panel.panel_id, s.series_id)
            if bound:
                label = value
            elif factor.get('value_source') == 'panel_title' and panel.title in factor.get('levels', ()):
                label = panel.title
        labels.append(p.extra.get('table_values', {}).get(field, label))
    styles = [_style(s,p) for s,p in rows]
    named = defaultdict(set)
    style_owners = defaultdict(set)
    panel_styles = defaultdict(set)
    for (s,_), style, label in zip(rows,styles,labels):
        if style:
            style_owners[s.axis_group_id,style].add(s.series_id)
            panel_styles[s.axis_group_id].add(style)
        if style and _named_group(label):
            named[s.axis_group_id,style].add(label)
    groups = []
    for (s,_), style, label in zip(rows,styles,labels):
        if _named_group(label):
            groups.append(('name',label))
        elif (field == 'series' and style and len(style_owners[s.axis_group_id,style]) == 1
              and len(named[s.axis_group_id,style]) <= 1
              and (named[s.axis_group_id,style] or len(panel_styles[s.axis_group_id]) > 1)):
            identified = named[s.axis_group_id,style]
            groups.append(('name',next(iter(identified))) if identified else ('style',style))
        else:
            groups.append(None)
    return groups


def _observation_positions(axis, points, *, bar_centers=False):
    if is_category_axis(axis):
        positions = [bound_tick(axis, p) for p in points]
        if any(t is None or t.pixel is None or not isfinite(t.pixel) for t in positions):
            raise ValueError('部分点缺少明确的 X 类别位置，请先核对横轴。')
        if bar_centers:
            if any(p.pixel_x is None or not isfinite(p.pixel_x) for p in points):
                raise ValueError('部分柱缺少有效的取点横像素，请先核对取点位置。')
            return [(tick.pixel, point.pixel_x) for tick, point in zip(positions, points)]
        return [t.pixel for t in positions]
    values = [p.extra.get('manual_x_value', p.x_value) for p in points]
    if not all(isinstance(value, (int, float)) and isfinite(value) for value in values):
        raise ValueError('部分点没有有效的 X 数值，请先核对横轴。')
    return values


def sort_rows(panel, mode, *, group_field=None, target=None, first=False):
    if mode not in ('series', 'x'):
        raise ValueError('请选择按系列或按 X 排序。')
    rows = table_rows(panel)
    live = [(s,p) for s,p in rows if not p.extra.get('table_draft')]
    if not live:
        raise ValueError('当前没有可排序的观测。')
    field = group_field or panel.point_table.get('row_group_field','series')
    labels = _groups(panel, live, field, target)
    missing = labels.count(None)
    if mode == 'series' and missing:
        if missing == len(live):
            reason = f'当前 {missing} 行均无可区分的 treatment'
        else:
            reason = f'当前 {len(live)} 行中有 {missing} 行的 treatment 未确定'
        raise ValueError(reason + '。请核对系列列或图例，也可选择先 X 排序。')
    axis = panel.group('x')
    points = [p for _, p in live]
    chart_type = getattr(target, 'chart_type', 'unknown')
    bar_centers = is_category_axis(axis) and (
        chart_type == 'bar' or (chart_type == 'unknown' and any(
            p.extra.get('layer') == 'bar' or 'bar_group_x_pixel' in p.extra for p in points)))
    positions = _observation_positions(axis, points, bar_centers=bar_centers)
    groups = {}
    if field == 'series' and panel.point_table.get('row_sort') != 'manual':
        for s in panel.series:
            if _named_group(s.name):
                groups.setdefault((s.axis_group_id,('name',s.name)),len(groups))
    domains = defaultdict(list)
    for (s,p), position, name in zip(live, positions, labels):
        # Unknown treatments share a trailing rank for equal X; stable sorting
        # preserves their existing relative order without giving them a label.
        group = (float('inf') if name is None else
                 groups.setdefault((s.axis_group_id, name), len(groups)))
        domain = None if mode == 'x' else s.axis_group_id
        domains[domain].append((group,position,p.point_id))
    ordered = []
    sort_key = itemgetter(1, 0) if mode == 'x' else itemgetter(0, 1)
    if mode == 'x' and bar_centers:
        # Within a printed category use each measured center. Coincident bars
        # carry no further horizontal ordering evidence; keep their row order.
        sort_key = itemgetter(1)
    for records in domains.values():
        block = sorted(records, key=sort_key)
        ordered.extend(r[2] for r in block)
    points = iter(ordered)
    panel.point_table['row_order'] = [p.point_id if p.extra.get('table_draft') else next(points) for _,p in rows]
    panel.point_table['row_sort'] = mode
    panel.point_table['row_group_field'] = field
    if first and missing:
        panel.point_table['sort_notice'] = f'{missing} 行 treatment 待核对，已按 X 排列并保留全部点。'
    else:
        panel.point_table.pop('sort_notice', None)
    panel.point_table.pop('pending_first_sort', None)
    panel.point_table.pop('row_sort_keys', None)
    return ordered != [p.point_id for _, p in live]


def cell_sort_key(value):
    """Numbers sort before text; the caller keeps empty cells out of the comparison."""
    try:
        number = float(str(value).strip().replace('−', '-'))
        if isfinite(number):
            return 0, number
    except ValueError:
        pass
    return 1, str(value).casefold()


def _column_values(panel, rows, field, target):
    """What each row shows in this column; X follows the axis instead of the label text."""
    if field == 'x_value':
        axis = panel.group('x')
        points = [p for _, p in rows]
        chart_type = getattr(target, 'chart_type', 'unknown')
        bar_centers = is_category_axis(axis) and (
            chart_type == 'bar' or (chart_type == 'unknown' and any(
                p.extra.get('layer') == 'bar' or 'bar_group_x_pixel' in p.extra for p in points)))
        try:
            return _observation_positions(axis, points, bar_centers=bar_centers)
        except ValueError:
            pass
    from .figure_schema import point_table_factors
    from .visible_cells import point_row_values
    factors = () if field == 'series' else point_table_factors(getattr(target, 'figure_schema', None), panel)
    return [point_row_values(panel, series, point, factors).get(field) for series, point in rows]


def sort_rows_by(panel, keys, *, target=None):
    """Reorder whole rows by several columns in priority order; blank draft rows keep their slots."""
    keys = [(str(field), bool(descending)) for field, descending in keys]
    if not keys:
        raise ValueError('请至少选择一列再排序。')
    rows = table_rows(panel)
    live = [(s, p) for s, p in rows if not p.extra.get('table_draft')]
    if not live:
        raise ValueError('当前没有可排序的观测。')
    columns = {field: _column_values(panel, live, field, target) for field, _ in keys}

    def empty(field, index):
        value = columns[field][index]
        return value is None or not str(value).strip()

    # Stable sorts from the last level to the first give every level its own direction.
    ordered = list(range(len(live)))
    for field, descending in reversed(keys):
        present = [i for i in ordered if not empty(field, i)]
        ordered = (sorted(present, key=lambda i: cell_sort_key(columns[field][i]), reverse=descending)
                   + [i for i in ordered if empty(field, i)])
    sequence = iter(live[i][1].point_id for i in ordered)
    panel.point_table['row_order'] = [p.point_id if p.extra.get('table_draft') else next(sequence) for _, p in rows]
    panel.point_table['row_sort'] = 'multi'
    panel.point_table['row_sort_keys'] = [[field, descending] for field, descending in keys]
    panel.point_table.pop('sort_notice', None)
    panel.point_table.pop('pending_first_sort', None)
    return ordered != list(range(len(live)))


def initial_sort(panel, *, target=None):
    if (panel.point_table.get('row_sort') == 'manual'
            or ('row_order' in panel.point_table and not panel.point_table.get('pending_first_sort'))
            or not any(s.points for s in panel.series)):
        return
    try:
        sort_rows(panel, 'x', target=target, first=True)
    except ValueError as exc:
        panel.point_table['sort_notice'] = str(exc)
        panel.point_table['pending_first_sort'] = True


def has_cell_value(value):
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def is_blank_tick(tick):
    return (tick.pixel is None and tick.value is None and tick.image_position is None
            and not has_cell_value(tick.text) and not any(map(has_cell_value, tick.inputs.values())))


def compact_tick_rows(group, *, keep_rows=(), keep_columns=()):
    """Remove blank draft slots without treating zero or an unparsed label as blank."""
    empty = {t.tick_id for t in group.draft_ticks
             if t.tick_id not in keep_rows and is_blank_tick(t)}
    if empty:
        group.draft_ticks[:] = [t for t in group.draft_ticks if t.tick_id not in empty]
        group.table_row_order[:] = [key for key in group.table_row_order if key not in empty]
        for key in empty:
            group.reference_page_ticks.pop(key, None)
    used = {key for tick in [*group.ticks, *group.draft_ticks]
            for key, value in tick.inputs.items() if has_cell_value(value)}
    blank_columns = {col['id'] for col in group.table_columns} - used - set(keep_columns)
    if blank_columns:
        group.table_columns = [spec for spec in group.table_columns if spec['id'] not in blank_columns]
        for tick in [*group.ticks, *group.draft_ticks]:
            for field in blank_columns:
                tick.inputs.pop(field, None)
    return len(empty) + len(blank_columns)


def compact_point_drafts(panel, *, target=None, keep_ids=()):
    from .point_cells import is_empty_observation
    from .figure_schema import point_table_factors
    from .point_table import has_retained_point_cells
    factors = point_table_factors(getattr(target, 'figure_schema', None), panel)
    empty = set()
    owners = {s.series_id: s for s in panel.series}
    for key, entry in panel.point_table.get('draft_rows', {}).items():
        if key in keep_ids:
            continue
        point = DataPoint.from_dict(entry['point'])
        owner = owners.get(entry['series_id'])
        if owner is None:
            owner = Series(series_id=entry['series_id'], name='', axis_group_id=entry.get('axis_group_id', ''))
        if not has_retained_point_cells(panel, owner, point, factors):
            empty.add(key)
    for series in panel.series:
        removed = {p.point_id for p in series.points if is_empty_observation(p)
                   and not has_retained_point_cells(panel, series, p, factors)}
        if removed:
            empty.update(removed)
            series.points[:] = [point for point in series.points if point.point_id not in removed]
    if empty:
        remove_slots(panel, empty)
    return len(empty)


def compact_custom_columns(panel, *, target=None, keep_fields=(), keep_ids=()):
    settings = panel.point_table
    if not settings.get('custom_columns'):
        return 0
    points = [p.extra for s in panel.series for p in s.points]
    points.extend(d['point'].get('extra', {}) for d in settings.get('draft_rows', {}).values())
    used = {k for extra in points for k, v in extra.get('table_values', {}).items() if has_cell_value(v)}
    empty = {s['id'] for s in settings['custom_columns']} - used - set(keep_fields)
    if empty:
        delete_point_fields(panel, empty, target=target, keep_ids=keep_ids)
    return len(empty)


def restore_empty_slots(project):
    """Compact legacy slots at the normal load and save boundaries."""
    count = 0
    for target in project.targets:
        for panel in target.panels:
            count += compact_point_drafts(panel, target=target)
            count += compact_custom_columns(panel, target=target)
            count += sum(compact_tick_rows(group) for group in panel.axis_groups)
    return count
