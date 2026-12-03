"""Remove empty table dimensions while preserving the saved source for a reread."""
from copy import copy

from .edit_layout import compact_table
from .numeric_export import numeric_table_view


def displayed_table(target, *, keep_rows=(), keep_cols=()):
    """Build the same editable rows and columns for the screen and the workbook."""
    warning = ""
    try:
        view = numeric_table_view(target)
    except ValueError as exc:
        view, warning = target, str(exc)
    cells, rows, cols = compact_table(view.table_cells, view.table_header_rows,
                                      keep_rows=keep_rows, keep_cols=keep_cols)
    headers = sum(r < view.table_header_rows for r in rows) if cells else 1
    if cells is not view.table_cells or headers != view.table_header_rows:
        view = copy(view)
        view.table_cells = cells
        view.table_header_rows = headers
    return view, rows, cols, warning


def compact_saved_table(target):
    """Return the original target when its displayed table needs no change."""
    if target.merged_into or (not target.table_cells and not target.empty_table_rows):
        return target
    try:
        view = numeric_table_view(target)
    except ValueError:
        # An unreadable legacy word grid retains its printed tokens for recovery.
        return target
    cells, rows, _ = compact_table(view.table_cells, view.table_header_rows)
    # Previous releases saved human-entered group labels only in input_text.
    # Restore the exact spelling on the live target, leaving the journal intact.
    if any(c.get("input_invalid") and c.get("manual_edit") and "input_text" in c for c in cells):
        cells = [dict(c) for c in cells]
        for cell in cells:
            if cell.get("input_invalid") and cell.get("manual_edit") and "input_text" in cell:
                cell["text"] = cell["input_text"] or None
                cell.pop("input_invalid")
    headers = sum(r < view.table_header_rows for r in rows) if cells else 1
    empty = 0 if cells else 1  # Distinguish a cleared table from an unprocessed crop.
    if cells == view.table_cells and headers == view.table_header_rows and empty == target.empty_table_rows:
        return target
    updated = copy(target)
    updated.table_cells = cells
    updated.table_header_rows = headers
    updated.empty_table_rows = empty
    return updated


def compact_project_tables(project):
    from app.workbench.history import transaction

    for target in project.targets:
        if target.kind != 'table':
            continue
        updated = compact_saved_table(target)
        if updated is not target:
            with transaction(project, 'table.blank.compact', 'system', {'target_id': target.target_id}):
                target.table_cells = updated.table_cells
                target.table_header_rows = updated.table_header_rows
                target.empty_table_rows = updated.empty_table_rows
