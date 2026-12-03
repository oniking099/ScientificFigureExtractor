from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTableWidgetSelectionRange

from app.gui.workbench_window import WorkbenchWindow
from app.workbench.project_store import load_project, save_project_pair


ARCHIVE = Path(__file__).resolve().parents[1] / '测试产物/开发回归/20261031_T1_R13'


def test_empty_and_duplicate_chart_targets_remain_navigable(tmp_path):
    from shutil import copyfile

    app = QApplication.instance() or QApplication([])
    folder = Path(r'D:\project\ACP文献\工程文件\高亮标记邓')
    original = next(folder.glob('2026-48 *.sfeproj'), None)
    if original is None:
        pytest.skip('需要本机保存的工程 48')
    path = tmp_path / original.name
    copyfile(original, path)
    options = {'llm.enabled': False, 'llm_verify.enabled': False}
    config = SimpleNamespace(get=options.get, resolve_path=lambda _: tmp_path / 'work')
    win = WorkbenchWindow(SimpleNamespace(config=config, compute=None), automation=True)
    win.load_project_file(path)
    try:
        targets = win.project.targets
        assert [len(t.panels) for t in targets] == [0, 0, 1, 1, 1, 1]
        saved_series = [deepcopy(t.panels[0].series) for t in targets[2:]]
        win.target_list.setCurrentRow(1)
        win._goto_step(6)
        assert not win.stack.isHidden()
        selector = win.stack.currentWidget().panel_selector
        assert selector.count() == 6 and selector.currentIndex() == 1
        assert '无子图' in selector.currentText()
        win._capture_project_view()
        state = deepcopy(win.project.view_state)
        assert state['stage'] == 'points' and state['target_id'] == targets[1].target_id
        for index, target in enumerate(targets):
            selector = win.stack.currentWidget().panel_selector
            selector.setCurrentIndex(index)
            assert win._active_target is target and win.target_list.currentRow() == index
            assert f'目标 {index+1}' in win.target_list.currentItem().text()
            if target.panels:
                assert win.stack.currentWidget() is win.points_page
                assert win.points_page._panel is target.panels[0]
            else:
                assert win._current_panel() is None and not win.stack.isHidden()
        win._restore_project_stage(state)
        assert win.stack.currentWidget().panel_selector.currentIndex() == 1
        win._goto_step(4)
        win.stack.currentWidget().panel_selector.setCurrentIndex(4)
        assert win.axis_page._panel is targets[4].panels[0]
        win._goto_step(2)
        assert win.target_list.currentItem().data(Qt.UserRole + 1) == targets[4].panels[0].panel_id
        assert [t.panels[0].series for t in targets[2:]] == saved_series
        # An unfinished manual calibration may still have retained points.
        panel = targets[4].panels[0]
        panel.calibration_mode = 'manual'
        panel.axis_groups[0].model_params.clear()
        win._goto_step(6)
        assert win.stack.currentWidget() is win.points_page and win.points_page._panel is panel
        assert win.points_page.panel_selector.isEnabled() and not win.points_page.btn_add.isEnabled()
        win.points_page.panel_selector.setCurrentIndex(5)
        assert win.points_page._target is targets[5] and win.points_page.btn_add.isEnabled()
    finally:
        win._document.close()
        win.deleteLater()


@pytest.fixture
def saved(tmp_path):
    app = QApplication.instance() or QApplication([])
    paths = list(ARCHIVE.glob('2026-8 *.sfeproj'))
    if not paths:
        pytest.skip('Requires the archived 19:04 project 8')
    config = SimpleNamespace(get={}.get, resolve_path=lambda value: tmp_path/'work')
    win = WorkbenchWindow(SimpleNamespace(config=config, compute=None))
    win.load_project_file(paths[0])
    yield win
    win._document.close()
    win.deleteLater()


