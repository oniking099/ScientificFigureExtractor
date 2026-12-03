"""Ten real crop, editing and export scenarios from the Naman workbench session."""
import json
import os
import zipfile
from pathlib import Path
from shutil import copyfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from openpyxl import load_workbook
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog

from app.core.compute_manager import ComputeManager
from app.gui.pages.axis_page import AxisPage
from app.gui.pages.points_page import PointsPage
from app.io.paper_sheet import canonical_metric
from app.ocr.ocr_engine import PaddleOCREngine
from app.workbench.engine import WorkbenchEngine
from app.workbench.metric_units import series_metric
from app.workbench.models import ExtractionTarget
from app.workbench.project_store import load_project, save_project, save_project_pair


def project9_source():
    folder = Path(__file__).resolve().parents[1] / "测试产物/人工验收/20261124_02_工程9工作台修复/原始副本"
    source = folder / "2026-9 Naman S et al.2026.sfeproj"
    if not source.is_file():
        pytest.skip(f"需要真实工程副本 {source}")
    return source


@pytest.fixture
def editing_paper9(tmp_path):
    app = QApplication.instance() or QApplication([])
    original = project9_source()
    path = tmp_path / original.name
    copyfile(original, path)
    project = load_project(path)
    target = next(t for t in project.targets if t.figure_no == "Fig. 4")
    pdf = tmp_path / project.source_document_name
    pdf.write_bytes(project.source_document_bytes)
    engine = WorkbenchEngine()
    engine.load_document(pdf)
    yield app, path, project, target, target.panels[0], engine
    engine.document.close()


def test_paper9_tick_row_and_input_column_delete(editing_paper9):
    app, path, project, target, panel, engine = editing_paper9
    page = AxisPage(engine)
    from app.workbench.session_undo import SessionUndo
    undo = SessionUndo(project, dict, lambda: None)
    page._history_project_provider = lambda: project
    page.load_panel(target, panel)
    axis = panel.group("x")
    table = page._group_widgets[axis.group_id]["table"]
    assert len(axis.ticks) == 3 and not axis.draft_ticks
    from app.workbench.category_axis import bound_tick, displayed_x
    original = {p.point_id: (bound_tick(axis, p).tick_id, displayed_x(axis,p), p.x_value)
                for s in panel.series for p in s.points}
    middle = next(t for t in axis.ticks if t.text == 'eCO2')
    table.selectRow(page._group_widgets[axis.group_id]['rows'].index(middle))
    QTest.keyClick(table, Qt.Key_Delete)
    assert table.rowCount() == 2 and len(axis.ticks) == 2
    for series in panel.series:
        for point in series.points:
            tick_id, label, value = original[point.point_id]
            assert displayed_x(axis, point) == label
            if tick_id == middle.tick_id:
                assert point.x_value == value and 'X' in point.extra.get('calibration_pending', ())
            else:
                assert bound_tick(axis, point).tick_id == tick_id
    positions = {p.point_id: (p.pixel_x, p.pixel_y, p.x_value, p.y_value, p.error)
                 for s in panel.series for p in s.points}
    before = len(project.operation_history["events"])
    pixel_column = next(c for c in range(table.columnCount()) if table.horizontalHeaderItem(c).text() == "像素")
    table.selectColumn(pixel_column)
    QTest.keyClick(table, Qt.Key_Delete)
    assert "像素" not in [table.horizontalHeaderItem(c).text() for c in range(table.columnCount())]
    assert not axis.model_params and not axis.reference_page_ticks
    assert all(t.pixel is None for t in axis.ticks + axis.draft_ticks)
    assert positions == {p.point_id: (p.pixel_x, p.pixel_y, p.x_value, p.y_value, p.error)
                         for s in panel.series for p in s.points}
    assert all("X" in p.extra["calibration_pending"] for s in panel.series for p in s.points)
    assert all(displayed_x(axis,p) == original[p.point_id][1] for s in panel.series for p in s.points)
    assert len(project.operation_history["events"]) == before + 1
    undo.undo()
    assert len(axis.ticks) == 2 and all(t.pixel is not None for t in axis.ticks)
    undo.redo()
    assert not axis.ticks and len(axis.draft_ticks) == 2
    save_project(project, path)
    again = load_project(path)
    restored_panel = next(t for t in again.targets if t.figure_no == "Fig. 4").panels[0]
    restored = restored_panel.group("x")
    assert restored.to_dict() == axis.to_dict()
    assert all(displayed_x(restored,p) == original[p.point_id][1]
               for s in restored_panel.series for p in s.points)
    page.close()


