"""Real saved points are the owners; the printed frame never moves a point."""
from copy import deepcopy
from pathlib import Path

import pytest

from app.workbench.engine import WorkbenchEngine
from app.workbench.project_store import load_project, materialize_project_source, save_project


def paper(n, tmp_path):
    root = Path(r'D:\project\ACP文献\工程文件\高亮标记邓')
    path = next(root.glob(f'2026-{n} *.sfeproj'), None)
    if path is None:
        pytest.skip(f'缺少真实工程 {n}')
    project = load_project(path)
    engine = WorkbenchEngine()
    engine.load_document(materialize_project_source(project, tmp_path))
    return project, engine


def outside(panel, box):
    return sum(not (box[0] <= p.pixel_x <= box[2] and box[1] <= p.pixel_y <= box[3])
               for series in panel.series for p in series.points)


def test_27_one_physical_frame_per_group_without_reassigning_points(tmp_path):
    project, engine = paper(27, tmp_path)
    try:
        target = project.targets[0]
        before = deepcopy([t.to_dict() for t in project.targets])
        assert {p.label:outside(p,p.bbox_analysis) for p in target.panels} == {'a':0,'b':7,'c':0,'d':16}
        changes = engine.reconcile_panel_ownership(project, target)
        assert changes
        expected = {'a':(333,76,1091,689),'b':(1188,77,1956,680),
                    'c':(335,736,1094,1335),'d':(1192,731,1958,1327)}
        for p, original in zip(target.panels, before[0]['panels'], strict=True):
            assert p.plot_bbox_analysis == pytest.approx(expected[p.label], abs=4)
            assert outside(p,p.plot_bbox_analysis)==outside(p,p.bbox_analysis)==0
            assert sum(len(s.points) for s in p.series)==16
            state = p.to_dict()
            for k in ('bbox_analysis','plot_bbox_analysis','isolation_bbox'):
                if p.label!='a':
                    state[k] = original[k]
            assert state == original
        assert project.targets[1].to_dict() == before[1]
        frozen = deepcopy(target.to_dict())
        assert not engine.reconcile_panel_ownership(project,target)
        path = save_project(project,tmp_path/'fixed.sfeproj')
        assert load_project(path).targets[0].to_dict()==frozen
    finally:
        engine.document.close()


def test_29_printed_letters_bind_species_by_id_and_preserve_all_edits(tmp_path):
    from app.workbench.figure_schema import bound_factor_value
    project, engine = paper(29, tmp_path)
    try:
        target = project.targets[0]
        before = deepcopy(target.to_dict())
        assert [p.label for p in target.panels] == ['b','d','c','d']
        engine.reconcile_panel_ownership(project,target)
        factor = target.figure_schema.experiment_factors[0]
        species = ['Cotinus coggygria','Magnolia denudata'] * 2
        for p,label,name,orig in zip(target.panels,'abcd',species,before['panels'],strict=True):
            assert (p.label,p.title)==(label,name)
            assert bound_factor_value(factor,p.panel_id)==(True,name)
            assert sum(len(s.points) for s in p.series)==30
            assert dict(p.to_dict(),label=orig['label'],title=orig['title'])==orig
        assert set(factor['levels'])==set(species)
        assert target.figure_schema.metrics==before['figure_schema']['metrics']
        frozen = deepcopy(target.to_dict())
        path = save_project(project,tmp_path/'fixed.sfeproj')
        assert load_project(path).targets[0].to_dict()==frozen
    finally:
        engine.document.close()


@pytest.mark.parametrize(('number','letters'),[(27,'abcdefgh'),(29,'abcd')])
def test_fresh_crop_uses_printed_layout(number,letters,tmp_path):
    from app.core.compute_manager import ComputeManager
    from app.ocr.ocr_engine import get_ocr_engine
    from app.workbench.figure_schema import build_rule_schema
    from app.workbench.models import ExtractionTarget
    project,engine = paper(number,tmp_path)
    try:
        engine._ocr_engine = get_ocr_engine(ComputeManager(mode='cpu'), {'ocr.lang':'en'})
        assert engine._ocr_engine.name=='paddleocr'
        t = ExtractionTarget.from_dict(dict(project.targets[0].to_dict(),panels=[],selected_panel_ids=[],
                                            figure_schema=None))
        engine.analyze_target(t)
        assert [p.label for p in t.panels]==list(letters)
        assert all(p.collection['printed_panel_identity']['frame']==list(p.plot_bbox_analysis) for p in t.panels)
        if number==29:
            schema = build_rule_schema(t)
            binding = schema.experiment_factors[0]['panel_id_map']
            assert [binding[p.panel_id] for p in t.panels]==['Cotinus coggygria','Magnolia denudata']*2
    finally:
        engine.document.close()


def test_manual_titles_bounds_and_shared_positions_are_retained(tmp_path):
    from app.workbench.panel_identity import PrintedPanel, saved_changes
    project, engine = paper(29, tmp_path)
    try:
        t = project.targets[0]
        rows = [PrintedPanel(label,tuple(p.plot_bbox_analysis),tuple(p.bbox_analysis),species)
                for p,label,species in zip(t.panels,'abcd',['Cotinus coggygria','Magnolia denudata']*2)]
        # A manual crop/title and a second collection in the same plot.
        first = t.panels[0]
        first.title = '人工名称'
        first.label = '人工标签'
        first.collection['point_region_evidence'] = {'source':'manual'}
        t.panels.append(deepcopy(t.panels[1]))
        t.panels[-1].panel_id = 'another-acquisition'
        before = deepcopy(t.to_dict())
        edits,factor = saved_changes(project,t,rows)
        assert first.panel_id not in edits and t.panels[1].panel_id not in edits
        assert not factor and t.to_dict()==before
    finally:
        engine.document.close()


def test_repair_discards_stale_target_revision(tmp_path):
    from app.workbench.panel_identity import PrintedPanel
    project,engine = paper(27,tmp_path)
    try:
        target = project.targets[0]
        before = deepcopy(target.to_dict())
        events = len(project.operation_history['events'])
        def change_scope_while_reading(*_):
            target._scope_revision = getattr(target,'_scope_revision',0)+1
            return [PrintedPanel('d',(1192,731,1958,1327),(1135,710,2130,1355))]
        assert not engine.reconcile_panel_ownership(project,target,compute=change_scope_while_reading)
        assert len(project.operation_history['events'])==events and target.to_dict()==before
    finally:
        engine.document.close()
