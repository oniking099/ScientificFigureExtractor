"""Project 87's printed legend, observed bars, error caps, and an excluded legend."""
from collections import Counter
import re
from pathlib import Path

import pytest

from app.core.compute_manager import ComputeManager
from app.ocr.ocr_engine import get_ocr_engine
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import DataPoint, WorkbenchProject
from app.workbench.project_store import load_project, materialize_project_source, save_project_pair


ARCHIVE = (Path(__file__).resolve().parents[1] / '测试产物/人工验收' /
           '20261120_03_排序表头分图与图例/原始副本')
LABELS = ['FCs', 'NFCs', 'NFCLOs', 'NFCHOs']


@pytest.fixture(scope='module')
def source(tmp_path_factory):
    paths = list(ARCHIVE.glob('2026-87 *.sfeproj'))
    cache = Path.home() / '.paddleocr/whl'
    models = ['det/en/en_PP-OCRv3_det_infer','rec/en/en_PP-OCRv4_rec_infer',
              'cls/ch_ppocr_mobile_v2.0_cls_infer']
    if not paths or not all((cache/model/'inference.pdmodel').is_file() for model in models):
        pytest.skip('需要已归档的工程 87 和本机离线英文 OCR 模型')
    project = load_project(paths[0])
    engine = WorkbenchEngine(lambda: get_ocr_engine(ComputeManager('cpu'), {}))
    engine.load_document(materialize_project_source(project,tmp_path_factory.mktemp('sarkar')))
    try:
        yield engine, project.targets[0]
    finally:
        engine.document.close()


def test_87_figure_and_later_manual_points(source,tmp_path,record_property):
    from openpyxl import load_workbook
    from PySide6.QtWidgets import QApplication
    from app.gui.pages.points_page import PointsPage
    from app.workbench.collection import begin_collection
    from app.workbench.recalc import axis_model_of

    engine, saved = source
    target = engine.create_manual_target(saved.page_no,saved.bbox_pt)
    target.analysis_dpi = saved.analysis_dpi
    engine.analyze_target(target)
    assert len(target.panels) == 2
    endpoint_counts = Counter()
    for panel, reference in zip(target.panels,saved.panels):
        observed = sorted(((p,s.name) for s in panel.series for p in s.points),
                          key=lambda row:row[0].pixel_x)
        truth = sorted((p for s in reference.series for p in s.points),key=lambda p:p.pixel_x)
        assert len(observed) == len(truth) == 8
        assert [name for _,name in observed] == LABELS*2
        for (p,name),actual in zip(observed,truth):
            assert abs(p.pixel_x-actual.pixel_x) < 4 and abs(p.pixel_y-actual.pixel_y) < 4
            assert name == actual.extra['table_values']['series']
            assert p.y_value == pytest.approx(actual.y_value,abs=.05*max(1,abs(actual.y_value)))
            if p.error_pixel_upper is None:
                assert name == LABELS[0] and p.error_pixel_lower is None
                assert p.extra.get('error_review_reason') and p.error is None
                endpoint_counts['review'] += 1
            else:
                assert abs(p.error_pixel_upper-actual.error_pixel_upper) < 4
                axis = panel.group('y')
                model = axis_model_of(axis)
                assert p.error == pytest.approx(abs(model.pixel_to_value(p.error_pixel_upper)-p.y_value))
                endpoint_counts['measured'] += 1
            # Manual coordinates and user-selected caps in both saved acquisitions.
            point = DataPoint.from_dict(actual.to_dict())
            before = point.to_dict()
            engine.bind_clicked_bar_treatment(saved,reference,point)
            assert point.to_dict() == before
            point.extra['manual_fields'].remove('series')
            del point.extra['table_values']['series']
            engine.bind_clicked_bar_treatment(saved,reference,point)
            assert point.extra['table_values']['series'] == name
            assert (point.pixel_x, point.pixel_y, point.error, point.error_pixel_upper) == (
                actual.pixel_x, actual.pixel_y, actual.error, actual.error_pixel_upper)
    record_property('physical_bars',16)
    record_property('automatic_upper_caps',endpoint_counts['measured'])
    record_property('equal_evidence_review',endpoint_counts['review'])
    record_property('plot_frames',str([p.isolation_bbox for p in target.panels]))
    project = WorkbenchProject(targets=[target],document_path=str(engine.document._pdf_path))
    reopened,book_path = save_project_pair(project,tmp_path/'labels.sfeproj')
    assert [s.name for p in load_project(reopened).targets[0].panels for s in p.series] == [
        s.name for p in target.panels for s in p.series]
    book = load_workbook(book_path,data_only=True)
    try:
        # The workbook shares a row between the two metrics and suppresses
        # repeated treatment labels. Check the actual point identities on that row.
        exported = {}
        for sheet in book:
            treatment = None
            for row in sheet.iter_rows(min_row=5):
                treatment = row[3].value or treatment
                for cell in row:
                    match = re.search(r'point_id=(\S+)',cell.comment.text) if cell.comment else None
                    if match:
                        exported[match[1]] = treatment
        assert exported == {p.point_id:s.name for panel in target.panels
                            for s in panel.series for p in s.points}
    finally:
        book.close()
    # The real add-point handler on an additional acquisition; the receiver is offscreen.
    qt = QApplication.instance() or QApplication(['sfe-test','-platform','offscreen'])
    later = begin_collection(target,target.panels[1])
    page = PointsPage(engine)
    try:
        page.load_panel(target,later)
        page.btn_add.setChecked(True)
        original_point = saved.panels[1].series[0].points[1]
        page._add_data_point(original_point.pixel_x,original_point.pixel_y)
        added = [p for s in later.series for p in s.points]
        assert len(added) == 1 and added[0].extra['table_values']['series'] == LABELS[1]
    finally:
        page.close()


def test_87_crop_without_legend(source):
    engine, saved = source
    x1,y1,x2,y2 = saved.bbox_pt
    # Drop the narrow external legend band; keep both sets of data bars.
    target = engine.create_manual_target(saved.page_no,(x1,y1+.04*(y2-y1),x2,y2))
    target.analysis_dpi = saved.analysis_dpi
    target.chart_type = 'bar'
    engine.analyze_target(target)
    points = [(panel,s,p) for panel in target.panels for s in panel.series for p in s.points]
    assert points and not engine._pattern_legends(target)
    assert all(s.name.startswith('系列 ') for _,s,_ in points)
    panel,_,p = points[0]
    click = DataPoint(pixel_x=p.pixel_x,pixel_y=p.pixel_y)
    engine.bind_clicked_bar_treatment(target,panel,click)
    assert not click.extra.get('table_values',{}).get('series')
