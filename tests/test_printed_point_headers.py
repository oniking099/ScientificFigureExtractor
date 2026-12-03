"""Fresh recognition of axis headings from the three original bitmap figures."""
from pathlib import Path

import pytest
from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication

from app.core.compute_manager import ComputeManager
from app.gui.pages.points_page import PointsPage
from app.ocr.ocr_engine import PaddleOCREngine
from app.workbench.engine import WorkbenchEngine
from app.workbench.figure_schema import build_rule_schema
from app.workbench.metric_units import parse_unit
from app.workbench.models import WorkbenchProject
from app.workbench.project_store import load_project, materialize_project_source, save_project_pair
from app.workbench.v4_pipeline import post_process_target


ARCHIVE = (Path(__file__).resolve().parents[1] / '测试产物/人工验收'
           / '20261120_03_排序表头分图与图例/原始副本')


@pytest.fixture(scope='module')
def runtime():
    models = Path.home() / '.paddleocr/whl'
    folders = ('det/en/en_PP-OCRv3_det_infer', 'rec/en/en_PP-OCRv4_rec_infer',
               'cls/ch_ppocr_mobile_v2.0_cls_infer')
    assert all((models / d / f).is_file() for d in folders
               for f in ('inference.pdmodel', 'inference.pdiparams')), '需先准备本机离线 OCR 模型'
    application = QApplication.instance() or QApplication([])
    return application, PaddleOCREngine(ComputeManager('cpu'))


@pytest.mark.parametrize('number,x_title,names,units', [
    (87, 'Cultivar', ['Photosynthetic rate', 'Stomatal conductance'],
     ['umol.m-2.s-1', 'mol.m-2.s-1']),
    (89, 'OZONE EXPOSURE TIME (h)', ['Pₙ', 'gₛ', 'Cᵢ'],
     ['umol.m-2.s-1', 'mmol.m-2.s-1', 'µmol mol-1']),
    (90, 'DOY', ['Aₛₐₜ', 'gs', 'Ci', 'Tr'],
     ['umol.m-2.s-1', 'mmol.m-2.s-1', '10^-6 mmol', 'mmol.m-2.s-1']),
])
def test_original_printed_axes(runtime, tmp_path, number, x_title, names, units):
    _, ocr = runtime
    old = load_project(next(ARCHIVE.glob(f'2026-{number} *.sfeproj')))
    engine = WorkbenchEngine(lambda: ocr)
    engine.load_document(materialize_project_source(old, tmp_path / 'source'))
    saved = old.targets[-1]
    target = engine.create_manual_target(saved.page_no, saved.bbox_pt)
    page = PointsPage(engine)
    try:
        if number == 87:
            for panel, expected in zip(saved.panels, ('A(umol.m-2.s-1)', 'Asat(mol.m-2.s-1)')):
                page.load_panel(saved, panel)
                assert page.table.horizontalHeaderItem(page._table_fields.index('y_value')).text() == expected
        engine.analyze_target(target)
        post_process_target(target, engine)
        target.figure_schema = build_rule_schema(target)
        width = 1 if number == 87 else 2
        assert len(target.panels) == width * len(names)
        measured = {}
        for index, panel in enumerate(target.panels):
            name, unit = names[index // width], units[index // width]
            page.load_panel(target, panel)
            headers = {f: page.table.horizontalHeaderItem(i).text() for i,f in enumerate(page._table_fields)}
            assert headers['x_value'] == x_title
            assert headers['y_value'].replace(' (', '(') == f'{name}({unit})'
            points = [p for s in panel.series for p in s.points if isinstance(p.y_value,(float,int))]
            if points:
                measured.setdefault(name, (unit, []))[1].extend(points)
        fresh = WorkbenchProject(document_path=old.document_path, document_hash=old.document_hash,
                                 source_document_name=old.source_document_name,
                                 source_document_bytes=old.source_document_bytes, targets=[target])
        _, excel = save_project_pair(fresh, tmp_path / 'fresh.sfeproj', chart_evidence=engine.paper_chart_evidence)
        book = load_workbook(excel)
        try:
            sheet = book.active
            headers = [c.value for c in sheet[4]]
            assert x_title in headers
            for name,(unit,points) in measured.items():
                if not unit.endswith('.m-2.s-1'):
                    continue
                col = headers.index(f'{name}(umol.m-2.s-1)') + 1
                observed = {p.point_id:p for p in points}
                factor = parse_unit(unit).factor / 1e-6
                verified = 0
                for row in range(5, sheet.max_row+1):
                    cell = sheet.cell(row,col)
                    if cell.comment and cell.value is not None:
                        key = cell.comment.text.partition('point_id=')[2].splitlines()[0]
                        if key in observed:
                            assert cell.value == pytest.approx(observed[key].y_value * factor)
                            if observed[key].error is not None:
                                assert sheet.cell(row,col+1).value == pytest.approx(observed[key].error * factor)
                            verified += 1
                assert verified > 0
        finally:
            book.close()
    finally:
        page.close()
        engine.document.close()
