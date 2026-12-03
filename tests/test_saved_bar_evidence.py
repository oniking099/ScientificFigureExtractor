"""Physical measurements from the source PDFs; all source archives stay read-only."""
from copy import deepcopy
from pathlib import Path
from contextlib import contextmanager
import socket

import pytest

from app.workbench.engine import WorkbenchEngine
from app.workbench.history import replay_history
from app.workbench.models import WorkbenchProject
from app.workbench.project_store import load_project, materialize_project_source
from app.workbench.saved_bar_evidence import repair_saved_bars


@contextmanager
def chart(number, tmp_path):
    path = next(Path(r"D:\project\ACP文献\工程文件\高亮标记邓").glob(f"2026-{number} *.sfeproj"), None)
    if path is None:
        pytest.skip("需要真实工程及内嵌原文")
    project = load_project(path)
    engine = WorkbenchEngine()
    engine.load_document(materialize_project_source(project, tmp_path))
    try:
        yield project, engine
    finally:
        engine.document.close()


def test_joined_outlines_keep_fills_and_match_visible_caps(tmp_path):
    with chart(44, tmp_path) as (project, engine):
        target = project.targets[0]
        panel = target.panels[0]
        saved = [(p.point_id, p.pixel_x,p.pixel_y,p.y_value) for p in panel.series[0].points]
        # This project's historical deletion was for a different target.
        assert repair_saved_bars(engine, target, project=project) == 8
        assert [(s.name,len(s.points)) for s in panel.series] == [("CF",4),("E-O₃",4)]
        assert [(p.point_id,p.pixel_x,p.pixel_y,p.y_value) for p in panel.series[0].points] == saved
        assert [p.pixel_y for p in panel.series[1].points] == pytest.approx([208,330,348,424],abs=1)
        for s, upper in zip(panel.series, ([147,257,300,348],[180,303,335,420])):
            assert [p.error_pixel_upper for p in s.points] == pytest.approx(upper,abs=1)
            assert all(p.error > 0 and p.error_pixel_lower is None for p in s.points)
        assert repair_saved_bars(engine, target, project=project) == 0


def test_printed_values_and_preserved_manual_fields(tmp_path):
    with chart(24,tmp_path) as (project,engine):
        for target, printed, tolerance in zip(project.targets[1:],
                ([.372,.286,.452,.365], [15.08,11.63,15.50,12.47,16.89,13.37,17.18,14.73]), (.0012,.026)):
            panel = target.panels[0]
            points = sorted((p for s in panel.series for p in s.points), key=lambda p:p.pixel_x)
            manual = [(p.point_id,p.extra["table_values"].copy(),p.extra["manual_error_endpoint"].copy()) for p in points]
            before = [p.y_value for p in points]
            assert repair_saved_bars(engine,target, project=project)
            assert [p.y_value for p in points] == pytest.approx(printed,abs=tolerance)
            assert all(abs(p.y_value-v) <= abs(old-v)+1.e-10 for p,v,old in zip(points,printed,before))
            assert [(p.point_id,p.extra["table_values"],p.extra["manual_error_endpoint"]) for p in points] == manual
            assert repair_saved_bars(engine,target, project=project) == 0


def test_stipple_and_upper_row_from_original_pre_extraction_state(tmp_path, monkeypatch):
    from app.core.compute_manager import ComputeManager
    from app.ocr.ocr_engine import PaddleOCREngine

    def offline(*args,**kwargs):
        raise OSError("仅使用本机离线 OCR")
    monkeypatch.setattr(socket.socket, "connect", offline)
    with chart(28,tmp_path) as (project,engine):
        target = project.targets[0]
        upper,lower = target.panels
        manual = deepcopy(upper.to_dict())
        original = {p.point_id:(p.pixel_x,p.pixel_y,p.y_value,deepcopy(p.extra.get("table_values")))
                    for s in lower.series for p in s.points}
        assert repair_saved_bars(engine,target, project=project) == 6
        assert upper.to_dict() == manual
        assert all(len(s.points)==6 for s in lower.series) and len(lower.series)==6
        assert {p.point_id:(p.pixel_x,p.pixel_y,p.y_value,p.extra.get("table_values"))
                for s in lower.series for p in s.points} == original
        assert [(s.points[0].extra["bar_pattern"],len(s.points)) for s in lower.series[-2:]] == [("cross",6),("dotted",6)]
        start = WorkbenchProject.from_dict(replay_history(project.operation_history,23)).targets[0]
        engine._ocr_provider = lambda: PaddleOCREngine(ComputeManager("cpu"))
        engine.extract_panel_range(start,start.panels[0])
        measured = start.panels[0]
        assert measured.plot_bbox_analysis[3] == pytest.approx(508,abs=2)
        x = [222,479,737,995,1252,1510]
        # Independently read centres and roofs from the 300 dpi source image.
        roofs = [[352,295,345,354,428,452],[346,295,301,358,444,421],[350,339,303,377,438,430],
                 [316,312,270,317,394,424],[293,282,288,332,398,463],[312,320,276,328,393,409]]
        ordered = sorted(measured.series, key=lambda s:min(p.pixel_x for p in s.points))
        assert len(ordered) == 6
        for index,(series,expected) in enumerate(zip(ordered,roofs)):
            points = sorted(series.points,key=lambda p:p.pixel_x)
            assert [p.pixel_x for p in points] == pytest.approx([c+38*index for c in x],abs=5)
            assert [p.pixel_y for p in points] == pytest.approx(expected,abs=3)
            if index >= 4:
                assert {p.extra["bar_pattern"] for p in points} == {("dotted","cross")[index-4]}


@pytest.mark.parametrize(("number","populations"), [
    (30, (5,5)), (31, (2,2)), (26, (3,2,2,3))])
def test_saved_row_ids_match_printed_treatments_without_remeasuring(tmp_path,number,populations):
    from app.workbench.point_rows import table_rows
    from app.workbench.history import transaction

    def visible_rows(panel):
        return [(point.point_id, point.to_dict(),
                 point.extra.get("table_values",{}).get("series",s.name))
                for s,point in table_rows(panel)]

    with chart(number,tmp_path) as (project,engine):
        target = project.targets[0]
        original = deepcopy([visible_rows(p) for p in target.panels])
        if number == 30:
            # A recorded, intentional rename is preserved even if it happens
            # to resemble a generated default name.
            protected = deepcopy(project)
            guarded = protected.targets[0]
            panel = guarded.panels[0]
            with transaction(protected,"point.edit","human",
                             dict(target_id=guarded.target_id,panel_id=panel.panel_id)):
                panel.series[0].name = "Bar 7"
            before = deepcopy(panel.to_dict())
            assert repair_saved_bars(engine,guarded,project=protected) == 0
            assert panel.to_dict() == before
        assert repair_saved_bars(engine,target,project=project)
        for panel,population,rows in zip(target.panels,populations,original):
            assert visible_rows(panel) == rows
            active = [s for s in panel.series if s.points]
            assert all(len(s.points)==population for s in active)
            if number==30 and panel is target.panels[1]:
                continue  # control: the second panel was already assigned correctly
            assert all(p.extra.get("table_values",{}).get("series",s.name)==s.name
                       for s in active for p in s.points)
            assert any(w.get("code")=="SAVED_SERIES_OWNERSHIP" for w in panel.warnings)
        assert repair_saved_bars(engine,target,project=project) == 0
