"""Physical row and column edits for the materialized table on the extraction page."""
from copy import deepcopy
from itertools import groupby
import math

from .numeric_export import pending_cell, table_display_value


def _protected(cell):
    return (cell.get('manual_edit') or 'input_text' in cell
            or cell.get('input_invalid') or cell.get('needs_review'))


def _projection(cells, order, axis):
    """Map one axis and carry only the surviving members of each merged cell."""
    positions = {old: new for new, old in enumerate(order) if old is not None}
    if len(positions) != sum(old is not None for old in order):
        raise ValueError('同一行或列不能出现两次')
    by_old = {(c['row'], c['col']): c for c in cells}
    result = {}
    for key, cell in by_old.items():
        if cell[axis] in positions:
            copy = deepcopy(cell)
            copy[axis] = positions[cell[axis]]
            result[key] = copy

    span, membership = ('rowspan', 'span_rows') if axis == 'row' else ('colspan', 'span_columns')
    for key, cell in by_old.items():
        start = cell[axis]
        members = cell.get(membership) or range(start, start + cell.get(span, 1))
        if len(members) < 2:
            continue
        remaining = [i for i in members if i in positions]
        if not remaining:
            continue
        # Keep the label with its anchor when the user separates a span. If the
        # anchor was deleted, transfer to a surviving, genuinely empty member.
        anchor = result.get(key)
        if anchor is None:
            for i in sorted(remaining, key=positions.get):
                place = (i, cell['col']) if axis == 'row' else (cell['row'], i)
                dest = result.get(place)
                if dest and (_protected(dest) or dest.get('text') not in ('', None)):
                    continue
                anchor = deepcopy(cell)
                anchor[axis] = positions[i]
                # The destination still describes the same printed observation
                # or field, even if its merged label came from another cell.
                if dest:
                    for field in ('source_' + axis, 'pair_id', 'table_role', 'cell_role'):
                        if field in dest:
                            anchor[field] = dest[field]
                result[place] = anchor
                break
        if anchor is None:
            continue
        anchor.pop(span, None)
        anchor.pop(membership, None)
        mapped = sorted(positions[old] for old in remaining)
        if len(mapped) > 1:
            anchor[membership] = mapped
            if mapped == list(range(anchor[axis], anchor[axis] + len(mapped))):
                anchor[span] = len(mapped)
    return {(c['row'], c['col']): c for c in result.values()}


def _identifier_groups(cells):
    """Resolve inherited labels using printed coordinates, before changing order."""
    source_cols = {int(k) for cell in cells for k in cell.get('identifier_source_rows', {})}
    source_cols.update(c['source_col'] for c in cells if c.get('table_role') == 'identifier'
                       and c.get('source_col') is not None)
    source_order = {col: i for i, col in enumerate(sorted(source_cols))}
    fallback, corrections, uncertain = {}, {}, set()
    for cell in cells:
        parents = cell.get('identifier_source_rows', {})
        for col in cell.get('pending_identifier_cols', ()):
            uncertain.add((cell.get('source_page'), col, parents.get(str(col))))
        for col, binding in cell.get('manual_identifiers', {}).items():
            if binding.get('source_row') == parents.get(col):
                corrections[cell.get('source_page'), int(col), binding['source_row']] = binding.get('value')

    groups, labels = {}, {}
    for cell in cells:
        if cell.get('cell_role') != 'identifier':
            continue
        source_col = cell.get('source_col')
        parent = cell.get('identifier_source_rows', {}).get(str(source_col))
        if parent is None:
            continue
        group = (cell.get('source_page'), source_col, parent)
        groups[cell['row'], cell['col']] = group
        bindings = cell.get('source_identifiers', ())
        if (group not in uncertain and len(bindings) == len(source_order)
                and source_col in source_order):
            fallback[group] = bindings[source_order[source_col]]
        label = cell.get('layout_group_value', cell.get('text'))
        if parent == cell.get('source_row'):
            labels[group] = cell.get('text') if _protected(cell) else label
        elif label not in ('', None) and not _protected(cell):
            labels.setdefault(group, label)
    # A legacy project may already have lost the printed anchor. The saved
    # observation binding identifies it without relying on a neighbouring row.
    return groups, fallback | corrections | labels


def arrange_rows(cells, order, column_count, header_rows=1):
    """Return a new grid. Entries in order are old physical rows or None for insertion."""
    result = _projection(cells, order, 'row')
    headers = {c['col']: c for c in cells if c['row'] == 0}
    groups, labels = _identifier_groups(cells)
    previous = {}
    for row, old in enumerate(order):
        for col in range(column_count):
            cell = result.get((row, col))
            if cell is None:
                cell = dict(row=row, col=col, text=None)
                if old is None:
                    cell.update(manual_edit=True, row_role='header' if row < header_rows else 'observation')
                    header = headers.get(col, {})
                    for source, name in (('table_role', 'cell_role'), ('pair_id', 'pair_id')):
                        if source in header:
                            cell[name] = header[source]
                result[row, col] = cell
            group = groups.get((old, col))
            if group in labels and not _protected(cell):
                label = labels[group]
                value = label if previous.get(col) != group else None
                if cell.get('text') != value or 'layout_group_value' in cell:
                    cell.update(text=value, layout_group_value=label)
            # A distinct manual value interrupts the visible run. The next
            # observation must show its own original group.
            previous[col] = group if not _protected(cell) or cell.get('text') == labels.get(group) else None
    return [result[k] for k in sorted(result)]


