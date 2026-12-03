from hashlib import sha256
import json
from zipfile import ZipFile

from openpyxl import load_workbook
import pytest

from app.gui.pages.points_page import PointsPage
from app.workbench.project_store import load_project, save_project_pair
from tests.real_bar_feedback import EVIDENCE


def test_six_grouped_bars_match_physical_tops(tmp_path):
    from app.gui.panel_jobs import apply_panel_result
    from tests.real_bar_feedback import real_chart, extract_result
    # Original PDF image pixels (829×678), measured independent of the parser.
    references = [(332,92,93), (344,174,175), (357,177,178),
                  (393,65,66), (405,107,108), (417,110,111)]
    with real_chart(80, tmp_path, event=228) as (project, engine):
        target = project.targets[0]
        panel = next(p for p in target.panels if p.panel_id == 'pan-2968456f')
        assert not any(s.points for s in panel.series)
        previous_ids = {s.series_id for s in panel.series}
        result = extract_result(project, target, panel, engine)
        assert apply_panel_result(project, result)
        points = sorted((p for s in panel.series for p in s.points), key=lambda p:p.pixel_x)
        assert len(points) == len(references)
        image = engine.document._doc[target.page_no-1].get_image_info()[0]
        x0,y0,x1,y1 = image['bbox']
        for point,(x,y_low,y_high) in zip(points,references):
            px,py = target.transform.analysis_to_page(point.pixel_x,point.pixel_y)
            assert (px-x0)*image['width']/(x1-x0) == pytest.approx(x,abs=1)
            assert y_low-1 <= (py-y0)*image['height']/(y1-y0) <= y_high+1
        assert [p.extra.get('bar_pattern','plain') for p in points] == [
            'plain','diagonal-up','cross','plain','diagonal-up','cross']
        assert sorted(len(s.points) for s in panel.series if s.points) == [2,2,2]
        assert previous_ids <= {s.series_id for s in panel.series}


def test_one_supported_error_survives_real_project_roundtrip(tmp_path):
    original = next(EVIDENCE.glob("2026-80 *.sfeproj"))
    digest = sha256(original.read_bytes()).digest()
    with ZipFile(original) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    original_events = manifest["operation_history"]["events"]
    project = load_project(original)

    def find_point(project):
        return next((s, p) for t in project.targets for panel in t.panels
                    for s in panel.series for p in s.points if p.point_id == "pt-f21e7582")

    series, point = find_point(project)
    # 原图 267 落在柱顶，287.5 是下帽。没有逐端墨线依据的旧档只可待核。
    assert point.error_pixel_upper is None
    if point.error_pixel_lower is None:
        assert point.error is None and point.extra["error_review_reason"]
    else:
        assert point.error_pixel_lower == 287.5
        assert point.error == pytest.approx(.7519338261669919)
    assert point.error_upper is point.error_lower is None
    locations = PointsPage._error_locations(None, series, point)
    assert len(locations) == int(point.error_pixel_lower is not None)
    saved, xlsx = save_project_pair(project, tmp_path / "reviewed.sfeproj")
    reopened = load_project(saved)
    assert reopened.operation_history["events"][:len(original_events)] == original_events
    assert find_point(reopened)[1].to_dict() == point.to_dict()
    book = load_workbook(xlsx, read_only=True, data_only=True)
    try:
        assert book.active["J6"].value == point.error
    finally:
        book.close()
    assert sha256(original.read_bytes()).digest() == digest
