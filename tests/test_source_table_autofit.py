"""Whole-table sizing, shared width of a merged heading, and selection semantics."""
from copy import deepcopy
import json
from pathlib import Path
from shutil import copyfile
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QAbstractButton

from app.core.config_manager import ConfigManager
from app.gui.workbench_window import WorkbenchWindow


def _double_click_divider(grid, header, section):
    horizontal = header is grid.horizontalHeader()
    row = next(r for r in range(grid.rowCount()) if not grid.isRowHidden(r)) if horizontal else section
    col = section if horizontal else next(c for c in range(grid.columnCount()) if not grid.isColumnHidden(c))
    grid.scrollTo(grid.model().index(row, col))
    QApplication.processEvents()
    at = header.sectionViewportPosition(section) + header.sectionSize(section) - 1
    point = QPoint(at, 6) if horizontal else QPoint(6, at)
    assert header.viewport().rect().contains(point)
    QTest.mouseMove(header.viewport(), point)
    # The initial press and release are part of a physical double-click too.
    QTest.mouseClick(header.viewport(), Qt.LeftButton, Qt.NoModifier, point)
    QTest.mouseDClick(header.viewport(), Qt.LeftButton, Qt.NoModifier, point)
    QTest.mouseRelease(header.viewport(), Qt.LeftButton, Qt.NoModifier, point)
    QApplication.processEvents()


@pytest.mark.parametrize('select_all', ['keyboard', 'corner'])
def test_select_all_fits_each_section_and_keeps_selection(tmp_path, select_all):
    root = Path(__file__).resolve().parents[1]
    archive = root/'测试产物/人工验收/20261123_06_全选适应行高列宽/原始副本'
    source = next(archive.glob('2026-8 *.sfeproj'), None)
    if source is None:
        pytest.skip('需要工程 8 的 21:02 原始副本')
    project_file = tmp_path/source.name
    copyfile(source, project_file)
    app = QApplication.instance() or QApplication([])
    config = ConfigManager(root/'config/default.yaml', tmp_path/'user.yaml')
    config.set('tasks.work_root', str(tmp_path))
    config.set('llm.enabled', False)
    window = WorkbenchWindow(SimpleNamespace(config=config, compute=None), automation=True)
    window._engine.table_structure_reviewer = None
    window.resize(1200, 800)
    window.show()
    try:
        window.load_project_file(project_file)
        page = window.table_page
        grid = page.grid
        assert page.isVisible() and page.target.page_no == 9
        assert (grid.rowCount(), grid.columnCount()) == (10, 6)
        if select_all == 'keyboard':
            # The offscreen rows and columns are also part of Select All.
            grid.setMaximumSize(390, 210)
            app.processEvents()
        else:
            # Give different rows different desired heights in the disposable copy.
            grid.item(4, 1).setText('AA\n重复测量')
            grid.item(7, 1).setText('AA\n第一批\n第二批')
        targets_before = deepcopy([t.to_dict() for t in window.project.targets])
        axes = {'columns': grid.horizontalHeader(), 'rows': grid.verticalHeader()}
        order = ('columns', 'rows') if select_all == 'keyboard' else ('rows', 'columns')

        def sizes():
            return {key: [h.sectionSize(i) for i in range(h.count())] for key, h in axes.items()}

        def reset_sizes():
            for i in range(grid.columnCount()):
                grid.setColumnWidth(i, 33 if i % 2 == 0 else 139)
            for i in range(grid.rowCount()):
                grid.setRowHeight(i, 23 if i % 2 == 0 else 62)
            app.processEvents()

        reset_sizes()
        grid.clearSelection()
        expected = {}
        for axis in order:
            header = axes[axis]
            for i in range(header.count()):
                if not header.isSectionHidden(i):
                    _double_click_divider(grid, header, i)
            expected[axis] = sizes()
        assert len(set(expected['columns']['columns'])) > 1
        if select_all == 'corner':
            assert len(set(expected['rows']['rows'])) > 1

        reset_sizes()
        _double_click_divider(grid, axes['columns'], 1)
        single_on_original_widths = sizes()
        reset_sizes()
        before = sizes()
        grid.setFocus()
        if select_all == 'keyboard':
            QTest.keyClick(grid, Qt.Key_A, Qt.ControlModifier)
        else:
            corner = grid.findChild(QAbstractButton, 'qt_tableview_cornerbutton')
            QTest.mouseClick(corner, Qt.LeftButton)
        assert grid.has_full_selection() and grid.selection_axis() == 'all'
        observed = {}
        for axis in order:
            _double_click_divider(grid, axes[axis], 1)
            observed[axis] = sizes()
            assert observed[axis]['rows'] == expected[axis]['rows']
            assert observed[axis]['columns'][2:] == expected[axis]['columns'][2:]
            # A1:B1 is one printed label. One-at-a-time fitting can put the
            # shortfall in B; batch fitting shares it across both columns.
            assert sum(observed[axis]['columns'][:2]) == sum(expected[axis]['columns'][:2])
            assert grid.has_full_selection() and grid.selection_axis() == 'all'
        # Ordinary partial selections still fit just the clicked section.
        grid.clearSelection()
        grid.setCurrentCell(1, 2)
        reset_sizes()
        _double_click_divider(grid, axes['columns'], 1)
        partial = sizes()
        assert partial == single_on_original_widths
        assert partial['columns'][:1] + partial['columns'][2:] == before['columns'][:1] + before['columns'][2:]
        assert partial['rows'] == before['rows']
        assert [t.to_dict() for t in window.project.targets] == targets_before
        (tmp_path/'sizes.json').write_text(json.dumps(dict(method=select_all, before=before,
            expected=expected, actual=observed), indent=2), encoding='utf-8')
    finally:
        window.close()
