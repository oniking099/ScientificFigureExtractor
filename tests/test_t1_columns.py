"""Column ownership, persistence and Excel checks for T1; no desktop automation."""
import copy
import pytest
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog, QMenu
from openpyxl import load_workbook
from app.workbench.models import WorkbenchProject, Panel
from app.workbench.project_store import load_project, save_project
from app.workbench.history import start_history, verify_history
from app.io.exporter import export_paper_workbook
from tests.test_v4_review_b07_manual import make_page, panel_with_series

@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])

def names(page):
    return [page.table.horizontalHeaderItem(c).text() for c in range(page.table.columnCount())]

def rename(page, column, text, monkeypatch):
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: (text, True))
    page.table.horizontalHeader().sectionDoubleClicked.emit(column)


def test_metric_header_rename_updates_error_header_and_undo_together(qapp, monkeypatch, tmp_path):
    from app.gui.pages.points_page import _set_manual_error
    from app.workbench.session_undo import SessionUndo
    panel = panel_with_series()
    panel.point_table['headers'] = {'y_value': 'Pn(unit)', 'error': 'Pn-error'}
    page = make_page(panel)
    other = panel_with_series()
    for sample in (panel, other):
        _set_manual_error(sample.series[0].points[0], 2)
    page._target.panels.append(other)
    before = copy.deepcopy(other.to_dict())
    project = WorkbenchProject(targets=[page._target])
    page._history_project_provider = lambda: project
    undo = SessionUndo(project, dict, lambda: None)
    points = copy.deepcopy([s.to_dict() for s in panel.series])
    rename(page, 2, 'gs(moil.m-2.s-1)', monkeypatch)
    assert names(page)[2:4] == ['gs(moil.m-2.s-1)', 'gs-error']
    loaded = load_project(save_project(project, tmp_path/'names.sfeproj'))
    restored = make_page(loaded.targets[0].panels[0])
    assert names(restored)[2:4] == names(page)[2:4]
    assert [s.to_dict() for s in panel.series] == points and other.to_dict() == before
    undo.undo()
    page._reload_table()
    assert names(page)[2:4] == ['Pn(unit)', 'Pn-error']
    page.close()
    restored.close()


def test_factor_roles_preserve_explicitly_empty_x_and_point_fields(qapp, monkeypatch, tmp_path):
    from pathlib import Path
    from app.gui.pages.points_page import PointsPage
    from app.workbench.engine import WorkbenchEngine
    from app.workbench.project_store import save_project_pair
    folder = Path(__file__).parents[1]/'测试产物/人工验收/20261119_01_人工编辑联动与单误差/原始副本'
    project = load_project(next(folder.rglob('2026-81 *.sfeproj')))
    t = project.targets[0]
    expected = [(cultivar, str(day), treatment) for cultivar in ('Malviya dhan 36','Shivani')
                for day in (25,50,75) for treatment in ('FC','OP','NFC','NFC+','NFC++')]
    for index, panel in enumerate(t.panels):
        other = t.panels[1-index]
        before = copy.deepcopy(other.to_dict())
        page = PointsPage(WorkbenchEngine())
        page._target, page._panel = t,panel
        page._reload_table()
        date, treatment = [c['id'] for c in panel.point_table['custom_columns']]
        for field, label in (('series','品种'), (date,'DAT'), (treatment,'处理')):
            rename(page,page._table_fields.index(field),label,monkeypatch)
        series_col = page._table_fields.index('series')
        page._paste_point_cells([(row,series_col,values[0]) for row,values in enumerate(expected)])
        for row,(_,point) in enumerate(page._ordered_rows()):
            assert point.extra['manual_x_value'] is None and point.x_value is None
            assert tuple(point.extra['table_values'][k] for k in ('series',date,treatment)) == expected[row]
        assert other.to_dict() == before
        page.close()
    path,xlsx = save_project_pair(project,tmp_path/'fields.sfeproj')
    assert sum(p.extra['manual_x_value'] is None for panel in load_project(path).targets[0].panels
               for s in panel.series for p in s.points) == 60
    book = load_workbook(xlsx,read_only=True)
    try:
        rows = list(book.active.values)
        import re
        cols = [[i for i,v in enumerate(rows[3]) if re.fullmatch(name+r'(?: \(\d+\))?', str(v))]
                for name in ('品种','DAT','处理')]
        assert all(len(indices) == 2 for indices in cols)
        observed = [tuple(next((row[i] for i in indices if row[i] is not None), None)
                          for indices in cols) for row in rows[4:]]
        assert observed == expected*2
    finally:
        book.close()

