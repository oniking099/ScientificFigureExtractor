from pathlib import Path

import pytest
from openpyxl import load_workbook
from PySide6.QtWidgets import QAbstractItemView, QApplication, QInputDialog

from app.gui.pages.points_page import PointsPage
from app.workbench.engine import WorkbenchEngine
from app.workbench.project_store import load_project, materialize_project_source, save_project_pair


def test_flux_header_spelling_and_factors():
    from app.workbench.metric_units import (normalize_flux_heading, point_export_unit, convert_value,
                                            unresolved_flux_heading, series_metric)
    from app.workbench.models import ExtractionTarget, Panel, AxisGroup

    for label, native, scale in [
        ('gs（molm.-2 s-1）', 'mol.m-2.s-1', 1e6),
        ('gs(mmol.m-2s-1)', 'mmol.m-2.s-1', 1e3),
        ('gs（µmol m⁻² s⁻¹)', 'umol.m-2.s-1', 1),
    ]:
        assert normalize_flux_heading(label) == f'gs({native})'
        output = point_export_unit({'name': 'gs', 'unit': native})
        assert output == 'umol.m-2.s-1'
        assert convert_value(.25, native, output) == pytest.approx(.25 * scale)
        assert convert_value(.01, native, output, error=True) == pytest.approx(.01 * scale)
    assert normalize_flux_heading('My GS2（mmol O3 m.-2 ground s-1）') == 'My GS2(mmol.m-2.s-1)'
    assert normalize_flux_heading('GS2（moil.m-2.s-1）') == 'GS2（moil.m-2.s-1）'
    for text in ('mmol m**-2 s**-1', 'mol/m²/s'):
        assert point_export_unit({'name': 'gs', 'unit': text}) == 'umol.m-2.s-1'
    panel = Panel(axis_groups=[AxisGroup(role='y', unit='mol.m-2.s-1')])
    for header in ('gs(mol.m-2.s-X)', 'gs(mol.m-2)', 'gs（moil.m-2.s-1）', 'gs(mol.m-2.s-1'):
        panel.point_table['headers'] = {'y_value': header}
        assert normalize_flux_heading(header) == header and unresolved_flux_heading(header)
        assert point_export_unit(series_metric(ExtractionTarget(), panel)) is None


def test_real_87_manual_header_color_and_one_excel_conversion(tmp_path, monkeypatch):
    application = QApplication.instance() or QApplication([])
    root = Path(__file__).resolve().parents[1] / '测试产物/人工验收/20261120_01_原文行序与单位/原始副本'
    project = load_project(next(root.glob('2026-87 *.sfeproj')))
    target = project.targets[0]
    panel = target.panels[1]
    point = next(q for s in panel.series for q in s.points)
    before = (point.pixel_x, point.pixel_y, point.y_value, point.error)
    engine = WorkbenchEngine()
    engine.load_document(materialize_project_source(project, tmp_path/'pdf'))
    page = PointsPage(engine)
    page._history_project_provider = lambda: project
    page.load_panel(target, panel)
    y, e = (page._table_fields.index(field) for field in ('y_value','error'))
    monkeypatch.setattr(QInputDialog, 'getText', lambda *args, **kwargs: ('GS2（mmolm.-2 s-1）', True))
    page._rename_table_header(y)
    assert page.table.horizontalHeaderItem(y).text() == 'GS2(mmol.m-2.s-1)'
    assert page.table.horizontalHeaderItem(e).text() == 'GS2-error'
    for col in (y, e):
        assert page.table.horizontalHeaderItem(col).background().color().name() == '#ffffff'
    page.setMinimumWidth(700)
    page.show()
    application.processEvents()
    page.table.scrollToItem(page.table.item(0, y), QAbstractItemView.ScrollHint.PositionAtCenter)
    application.processEvents()
    widget = page.table.horizontalHeader()
    picture = widget.viewport().grab().toImage()
    x = max(0, widget.sectionViewportPosition(y)) + 4
    assert x < picture.width() and picture.pixelColor(x, 3).name() == '#ffffff'
    assert (point.pixel_x, point.pixel_y, point.y_value, point.error) == before
    for cycle in (1, 2):
        archive, excel = save_project_pair(project, tmp_path / f'review{cycle}.sfeproj')
        book = load_workbook(excel)
        sheet = book.active
        hdr = [c.value for c in sheet[4]]
        col = hdr.index('GS2(umol.m-2.s-1)') + 1
        assert hdr[col] == 'GS2-error'
        values = [(sheet.cell(r, col).value,sheet.cell(r, col+1).value)
                  for r in range(5, sheet.max_row+1) if sheet.cell(r, col).value is not None]
        assert any(v == pytest.approx(before[2]*1000) and err == pytest.approx(before[3]*1000)
                   for v,err in values)
        book.close()
        project = load_project(archive)
        restored = project.targets[0].panels[1]
        assert next(q.y_value for s in restored.series for q in s.points if q.point_id == point.point_id) == before[2]
        page._target, page._panel = project.targets[0], restored
        page._reload_table()
        assert page.table.horizontalHeaderItem(y).background().color().name() == '#ffffff'
    monkeypatch.setattr(QInputDialog, 'getText', lambda *args, **kwargs: ('Asat（molm.-2 s-1）', True))
    page._rename_table_header(y)
    row = next(i for i, (_, q) in enumerate(page._ordered_rows()) if q.point_id == point.point_id)
    page._paste_point_cells([(row, y, '0.2500'), (row, e, '0.0100')])
    assert [page.table.item(row, c).text() for c in (y, e)] == ['0.2500', '0.0100']
    path, xlsx = save_project_pair(project, tmp_path/'manual-literals.sfeproj')
    book = load_workbook(xlsx)
    sheet = book.active
    result = next(c for cells in sheet.iter_rows(min_row=5) for c in cells
                  if c.comment and f'point_id={point.point_id}' in c.comment.text)
    assert sheet.cell(4, result.column).value == 'Asat(umol.m-2.s-1)'
    assert sheet.cell(4, result.column+1).value == 'Asat-error'
    assert result.value == 250000 and sheet.cell(result.row,result.column+1).value == 10000
    book.close()
    project = load_project(path)
    page.load_panel(project.targets[0],project.targets[0].panels[1])
    assert [page.table.item(row, c).text() for c in (y, e)] == ['0.2500', '0.0100']
    page.close()
    engine.document.close()
