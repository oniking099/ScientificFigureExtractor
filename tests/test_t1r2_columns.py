"""Developer checks for unrestricted panel-local column removal/order and paired save."""
import copy
from contextlib import nullcontext

import pytest
from openpyxl import load_workbook
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from app.gui.workbench_window import WorkbenchWindow
from app.workbench.models import WorkbenchProject
from app.workbench.project_store import load_project
from app.io.exporter import export_paper_workbook
from test_v4_review_b07_manual import make_page, panel_with_series
from test_t1_columns import insert


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def visual_fields(page):
    h = page.table.horizontalHeader()
    return [page._field_at(h.logicalIndex(i)) for i in range(h.count())]


def delete(page, field):
    column = page._table_fields.index(field)
    def choose():
        menu = QApplication.activePopupWidget()
        actions = [a for a in menu.actions() if a.text() == "删除列"]
        if not actions:
            menu.close()
            return
        QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(actions[0]).center())
    h = page.table.horizontalHeader()
    QTimer.singleShot(0, choose)
    h.customContextMenuRequested.emit(QPoint(h.sectionViewportPosition(column)+5, 8))
    assert field not in page._table_fields, "right-click must allow removal of any column"


@pytest.mark.parametrize("mode", ["manual", "auto"])
@pytest.mark.parametrize("field", ["series", "x_value", "y_value", "error"])
def test_delete_core_column_preserves_remaining_edits_and_never_resurrects(qapp, mode, field):
    panel = panel_with_series(); page = make_page(panel); page._target.extraction_mode = mode
    before = copy.deepcopy([g.to_dict() for g in panel.axis_groups])
    delete(page, field)
    remaining = "x_value" if field == "y_value" else "y_value"
    page.table.item(0, page._table_fields.index(remaining)).setText("215.123456789")
    assert getattr(panel.series[0].points[0], remaining) == pytest.approx(215.123456789, abs=1e-11)
    page._select_point_row(panel.series[0], panel.series[0].points[0])
    page._toggle_mode(); page._toggle_mode()
    assert field not in page._table_fields
    assert [g.to_dict() for g in panel.axis_groups] == before
    page.close()


def test_delete_every_column_keeps_empty_table_and_allows_new_column(qapp, monkeypatch):
    panel = panel_with_series(); page = make_page(panel)
    original = copy.deepcopy([s.to_dict() for s in panel.series])
    for field in list(page._table_fields):
        delete(page, field)
    page._redraw(); page._reload_table()
    page._select_point_row(panel.series[0], panel.series[0].points[0])
    assert page.table.columnCount() == 0
    assert [s.to_dict() for s in panel.series] == original
    # The empty header/table still offers insertion; no deleted field is revived.
    from PySide6.QtWidgets import QInputDialog
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("新列", True))
    page._insert_table_column(-1, "right")
    assert page.table.columnCount() == 1
    assert page.table.horizontalHeaderItem(0).text() == "新列"
    page.table.item(0, 0).setText("001")
    assert list(panel.series[0].points[0].extra["table_values"].values()) == ["001"]
    page.close()


@pytest.mark.parametrize("mode", ["manual", "auto"])
def test_first_column_moves_last_insert_obeys_visual_order_and_survives_reload(qapp, monkeypatch, mode):
    page = make_page(panel_with_series()); page._target.extraction_mode = mode
    h = page.table.horizontalHeader()
    assert h.sectionsMovable(), "users must be able to drag any header"
    h.moveSection(0, h.count()-1)
    assert visual_fields(page) == ["x_value", "y_value", "error", "series"]
    page._reload_table()
    assert visual_fields(page) == ["x_value", "y_value", "error", "series"]
    insert(page, page._table_fields.index("series"), "左", "备注", monkeypatch)
    custom = next(f for f in page._table_fields if f.startswith("custom:"))
    assert visual_fields(page) == ["x_value", "y_value", "error", custom, "series"]
    page.table.item(0, page._table_fields.index(custom)).setText("=1+1")
    delete(page, "y_value")
    page.table.item(0, page._table_fields.index("error")).setText("7")
    assert page._panel.series[0].points[0].error == 7
    assert page.table.item(0, page._table_fields.index(custom)).text() == "=1+1"
    page.close()


def test_click_save_updates_existing_xlsx_and_reopens_same_order(qapp, monkeypatch, tmp_path):
    page = make_page(panel_with_series())
    paper = tmp_path / "paper.pdf"
    import fitz
    doc = fitz.open(); doc.new_page(); doc.save(paper); doc.close()
    project = WorkbenchProject(document_path=str(paper), targets=[page._target])
    path = tmp_path / "paper.sfeproj"
    class Window:
        _project_file_path = path
        def _log_correction_snapshot(self): pass
        def _capture_project_view(self): pass
        def _busy(self, text): return nullcontext()
        def statusBar(self): return type("Status", (), {"showMessage": lambda *a: None})()
    window = Window(); window.project = project
    assert WorkbenchWindow._save_project(window)
    original = path.with_suffix(".xlsx").read_bytes()
    h = page.table.horizontalHeader(); h.moveSection(0, h.count()-1)
    delete(page, "y_value")
    insert(page, page._table_fields.index("series"), "左", "备注", monkeypatch)
    custom = next(f for f in page._table_fields if f.startswith("custom:"))
    page.table.item(0, page._table_fields.index(custom)).setText("001")
    assert WorkbenchWindow._save_project(window)
    assert path.with_suffix(".xlsx").read_bytes() != original
    loaded = load_project(path); restored = make_page(loaded.targets[0].panels[0])
    assert visual_fields(restored) == visual_fields(page)
    sheet = load_workbook(path.with_suffix(".xlsx")).active
    header = [c.value for c in sheet[4]]
    assert header.index("x") < header.index("备注") < header.index("treatment")
    assert not any(str(name).startswith("value (") for name in header)
    assert sheet.cell(5, header.index("备注")+1).value == "001"
    assert sheet.cell(5, header.index("x")+1).value == 200
    page.close(); restored.close()


