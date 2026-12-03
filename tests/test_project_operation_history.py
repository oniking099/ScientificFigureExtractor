"""A saved project must explain its changes, including objects no longer present."""
import copy
import json
import zipfile

import pytest

from app.workbench.models import AxisGroup, DataPoint, ExtractionTarget, Panel, Series, WorkbenchProject
from app.workbench.project_store import load_project, save_project


def history_api():
    from app.workbench import history
    return history


def example_project():
    axis = AxisGroup(role="y", label="Ps", unit="umol m-2 s-1", model_params={"a": -0.1, "b": 10})
    points = [DataPoint(pixel_x=10, pixel_y=20, x_value=1, y_value=8, error=0.2),
              DataPoint(pixel_x=30, pixel_y=40, x_value=3, y_value=6, error=0.4)]
    panel = Panel(axis_groups=[axis], series=[Series(axis_group_id=axis.group_id, points=points)])
    return WorkbenchProject(source_document_name="paper.pdf", source_document_bytes=b"PDF bytes",
                            targets=[ExtractionTarget(panels=[panel])])


def test_ordered_repeated_edits_and_delete_can_be_replayed_independently():
    h = history_api()
    p = example_project()
    h.start_history(p, "new_document")
    initial = h.state_of(p)
    point = p.targets[0].panels[0].series[0].points[0]
    deleted = point.to_dict()
    point.y_value = 9
    h.checkpoint(p, "point.edit", "human")
    first = h.state_of(p)
    point.y_value = 10
    point.error = 0.7
    h.checkpoint(p, "point.edit", "human")
    second = h.state_of(p)
    p.targets[0].panels[0].series[0].points.pop(0)
    h.checkpoint(p, "point.delete", "human")
    assert h.replay_history(p.operation_history, through=0) == initial
    assert h.replay_history(p.operation_history, through=1) == first
    assert h.replay_history(p.operation_history, through=2) == second
    assert h.replay_history(p.operation_history) == h.state_of(p)
    assert deleted["point_id"] in json.dumps(p.operation_history["events"][-1])
    assert [e["seq"] for e in p.operation_history["events"]] == [1, 2, 3]


def test_snapshot_is_detached_and_noop_not_an_event():
    h = history_api()
    p = example_project()
    h.start_history(p, "new_document")
    h.checkpoint(p, "noop", "human")
    assert p.operation_history["events"] == []
    p.targets[0].panels[0].axis_groups[0].ticks.clear()
    p.targets[0].panels[0].series[0].points[0].extra["nested"] = {"x": [1]}
    h.checkpoint(p, "point.edit", "human")
    frozen = copy.deepcopy(p.operation_history)
    p.targets[0].panels[0].series[0].points[0].extra["nested"]["x"].append(2)
    assert p.operation_history == frozen


@pytest.mark.parametrize("damage", ["value", "sequence", "hash", "baseline", "version"])
def test_corrupt_or_unknown_history_is_rejected(damage):
    h = history_api()
    p = example_project()
    h.start_history(p, "new_document")
    p.targets.clear()
    h.checkpoint(p, "target.delete", "human")
    data = copy.deepcopy(p.operation_history)
    if damage == "value":
        data["events"][0]["changes"][0]["after"] = "tampered"
    elif damage == "sequence":
        data["events"][0]["seq"] = 8
    elif damage == "hash":
        data["events"][0]["event_sha256"] = "broken"
    elif damage == "baseline":
        data["baseline"]["source_document_name"] = "other.pdf"
    else:
        data["schema_version"] = 999
    with pytest.raises(ValueError, match="历史|追溯"):
        h.replay_history(data)


def test_save_reload_continue_preserves_history_and_source(tmp_path):
    h = history_api()
    p = example_project()
    h.start_history(p, "new_document")
    p.targets[0].panels[0].series[0].points[0].y_value = 1.234567890123
    h.checkpoint(p, "point.edit", "human")
    path = save_project(p, tmp_path / "paper.sfeproj")
    reopened = load_project(path)
    assert reopened.source_document_bytes == b"PDF bytes"
    assert h.verify_history(reopened)["valid"]
    count = len(reopened.operation_history["events"])
    reopened.targets[0].panels[0].series[0].points.clear()
    h.checkpoint(reopened, "point.delete", "human")
    save_project(reopened, path)
    final = load_project(path)
    assert len(final.operation_history["events"]) > count
    assert h.verify_history(final)["valid"]
    with zipfile.ZipFile(path) as z:
        assert "operation_history" in json.loads(z.read("manifest.json"))
    assert {f.name for f in tmp_path.iterdir()} == {"paper.sfeproj"}


def test_legacy_import_does_not_invent_deleted_objects(tmp_path):
    h = history_api()
    p = example_project()
    data = p.to_dict()
    data.pop("operation_history", None)
    path = tmp_path / "old.sfeproj"
    path.write_text(json.dumps(data), encoding="utf8")
    reopened = load_project(path)
    assert reopened.operation_history["origin"] == "legacy_import"
    # This legacy fixture has a transform but no calibration controls. The
    # new guard is a present-time system action, never invented past edits.
    assert [e['action'] for e in reopened.operation_history['events']] == ['calibration.invalid_saved_values']
    assert all(e['actor']=='system' for e in reopened.operation_history['events'])
    assert reopened.operation_history['baseline']['targets']==data['targets']
    original_ids=[q['point_id'] for q in data['targets'][0]['panels'][0]['series'][0]['points']]
    assert [q.point_id for q in reopened.targets[0].panels[0].series[0].points]==original_ids
    assert h.replay_history(reopened.operation_history) == h.state_of(reopened)


