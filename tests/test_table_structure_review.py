"""The structure reviewer can bind existing source IDs, never supply data values."""
from copy import deepcopy

import numpy as np


def test_verified_structure_uses_only_source_ids_and_position(monkeypatch):
    from app.tables import structure_review

    image = np.full((100, 160, 3), 255, dtype='uint8')
    tokens = [
        {'id': 'h0', 'text': 'Control', 'bbox': [5, 8, 57, 22]},
        {'id': 'h1', 'text': 'Stress', 'bbox': [85, 8, 135, 22]},
        {'id': 'a', 'text': '0.07 ± 0.00 b', 'bbox': [5, 32, 60, 48]},
        {'id': 'b', 'text': '0.10 ± 0.01 a', 'bbox': [84, 32, 142, 48]},
    ]
    cells = [
        dict(row=0, col=0, token_ids=['h0'], role='header'),
        dict(row=0, col=1, token_ids=['h1'], role='header'),
        dict(row=1, col=0, token_ids=['a'], role='measurement', header_ids=['h0']),
        dict(row=1, col=1, token_ids=['b'], role='measurement', header_ids=['h1']),
    ]
    replies = []
    def reply(*args, **kwargs):
        assert 'h0' in args[1] and args[3].startswith(b'\x89PNG')
        return replies[-1]
    monkeypatch.setattr(structure_review, 'vlm_call', reply)
    def check(data):
        replies.append(data)
        return structure_review.review_structure(image, tokens, ['ambiguous header'], {'enabled': True})
    result = check({'cells': cells, 'rereads': []})
    assert result['cells'][2]['token_ids'] == ['a']
    duplicate = deepcopy(cells)
    duplicate[3]['token_ids'] = ['a']
    assert check({'cells': duplicate}) is None
    swapped = deepcopy(cells)
    swapped[2]['col'], swapped[3]['col'] = 1, 0
    assert check({'cells': swapped}) is None
    injected = deepcopy(cells)
    injected[2]['value'] = 0.42
    assert check({'cells': injected}) is None
    assert check({'rereads': [{'token_id': 'a', 'bbox': [83, 32, 142, 48]}]}) is None
    assert check({'rereads': [{'token_id': 'a', 'bbox': [3, 30, 64, 50]}]})['rereads']


def test_provisional_table_can_recover_a_chart_but_manual_table_stays_table(monkeypatch):
    from types import SimpleNamespace
    from app.gui.workbench_window import WorkbenchWindow
    from app.tables import legacy_probe
    from app.workbench.models import ExtractionTarget, Panel, AxisGroup

    target = ExtractionTarget(kind='table', chart_type='table', table_header_rows=1,
        table_cells=[dict(row=0, col=0, text=None, input_invalid=True, table_role='unknown')])
    seen = []
    def graph_analysis(candidate):
        assert candidate is not target and candidate.kind == 'chart'
        seen.append(candidate.target_id)
        candidate.panels = [Panel(axis_groups=[AxisGroup(role='y')])]
        candidate.chart_type = 'scatter'
    owner = SimpleNamespace(_engine=SimpleNamespace(analyze_target=graph_analysis))
    monkeypatch.setattr(legacy_probe, 'probe_chart_table', lambda *_: None)
    WorkbenchWindow._maybe_retype_once(owner, target, 'manual')
    assert not seen and target.kind == 'table' and target.table_cells
    WorkbenchWindow._maybe_retype_once(owner, target, 'vlm')
    assert seen == [target.target_id] and target.kind == 'chart' and target.chart_type == 'scatter'
    assert not target.table_cells and target.panels[0].axis_groups[0].role == 'y'