def insert(page, column, side, text, monkeypatch):
    def choose():
        menu = QApplication.activePopupWidget()
        assert isinstance(menu, QMenu)
        matches = [a for a in menu.actions() if side in a.text()]
        assert len(matches) == 1, "header menu must offer left and right insertion"
        QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(matches[0]).center())
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: (text, True))
    header = page.table.horizontalHeader()
    QTimer.singleShot(0, choose)
    header.customContextMenuRequested.emit(QPoint(header.sectionViewportPosition(column)+5, 8))

@pytest.mark.parametrize("mode", ["manual", "auto"])
@pytest.mark.parametrize("focus", [True, False])
def test_header_rename_persists_and_never_changes_axis_or_points(qapp, monkeypatch, tmp_path, mode, focus):
    panel=panel_with_series(); page=make_page(panel); page._target.extraction_mode=mode
    page._focus_mode=focus; page._reload_table()
    axes=copy.deepcopy(panel.axis_groups); points=[p.to_dict() for s in panel.series for p in s.points]
    project=WorkbenchProject(targets=[page._target]); page._history_project_provider=lambda:project
    import fitz
    pdf=fitz.open();pdf.new_page()
    project.source_document_bytes=pdf.tobytes();project.source_document_name='test.pdf';pdf.close()
    start_history(project, "new_document")
    rename(page,1,"时间（天）",monkeypatch)
    assert names(page)[1]=="时间（天）", "double-click must rename the header"
    page._toggle_mode(); assert names(page)[1]=="时间（天）"
    loaded=load_project(save_project(project,tmp_path/'headers.sfeproj'))
    restored=make_page(loaded.targets[0].panels[0]); assert names(restored)[1]=="时间（天）"
    assert [g.to_dict() for g in panel.axis_groups]==[g.to_dict() for g in axes]
    assert [p.to_dict() for s in panel.series for p in s.points]==points
    assert verify_history(project)['valid']
    page.close(); restored.close()

@pytest.mark.parametrize("mode", ["manual", "auto"])
@pytest.mark.parametrize("focus", [True, False])
def test_inserted_columns_keep_values_bound_to_points_after_sort_and_numeric_edit(qapp,monkeypatch,tmp_path,mode,focus):
    panel=panel_with_series();page=make_page(panel);page._target.extraction_mode=mode
    page._focus_mode=focus;page._reload_table(); a,b=[s.points[0] for s in panel.series]
    insert(page,0,"左","备注",monkeypatch)
    assert names(page)[:4]==["备注","系列","X","Y"], "insert before the first column"
    page.table.item(0,0).setText("001")
    page.table.item(1,0).setText("=1+1")
    insert(page,3,"右","批次",monkeypatch)
    assert names(page)[:5]==["备注","系列","X","Y","批次"]
    page.table.item(0,4).setText("A")
    page.table.item(0,3).setText("215.123456789")
    assert a.y_value==pytest.approx(215.123456789,abs=1e-11) and b.y_value==3000
    page.table.item(0,2).setText("400")
    assert [page.table.item(r,0).text() for r in range(2)]==["=1+1","001"]
    assert page.table.item(1,4).text()=="A"
    page.table.item(1,5).setText("7")
    assert a.error==7 and b.error is None
    project=load_project(save_project(WorkbenchProject(targets=[page._target]),tmp_path/'columns.sfeproj'))
    restored=make_page(project.targets[0].panels[0])
    assert names(restored)[:5]==["备注","系列","X","Y","批次"]
    assert [restored.table.item(r,0).text() for r in range(2)]==["=1+1","001"]
    assert restored.table.item(1,4).text()=="A"
    page.close();restored.close()

def test_invalid_or_cancelled_header_operations_are_atomic(qapp,monkeypatch):
    page=make_page(panel_with_series());before=copy.deepcopy(page._panel.to_dict());original=names(page)
    rename(page,1,"  ",monkeypatch)
    insert(page,1,"右","  ",monkeypatch)
    monkeypatch.setattr(QInputDialog,"getText",lambda *a,**k:("ignored",False))
    page.table.horizontalHeader().sectionDoubleClicked.emit(1)
    assert names(page)==original and page._panel.to_dict()==before
    page.close()