def test_save_refuses_tampered_history_without_overwriting_file(tmp_path):
    h = history_api()
    p = example_project()
    h.start_history(p, "new_document")
    path = save_project(p, tmp_path / "paper.sfeproj")
    before = path.read_bytes()
    p.operation_history["baseline_sha256"] = "tampered"
    with pytest.raises(ValueError, match="历史|追溯"):
        save_project(p, path)
    assert path.read_bytes() == before


def test_automatic_evidence_and_calibration_recalculation_remain_distinct():
    h = history_api()
    p = example_project()
    h.start_history(p, "new_document")
    automatic = copy.deepcopy(p.targets[0].to_dict())
    h.checkpoint(p, "analysis.complete", "algorithm", {"automatic_result": automatic}, force=True)
    panel = p.targets[0].panels[0]
    panel.axis_groups[0].model_params["a"] = -0.2
    panel.series[0].points[0].y_value = 6
    h.checkpoint(p, "axis.calibrate", "human")
    assert p.operation_history["events"][0]["details"]["automatic_result"] == automatic
    assert p.operation_history["events"][1]["action"] == "axis.calibrate"
    assert len(p.operation_history["events"][1]["changes"]) >= 2
    assert h.verify_history(p)["valid"]

def test_background_candidate_never_mutates_live_manual_state():
    h = history_api()
    p = example_project()
    h.start_history(p, 'new_document')
    target = p.targets[0]
    candidate = h.prepare_candidate(p, target, {'model': 'configured-model', 'api_key': 'secret'})
    candidate.panels[0].series[0].points[0].y_value = 99
    assert target.panels[0].series[0].points[0].y_value == 8
    target.panels[0].series[0].points[0].y_value = 7
    h.checkpoint(p, 'point.edit', 'human')
    assert h.commit_candidate(p, candidate, 'vlm.enhance') is None
    assert target.panels[0].series[0].points[0].y_value == 7
    event = p.operation_history['events'][-1]
    assert event['details']['outcome'] == 'discarded_conflict'
    assert event['details']['candidate']['panels'][0]['series'][0]['points'][0]['y_value'] == 99
    assert 'secret' not in json.dumps(p.operation_history)
    assert h.verify_history(p)['valid']


def test_background_candidate_commit_records_automatic_baseline_and_cache():
    h = history_api()
    p = example_project()
    h.start_history(p, 'new_document')
    target = p.targets[0]
    candidate = h.prepare_candidate(p, target)
    candidate.panels[0].series[0].points[0].y_value = 7
    candidate._history_job['cache']['response'] = {'x': 1}
    assert h.commit_candidate(p, candidate, 'vlm.enhance') is target
    assert target.panels[0].series[0].points[0].y_value == 7
    assert p.vlm_cache['response'] == {'x': 1}
    assert p.operation_history['events'][-1]['actor'] == 'algorithm'
    assert h.verify_history(p)['valid']


def test_background_from_previous_document_does_not_enter_new_project():
    h = history_api()
    p = example_project()
    q = example_project()
    h.start_history(p, 'new_document')
    h.start_history(q, 'new_document')
    candidate = h.prepare_candidate(p, p.targets[0])
    candidate._history_job['cache']['old'] = {'paper': 'previous'}
    original = h.state_of(q)
    assert h.commit_candidate(q, candidate, 'vlm.enhance') is None
    assert h.state_of(q) == original
    assert q.operation_history['events'] == []


def test_candidate_with_real_crop_transform_keeps_panel_identity():
    from app.workbench.models import CropTransform
    h = history_api(); p = example_project(); t = p.targets[0]
    t.transform = CropTransform(1, (0, 0, 200, 200), 300)
    panel = t.panels[0]
    h.start_history(p)
    candidate = h.prepare_candidate(p, t)
    candidate.panels[0].series[0].points[0].y_value = 123
    assert h.commit_candidate(p, candidate, 'test') is t
    assert t.panels[0] is panel
    assert h.verify_history(p)['valid']


def test_nonfinite_legacy_state_remains_recordable_and_correctable(tmp_path):
    h = history_api(); p = example_project()
    point = p.targets[0].panels[0].series[0].points[0]
    point.y_value = float('nan')
    h.start_history(p)
    with h.transaction(p, 'point.edit'):
        point.y_value = 10
    assert h.verify_history(p)['valid']
    assert 'NaN' in json.dumps(p.operation_history, allow_nan=False)
    assert h.verify_history(load_project(save_project(p, tmp_path / 'recovered.sfeproj')))['valid']


def test_final_verification_does_not_equate_boolean_and_number():
    h = history_api(); p = example_project()
    point = p.targets[0].panels[0].series[0].points[0]
    point.y_value = 1
    h.start_history(p)
    point.y_value = True
    with pytest.raises(ValueError):
        h.verify_history(p)


def test_inspector_rejects_project_without_embedded_document(tmp_path):
    from scripts.inspect_project_history import inspect
    h = history_api(); p = example_project(); h.start_history(p)
    path = tmp_path / 'missing.sfeproj'
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('manifest.json', json.dumps(p.to_dict()))
    with pytest.raises(ValueError, match='原文|自包含'):
        inspect(path)
