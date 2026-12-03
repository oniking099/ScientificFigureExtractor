"""Transient reading position within the saved work item; no model edits."""
from copy import deepcopy

from PySide6.QtCore import QItemSelectionModel
from PySide6.QtWidgets import QTableWidget, QTableWidgetSelectionRange


def _widgets(window, stage):
    table = image = None
    if window.stack.currentWidget() is window.empty_page:
        return None, None
    if stage == "table":
        table = window.table_page.grid
    elif stage == "points":
        table = window.points_page.table
        image = window.points_page.image_view
    elif stage == "axis":
        tab = window.axis_page.tabs.currentWidget()
        table = tab.findChild(QTableWidget) if tab is not None else None
        image = window.axis_page.image_view
    return table, image


def _scroll(widget):
    return [widget.horizontalScrollBar().value(), widget.verticalScrollBar().value()]


def _restore_scroll(widget, values):
    widget.horizontalScrollBar().setValue(values[0])
    widget.verticalScrollBar().setValue(values[1])


def capture_image_views(window):
    views = (window.doc_page.viewer, window.axis_page.image_view, window.points_page.image_view)
    for view in views:
        view.remember_view()
    states = {}
    for view in views:
        states.update(view.view_states)
    return deepcopy(states)


def capture_position(window, stage):
    table, image = _widgets(window, stage)
    doc = window.doc_page.viewer
    state = {"document": doc.view_state()}
    if image is not None:
        state["image"] = image.view_state()
    if table is not None:
        state["table"] = {
            "current": [table.currentRow(), table.currentColumn()],
            "ranges": [[r.topRow(), r.leftColumn(), r.bottomRow(), r.rightColumn()]
                       for r in table.selectedRanges()],
            "scroll": _scroll(table),
        }
    return state


def restore_position(window, stage, state, *, legacy_doc_zoom=None):
    table, image = _widgets(window, stage)
    if table is not None and "table" in state:
        saved = state["table"]
        row, col = saved["current"]
        if 0 <= row < table.rowCount() and 0 <= col < table.columnCount():
            table.setCurrentCell(row, col, QItemSelectionModel.SelectionFlag.NoUpdate)
        table.clearSelection()
        for top, left, bottom, right in saved["ranges"]:
            if 0 <= top <= bottom < table.rowCount() and 0 <= left <= right < table.columnCount():
                table.setRangeSelected(QTableWidgetSelectionRange(top, left, bottom, right), True)
        _restore_scroll(table, saved["scroll"])
        if stage == "points":
            window.points_page._feedback_selection = True
            window.points_page._on_table_selection()
    for key, widget in (("document", window.doc_page.viewer), ("image", image)):
        saved = state.get(key, {})
        if widget is not None and "mode" in saved:
            widget.restore_view(saved)
        elif key == "document" and legacy_doc_zoom in (2, 3, 4, 5):
            # Only the four explicit percentage selections distinguish manual
            # zoom from a ratio computed in the previous window's viewport.
            window.doc_page.zoom_combo.setCurrentIndex(legacy_doc_zoom)
            if "scroll" in saved:
                _restore_scroll(widget, saved["scroll"])