def test_real_89_suggested_and_literal_duplicate_column_names(qapp, monkeypatch, tmp_path):
    from pathlib import Path
    from app.gui.pages.points_page import PointsPage
    from app.workbench.engine import WorkbenchEngine
    from app.workbench.project_store import save_project_pair

    folder = Path(__file__).parents[1] / '测试产物/人工验收/20261120_02_工程89取点联动/原始副本'
    project = load_project(next(folder.glob('2026-89 *.sfeproj')))
    target = project.targets[0]
    panel = target.panels[2]
    page = PointsPage(WorkbenchEngine())
    page._target, page._panel = target, panel
    page._history_project_provider = lambda: project
    page._reload_table()
    axes = [g.to_dict() for g in panel.axis_groups]
    observations = [(q.point_id,q.pixel_x,q.pixel_y,q.x_value,q.y_value,q.error)
                    for s in panel.series for q in s.points]
    other = target.panels[0].to_dict()

    suggested = []
    def accept(*args, **kwargs):
        default = kwargs.get('text', '')
        suggested.append(default)
        return default, True
    monkeypatch.setattr(QInputDialog, 'getText', accept)
    for _ in range(3):
        page._insert_table_column(page._table_fields.index('x_value'), 'left')
    assert suggested == ['系列','系列1','系列2']
    customs = [c['id'] for c in panel.point_table['custom_columns']]
    assert [page.table.horizontalHeaderItem(page._table_fields.index(f)).text() for f in customs] == suggested
    rename(page, page._table_fields.index(customs[0]), '时间', monkeypatch)
    rename(page, page._table_fields.index(customs[1]), '时间', monkeypatch)
    monkeypatch.setattr(QInputDialog, 'getText', lambda *args, **kwargs: ('时间', True))
    page._insert_table_column(page._table_fields.index('x_value'), 'right')
    fields = [customs[0],customs[1],panel.point_table['custom_columns'][-1]['id']]
    assert len(set(fields)) == 3 and names(page).count('时间') == 3
    point = page._ordered_rows()[0][1]
    literals = ('001', '=2+2', ' 早晨 ')
    for field, value in zip(fields, literals):
        page.table.item(0,page._table_fields.index(field)).setText(value)
    assert [point.extra['table_values'][f] for f in fields] == list(literals)
    assert observations == [(q.point_id,q.pixel_x,q.pixel_y,q.x_value,q.y_value,q.error)
                            for s in panel.series for q in s.points]
    assert axes == [g.to_dict() for g in panel.axis_groups]
    assert target.panels[0].to_dict() == other
    saved, workbook = save_project_pair(project, tmp_path/'同名列.sfeproj')
    restored = load_project(saved).targets[0].panels[2]
    assert restored.point_table == panel.point_table
    q = next(p for s in restored.series for p in s.points if p.point_id == point.point_id)
    assert [q.extra['table_values'][f] for f in fields] == list(literals)
    book = load_workbook(workbook)
    sheet = book.active
    columns = [c.column for c in sheet[4] if c.value == '时间']
    assert len(columns) == 3
    row = next(c.row for cells in sheet.iter_rows(min_row=5) for c in cells
               if c.comment and 'point_id=' + point.point_id in c.comment.text)
    assert [sheet.cell(row, col).value for col in columns] == list(literals)
    assert sheet.cell(row, columns[1]).data_type == 's'
    book.close()
    page.close()

def test_excel_keeps_panel_scoped_headers_custom_values_and_other_panels(qapp,monkeypatch,tmp_path):
    panel=panel_with_series();page=make_page(panel)
    other=panel_with_series();other.label='b';page._target.panels.append(other)
    rename(page,1,'时间',monkeypatch);rename(page,2,'测量值',monkeypatch)
    insert(page,2,'左','备注',monkeypatch)
    assert names(page)[:4]==['系列','时间','备注','测量值']
    page.table.item(0,2).setText('001');page.table.item(1,2).setText('=1+1')
    project=load_project(save_project(WorkbenchProject(targets=[page._target]),tmp_path/'export.sfeproj'))
    path=export_paper_workbook(project,tmp_path/'export.xlsx');book=load_workbook(path)
    sheet=book['Sheet1'];header=[c.value for c in sheet[4]]
    metrics=[i+1 for i,name in enumerate(header) if str(name).startswith('测量值')]
    assert '时间' in header and len(metrics)==2 and '备注' in header
    assert header.index('备注')+2==metrics[0]
    assert all('单位待确认' in header[i-1] for i in metrics)
    ix,ic=[header.index(s)+1 for s in ('时间','备注')]
    assert [(sheet.cell(r,ix).value,sheet.cell(r,ic).value) for r in (5,6)]==[(200,'001'),(300,'=1+1')]
    assert [[sheet.cell(r,c).value for c in metrics] for r in (5,6)]==[[200,None],[None,3000]]
    assert sheet.cell(6,ic).data_type=='s', 'custom text must not become an Excel formula'
    assert all(sheet.cell(r,ic).value is None for r in (7,8))
    raw_x=header.index('x')+1
    assert [sheet.cell(r,raw_x).value for r in (7,8)]==[200,300]
    assert all(sheet.cell(r,ix).value is None for r in (7,8))
    assert project.targets[0].panels[1].to_dict()==other.to_dict()
    page.close()