def test_deleted_columns_are_blank_for_this_panel_only(qapp, tmp_path):
    panel = panel_with_series(); page = make_page(panel)
    other = panel_with_series(); other.label = "b"; page._target.panels.append(other)
    before = copy.deepcopy(other.to_dict())
    for field in ("series", "x_value", "y_value", "error"):
        delete(page, field)
    sheet = load_workbook(export_paper_workbook(WorkbenchProject(targets=[page._target]), tmp_path/"panels.xlsx")).active
    assert not any(cell.value is not None for row in sheet.iter_rows(min_row=5, max_row=6, min_col=4) for cell in row)
    assert any(cell.value == 3000 for row in sheet.iter_rows(min_row=7, max_row=8) for cell in row)
    assert other.to_dict() == before
    page.close()


def test_old_export_headers_cannot_relabel_reordered_values(qapp):
    from openpyxl import Workbook
    from app.io.exporter import build_user_sheet, collect_user_columns, preview_user_sheet
    from test_metric_units_flow import chart
    project=WorkbenchProject(targets=[chart('gs','mmol m-2 s-1',300,20)])
    old={'header':collect_user_columns(project)['header']}
    project.targets[0].panels[0].point_table={'order':['x_value','y_value','error','series']}
    desired=collect_user_columns(project)['header']
    sheet=build_user_sheet(Workbook(),project,old)
    assert [c.value for c in sheet[4]]==desired
    assert sheet.cell(5,desired.index('x')+1).value==1
    preview=preview_user_sheet(project)
    override={'header':list(preview['header']),'header_layout':preview['header_layout']}
    override['header'][desired.index('x')]='My time'
    sheet=build_user_sheet(Workbook(),project,override)
    assert sheet.cell(4,desired.index('x')+1).value=='My time'
    assert sheet.cell(5,desired.index('x')+1).value==1


@pytest.mark.parametrize('field',['series','factor:treatment'])
def test_deleting_one_of_two_identity_columns_preserves_the_other(qapp,field):
    from openpyxl import Workbook
    from app.io.exporter import build_user_sheet
    from app.workbench.figure_schema import FigureSchema
    page=make_page(panel_with_series())
    page._target.figure_schema=FigureSchema(experiment_factors=[{'name':'treatment','levels':['A','B']}])
    page._focus_mode=False;page._reload_table();delete(page,field)
    sheet=build_user_sheet(Workbook(),WorkbenchProject(targets=[page._target]))
    rows=list(sheet.iter_rows(min_row=5,values_only=True))
    assert 'A' in rows[0] and 'B' in rows[1]
    if field=='factor:treatment':
        assert 'treatment' not in [c.value for c in sheet[4]]
    page.close()


def test_same_alias_with_opposite_panel_orders_remains_panel_local(qapp):
    from openpyxl import Workbook
    from app.io.exporter import build_user_sheet
    panels=[panel_with_series(),panel_with_series()]
    panels[1].label='b'
    for p,order in zip(panels,[['x_value','y_value','error','series'],['y_value','x_value','error','series']]):
        p.point_table={'headers':{'x_value':'Time','y_value':'Value'},'order':order}
    page=make_page(panels[0]);page._target.panels=panels
    sheet=build_user_sheet(Workbook(),WorkbenchProject(targets=[page._target]))
    headers=[c.value for c in sheet[4]]
    def occupied(row,prefix):
        return [i for i,name in enumerate(headers) if str(name).startswith(prefix) and sheet.cell(row,i+1).value not in (None, "")]
    assert occupied(5,'Time')[0] < occupied(5,'Value')[0]
    assert occupied(7,'Time')[0] > occupied(7,'Value')[0]
    page.close()


@pytest.mark.parametrize('alias',[False,True])
def test_reviewed_projected_numeric_headers_keep_actual_output_units(alias):
    from openpyxl import Workbook
    from app.io.exporter import build_user_sheet, preview_user_sheet
    from test_metric_units_flow import chart
    project=WorkbenchProject(targets=[chart('gs','mmol m-2 s-1',300,20)])
    settings={'order':['x_value','y_value','error','series']}
    if alias:
        settings['headers']={'y_value':'My gs','error':'My SE'}
    project.targets[0].panels[0].point_table=settings
    preview=preview_user_sheet(project)
    preview['header'][2]='Measured gs (mmol m-2 s-1)'
    preview['header'][3]='Measured SE (mmol m-2 s-1)'
    sheet=build_user_sheet(Workbook(),project,preview)
    assert sheet.cell(5,3).value==pytest.approx(300000)
    assert sheet.cell(5,4).value==pytest.approx(20000)
    assert sheet.cell(4,3).value=='Measured gs (umol.m-2.s-1)'
    assert sheet.cell(4,4).value=='Measured SE (umol.m-2.s-1)'
