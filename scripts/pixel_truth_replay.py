"""Replay the recorded calibration and extraction requests inside one packaged SFE process.

Only the paper and the operator's input are available here. Scoring is performed
by a different process after the projects and workbooks have reached disk.
"""
import hashlib
import json
import sys
import traceback
from copy import deepcopy
from pathlib import Path


def _json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


def _apply_ticks(engine, panel, action):
    from app.workbench.axis_type import manual_tick_value
    from app.workbench.collection import next_click_order, prepare_tick_axis
    from app.workbench.models import AxisTick, ReviewState
    from app.workbench.recalc import validate_axis_group

    results = {}
    for role in ("x", "y"):
        axis = panel.group(role)
        for event in action[role]:
            x, y = event["position"]
            spelling = event["text"]
            kind, value, _ = manual_tick_value(axis, spelling)
            prepare_tick_axis(panel, axis)
            if axis.model_type == "category" and not axis.manual_model_type:
                axis.manual_model_type = "category"
            tick = AxisTick(pixel=x if role == "x" else y, value=value, text=spelling,
                            inputs={"value": spelling}, kind=kind, source="manual", confidence=1.,
                            image_position=(x, y), click_order=next_click_order(panel, ticks=True))
            axis.ticks.append(tick)
            engine.recalc.refit_axis_group(axis)
        valid, reason = validate_axis_group(axis)
        if valid:
            axis.review_state = ReviewState.CONFIRMED
        results[role] = dict(valid=bool(valid), reason=reason, axis=axis.to_dict())
    return results


def _extract(engine, target, panel, operation):
    from app.workbench.calibration_adoption import panel_revision, protected_series
    from app.workbench.engine import NoPointCandidates, PointExtractionUnavailable
    from app.workbench.models import ExtractionTarget, ReviewState

    # Same worker snapshot, range/explicit dispatch and adoption as PanelJobs.
    snapshot = target.to_dict()
    snapshot["panels"] = [panel.to_dict()]
    detached = ExtractionTarget.from_dict(snapshot)
    detached._model_axis_context = [dict(label=p.label, bbox=list(p.bbox_analysis)) for p in target.panels]
    candidate = detached.panels[0]
    try:
        if operation == "extract_range":
            engine.extract_panel_range(detached, candidate)
        else:
            locked = {s.series_id for s in candidate.series if protected_series(s)}
            if not engine._reextract_panel(detached, candidate, engine.get_analysis_image(detached)):
                return panel, {"adopted": False, "reason": "no reliable candidates"}
            candidate.points_need_reextract = False
            for series in candidate.series:
                if series.series_id not in locked:
                    for point in series.points:
                        point.review_state = ReviewState.FORCED_REVIEW
    except (NoPointCandidates, PointExtractionUnavailable) as exc:
        return panel, {"adopted": False, "reason": str(exc)}
    result = panel_revision(panel, candidate, operation, [], target=target)
    if operation == "extract_range":
        target.chart_type, target.figure_schema = detached.chart_type, detached.figure_schema
    target.panels[target.panels.index(panel)] = result
    return result, {"adopted": True, "report": result.collection.get("last_point_extraction")}


def _write_stage(output, stage, template, selected, source, source_name):
    import re
    from app.io.paper_sheet import observation_cells, project_observations
    from app.workbench.models import WorkbenchProject
    from app.workbench.project_store import load_project, save_project_pair

    # The archived parent is a read-only input, outside the new measurement
    # sample. Export just the two acquisitions in a new project of their own.
    tested = deepcopy(template)
    tested.panels = [deepcopy(p) for p in selected.values()]
    tested.selected_panel_ids = [p.panel_id for p in tested.panels]
    doc = WorkbenchProject(document_path=str(source), source_document_name=source_name, targets=[tested])
    project_path, workbook_path = save_project_pair(doc, output / (stage + ".sfeproj"))
    reopened = load_project(project_path)
    if not reopened.source_document_bytes or reopened.document_hash != hashlib.sha256(source.read_bytes()).hexdigest():
        raise ValueError("重新打开的工程缺少相同的包内原文")
    actual = {p.panel_id: p for p in reopened.targets[0].panels}
    groups = {key: actual[p.panel_id].to_dict() for key, p in selected.items()}
    # The public worksheet omits point IDs and has repeated X labels. Capture its
    # normal exporter's dynamic observation-to-row lineage, without changing a
    # single cell. The external scorer verifies those rows against original marks.
    cells, _ = observation_cells(project_observations(reopened, point_notes={}))
    headings = {c["col"]: c for c in cells if c["row"] == 0}
    lineage = {}
    for c in cells:
        header = headings[c["col"]]
        if not c["row"] or header.get("table_role") != "value":
            continue
        match = re.search(r"(?m)^point_id=([^\n]+)$", c.get("observation_note", ""))
        if match:
            lineage.setdefault(match[1], []).append(dict(row_offset=c["row"], heading=header["text"]))
    fields = ("point_id", "pixel_x", "pixel_y", "x_value", "y_value", "error",
              "error_pixel_lower", "error_pixel_upper", "error_lower", "error_upper")
    def measurements(panel):
        return [(s.series_id, s.axis_group_id, tuple(getattr(p, key) for key in fields))
                for s in panel.series for p in s.points]
    same = all(measurements(p) == measurements(actual[p.panel_id]) for p in selected.values())
    return dict(project=project_path.name, workbook=workbook_path.name, groups=groups,
                lineage=lineage, measurements_roundtrip=same)


