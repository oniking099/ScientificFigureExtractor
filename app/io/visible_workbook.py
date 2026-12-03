"""Editable source grids used by the Excel review dialog."""
from dataclasses import dataclass, field

from app.core.task_feedback import check_stop
from app.tables.numeric_export import pending_cell, review_hint, table_spans, visible_table_text, visible_table_value
from app.workbench.decimal_display import formatted_point_decimal
from app.workbench.figure_schema import point_table_factors
from app.workbench.visible_cells import point_row_values, point_workbook_value


@dataclass
class GridCell:
    value: object = None
    text: str = ""
    note: str = ""
    point_id: str = ""


@dataclass
class GridBlock:
    target: object
    panel: object
    rows: list
    header_rows: int
    spans: list = field(default_factory=list)
    fields: tuple = ()


def _table_block(project, target):
    from app.tables.selected_view import selected_table_view
    view = selected_table_view(project, target)
    if not view.table_cells:
        return None
    height = max(c['row'] + c.get('rowspan', 1) for c in view.table_cells)
    width = max(c['col'] + c.get('colspan', 1) for c in view.table_cells)
    rows = [[GridCell() for _ in range(width)] for _ in range(height)]
    for cell in view.table_cells:
        check_stop()
        rows[cell['row']][cell['col']] = GridCell(
            visible_table_value(cell), visible_table_text(cell), review_hint(cell) if pending_cell(cell) else "")
    return GridBlock(target, None, rows, view.table_header_rows, list(table_spans(view.table_cells)))


def _chart_block(target, panel, focus):
    from app.workbench.point_table import visible_point_columns, visible_point_rows

    columns = visible_point_columns(target, panel, focus=focus)
    fields = tuple(field for field, _ in columns)
    factors = () if focus else point_table_factors(target.figure_schema, panel)
    rows = [[GridCell(title, title) for _, title in columns]]
    for series, point in visible_point_rows(target, panel, focus=focus, fields=fields):
        check_stop()
        values = point_row_values(panel, series, point, factors)
        row = []
        for key, title in columns:
            shown = values.get(key, "")
            value = point_workbook_value(panel, point, key, shown)
            formatted = formatted_point_decimal(panel, point, key, shown, title)
            text = formatted if formatted is not None else ("" if shown is None else str(shown))
            row.append(GridCell(value, text))
        by_field = dict(zip(fields, row))
        trace = next((by_field[key] for key in ("y_value", "error", "x_value")
                      if key in by_field and by_field[key].text), None)
        if trace is not None:
            trace.point_id = point.point_id
            trace.note = (f"系列={values.get('series', '')}\nX={values.get('x_value', '')}\n"
                          f"{target.figure_no} · 第 {target.page_no} 页 · 子图 {panel.label}\n"
                          f"target_id={target.target_id}\npanel_id={panel.panel_id}\n"
                          f"series_id={series.series_id}\naxis_group_id={series.axis_group_id}\npoint_id={point.point_id}")
        rows.append(row)
    if len(rows) == 1:
        return None
    return GridBlock(target, panel, rows, 1, fields=fields)


def visible_blocks(project):
    focus = getattr(project, "view_state", {}).get("points_focus_mode", True)
    for target in project.targets:
        check_stop()
        if target.merged_into:
            continue
        if target.kind == "table":
            block = _table_block(project, target)
            if block:
                yield block
        else:
            for panel in target.panels:
                block = _chart_block(target, panel, focus)
                if block:
                    yield block


def write_visible_sheet(workbook, project):
    """Compatibility entry point for callers requesting the paper worksheet."""
    from app.io.paper_sheet import write_paper_sheet
    return write_paper_sheet(workbook, project)