def test_custom_cell_edit_preserves_point_during_automatic_reextract(qapp,monkeypatch):
    import numpy as np
    from app.workbench.engine import WorkbenchEngine
    from app.workbench.models import Series, DataPoint
    panel=panel_with_series();page=make_page(panel);original=panel.series[0].points[0]
    insert(page,1,'左','备注',monkeypatch);page.table.item(0,1).setText('人工备注')
    engine=WorkbenchEngine()
    monkeypatch.setattr(engine,'_pdf_text_items',lambda *a:[object()]*3)
    monkeypatch.setattr(engine._axis_detector,'detect',lambda *a:None)
    def parse(crop,candidate,*args):
        candidate.series=[Series(name='A',points=[DataPoint(pixel_x=210,pixel_y=210)])]
        return True
    monkeypatch.setattr(engine,'_parse_panel_points',parse)
    assert engine._reextract_panel(page._target,panel,np.zeros((800,1000,3),np.uint8))
    point=next((p for s in panel.series for p in s.points if p.point_id==original.point_id),None)
    assert point is not None, 'automatic extraction must not discard a manually annotated point'
    assert (point.pixel_x,point.pixel_y,point.y_value)==(200,200,200)
    page._reload_table();assert page.table.item(0,1).text()=='人工备注'
    page.close()

def test_renamed_metric_unit_matches_converted_excel_values(qapp,monkeypatch,tmp_path):
    panel=panel_with_series();panel.series=panel.series[:1]
    y=panel.group('y','left');y.label='gs';y.unit='mmol m-2 s-1'
    point=panel.series[0].points[0];point.y_value=300;point.error=20
    # This test measures unit conversion of an explicitly entered scalar.
    # The shared legacy fixture also carries two unreviewed pixel endpoints.
    point.extra['manual_error_value'] = 20
    page=make_page(panel)
    rename(page,2,'My gs (mmol m-2 s-1)',monkeypatch)
    rename(page,3,'My error (mmol m-2 s-1)',monkeypatch)
    book=load_workbook(export_paper_workbook(WorkbenchProject(targets=[page._target]),tmp_path/'unit.xlsx'))
    sheet=book['Sheet1'];header=[c.value for c in sheet[4]]
    assert 'My gs(umol.m-2.s-1)' in header
    assert 'My error(umol.m-2.s-1)' in header
    assert sheet.cell(5,header.index('My gs(umol.m-2.s-1)')+1).value==pytest.approx(300000)
    assert sheet.cell(5,header.index('My error(umol.m-2.s-1)')+1).value==pytest.approx(20000)
    assert point.y_value==300 and point.error==20
    page.close()

def test_same_alias_does_not_merge_distinct_metric_identities(qapp,monkeypatch,tmp_path):
    from app.workbench.models import ExtractionTarget
    panels=[panel_with_series(),panel_with_series()]
    targets=[]
    for panel,label,value in zip(panels,['height','width'],[2,9]):
        panel.series=panel.series[:1];panel.group('y','left').label=label;panel.group('y','left').unit='cm'
        panel.series[0].points[0].y_value=value
        page=make_page(panel);rename(page,2,'Measurement',monkeypatch);targets.append(page._target);page.close()
    sheet=load_workbook(export_paper_workbook(WorkbenchProject(targets=targets),tmp_path/'distinct.xlsx')).active
    indices=[c.column for c in sheet[4] if str(c.value).startswith('Measurement')]
    assert len(indices)==2, 'display aliases must not merge height and width'
    values=[[sheet.cell(r,c).value for c in indices] for r in (5,6)]
    assert values==[[2,None],[None,9]]

@pytest.mark.parametrize('side',['左','右'])
def test_series_factor_anchor_preserves_left_and_right_insert_position(qapp,monkeypatch,tmp_path,side):
    from app.workbench.figure_schema import FigureSchema
    panel=panel_with_series();page=make_page(panel)
    page._target.figure_schema=FigureSchema(experiment_factors=[{'name':'treatment','levels':['A','B']}])
    insert(page,0,side,'Note',monkeypatch)
    sheet=load_workbook(export_paper_workbook(WorkbenchProject(targets=[page._target]),tmp_path/'anchor.xlsx')).active
    header=[c.value for c in sheet[4]]
    assert header.index('Note')==header.index('treatment')+(-1 if side=='左' else 1)
    page.close()