def arrange_columns(cells, order, row_count, new_titles=None):
    """Return a new grid with optional inserted titles keyed by their new column index."""
    result = _projection(cells, order, 'col')
    new_titles = new_titles or {}
    row_roles = {}
    for cell in cells:
        if cell.get('row_role'):
            row_roles.setdefault(cell['row'], set()).add(cell['row_role'])
    for row in range(row_count):
        for col, old in enumerate(order):
            if (row, col) in result:
                continue
            cell = dict(row=row, col=col, text=None)
            if old is None:
                cell['manual_edit'] = True
                if row == 0:
                    cell.update(text=new_titles.get(col, ''), table_role='custom', row_role='header')
                else:
                    roles = row_roles.get(row, set())
                    cell['row_role'] = next(iter(roles)) if len(roles) == 1 else 'observation'
                    cell['cell_role'] = 'custom'
            result[row, col] = cell
    return [result[k] for k in sorted(result)]


def _has_content(cell):
    """Count current input and visible unresolved readings, never old cleared evidence."""
    value = table_display_value(cell)
    if value is not None and str(value).strip():
        return True
    if str(cell.get('input_text') or '').strip():
        return True
    if not cell.get('manual_edit') and pending_cell(cell):
        return bool(str(cell.get('raw_text') or '').strip())
    return False


def compact_table(cells, header_rows=1, *, keep_rows=(), keep_cols=(), header_only_counts=False):
    """Drop empty dimensions and return (cells, old row indices, old column indices).

    A printed heading alone does not keep a column by default. Explicitly kept
    axes give newly inserted blanks a chance to receive keyboard or paste input.
    """
    height = max((c['row'] + c.get('rowspan', 1) for c in cells), default=0)
    width = max((c['col'] + c.get('colspan', 1) for c in cells), default=0)
    headings = range(min(header_rows, height))
    draft_rows = {r for r in keep_rows if 0 <= r < height}
    draft_cols = {c for c in keep_cols if 0 <= c < width}
    body_rows = {c['row'] for c in cells if c['row'] >= header_rows and _has_content(c)}
    rows = sorted(set(headings) | body_rows | draft_rows)
    if not rows:
        return [], [], []
    projected = (cells if len(rows) == height else
                 arrange_rows(cells, rows, width, header_rows))
    cols = sorted(draft_cols | {c['col'] for c in projected
                                 if (header_only_counts or rows[c['row']] >= header_rows)
                                 and _has_content(c)})
    if not cols:
        return [], [], []
    if len(cols) != width:
        projected = arrange_columns(projected, cols, len(rows))
    # A data grid needs its heading even when all its column names are empty.
    # Retain only meaningful levels of a multi-row heading (or one empty level).
    live_heads = {c['row'] for c in projected if c['row'] < len(headings) and _has_content(c)}
    live_heads.update(r for r in draft_rows if r in headings)
    if headings and not live_heads:
        live_heads.add(0)
    if len(live_heads) != len(headings):
        retained = sorted(live_heads) + list(range(len(headings), len(rows)))
        projected = arrange_rows(projected, retained, len(cols), len(live_heads))
        rows = [rows[r] for r in retained]
    return projected, rows, cols


def moved_row_order(row_count, selected_rows, destination):
    """Move rows as a stable block to an insertion gap in the original grid."""
    selected = {r for r in selected_rows if 0 <= r < row_count}
    remainder = [r for r in range(row_count) if r not in selected]
    gap = sum(r < destination for r in remainder)
    return remainder[:gap] + sorted(selected) + remainder[gap:]


def _sort_key(value):
    try:
        number = float(str(value).strip().replace('−', '-'))
        if math.isfinite(number):
            return 0, number
    except ValueError:
        pass
    return 1, str(value).casefold()


def sorted_row_order(cells, column, descending=False, header_rows=1):
    """Sort observations stably within each section. Empty values stay last."""
    row_count = max((c['row'] + c.get('rowspan', 1) for c in cells), default=0)
    groups, labels = _identifier_groups(cells)
    rows, values = {}, {}
    for cell in cells:
        row = cell['row']
        if cell.get('row_role'):
            rows.setdefault(row, set()).add(cell['row_role'])
        if cell['col'] != column:
            continue
        value = cell.get('text')
        if value in ('', None) and not _protected(cell):
            value = labels.get(groups.get((row, column)))
        values[row] = value

    def fixed(row):
        return row < header_rows or rows.get(row) in ({'header'}, {'statistic'})

    order = []
    for anchored, section in groupby(range(row_count), fixed):
        section = list(section)
        if anchored:
            order.extend(section)
            continue
        present = [r for r in section if values.get(r) not in ('', None)]
        order.extend(sorted(present, key=lambda r: _sort_key(values[r]), reverse=descending))
        order.extend(r for r in section if values.get(r) in ('', None))
    return order
