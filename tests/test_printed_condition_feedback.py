from copy import deepcopy

from tests.test_chart_grid_export import source
from app.workbench.project_store import load_project


def test_manual_count_dose_and_unit_conflicts_leave_saved_values_alone():
    from app.workbench.printed_conditions import prepare_printed_conditions, point_conflicts
    for number, word, expected in [(28, 'N80',36), (30,'DQ',8), (37,'ppm',40)]:
        pr = load_project(source(number))
        t = pr.targets[0]
        original = deepcopy(t.to_dict())
        prepare_printed_conditions(pr)
        hits = [(p.point_id, message) for a in t.panels for s in a.series for p in s.points
                for _,message in point_conflicts(t,a,s,p) if word in message]
        assert len(set(key for key,_ in hits)) == expected
        assert t.to_dict() == original


def test_caption_statistic_and_reported_replication_unit():
    from app.workbench.printed_conditions import prepare_printed_conditions, chart_error_type
    from app.io.paper_sheet import project_observations
    for number,kind in [(26,'SE'),(29,'SD'),(30,'SD'),(36,'SE')]:
        pr = load_project(source(number)); t = pr.targets[0]
        prepare_printed_conditions(pr)
        assert chart_error_type(t) == kind
        assert {o.statistic_type for o in project_observations(pr,point_notes={}) if o.error is not None} == {kind}
    assert 'standard error' in pr.targets[0]._printed_conditions['caption'].lower()


def test_open_recovers_warning_ownership_without_losing_later_group_warnings():
    from app.workbench.collection_history import discard_inherited_warnings
    pr = load_project(source(26)); groups = pr.targets[0].panels
    before = [deepcopy(p.to_dict()) for p in groups]
    discard_inherited_warnings(pr)
    for index, panel in enumerate(groups):
        assert dict(panel.to_dict(),warnings=before[index]['warnings'])==before[index]
        assert sum(w['code']=='VECTOR_SOURCE' for w in panel.warnings)==1
        if index:
            assert panel.warnings==before[index]['warnings'][len(before[index-1]['warnings']):]
    saved=deepcopy([p.to_dict() for p in groups])
    discard_inherited_warnings(pr)
    assert [p.to_dict() for p in groups]==saved
