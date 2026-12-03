from copy import deepcopy
from pathlib import Path
from shutil import copyfile

import pytest

from app.workbench.history import checkpoint, transaction, verify_history
from app.workbench.models import WorkbenchProject, ExtractionTarget, Panel


def test_same_label_undo_preserves_other_panel_and_history(tmp_path):
    from app.workbench.session_undo import SessionUndo
    from app.workbench.project_store import load_project

    original = (Path(__file__).resolve().parents[1] / "测试产物/开发回归/20261101_T24/原始工程"
                / "2026-5 Martins T S et al.2026.sfeproj")
    if not original.is_file():
        pytest.skip("缺少工程 5 本机验收样本")
    project = load_project(copyfile(original, tmp_path / "martins.sfeproj"))
    target = project.targets[0]
    edited, other = target.panels[2:4]
    assert (edited.panel_id, other.panel_id) == ("pan-57aa05db", "pan-7f655706")
    assert edited.label == other.label == "d"
    panel_order = [panel.panel_id for panel in target.panels]
    baseline = deepcopy(edited.to_dict())
    journal = project.operation_history
    original_events = list(journal["events"])
    source = project.source_document_bytes
    context = dict(stage="points", target_id=target.target_id, panel_id=edited.panel_id)
    undo = SessionUndo(project, lambda: dict(context), lambda: None)
    with transaction(project, "point.delete"):
        series = next(series for series in edited.series if series.points)
        series.points.pop(0)
        edited.title = "人工标题"
    with transaction(project, "panel.manual.delete"):
        target.panels.remove(edited)
    context["panel_id"] = other.panel_id
    with transaction(project, "analysis.panel.extract", "algorithm"):
        other.title = "异步结果"
    project.view_state["page"] = 3
    checkpoint(project, "project.save.prepare", "system")

    assert undo.undo()["panel_id"] == edited.panel_id
    assert [p.panel_id for p in target.panels] == panel_order
    restored = target.panels[2]
    with transaction(project, "analysis.panel.extract", "algorithm"):
        restored.title = "稍后的独立修改"
    conflict_state = deepcopy(restored.to_dict())
    with pytest.raises(ValueError):
        undo.undo()
    assert undo.can_undo and restored.to_dict() == conflict_state
    with transaction(project, "analysis.panel.extract", "algorithm"):
        restored.title = "人工标题"
    assert undo.undo()["panel_id"] == edited.panel_id
    assert restored.to_dict() == baseline and not undo.can_undo
    assert target.panels[3] is other and other.title == "异步结果"
    assert project.view_state["page"] == 3 and project.source_document_bytes is source
    assert journal["events"][:len(original_events)] == original_events
    assert [e["action"] for e in journal["events"]].count("session.undo") == 2
    assert verify_history(project)["valid"]
    _check_undone_axis_evidence(project, undo, target, restored)


def _check_undone_axis_evidence(project, undo, target, panel):
    from types import SimpleNamespace
    from app.workbench.collection_history import restore_collections
    from app.workbench.models import DataPoint, ReviewState
    from app.workbench.paper_evidence import enrich_chart_export

    group = panel.group("y")
    assert group.unit == ""
    with transaction(project, "axis.unit.edit", details={"axis_id": group.group_id}):
        group.unit = "人工单位"
    undo.undo()
    # Exercise the export projection with deterministic, already cached axis evidence.
    export = WorkbenchProject.from_dict(deepcopy(project.to_dict()))
    exported = next(p for p in export.targets[0].panels if p.panel_id == panel.panel_id)
    export.targets[0].panels = [exported]
    exported.warnings.append({"code": "AXIS_TITLE_UNCERTAIN"})
    box = tuple(exported.plot_bbox_analysis)
    cache_key = (project.document_hash, target.page_no, tuple(target.bbox_pt),
                 tuple(target.transform.clip_pt or ()), target.analysis_dpi, (box,), target.caption)
    engine = SimpleNamespace(document=SimpleNamespace(file_hash=project.document_hash),
                             _paper_labels={cache_key: ({box: (group.label, "缓存单位")}, [])})
    enrich_chart_export(engine, export)

    with transaction(project, "points.confirm"):
        panel.series[0].review_state = ReviewState.CONFIRMED
    with transaction(project, "axis.delete",
                     details={"target_id": target.target_id, "panel_id": panel.panel_id}):
        panel.axis_groups.remove(group)
    undo.undo()
    with transaction(project, "axis.tick.move"):
        panel.group("y").ticks[0].pixel += 1
    with transaction(project, "point.add"):
        panel.series[0].points.append(DataPoint(pixel_x=500, pixel_y=800))
    restore_collections(project)
    extra_groups = [p for p in target.panels if p.collection.get("previous_panel_id") == panel.panel_id]
    assert (exported.group("y").unit, len(extra_groups)) == ("缓存单位", 0)
    assert verify_history(project)["valid"]


def test_reserved_job_keeps_start_order_and_rejects_late_result():
    from app.workbench.session_undo import SessionUndo

    panel = Panel(title="初始")
    target = ExtractionTarget(panels=[panel])
    project = WorkbenchProject(targets=[target])
    context = dict(stage="axis", target_id=target.target_id, panel_id=panel.panel_id)
    undo = SessionUndo(project, lambda: dict(context), lambda: None)
    with transaction(project, "axis.confirm"):
        panel.calibration_mode = "manual"
        first = undo.reserve("analysis.panel.extract")
        with undo.independent():
            with transaction(project, "semantic.metadata.apply", "algorithm"):
                target.figure_no = "独立后台结果"
    second = undo.reserve("semantic.attachment.recognize")
    with undo.capture(second):
        with transaction(project, "semantic.attachment.apply", "model"):
            target.caption = "后发任务"
    undo.finish(second)
    with undo.capture(first):
        with transaction(project, "analysis.panel.extract", "algorithm"):
            with transaction(project, "point.edit"):
                panel.title = "先发任务"
    undo.finish(first)
    assert undo.undo() == context
    assert not target.caption and panel.title == "先发任务"
    assert undo.undo() == context
    assert panel.title == "初始" and panel.calibration_mode is None and not undo.can_undo
    assert target.figure_no == "独立后台结果"
    assert undo.last_touched == {target.target_id: {panel.panel_id}}

    with transaction(project, "axis.refit"):
        abandoned = undo.reserve("analysis.panel.extract")
    assert undo.is_live(abandoned) and undo.undo() == context
    assert undo.last_touched == {}
    assert not undo.is_live(abandoned)
    with pytest.raises(ValueError):
        with undo.capture(abandoned):
            panel.title = "过期写入"
    undo.finish(abandoned)
    undo.finish(undo.reserve("analysis.failed"))
    assert panel.title == "初始" and not undo.can_undo
