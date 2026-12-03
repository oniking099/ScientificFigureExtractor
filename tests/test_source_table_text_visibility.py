"""Read real painted glyphs after a Qt header gesture, independent of size hints."""
import json
import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from PySide6.QtCore import QModelIndex, QPoint, Qt
from PySide6.QtGui import QFont, QFontDatabase, QFontInfo, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractItemView, QApplication, QTableWidgetItem

from app.gui.pages.table_page import TablePage
from app.gui.widgets.source_table_grid import SourceTableGrid
from app.workbench.project_store import load_project


ARCHIVE = (Path(__file__).resolve().parents[1] / '测试产物' / '人工验收' /
           '20261123_07_适配完整显示列内容' / '原始副本')


@pytest.fixture
def ui_font():
    # The Windows offscreen platform starts without the desktop font database.
    # Load the real font files so missing-character boxes cannot pass the oracle.
    app = QApplication.instance() or QApplication([])
    family = 'Microsoft YaHei UI'
    font_id = None
    if family not in QFontDatabase.families():
        font_path = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts' / 'msyh.ttc'
        if not font_path.is_file():
            pytest.skip('需要 Windows 微软雅黑字体以复现用户截图')
        font_id = QFontDatabase.addApplicationFont(str(font_path))
        assert family in QFontDatabase.applicationFontFamilies(font_id)
    font = QFont(family, 9)
    assert QFontInfo(font).family() == family
    yield font
    if font_id is not None:
        QFontDatabase.removeApplicationFont(font_id)


def _image(pixmap):
    qimage = pixmap.toImage().convertToFormat(QImage.Format_RGBA8888)
    return Image.frombytes('RGBA', (qimage.width(), qimage.height()), bytes(qimage.constBits()))


def _ink(cell):
    # Discard the header divider tip at the top edge and the grid outline.
    # Compare all remaining ink irrespective of the text's vertical alignment.
    rgb = np.asarray(cell.convert('RGB'), dtype=np.int16)[2:-2, 1:-1]
    light = np.median(rgb.reshape(-1, 3), axis=0)
    marked = np.abs(rgb - light).max(axis=2) > 65
    ys, xs = np.nonzero(marked)
    if not len(xs):
        return np.empty((0, 0), dtype=bool)
    return marked[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


def _cell_pixels(grid, row, col):
    index = grid.model().index(row, col)
    grid.scrollTo(index, QAbstractItemView.PositionAtCenter)
    QApplication.processEvents()
    rect = grid.visualRect(index)
    assert grid.viewport().rect().contains(rect), (row, col, rect, grid.viewport().rect())
    return _image(grid.viewport().grab(rect))


def _fit_at_grip(grid, col=1, *, select_all=True):
    grid.setFocus()
    if select_all:
        QTest.keyClick(grid, Qt.Key_A, Qt.ControlModifier)
    header = grid.horizontalHeader()
    grip = QPoint(header.sectionViewportPosition(col) + header.sectionSize(col) - 1, 7)
    assert header.viewport().rect().contains(grip)
    QTest.mouseMove(header.viewport(), grip)
    QTest.mouseClick(header.viewport(), Qt.LeftButton, Qt.NoModifier, grip)
    QTest.mouseDClick(header.viewport(), Qt.LeftButton, Qt.NoModifier, grip)
    QTest.mouseRelease(header.viewport(), Qt.LeftButton, Qt.NoModifier, grip)
    QApplication.processEvents()
    assert grid.has_full_selection() == select_all


def test_real_page_full_column_fit_preserves_each_visible_glyph(tmp_path, ui_font):
    source = ARCHIVE / '2026-8 Marra, E.et al.2026.sfeproj'
    if not source.is_file():
        pytest.skip('需要工程 8 的 21:24 原始副本')
    app = QApplication.instance()
    project = load_project(source)
    page = TablePage(None, lambda: project)
    page.setFont(ui_font)
    page.resize(1150, 620)
    page.load_target(project.targets[1])
    page.show()
    app.processEvents()
    grid = page.grid
    try:
        assert (page.target.page_no, page.target.figure_no) == (9, 'Table1')
        assert (grid.rowCount(), grid.columnCount()) == (10, 6)
        assert grid.columnSpan(0, 0) == 2 and grid.item(0, 0).text() == 'O3×Time'
        physical = {(c['row'], c['col']) for c in page.target.table_cells}
        assert physical == {(r, c) for r in range(10) for c in range(6)}
        assert grid.visualRect(grid.model().index(0, 0)) == grid.visualRect(grid.model().index(0, 1))
        assert grid.item(0, 1).text() == ''
        anchors = sorted(physical - {(0, 1)})
        # Start with the wide first three columns seen before the user's gesture.
        # The test must exercise the grip even if initial loading also fits cells.
        starting_widths = [101, 119, 265, 65, 105, 54]
        for col, width in enumerate(starting_widths):
            grid.setColumnWidth(col, width)
        app.processEvents()
        _fit_at_grip(grid)
        assert grid.columnWidth(2) < starting_widths[2]
        _image(grid.grab()).save(tmp_path / 'fitted-selected.png')
        grid.clearSelection()
        grid.setCurrentIndex(QModelIndex())
        grid.clearFocus()
        app.processEvents()
        _image(grid.grab()).save(tmp_path / 'fitted-table.png')
        widths = [grid.columnWidth(c) for c in range(grid.columnCount())]
        observed = {rc: _cell_pixels(grid, *rc) for rc in anchors}
        observed[0, 0].save(tmp_path / 'fitted-O3-Time.png')
        # For the reference use ample fixed space in both directions and the
        # same live widget, text, delegate, font, paint device, style and DPI.
        for c in range(grid.columnCount()):
            grid.setColumnWidth(c, 350)
        for r in range(grid.rowCount()):
            grid.setRowHeight(r, 60)
        app.processEvents()
        results = []
        for row, col in anchors:
            text = grid.item(row, col).text()
            wide = _cell_pixels(grid, row, col)
            if (row, col) == (0, 0):
                wide.save(tmp_path / 'reference-O3-Time.png')
            reference = _ink(wide)
            actual = _ink(observed[row, col])
            assert reference.any() == bool(text), (row, col, text)
            assert reference.shape[1] < wide.width - 20 and reference.shape[0] < wide.height - 10
            results.append(dict(row=row + 1, column=col + 1, text=text,
                                actual=list(actual.shape), reference=list(reference.shape),
                                identical=np.array_equal(actual, reference)))
        metadata = dict(font=QFontInfo(grid.font()).family(), points=grid.font().pointSizeF(),
                        style=grid.style().objectName(), dpr=grid.devicePixelRatioF(),
                        logical_dpi=grid.logicalDpiX(), widths=widths, slots=len(physical),
                        covered={'B1': 'A1'}, cells=results)
        (tmp_path / 'painted-cells.json').write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2), encoding='utf-8')
        failures = [cell for cell in results if not cell['identical']]
        assert not failures, failures
    finally:
        page.close()


