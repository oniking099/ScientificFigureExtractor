"""T1 developer-side checks; offscreen results are not human acceptance."""
import copy

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication

from test_v4_review_b07_manual import make_page, panel_with_series


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("manual", [False, True])
@pytest.mark.parametrize("focus", [False, True])
def test_crosshair_marks_current_row_column_without_changing_data(qapp, manual, focus):
    panel = panel_with_series()
    if manual:
        for series in panel.series:
            for point in series.points:
                point.source = "manual"
                point.extra["manual_added"] = True
    page = make_page(panel)
    page._target.extraction_mode = "manual" if manual else "auto"
    page._focus_mode = focus
    page._reload_table()
    before = copy.deepcopy(panel.to_dict())
    page.resize(1400, 800)
    page.show()
    page.table.setCurrentCell(0, 2)
    qapp.processEvents()
    def color(row, col):
        rect = page.table.visualItemRect(page.table.item(row, col))
        return page.table.viewport().grab().toImage().pixelColor(rect.topLeft() + QPoint(6, 4)).name()
    assert color(0, 2) == "#b71c1c", "current cell must be dark red"
    assert color(0, 1) == "#ffebee", "current row must form the horizontal arm"
    assert color(1, 2) == "#ffebee", "current column must form the vertical arm"
    assert color(1, 1) == ("#ffffff" if manual else "#303030")
    page.btn_mode_toggle.setFocus()
    qapp.processEvents()
    assert color(0, 2) == "#b71c1c", "selection remains readable after focus leaves table"
    page.table.setCurrentCell(1, 1)
    qapp.processEvents()
    assert color(0, 2) == ("#ffffff" if manual else "#303030"), "old crosshair must clear"
    assert panel.to_dict() == before
    page.close()