def run(source, action_file, output, packaged, model_install):
    from app.core.compute_manager import ComputeManager, GPUCapabilities
    from app.io.document import Document
    from app.ocr.ocr_engine import get_ocr_engine
    from app.workbench.engine import WorkbenchEngine
    from app.workbench.models import ExtractionTarget

    # Keep OCR, GPU selection and optional model calls independent of user.yaml.
    compute = ComputeManager(mode="cpu", capabilities=GPUCapabilities())
    # A bare onedir gets its models from the same explicit local files as the
    # installer. Only the factory's adjacent-resource lookup uses that staging
    # directory. The running executable, DLLs and frozen import paths stay its own.
    actual_exe = sys.executable
    try:
        if model_install:
            sys.executable = str(Path(model_install) / Path(actual_exe).name)
        ocr = get_ocr_engine(compute, {"ocr.lang": "en", "ocr.det_limit_side_len": 1280})
    finally:
        sys.executable = actual_exe
    if ocr.name != "paddleocr":
        raise RuntimeError("离线 OCR 不可用：" + str(getattr(ocr, "reason", ocr.name)))
    engine = WorkbenchEngine(ocr_provider=lambda: ocr)
    engine._llm_config_provider = lambda: None
    engine._verify_config_provider = lambda: None
    actions = json.loads(action_file.read_text("utf-8"))
    target = ExtractionTarget.from_dict(actions["target"])
    parent = target.panels[0]
    before = parent.to_dict()
    if parent.group("y").model_type != "category":
        raise ValueError("固定前态缺少已保存的类别 Y 轴")
    engine.document = Document(source)
    selected, calibration, stages = {}, {}, {}
    try:
        image = engine.get_analysis_image(target)
        rendering = dict(sha256=hashlib.sha256(image.tobytes()).hexdigest(), shape=list(image.shape))
        for name, action in actions["groups"].items():
            panel = engine.begin_collection_in_region(target, parent, action["bounds"])
            selected[name] = panel
            initial_axis = panel.group("y").to_dict()
            fresh = not any(s.points for s in panel.series) and not any(g.ticks for g in panel.axis_groups)
            calibration[name] = dict(initial_y=initial_axis, empty_collection=fresh,
                                     **_apply_ticks(engine, panel, action))
            # Replay the recorded point-table headings; they contain the source
            # units needed by the real export. They contain no measured values.
            panel.point_table.update(headers=dict(action["headers"]), manual_headers=list(action["headers"]),
                                     header_unit_axis=panel.group("y").group_id)
        for stage in ("extract_range", "extract"):
            operations = {}
            for name, panel in list(selected.items()):
                selected[name], operations[name] = _extract(engine, target, panel, stage)
            saved = _write_stage(output, stage, target, selected, source, actions["provenance"]["source_document"])
            stages[stage] = dict(operations=operations, **saved)
        if parent.to_dict() != before:
            raise ValueError("新建采集组或取点修改了历史父组")
    finally:
        engine.document.close()
    modules = {}
    for name in ("app.workbench.engine", "app.workbench.project_store", "app.io.exporter", "app.ocr.ocr_engine",
                 "cv2", "numpy", "pymupdf", "paddle", "paddleocr", "openpyxl"):
        mod = sys.modules[name]
        modules[name] = str(mod.__file__)
        if packaged and not Path(mod.__file__).is_relative_to(sys._MEIPASS):
            raise RuntimeError("成品核验加载了所在运行包以外的库：" + name)
    return dict(executed_exe=sys.executable, runtime_root=getattr(sys, "_MEIPASS", None), modules=modules,
                frozen=bool(getattr(sys, "frozen", False)), ocr=ocr.name, config="CPU/en/offline/no model",
                render=rendering, parent_unchanged=True, calibration=calibration, stages=stages)


def worker(source, actions, output, packaged, model_install=None):
    output = Path(output)
    network = []

    def offline(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.sendto"}:
            network.append(event)
            raise PermissionError("本地回归样本禁止网络访问")

    sys.addaudithook(offline)
    output.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or sys.stderr is None:
        stream = (output / "worker.log").open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = stream
        if sys.stderr is None:
            sys.stderr = stream
    try:
        if packaged and not getattr(sys, "frozen", False):
            raise RuntimeError("发布门必须运行实际 PyInstaller 成品")
        result = run(Path(source), Path(actions), output, packaged, model_install)
        result["network_attempts"] = network
        if network:
            raise RuntimeError("离线重放发起了网络请求")
        _json(output / "replay.json", result)
    except BaseException:
        _json(output / "worker-failure.json", dict(error=traceback.format_exc(), network_attempts=network))
        raise


if __name__ == "__pixel_truth_worker__":
    worker(**worker_args)