def test_paper9_selected_point_rows_and_columns_collapse(editing_paper9):
    app, path, project, target, panel, engine = editing_paper9
    page = PointsPage(engine)
    page._history_project_provider = lambda: project
    page.load_panel(target, panel)
    grid = page.table
    page.resize(1200, 700)
    page.show()
    app.processEvents()
    before = grid.rowCount()
    removed = grid.item(0, 0).data(Qt.UserRole)[1]
    header = grid.verticalHeader()
    QTest.mouseClick(header.viewport(), Qt.LeftButton,
                     pos=QPoint(header.width() // 2, header.sectionViewportPosition(0) + header.sectionSize(0) // 2))
    QTest.keyClick(grid, Qt.Key_Delete)
    assert grid.rowCount() == before - 1
    assert removed not in {p.point_id for s in panel.series for p in s.points}
    assert removed not in panel.point_table.get("draft_rows", {})
    # Two automatic observations have no per-cell spelling/override or error.
    # One is identified by its series, the other solely by a schema factor.
    from app.workbench.vertical_error import clear_active
    first, second = [(s, s.points[0]) for s in panel.series if s.points][:2]
    stage = second[1].extra['table_values']['series']
    target.figure_schema.experiment_factors.append({
        'name': '采样期', 'value_source': 'semantic_capture',
        'series_id_map': {panel.panel_id: {second[0].series_id: stage}}})
    second[0].name = ''
    for _, p in (first, second):
        clear_active(p)
        for key in ('table_values', 'input_text', 'invalid_cells', 'manual_error_value', 'manual_error_endpoint'):
            p.extra.pop(key, None)
    if page._focus_mode:
        page.btn_mode_toggle.click()
    page._reload_table()
    column = page._table_fields.index("x_value")
    header = grid.horizontalHeader()
    QTest.mouseClick(header.viewport(), Qt.LeftButton,
                     pos=QPoint(header.sectionViewportPosition(column) + header.sectionSize(column) // 2,
                                header.height() // 2))
    QTest.keyClick(grid, Qt.Key_Delete)
    assert "x_value" not in page._table_fields
    assert all(p.x_value is None and p.extra.get('manual_x_value', 'missing') is None
               for s in panel.series for p in s.points)
    assert any(p.y_value is not None for s in panel.series for p in s.points)
    retained_order = [p.point_id for _, p in page._ordered_rows()]
    grid.selectColumn(page._table_fields.index('y_value'))
    QTest.keyClick(grid, Qt.Key_Delete)
    assert [p.point_id for _, p in page._ordered_rows()] == retained_order
    def retained_text(owner, field):
        sid, pid = owner[0].series_id, owner[1].point_id
        row = next(r for r in range(grid.rowCount()) if tuple(grid.item(r,0).data(Qt.UserRole)) == (sid,pid))
        return grid.item(row,page._table_fields.index(field)).text()
    assert retained_text(first, 'series') == first[0].name
    assert retained_text(second, 'factor:采样期') == stage
    save_project(project, path)
    other = load_project(path)
    other_panel = next(t for t in other.targets if t.figure_no == "Fig. 4").panels[0]
    assert "x_value" in other_panel.point_table["deleted"]
    assert removed not in {p.point_id for s in other_panel.series for p in s.points}
    page.load_panel(next(t for t in other.targets if other_panel in t.panels), other_panel)
    assert [p.point_id for _, p in page._ordered_rows()] == retained_order
    assert retained_text(first, 'series') == first[0].name
    assert retained_text(second, 'factor:采样期') == stage
    page.close()
    # A source table can display its printed headers as ordinary selectable rows.
    # Remove both levels, preserving the first body observation (including zero).
    from app.gui.pages.table_page import TablePage
    from app.workbench.models import ExtractionTarget, WorkbenchProject
    values = [('Treatment', 'Measurement'), ('Group', 'Y'), ('A', 0), ('B', 7)]
    cells = [dict(row=r, col=c, text=v, row_role='header' if r < 2 else 'observation',
                  **({'table_role': 'custom'} if r == 0 else {}))
             for r, row in enumerate(values) for c,v in enumerate(row)]
    source = ExtractionTarget(kind='table', table_cells=cells, table_header_rows=2)
    data = WorkbenchProject(targets=[source])
    view = TablePage(engine, lambda: data)
    view.load_target(source)
    view.resize(900, 500)
    view.show()
    app.processEvents()
    header = view.grid.verticalHeader()
    for r, mods in ((0, Qt.NoModifier), (1, Qt.ShiftModifier)):
        pos = QPoint(header.width() // 2, header.sectionViewportPosition(r) + header.sectionSize(r) // 2)
        QTest.mouseClick(header.viewport(), Qt.LeftButton, mods, pos)
    QTest.keyClick(view.grid, Qt.Key_Delete)
    assert source.table_header_rows == 0 and view.grid.rowCount() == 2 and not view.grid.isRowHidden(0)
    assert [[view.grid.item(r,c).text() for c in range(2)] for r in range(2)] == [['A','0'], ['B','7']]
    view.close()


def test_paper9_bare_metric_rename_keeps_source_and_display_default(editing_paper9, monkeypatch):
    app, path, project, target, panel, engine = editing_paper9
    page = PointsPage(engine)
    page._history_project_provider = lambda: project
    page.load_panel(target, panel)
    axis = panel.group("y")
    source = series_metric(target, panel, axis=axis)["unit"]
    column = page._table_fields.index("y_value")
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: ("Parameter", True))
    page.table.horizontalHeader().sectionDoubleClicked.emit(column)
    assert page.table.horizontalHeaderItem(column).text() == "Parameter(umol.m-2.s-1)"
    assert source == "mol.m-2.s-1" and series_metric(target, panel, axis=axis)["unit"] == source
    save_project(project, path)
    again = next(t for t in load_project(path).targets if t.figure_no == "Fig. 4")
    page.load_panel(again, again.panels[0])
    assert page.table.horizontalHeaderItem(column).text() == "Parameter(umol.m-2.s-1)"
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: ("Parameter(mmol.m-2.s-1)", True))
    page.table.horizontalHeader().sectionDoubleClicked.emit(column)
    assert page.table.horizontalHeaderItem(column).text() == "Parameter(mmol.m-2.s-1)"
    page.close()


def check_project9_sheet(project, source, tmp_path, grid):
    # Read the actual recorded observations independently of the export projection.
    with zipfile.ZipFile(source) as archive:
        original = json.loads(archive.read("manifest.json"))
    _, path = save_project_pair(project, tmp_path / source.name)
    book = load_workbook(path)
    try:
        assert book.sheetnames == ["Sheet1"]
        sheet = book.active
        assert sheet["A1"].value == "A&GS from Table3 and fig3 and fig4"
        assert sheet["C4"].value == "n(leaves)"
        header = {str(cell.value).partition("(")[0]: cell.column for cell in sheet[4] if cell.value}
        assert {"A", "A-error", "Gs", "Gs-error"} <= header.keys()
        used = set()

        def check_observation(metric, conditions, value, error, source_id):
            found = [sheet.cell(row, header[metric]) for row in range(5, sheet.max_row + 1)
                     if conditions <= {item.value for item in sheet[row][2:min(header["A"], header["Gs"]) - 1]}
                     and sheet.cell(row, header[metric]).value == pytest.approx(value, rel=1e-12)
                     and sheet.cell(row, header[metric + "-error"]).value == pytest.approx(error, rel=1e-12)]
            assert len(found) == 1, source_id
            cell = found[0]
            assert cell.coordinate not in used
            used.add(cell.coordinate)
            assert conditions <= {item.value for item in sheet[cell.row][:min(header["A"], header["Gs"]) - 1]}
            assert cell.data_type == "n" and cell.value == pytest.approx(value, rel=1e-12)
            err = sheet.cell(cell.row, header[metric + "-error"])
            assert err.data_type == "n" and err.value == pytest.approx(error, rel=1e-12)
            return cell

        table = next(t for t in original["targets"] if t["kind"] == "table")
        cells = {(c["row"], c["col"]): c for c in table["table_cells"]}
        for row in (2, 3):
            # 原表参数列写作 gs，工作簿列名按 2026-12-01 约定写作 Gs。
            metric = canonical_metric(cells[row, 0]["text"])
            for col in range(1, 19, 2):
                conditions = {cells[1, col]["input_text"], cells[0, col]["text"]}
                check_observation(metric, conditions, cells[row, col]["text"],
                                  cells[row, col + 1]["text"], f"原表第 {row+1} 行第 {col+1} 列")

        for target in original["targets"]:
            for panel in target["panels"]:
                metric, scale = ("A", 1) if target["figure_no"] == "Fig. 3" else ("Gs", 1_000_000)
                pts = {p["point_id"]: p for s in panel["series"] for p in s["points"]}
                ticks = next(g for g in panel["axis_groups"] if g["role"] == "x")["ticks"]
                for pid in panel["point_table"]["row_order"]:
                    p = pts[pid]
                    conditions = {p["extra"]["table_values"]["series"], ticks[int(p["x_value"])]["text"]}
                    actual = check_observation(metric, conditions, p["y_value"] * scale, p["error"] * scale,
                                               f"point_id={pid}")
                    assert "umol.m-2.s-1" in actual.number_format
        metric_cells = {sheet.cell(r, header[m]).coordinate for r in range(5, sheet.max_row + 1)
                        for m in ("A", "Gs") if sheet.cell(r, header[m]).value is not None}
        assert used == metric_cells and len(used) == 36
        assert (grid.rowCount(), grid.columnCount()) == (sheet.max_row, sheet.max_column)
        for row in sheet:
            for cell in row:
                assert cell.comment is None
                if cell.value is None:
                    continue
                item = grid.item(cell.row - 1, cell.column - 1)
                assert item is not None, cell.coordinate
                if cell.data_type == 'n' and cell.value is not None:
                    number, _, unit = item.text().partition(' ')
                    assert float(number) == pytest.approx(cell.value, rel=1e-12)
                    if 'umol.m-2.s-1' in cell.number_format:
                        assert unit == 'umol.m-2.s-1'
                else:
                    assert item.text() == (cell.value or '')
                assert not item.toolTip()
    finally:
        book.close()


def test_workbook_matches_visible_project9_cells_and_points(tmp_path):
    from copy import deepcopy
    from types import SimpleNamespace
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialog
    from app.core.config_manager import ConfigManager
    from app.gui.dialogs.workbook_preview import WorkbookPreviewDialog
    from app.gui.workbench_window import WorkbenchWindow
    from app.io.visible_workbook import visible_blocks

    source = project9_source()
    project = load_project(source)
    app = QApplication.instance() or QApplication([])
    assert app.platformName() == 'offscreen'
    config = ConfigManager(Path.cwd() / 'config/default.yaml', tmp_path / 'preview-user.yaml')
    window = WorkbenchWindow(SimpleNamespace(config=config, compute=None), automation=True)
    window.project._session_undo.close()
    window.project = project
    window._attach_session_undo()
    before = deepcopy([t.to_dict() for t in project.targets])
    blocks = list(visible_blocks(project))
    dlg = WorkbookPreviewDialog(window)
    try:
        dlg.show()
        dlg.activateWindow()
        app.processEvents()
        assert dlg.blocks.count() == len(blocks) + 1 == 4
        assert dlg.blocks.currentIndex() == 0 and 'Sheet1' in dlg.blocks.currentText()
        check_project9_sheet(project, source, tmp_path, dlg.grid)
        def preview_values(grid, name):
            col = next(c for c in range(grid.columnCount()) if grid.item(3, c)
                       and grid.item(3, c).text().partition('(')[0] == name)
            return {r: float(grid.item(r, col).text().split()[0]) for r in range(4, grid.rowCount())
                    if grid.item(r, col) is not None}
        original_a = list(preview_values(dlg.grid, 'A').values())
        for i, block in enumerate(blocks, 1):
            dlg.blocks.setCurrentIndex(i)
            grid = dlg.grid
            cols = [c for c in range(grid.columnCount()) if not grid.isColumnHidden(c)]
            shown = []
            if block.panel is not None or grid.isRowHidden(0):
                shown.append([grid.horizontalHeaderItem(c).text() for c in cols])
            shown.extend([(grid.item(r,c).text() if grid.item(r,c) else '') for c in cols]
                         for r in range(grid.rowCount()) if not grid.isRowHidden(r))
            assert shown == [[cell.text for cell in row] for row in block.rows]
        dlg.blocks.setCurrentIndex(2)
        assert dlg.grid.rowCount() == 9
        header = dlg.grid.verticalHeader()
        def pick_row(row, modifier=Qt.KeyboardModifier.NoModifier):
            pos = QPoint(header.width() // 2, header.sectionViewportPosition(row) + header.sectionSize(row)//2)
            QTest.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, modifier, pos)
        pick_row(0)
        pick_row(2, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClick(dlg.grid, Qt.Key.Key_Delete)
        assert dlg.grid.rowCount() == 7
        dlg.grid.setFocus()
        app.processEvents()
        QTest.keyClick(dlg.grid, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        assert dlg.grid.rowCount() == 9
        dlg.redo()
        assert dlg.grid.rowCount() == 7
        dlg.blocks.setCurrentIndex(0)
        order = blocks[1].panel.point_table['row_order']
        originals = {p.point_id: p.y_value for s in blocks[1].panel.series for p in s.points}
        for i in (0, 2):
            original_a.remove(next(v for v in original_a if v == pytest.approx(originals[order[i]])))
        assert sorted(preview_values(dlg.grid, 'A').values()) == pytest.approx(sorted(original_a), rel=1e-12)
        dlg.reject()
        assert [t.to_dict() for t in project.targets] == before
        dlg.deleteLater()
        dlg = WorkbookPreviewDialog(window)
        dlg.blocks.setCurrentIndex(3)
        dlg.show()
        grid = dlg.grid
        grid.selectColumn(3)
        QTest.keyClick(grid, Qt.Key.Key_Delete)
        assert grid.columnCount() == 3
        # A concurrent annotation belongs to the current project and must survive acceptance.
        panel = blocks[2].panel
        panel.collection['test_parallel_note'] = 'new'
        dlg.blocks.setCurrentIndex(0)
        grid = dlg.grid
        headers = {grid.item(3, c).text().partition('(')[0]: c for c in range(grid.columnCount())
                   if grid.item(3, c)}
        point_id = panel.point_table['row_order'][0]
        point = next(p for s in panel.series for p in s.points if p.point_id == point_id)
        exported_row = next(r for r, v in preview_values(grid, 'Gs').items()
                            if v == pytest.approx(point.y_value * 1e6, rel=1e-12))
        error_cell = grid.item(exported_row, headers['Gs-error'])
        assert error_cell is None or error_cell.text() == ''
        dlg.accept()
        assert dlg.result() == QDialog.DialogCode.Accepted
        assert panel.collection['test_parallel_note'] == 'new'
        assert all(p.error is None for s in panel.series for p in s.points)
        public = list(visible_blocks(project))
        assert 'error' not in public[2].fields and len(public[2].rows) == 10
    finally:
        dlg.deleteLater()
        window.project._session_undo.close()
        window.hide()
        window.deleteLater()


def test_04_project9_table_and_figure_keep_distinct_identities():
    from copy import copy
    from app.workbench.project_store import load_project
    from app.workbench.history import verify_history
    from app.tables.table_merge import continuation_root

    source = project9_source()
    with zipfile.ZipFile(source) as archive:
        original = json.loads(archive.read('manifest.json'))
    restored = load_project(source)
    table = restored.targets[0]
    assert table.figure_no == table.figure_schema.figure_no == 'Table 3'
    assert table.caption.startswith('Table 3. Physiological parameters')
    def readings(cells):
        return [(c['row'], c['col'], c.get('input_text', c.get('text')), c.get('manual_edit'))
                for c in cells]
    assert readings(table.table_cells) == readings(original['targets'][0]['table_cells'])
    assert [row.figure_no for row in restored.targets[1:]] == ['Fig. 3', 'Fig. 3', 'Fig. 4']
    assert verify_history(restored)['valid']
    second, third, unrelated = (copy(table) for _ in range(3))
    second.target_id, third.target_id, unrelated.target_id = 'part-2', 'part-3', 'other'
    second.merged_into = table.target_id
    unrelated.figure_no = 'Table 4'
    root, message = continuation_root([table, second, unrelated], third)
    assert root is table and not message
    unrelated.figure_no = 'Table 3'
    root, message = continuation_root([table, second, unrelated], third)
    assert root is None and '不唯一' in message


def test_05_project9_confirmed_crop_automatically_calibrates_and_extracts(tmp_path):
    import time
    from types import SimpleNamespace
    from app.core.config_manager import ConfigManager
    from app.gui.workbench_window import WorkbenchWindow
    from app.workbench.manual_stages import is_manual
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QPushButton, QLineEdit

    qt = QApplication.instance() or QApplication([])
    config = ConfigManager(Path.cwd()/'config/default.yaml', tmp_path/'settings.yaml')
    config.save_user_section('tasks.work_root', str(tmp_path))
    config.save_user_section('llm.enabled', False)
    win = WorkbenchWindow(SimpleNamespace(config=config, compute=ComputeManager('cpu')), automation=True)
    with zipfile.ZipFile(project9_source()) as z:
        pdf = tmp_path/'selection9.pdf'
        pdf.write_bytes(z.read('source.pdf'))
    win.open_document(pdf)
    win._project_file_path = tmp_path/'trial.sfeproj'
    page = win.doc_page
    page._goto(4)
    scale = page._view_dpi/72
    box = tuple(v*scale for v in (132.8892, 192.2913, 475.2168, 404.1792))
    errors = []

    def choose(action):
        def click():
            dialog = qt.activeModalWidget()
            try:
                buttons = {b.text(): b for b in dialog.findChildren(QPushButton) if b.isVisible()}
                assert set(buttons) == {'图', '表', '确认', '取消'}
                assert buttons['图'].isChecked() and dialog.findChild(QLineEdit).text() == '3'
                buttons[action].click()
            except BaseException as exc:
                errors.append(exc)
            finally:
                if dialog.isVisible():
                    dialog.reject()
        QTimer.singleShot(0, click)
        page._on_rubber(*box)
        if errors:
            raise errors[0]

    try:
        choose('取消')
        assert not win.project.targets and not win._operation_status.tasks
        choose('确认')
        deadline = time.monotonic() + 70
        while not win.project.targets and time.monotonic() < deadline:
            qt.processEvents()
            QTest.qWait(25)
        assert win.project.targets, win.statusBar().currentMessage()
        target, = win.project.targets
        panel, = target.panels
        assert target.figure_no == 'Fig. 3' and target.extraction_mode == 'auto'
        assert not is_manual(target, panel, 'calibration') and not is_manual(target, panel, 'points')
        assert [t.text for t in sorted(panel.group('x').ticks, key=lambda t:t.pixel)] == ['Control', 'eCO2', 'eO3']
        assert sorted(t.value for t in panel.group('y').ticks) == [0, 10, 20, 30, 40]
        assert sorted(p.x_value for s in panel.series for p in s.points) == [0]*3 + [1]*3 + [2]*3
    finally:
        win.hide()
        win._document.close()
        win.project._session_undo.close()
        win.deleteLater()
        qt.processEvents()


def test_06_project9_escape_stops_displayed_worker_only(monkeypatch):
    import multiprocessing
    import pytest
    import time
    from threading import Event, Thread
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QWidget
    from app.gui.operation_status import OperationStatus
    from app.gui.widgets.operation_wait_view import OperationWaitView
    from app.core.task_feedback import TaskCancelled, interruptible_call
    from app.core.task_feedback import task_feedback
    from app.workbench.engine import WorkbenchEngine
    from app.workbench.models import ExtractionTarget, Panel, Series
    from app.legends.legend_detector import LegendDetector, LegendParser
    from types import SimpleNamespace
    import numpy as np

    qt = QApplication.instance() or QApplication([])
    surface = QWidget()
    status = OperationStatus(surface)
    view = OperationWaitView(surface, status)
    status.changed.connect(view.setText)
    surface.show()
    other = status.begin('另一子图', exclusive=False)
    token = status.begin('测试图例', exclusive=True)
    status.tasks[token].started_at -= 3
    view.refresh()
    stopped = Event()
    status.set_cancel(token, stopped.set)
    previous = {p.pid for p in multiprocessing.active_children()}
    done = Event()
    commits = []
    def waiting():
        try:
            interruptible_call(time.sleep, 20)
            commits.append('late')
        finally:
            done.set()
    thread = Thread(target=status.worker(token, waiting))
    thread.start()
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline and not any(p.pid not in previous for p in multiprocessing.active_children()):
        time.sleep(.02)
    assert any(p.pid not in previous for p in multiprocessing.active_children())
    QTest.keyClick(surface, Qt.Key_Escape)
    qt.processEvents()
    assert stopped.is_set() and token not in status.tasks and other in status.tasks
    assert done.wait(2) and not commits and {p.pid for p in multiprocessing.active_children()} == previous
    sync = status.begin('正在按图例重命名系列', exclusive=False, synchronous=True)
    control = status.tasks[sync].control
    status.tasks[sync].started_at -= 3
    view.refresh()
    def post_escape():
        time.sleep(.20)
        QCoreApplication.postEvent(surface, QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    panel = Panel(series=[Series(name='Series 1')])
    target = ExtractionTarget(panels=[panel])
    before = target.to_dict()
    engine = WorkbenchEngine()
    engine.document = object()
    engine._llm_config_provider = lambda: {'enabled': True}
    monkeypatch.setattr(engine, '_build_analysis_image', lambda _: np.zeros((30, 60, 3), np.uint8))
    monkeypatch.setattr(engine, '_pdf_text_items', lambda *_: [object(), object()])
    monkeypatch.setattr(LegendDetector, 'detect', lambda *_: (0, 0, 60, 30))
    monkeypatch.setattr(LegendParser, 'parse', lambda *_: [SimpleNamespace(name='control', color_bgr=(0,0,0))])
    monkeypatch.setattr('app.semantics.semantic_layer.run_semantic_task',
                        lambda *_: interruptible_call(time.sleep, 20))
    Thread(target=post_escape, daemon=True).start()
    with control.active(), task_feedback(view.repaint_if_due, view.run_work), pytest.raises(TaskCancelled):
        engine.apply_legend_selection(target, 1, (0,0,60,30), panel=panel)
    assert target.to_dict() == before
    assert sync not in status.tasks and other in status.tasks
    assert {p.pid for p in multiprocessing.active_children()} == previous
    status.finish(other)
    surface.hide()


LABELS = ['Control', 'eCO2', 'eO3']


@pytest.fixture(scope='module')
def original_crops(tmp_path_factory):
    model_root = Path.home() / '.paddleocr/whl'
    for model in ('det/en/en_PP-OCRv3_det_infer', 'rec/en/en_PP-OCRv4_rec_infer',
                  'cls/ch_ppocr_mobile_v2.0_cls_infer'):
        assert all((model_root / model / f'inference.{ext}').is_file() for ext in ('pdmodel', 'pdiparams'))
    with zipfile.ZipFile(project9_source()) as saved:
        events = json.loads(saved.read('manifest.json'))['operation_history']['events']
        pdf = tmp_path_factory.mktemp('calibration9') / 'source.pdf'
        pdf.write_bytes(saved.read('source.pdf'))
    engine = WorkbenchEngine(ocr_provider=lambda: PaddleOCREngine(ComputeManager('cpu')))
    engine.load_document(pdf)
    yield engine, events
    engine.document.close()


@pytest.mark.parametrize('sequence,x_pixels,y_pixels,y_values,bar_centers', [
    (20, (267, 600, 933), (688, 535, 381, 228, 74), (0, 10, 20, 30, 40),
     (178, 267, 359, 510, 601, 693, 844, 933, 1025)),
    (36, (313, 646.5, 978.5), (736, 583, 429, 276, 122), (0, 10, 20, 30, 40),
     (224, 313, 405, 556, 647, 739, 890, 979, 1071)),
    (75, (318.5, 657.5, 995), (857, 614, 371, 128), (0, .2, .4, .6),
     (228, 319, 412, 566, 657, 750, 904, 997, 1088)),
], ids=['fig3-tight', 'fig3-full', 'fig4-full'])
def test_project9_original_axes_and_bar_ownership(original_crops, sequence, x_pixels, y_pixels,
                                                  y_values, bar_centers):
    engine, events = original_crops
    original = events[sequence - 1]['details']['automatic_result']
    target = ExtractionTarget(page_no=original['page_no'], bbox_pt=tuple(original['bbox_pt']),
                              analysis_dpi=original['analysis_dpi'], chart_type=original['chart_type'])
    engine.analyze_target(target)
    assert len(target.panels) == 1
    panel = target.panels[0]
    x = sorted(panel.group('x').ticks, key=lambda t: t.pixel) if panel.group('x') else []
    y = sorted(panel.group('y').ticks, key=lambda t: -t.pixel) if panel.group('y') else []
    bars = sorted((p.pixel_x, p.x_value, s.series_id, s.axis_group_id)
                  for s in panel.series for p in s.points)
    print(sequence, 'plot', panel.plot_bbox_analysis, 'X', [(t.text, t.pixel) for t in x],
          'Y', [(t.text, t.pixel) for t in y], 'bars', [(int(px), xv) for px, xv, *_ in bars])
    assert [t.text for t in x] == LABELS
    assert [t.pixel for t in x] == pytest.approx(x_pixels, abs=3.5)
    assert [t.value for t in y] == pytest.approx(y_values)
    assert [t.pixel for t in y] == pytest.approx(y_pixels, abs=3.5)
    assert panel.plot_bbox_analysis[3] == pytest.approx(y_pixels[0], abs=3.5)
    assert [p[0] for p in bars] == pytest.approx(bar_centers, abs=4)
    assert [p[1] for p in bars] == [0, 0, 0, 1, 1, 1, 2, 2, 2]
    series = [p[2] for p in bars]
    assert len(set(series[:3])) == 3 and series[:3] == series[3:6] == series[6:]
    assert {p[3] for p in bars} == {panel.group('y').group_id}