def test_open_saved_project_switch_table_graph_and_restore_table(saved,tmp_path):
    win = saved
    table, chart = win.project.targets
    before = deepcopy([p.to_dict() for p in chart.panels])
    selector = win.points_page.panel_selector
    assert selector.count()==3 and selector.currentIndex()==1
    assert '表 T1' in selector.itemText(0)
    selector.setCurrentIndex(0)
    assert win.stack.currentWidget() is win.table_page and win.table_page.target is table
    assert win.table_page.grid.rowCount()==10
    win.table_page.panel_selector.setCurrentIndex(2)
    assert win.points_page._panel is chart.panels[1]
    assert win.target_list.currentItem().data(Qt.UserRole + 1) == chart.panels[1].panel_id
    win._goto_step(4)
    assert win.axis_page.panel_selector.currentIndex()==2
    win.axis_page.panel_selector.setCurrentIndex(0)
    assert win._active_target is table and win.target_list.currentRow()==0
    path = tmp_path / "迁移副本 renamed.sfeproj"
    grid = win.table_page.grid
    grid.setCurrentCell(3, 2)
    grid.setRangeSelected(QTableWidgetSelectionRange(2, 1, 4, 3), True)
    win.doc_page.viewer.zoom_to(1.75)
    win.btn_toggle_refs.setChecked(True)
    win._project_file_path = path
    assert win._save_project()
    win.load_project_file(path)
    assert win.stack.currentWidget() is win.table_page
    assert win.table_page.panel_selector.currentIndex()==0 and win.table_page.panel_selector.count()==3
    assert win.target_list.currentRow()==0
    assert path.with_suffix(".xlsx").is_file() and win._project_file_path == path
    assert (grid.currentRow(), grid.currentColumn()) == (3, 2)
    assert {(i.row(), i.column()) for i in grid.selectedIndexes()} == {
        (r, c) for r in range(2, 5) for c in range(1, 4)}
    assert win.doc_page.viewer.current_zoom() == pytest.approx(1.75)
    assert win.btn_toggle_refs.isChecked() and not win.doc_page.isHidden()
    assert [p.to_dict() for p in win.project.targets[1].panels] == before


def test_axis_names_and_manual_header_from_saved_evidence(saved):
    table,chart=saved.project.targets
    a,b=chart.panels
    assert a.group('y').label == 'Relative Asat'
    assert b.group('y').label == 'Relative gs'
    assert [(p.group('x').label,p.group('x').unit.replace('−','-')) for p in (a,b)] == [('POD1','mmol m-2')]*2
    page=saved.points_page
    assert page.table.horizontalHeaderItem(page._table_fields.index('y_value')).text()=='Asat'
    assert 'mmol' in page.table.horizontalHeaderItem(page._table_fields.index('x_value')).text()
    page.panel_selector.setCurrentIndex(2)
    assert page.table.horizontalHeaderItem(page._table_fields.index('y_value')).text() == 'Relative gs'
    before = load_project(next(ARCHIVE.glob('*.sfeproj'))).targets[1]
    for old, current in zip(before.panels, chart.panels, strict=True):
        assert old.point_table == current.point_table and old.series == current.series
        for g1, g2 in zip(old.axis_groups, current.axis_groups, strict=True):
            assert g1.ticks == g2.ticks and g1.model_params == g2.model_params


def test_table_selection_columns_and_persistence(saved,tmp_path):
    win=saved
    table,chart=win.project.targets
    chart_before=deepcopy(chart.to_dict())
    win._open_target(0)
    page=win.table_page
    assert page.grid.selectionBehavior()==page.grid.SelectionBehavior.SelectItems
    assert type(page.grid.itemDelegate()) is type(win.points_page.table.itemDelegate())
    assert page.grid.isRowHidden(0) and page.grid.horizontalHeaderItem(1).text() == ''
    page.grid.setCurrentCell(2,2)
    QTest.keyClick(page.grid,Qt.Key_Delete)
    assert page.grid.item(2,2).text()=='' and page.grid.item(2,3).text()!=''
    page.insert_column(2,'记录')
    page.grid.item(1,2).setText('人工')
    page.grid.item(2,2).setText('42.5')
    page.grid.horizontalHeader().moveSection(2,0)
    assert page.grid.item(1,0).text()=='人工'
    page.rename_column(0,'核对记录')
    path,book=save_project_pair(win.project,tmp_path/'table.sfeproj')
    restored=load_project(path)
    assert restored.targets[1].to_dict()==chart_before
    page.load_target(restored.targets[0])
    assert page.grid.item(0,0).text()=='核对记录' and page.grid.item(1,0).text()=='人工'
    wb=load_workbook(book,read_only=True)
    assert wb.active['A1'].value=='核对记录' and wb.active['A2'].value=='人工'
    assert wb.active['A3'].value == 42.5 and wb.active['A3'].data_type == 'n'
    wb.close()
    page.delete_column(0)
    assert page.grid.columnCount()==6