def test_single_column_grip_displays_long_offscreen_body_in_its_own_font(tmp_path, ui_font):
    app = QApplication.instance()
    grid = SourceTableGrid(8, 3)
    grid.setFont(ui_font)
    grid.resize(650, 150)
    grid.setHorizontalHeaderLabels(['编号', '指标', '单位'])
    grid.setItem(0, 1, QTableWidgetItem('A'))
    entry = QTableWidgetItem('Fe/Mn · 中文重复测量 2.0×（末）')
    font = grid.font()
    font.setPointSize(13)
    entry.setFont(font)
    grid.setItem(7, 1, entry)
    grid.setRowHeight(7, 50)
    grid.setColumnWidth(1, 65)
    grid.show()
    app.processEvents()
    try:
        assert not grid.viewport().rect().intersects(grid.visualItemRect(entry))
        neighbors = (grid.columnWidth(0), grid.columnWidth(2))
        grid.setCurrentCell(0, 1)
        _fit_at_grip(grid, select_all=False)
        assert (grid.columnWidth(0), grid.columnWidth(2)) == neighbors
        grid.clearSelection()
        grid.setCurrentIndex(QModelIndex())
        grid.clearFocus()
        actual = _cell_pixels(grid, 7, 1)
        actual.save(tmp_path / 'fitted-long-body.png')
        grid.setColumnWidth(1, 520)
        reference = _cell_pixels(grid, 7, 1)
        reference.save(tmp_path / 'reference-long-body.png')
        glyphs = _ink(reference)
        assert 0 < glyphs.shape[1] < reference.width - 20
        assert np.array_equal(_ink(actual), glyphs)

        # The clicked column is the covered right-hand side, not the anchor.
        # A narrow manually sized left column must stay untouched.
        grid.setItem(0, 1, QTableWidgetItem('O3×Time · 处理组'))
        grid.setSpan(0, 1, 1, 2)
        grid.setColumnWidth(1, 27)
        grid.setColumnWidth(2, 32)
        grid.scrollToTop()
        grid.setCurrentCell(1, 2)
        app.processEvents()
        _fit_at_grip(grid, col=2, select_all=False)
        assert grid.columnWidth(1) == 27 and grid.columnWidth(2) > 32
        grid.clearSelection()
        grid.setCurrentIndex(QModelIndex())
        grid.clearFocus()
        fitted_span = _cell_pixels(grid, 0, 1)
        grid.setColumnWidth(2, 400)
        wide_span = _cell_pixels(grid, 0, 1)
        fitted_span.save(tmp_path / 'single-covered-column.png')
        assert np.array_equal(_ink(fitted_span), _ink(wide_span))
    finally:
        grid.close()