def test_delete_all_columns_and_rebuild_after_save(saved, tmp_path):
    saved._open_target(0)
    page = saved.table_page
    rows = page.grid.rowCount()
    while page.grid.columnCount():
        page.delete_column(0)
    path = tmp_path/'empty.sfeproj'
    saved._project_file_path = path
    assert saved._save_project()
    saved.load_project_file(path)
    saved._open_target(0)
    assert page.grid.columnCount() == 0 and page.grid.rowCount() == rows
    assert not page.add_first_column.isHidden()
    page.insert_column(0, '人工记录')
    assert page.grid.rowCount() == rows
    page.grid.item(rows-1, 0).setText('最后一行')
    assert any(c['text'] == '最后一行' for c in saved.project.targets[0].table_cells)


def test_keep_metric_after_moving_its_error_to_first_column(saved):
    saved._open_target(0)
    page = saved.table_page
    expected = [page.grid.item(r,3).text() for r in range(1,page.grid.rowCount())]
    page.grid.horizontalHeader().moveSection(3,0)
    page.rename_column(3, 'A (µmol m−2 s−1)')
    page.grid.selectColumn(3)
    page.keep_columns()
    assert page.grid.columnCount() == 4
    assert [page.grid.item(r,0).text() for r in range(1,page.grid.rowCount())] == expected
    assert next(c['text'] for c in page.target.table_cells if c['row'] == c['col'] == 0).startswith('A-error')


def test_axis_title_requires_consistent_evidence():
    from app.workbench.bitmap_semantics import _caption_title, _document_unit
    tokens = {'Relative', 'Asat', 'gs'}
    assert not _caption_title(["Relative A. 'sat", 'Relative gs'], tokens)
    assert not _caption_title(["Relative A. 'sat", ''], tokens)
    assert not _document_unit('POD1', 'POD, (mmol m2)', '1 mmol m−2 for POD10')


def test_new_figure_from_real_pdf_and_local_ocr(tmp_path):
    from app.core.compute_manager import ComputeManager
    from app.ocr.ocr_engine import get_ocr_engine
    from app.workbench.engine import WorkbenchEngine
    from app.workbench.project_store import materialize_project_source

    paths = list(ARCHIVE.glob('*.sfeproj'))
    cache = Path.home() / '.paddleocr/whl'
    models = ('det/en/en_PP-OCRv3_det_infer', 'rec/en/en_PP-OCRv4_rec_infer',
              'cls/ch_ppocr_mobile_v2.0_cls_infer')
    if not paths or any(not (cache / model / 'inference.pdmodel').is_file() for model in models):
        pytest.skip('Requires the local project 8 and cached English OCR models')
    original = load_project(paths[0])
    engine = WorkbenchEngine(lambda: get_ocr_engine(ComputeManager('cpu'), {}))
    document = engine.load_document(materialize_project_source(original, tmp_path))
    try:
        chart = original.targets[1]
        fresh = engine.create_manual_target(chart.page_no, chart.bbox_pt)
        fresh.analysis_dpi = chart.analysis_dpi
        engine.analyze_target(fresh)
        assert [(p.group('y').label, p.group('x').label, p.group('x').unit)
                for p in fresh.panels] == [('Relative Asat', 'POD1', 'mmol m-2'),
                                            ('Relative gs', 'POD1', 'mmol m-2')]
    finally:
        document.close()
