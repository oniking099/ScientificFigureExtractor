"""Offline contract tests: crop evidence, atomic confirmation and stable bindings."""
import base64
import copy
import hashlib
import importlib
import json

import cv2
import numpy as np
import pymupdf
import pytest
from openpyxl import load_workbook

from app.io.document import Document
from app.io.exporter import export_paper_workbook
from app.workbench.figure_schema import FigureSchema
from app.workbench.models import (AxisGroup, AxisTick, CropTransform, DataPoint,
                                  ExtractionTarget, Panel, Series, WorkbenchProject)
from app.workbench.project_store import load_project, save_project


def service():
    assert importlib.util.find_spec('app.workbench.semantic_capture'), 'semantic capture service missing'
    return importlib.import_module('app.workbench.semantic_capture')


def proposal(field, value, panel_id='', axis_group_id='', series_id='', **extra):
    return dict(field=field, value=value, panel_id=panel_id, axis_group_id=axis_group_id,
                series_id=series_id, evidence='Visible source caption', **extra)


@pytest.fixture
def target():
    panels = []
    for pid in ('p1', 'p2'):
        axes = [AxisGroup(group_id=f'{pid}-{role}', role=role, side=side, label=label,
                          unit=unit, model_params={'a': .125, 'b': 3},
                          ticks=[AxisTick(pixel=10, value=1, source='manual')],
                          fit_error={'r2': 1}, confidence=.9, review_state='MANUAL_CORRECTED',
                          pixel_to_value_cache={'10': 1})
                for role, side, label, unit in [('x', 'bottom', 'Time', 'd'),
                                                ('y', 'left', 'Length', 'cm')]]
        series = []
        for suffix in ('s1', 's2'):
            point = DataPoint(point_id=f'{pid}-{suffix}-pt', pixel_x=31, pixel_y=49,
                              x_value=2.125, y_value=7.00012345, error=.3,
                              error_upper=.4, error_lower=.2, error_pixel_upper=45,
                              error_pixel_lower=51, original_y_value=6.9,
                              source='manual', correction_reason='reviewed',
                              review_state='MANUAL_CORRECTED', confidence=.7,
                              extra={'error_type': 'Unknown', 'manual_fields': ['y_value', 'error'],
                                     'manual_y_value': 7.00012345, 'manual_error_value': .3,
                                     'error_x_left': .1, 'error_x_right': .2,
                                     'manual_error_endpoint': {'x': 31, 'y': 45}})
            series.append(Series(series_id=f'{pid}-{suffix}', name='same label',
                                 axis_group_id=f'{pid}-y', points=[point]))
        panels.append(Panel(panel_id=pid, label='a', title='same title',
                            axis_groups=axes, series=series))
    return ExtractionTarget(target_id='t1', caption='existing caption', figure_no='Fig. 1',
                            panels=panels, transform=CropTransform(1, (0, 0, 100, 100), 300),
                            figure_schema=FigureSchema(figure_no='Fig. 1', replication='old n',
                                                       x_var={'name': 'legacy X', 'unit': 'h'}))


@pytest.fixture
def document(tmp_path):
    path = tmp_path / 'source.pdf'
    pdf = pymupdf.open()
    for n in range(2):
        page = pdf.new_page(width=200, height=160)
        page.insert_text((10, 30), f'Fig. {n+1}: Length; n = 6; error bars = SE')
    pdf.save(path)
    pdf.close()
    doc = Document(path)
    yield doc
    doc.close()


def attachment():
    image = np.full((10, 20, 3), 255, dtype=np.uint8)
    ok, data = cv2.imencode('.png', image)
    assert ok
    return dict(id='cap-1', role='caption', page_no=2, bbox_pt=[0, 0, 100, 40],
                panel_id='', image_png_b64=base64.b64encode(data).decode('ascii'),
                source_hash='pdf-hash', status='captured')


def protected_state(target):
    """Only labels, units, names and unprotected error-type semantics may change."""
    state = copy.deepcopy([p.to_dict() for p in target.panels])
    for panel in state:
        for axis in panel['axis_groups']:
            axis.pop('label'); axis.pop('unit')
        for series in panel['series']:
            series.pop('name')
            for point in series['points']:
                point['extra'].pop('error_type', None)
    return state


def test_capture_renders_source_page_without_appending_or_changing_target(target, document):
    before = copy.deepcopy(target.to_dict())
    crop = service().capture_attachment(document, target, 2, (0, 0, 160, 50), 'caption', 'p1')
    assert target.to_dict() == before
    assert crop['id'] and crop['status'] == 'captured'
    assert crop['page_no'] == 2 and crop['bbox_pt'] == [0, 0, 160, 50]
    assert crop['panel_id'] == 'p1' and crop['role'] == 'caption'
    assert crop['source_hash'] == hashlib.sha256(document.path.read_bytes()).hexdigest()
    png = base64.b64decode(crop['image_png_b64'])
    image = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
    assert image.shape[0] > 200 and image.shape[1] > 600
    assert (image < 100).any()
    assert service().capture_attachment(document, target, 2, (0, 0, 160, 50), 'caption')['id'] != crop['id']


@pytest.mark.parametrize('page,box,panel', [(0, (0,0,10,10), ''), (3, (0,0,10,10), ''),
    (1, (10,0,5,10), ''), (1, (0,0,float('nan'),10), ''), (1, (0,0,10,10), 'missing')])
def test_invalid_capture_is_rejected_without_mutating_target(target, document, page, box, panel):
    before = copy.deepcopy(target.to_dict())
    with pytest.raises(ValueError):
        service().capture_attachment(document, target, page, box, 'caption', panel)
    assert target.to_dict() == before


def test_recognize_uses_image_inventory_and_does_not_apply(target, monkeypatch):
    from app.vlm import runtime
    crop = attachment(); before = copy.deepcopy(target.to_dict()); original = copy.deepcopy(crop)
    config = {'enabled': True, 'api_key': 'PRIVATE_SENTINEL'}; cache = {}
    raw = {'text': 'n=6; error bars SE', 'proposals': [proposal('replication', '6', 'p1')], 'warnings': []}
    def fake_call(name, prompt, version, image, cfg, project_cache):
        assert name == 'P7-semantic-capture' and version == 'P7-semantic-capture-v1'
        assert image == base64.b64decode(crop['image_png_b64'])
        assert cfg is config and project_cache is cache
        for word in ('p1', 'p2', 'p1-y', 'p2-s2', 'same label', 'Length', 'axis_unit', 'error_type'):
            assert word in prompt
        assert 'PRIVATE_SENTINEL' not in prompt
        assert '7.00012345' not in prompt and 'manual_error_endpoint' not in prompt
        return raw
    monkeypatch.setattr(runtime, 'vlm_call', fake_call)
    result = service().recognize_attachment(crop, target, config, cache)
    assert result['proposals'] == raw['proposals'] and result['text'] == raw['text']
    assert result['raw_output'] == raw
    assert crop == original and target.to_dict() == before


@pytest.mark.parametrize('raw', [None, [], {'text': 'unsafe', 'proposals': [proposal('x_value', '33')]},
    {'text': 'unsafe', 'proposals': [proposal('caption', 'new')], 'x_values': [3,4]},
    {'text': 'bad', 'proposals': [proposal('replication', 6, 'p1')]}])
def test_malformed_or_numeric_model_results_fail_closed(target, monkeypatch, raw):
    from app.vlm import runtime
    monkeypatch.setattr(runtime, 'vlm_call', lambda *args: raw)
    before = copy.deepcopy(target.to_dict())
    result = service().recognize_attachment(attachment(), target, {}, {})
    assert result['proposals'] == [] and result['warnings']
    assert result['raw_output'] == raw
    assert target.to_dict() == before


def test_invalid_binding_does_not_discard_independent_caption(target, monkeypatch):
    from app.vlm import runtime
    raw = {'text': 'caption text', 'proposals': [proposal('caption', 'new'),
            proposal('axis_unit','m','p2','p1-y')]}
    monkeypatch.setattr(runtime, 'vlm_call', lambda *args: raw)
    before = copy.deepcopy(target.to_dict())
    result = service().recognize_attachment(attachment(), target, {}, {})
    assert result['proposals'] == [raw['proposals'][0]]
    assert result['skipped_proposals'][0]['proposal'] == raw['proposals'][1]
    assert result['raw_output'] == raw
    assert target.to_dict() == before


@pytest.mark.parametrize('bad', [proposal('x', '10'), proposal('error', '.2'),
    proposal('caption', ''), proposal('replication', '', 'p1'), proposal('axis_label','new','p2','p1-y'),
    proposal('series_name','new','p1',series_id='p2-s1'), proposal('axis_unit','m','p1'),
    proposal('replication','6'), proposal('factor','warm','p1'),
    proposal('factor','warm','p1',name=''), proposal('caption','new','p1'),
    proposal('caption','new',x_value='4'), proposal('error_type','SE','missing'),
    proposal('factor',{'bad': 'nested'},'p1',name='temperature'),
    proposal('replication',6,'p1'), proposal('error_type','4.2','p1'),
    proposal('caption', 'new', series_id='p1-s1')])
def test_invalid_batch_is_atomic_including_valid_prefix(target, bad):
    crop = attachment(); target.semantic_attachments = [crop]
    before = copy.deepcopy(target.to_dict()); old_crop = copy.deepcopy(crop)
    with pytest.raises(ValueError):
        service().apply_proposals(target, crop, [proposal('figure_no','Fig. 2'), bad])
    assert target.to_dict() == before and crop == old_crop


def test_confirmed_metadata_changes_only_explicit_bindings_and_preserves_manual_error(target):
    api = service(); crop = attachment(); target.semantic_attachments = [crop]
    manual = target.panels[0].series[1].points[0]
    manual.extra.update(error_type='SD', manual_error_type=True)
    before = protected_state(target)
    selected = [proposal('figure_no','Fig. 9'), proposal('a1_semantic','Leaf length'),
                proposal('caption','Reviewed caption'), proposal('axis_label','Height','p1','p1-y'),
                proposal('axis_unit','mm','p1','p1-y'), proposal('series_name','renamed','p1',series_id='p1-s1'),
                proposal('replication','6','p1'), proposal('error_type','SE','p1'),
                proposal('factor','warm','p1',series_id='p1-s1',name='temperature')]
    crop['result'] = {'text': 'original evidence', 'proposals': copy.deepcopy(selected), 'raw_output': {'all': 'raw'}}
    applied = api.apply_proposals(target, crop, selected)
    assert len(applied) == len(selected)
    assert crop['status'] == 'confirmed' and crop['confirmed_values'] == selected
    assert crop['result']['text'] == 'original evidence' and crop['result']['raw_output'] == {'all':'raw'}
    assert target.figure_no == target.figure_schema.figure_no == 'Fig. 9'
    assert target.caption == 'Reviewed caption' and target.figure_schema.a1_semantic == 'Leaf length'
    assert target.panels[0].axis_groups[1].label == 'Height'
    assert target.panels[0].axis_groups[1].unit == 'mm'
    assert target.panels[1].axis_groups[1].label == 'Length'
    assert target.panels[1].axis_groups[1].unit == 'cm'
    assert target.panels[0].series[0].name == 'renamed' and target.panels[1].series[0].name == 'same label'
    assert target.panels[0].series[0].points[0].extra['error_type'] == 'SE'
    assert manual.extra['error_type'] == 'SD'
    assert target.panels[1].series[0].points[0].extra['error_type'] == 'Unknown'
    assert protected_state(target) == before
    assert target.figure_schema.replication == 'old n'
    assert api.proposal_current_value(target, proposal('replication','7','p1')) == '6'
    assert api.proposal_current_value(target, proposal('replication','7','p2')) == 'old n'
    assert api.proposal_current_value(target, selected[-1]) == 'warm'
    assert 'cap-1' in json.dumps(target.figure_schema.sources)
    assert 'p1-y' in api.proposal_binding_label(target, selected[3])
    assert 'p1-s1' in api.proposal_binding_label(target, selected[-1])


def test_unselected_and_empty_confirmation_leave_existing_values_unchanged(target):
    api = service(); crop = attachment()
    crop['result'] = {'text': 'n=6', 'proposals': [proposal('caption','new'), proposal('replication','6','p1')]}
    target.semantic_attachments = [crop]
    before = copy.deepcopy(target.to_dict())
    assert api.apply_proposals(target,crop,[]) == [] and target.to_dict() == before
    api.apply_proposals(target,crop,[crop['result']['proposals'][1]])
    assert target.caption == 'existing caption'
    assert api.proposal_current_value(target, proposal('caption','?')) == 'existing caption'


def test_gui_helpers_tolerate_unbound_and_invalid_proposals(target, monkeypatch):
    api = service()
    for unbound in (proposal('axis_label','Height'), proposal('factor','warm',name='site'),
                    proposal('axis_unit','mm','p2','p1-y'), {}, None):
        assert api.proposal_current_value(target, unbound) == ''
        assert api.proposal_binding_label(target, unbound) == ''
    from app.vlm import runtime
    unbound = proposal('axis_label','Height')
    monkeypatch.setattr(runtime, 'vlm_call', lambda *args: {'text':'Height','proposals':[unbound]})
    result = api.recognize_attachment(attachment(),target,{}, {})
    assert result['proposals'] == [unbound] and result['warnings']
    with pytest.raises(ValueError):
        api.apply_proposals(target,attachment(),result['proposals'])


def test_attachment_survives_self_contained_project_and_snapshot_is_detached(target, document, tmp_path):
    crop = attachment(); target.semantic_attachments = [crop]
    crop['result'] = {'text': 'raw caption', 'proposals': [], 'warnings': ['uncertain']}
    snapshot = target.to_dict()
    crop['result']['text'] = 'edited'
    assert snapshot['semantic_attachments'][0]['result']['text'] == 'raw caption'
    project = WorkbenchProject(targets=[target], document_path=str(document.path))
    restored = load_project(save_project(project, tmp_path/'project.sfeproj'))
    assert restored.targets[0].semantic_attachments == target.semantic_attachments
    assert restored.source_document_bytes == document.path.read_bytes()
    assert protected_state(restored.targets[0]) == protected_state(target)
    legacy = target.to_dict(); legacy.pop('semantic_attachments')
    assert ExtractionTarget.from_dict(legacy).semantic_attachments == []


def test_confirmed_schema_survives_rule_rebuild_and_llm_merge(target):
    from app.workbench.figure_schema import build_rule_schema, apply_llm_schema
    api = service(); crop = attachment(); target.semantic_attachments = [crop]
    api.apply_proposals(target,crop,[proposal('a1_semantic','Reviewed title'),
        proposal('replication','6','p1'),
        proposal('factor','warm','p1',series_id='p1-s1',name='temperature')])
    target.figure_schema = build_rule_schema(target)
    apply_llm_schema(target.figure_schema, {'a1_semantic':'bad title','replication':'99',
        'experiment_factors':[{'name':'temperature','levels':['wrong']}]})
    assert target.figure_schema.a1_semantic == 'Reviewed title'
    assert api.proposal_current_value(target,proposal('replication','?','p1')) == '6'
    assert api.proposal_current_value(target,proposal('factor','?','p1',series_id='p1-s1',name='temperature')) == 'warm'


def test_empty_new_fields_keep_legacy_canonical_state(tmp_path):
    from app.workbench.history import verify_history, transaction
    # Fixed legacy wire state, independent of the current model's serializer.
    # Neither semantic_attachments nor scoped_metadata existed in this format.
    legacy_target = {
        'target_id':'legacy-table', 'page_no':1, 'bbox_pt':[0,0,100,100], 'kind':'table',
        'selection_method':'MANUAL', 'auto_confidence':0.0, 'auto_evidence':[],
        'source_dpi':120.0, 'analysis_dpi':300.0, 'transform':None, 'panels':[],
        'selected_panel_ids':[], 'caption':'Legacy caption', 'chart_type':'unknown',
        'figure_no':'Table 1', 'figure_schema':{
            'figure_no':'Table 1', 'a1_semantic':'Legacy title', 'experiment_factors':[],
            'metrics':[], 'x_var':{}, 'replication':'', 'error_notation':{},
            'stats_rows':[], 'sources':{},
        },
        'table_cells':[{'row':0,'col':0,'text':'Height (cm)'},
                       {'row':1,'col':0,'text':'7.123456789','source':'manual'}],
        'table_header_rows':1, 'no_split':False, 'semantic_report':None,
        'non_metric_series':[], 'confirmed_excluded_series_ids':[],
        'continue_table_from':'', 'merged_into':'', 'created_at':100.0,
    }
    baseline = {
        'document_path':'', 'document_hash':'', 'source_document_name':'',
        'mode':'SEMI_AUTO', 'targets':[legacy_target], 'corrections_log':[],
        'llm_usage':[], 'vlm_cache':{}, 'view_state':{}, 'export_overrides':{},
        'created_at':100.0, 'embedded_source_sha256':'',
    }
    def digest(value):
        encoded = json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
        return hashlib.sha256(encoded.encode('utf-8')).hexdigest()
    current = copy.deepcopy(baseline)
    current['targets'][0]['caption'] = 'Legacy reviewed caption'
    event = {
        'seq':1, 'event_id':'legacy-event-1', 'at':101.0,
        'action':'caption.edit', 'actor':'human', 'runtime':{}, 'details':{},
        'changes':[{'path':['targets',0,'caption'], 'before_present':True, 'after_present':True,
                    'before':'Legacy caption', 'after':'Legacy reviewed caption'}],
        'before_sha256':digest(baseline), 'after_sha256':digest(current),
        'previous_sha256':digest(baseline),
    }
    event['event_sha256'] = digest(event)
    history = {'schema_version':1, 'origin':'legacy_import', 'started_at':100.0,
               'runtime':{}, 'baseline':baseline, 'baseline_sha256':digest(baseline), 'events':[event]}
    manifest = copy.deepcopy(current)
    manifest.pop('embedded_source_sha256')
    manifest.update(updated_at=101.0,operation_history=history)
    source = tmp_path/'legacy-canonical.sfeproj'
    source.write_text(json.dumps(manifest,ensure_ascii=False),encoding='utf-8')
    project = load_project(source)
    assert verify_history(project)['valid']
    assert project.operation_history == history
    assert project.targets[0].to_dict() == current['targets'][0]
    assert 'semantic_attachments' not in project.targets[0].to_dict()
    assert 'scoped_metadata' not in project.targets[0].figure_schema.to_dict()
    restored = load_project(save_project(project,tmp_path/'old-project.sfeproj'))
    assert verify_history(restored)['valid']
    original_history = copy.deepcopy(restored.operation_history)
    old_target = restored.targets[0]
    before_cells = copy.deepcopy(old_target.table_cells)
    crop = attachment()
    with transaction(restored, 'semantic.attachment.apply', 'human'):
        old_target.semantic_attachments.append(crop)
        service().apply_proposals(old_target, crop, [proposal('a1_semantic','Reviewed archive title')])
    assert verify_history(restored)['valid']
    reopened = load_project(save_project(restored,tmp_path/'old-with-capture.sfeproj'))
    assert verify_history(reopened)['valid']
    assert reopened.targets[0].figure_schema.a1_semantic == 'Reviewed archive title'
    assert reopened.targets[0].table_cells == before_cells
    assert reopened.targets[0].semantic_attachments == [crop]
    assert reopened.operation_history['baseline'] == baseline
    assert reopened.operation_history['baseline_sha256'] == history['baseline_sha256']
    assert reopened.operation_history['events'][:len(original_history['events'])] == original_history['events']


def test_reconfirm_keeps_original_model_proposals_and_earlier_confirmations(target):
    api = service(); crop = attachment()
    crop['result'] = {'text':'original','proposals':[proposal('caption','model caption')], 'warnings':[]}
    raw = copy.deepcopy(crop['result'])
    api.apply_proposals(target,crop,[proposal('caption','first edit')])
    api.apply_proposals(target,crop,[proposal('a1_semantic','reviewed title')])
    api.apply_proposals(target,crop,[proposal('caption','second edit')])
    assert crop['result'] == raw
    assert {p['field']:p['value'] for p in crop['confirmed_values']} == {'caption':'second edit','a1_semantic':'reviewed title'}
    assert [p['previous_value'] for p in crop['applied_records'] if p['field']=='caption'] == ['existing caption','first edit']


def test_conflicting_duplicate_batch_rejects_before_mutation(target):
    before = copy.deepcopy(target.to_dict()); crop = attachment()
    with pytest.raises(ValueError):
        service().apply_proposals(target,crop,[proposal('caption','one'),proposal('caption','two')])
    assert target.to_dict() == before and crop['status'] == 'captured'


def test_series_error_type_overrides_panel_without_touching_manual_fields(target):
    api = service(); crop = attachment()
    manual = target.panels[0].series[1].points[0]
    manual.extra['manual_fields'].append('error_type')
    manual.extra['error_type'] = 'CI'
    before = protected_state(target)
    api.apply_proposals(target,crop,[proposal('error_type','SD','p1',series_id='p1-s1'),
                                     proposal('error_type','SE','p1')])
    assert target.panels[0].series[0].points[0].extra['error_type'] == 'SD'
    assert manual.extra['error_type'] == 'CI'
    assert protected_state(target) == before


def test_scoped_factors_replication_axis_headers_reach_excel_and_gui(target, tmp_path):
    api = service(); crop = attachment(); target.semantic_attachments = [crop]
    selected = [proposal('replication','6','p1'), proposal('replication','8','p2'),
        proposal('replication','7','p1',series_id='p1-s2'),
        proposal('factor','warm','p1',series_id='p1-s1',name='temperature'),
        proposal('factor','cold','p1',series_id='p1-s2',name='temperature'),
        proposal('factor','field','p2',name='site'),
        proposal('axis_label','Height','p1','p1-y'), proposal('axis_unit','mm','p1','p1-y'),
        proposal('axis_label','Age','p1','p1-x'), proposal('axis_unit','d','p1','p1-x')]
    api.apply_proposals(target,crop,selected)
    project = load_project(save_project(WorkbenchProject(targets=[target]), tmp_path/'scope.sfeproj'))
    target = project.targets[0]
    output = export_paper_workbook(project, tmp_path/'out.xlsx')
    book = load_workbook(output)
    sheet = book['Sheet1']; headers = [cell.value for cell in sheet[4]]
    def cell(row, name):
        return sheet.cell(row, headers.index(name)+1).value
    assert [cell(r,'n(leaves)') for r in (5,6,7,8)] == ['6','7','8','8']
    assert [cell(r,'temperature') for r in (5,6,7,8)] == ['warm','cold',None,None]
    assert [cell(r,'site') for r in (5,6,7,8)] == [None,None,'field','field']
    assert cell(5,'Height (mm)') == pytest.approx(7.00012345)
    assert cell(7,'Length (cm)') == pytest.approx(7.00012345)
    assert any('Age' in (h or '') for h in headers)
    book.close()
    from PySide6.QtWidgets import QApplication
    from app.gui.pages.points_page import PointsPage
    qapp = QApplication.instance() or QApplication([])
    page = PointsPage(None)
    try:
        page._target = target; page._panel = target.panels[0]; page._focus_mode = False
        page._reload_table()
        gui_headers = [page.table.horizontalHeaderItem(c).text() for c in range(page.table.columnCount())]
        assert 'Age (d)' in gui_headers and 'Height (mm)' in gui_headers
        tc = gui_headers.index('temperature'); sc = gui_headers.index('site')
        assert [page.table.item(r,tc).text() for r in (0,1)] == ['warm','cold']
        assert [page.table.item(r,sc).text() for r in (0,1)] == ['','']
        page._panel = target.panels[1]; page._reload_table()
        assert [page.table.item(r,tc).text() for r in (0,1)] == ['','']
        assert [page.table.item(r,sc).text() for r in (0,1)] == ['field','field']
    finally:
        page.close(); page.deleteLater(); qapp.processEvents()


@pytest.fixture
def table_target():
    # Deliberately non-row-major storage: confirmation must not reorder cells.
    return ExtractionTarget(target_id='table1', kind='table', figure_no='Table 1',
        table_header_rows=2, table_cells=[
            {'row':2, 'col':1, 'text':'0.314159', 'source':'manual'},
            {'row':0, 'col':0, 'text':'Length', 'bbox':[1,2,3,4]},
            {'row':1, 'col':0, 'text':'cm', 'source':'manual'},
            {'row':3, 'col':0, 'text':'12.875'},
            {'row':0, 'col':1, 'text':'SE'},
            {'row':1, 'col':1, 'text':''},
            {'row':2, 'col':0, 'text':'7.123456789'},
            {'row':3, 'col':1, 'text':'0.271828'},
        ])


def table_proposal(value, row='0', column='0', **extras):
    return proposal('table_header', value, row_index=row, column_index=column, **extras)


def test_table_header_recognition_sends_only_existing_headers(table_target, monkeypatch):
    api = service()
    from app.vlm import runtime
    candidate = table_proposal('Height')
    def fake_call(name, prompt, version, image, cfg, cache):
        inventory = json.loads(prompt.split('Inventory:\n', 1)[1])
        assert inventory['table_headers'] == [
            {'row_index':'0', 'column_index':'0', 'text':'Length'},
            {'row_index':'1', 'column_index':'0', 'text':'cm'},
            {'row_index':'0', 'column_index':'1', 'text':'SE'},
            {'row_index':'1', 'column_index':'1', 'text':''},
        ]
        assert inventory['panels'] == []
        assert 'row_index' in prompt and 'column_index' in prompt and 'table_header' in prompt
        for numeric in ('7.123456789','0.314159','12.875','0.271828'):
            assert numeric not in prompt
        return {'text':'Height (cm)', 'proposals':[candidate], 'warnings':[]}
    monkeypatch.setattr(runtime,'vlm_call',fake_call)
    before = copy.deepcopy(table_target.to_dict())
    result = api.recognize_attachment(attachment(),table_target,{}, {})
    assert result['proposals'] == [candidate] and not result['warnings']
    assert table_target.to_dict() == before


def test_two_level_table_header_confirmation_persists_and_exports_without_numeric_changes(table_target, tmp_path):
    api = service(); crop = attachment(); table_target.semantic_attachments = [crop]
    selected = [table_proposal('Height'), table_proposal('mm', '1'), table_proposal('SD','0','1')]
    crop['result'] = {'text':'raw model table evidence','proposals':copy.deepcopy(selected),'warnings':[]}
    before = copy.deepcopy(table_target.table_cells)
    cell_list = table_target.table_cells; cells = list(cell_list)
    project = WorkbenchProject(targets=[table_target])
    baseline_path = export_paper_workbook(project,tmp_path/'before-table.xlsx')
    assert api.proposal_current_value(table_target,selected[0]) == 'Length'
    assert api.proposal_current_value(table_target,selected[1]) == 'cm'
    assert '1' in api.proposal_binding_label(table_target,selected[1])
    records = api.apply_proposals(table_target,crop,selected)
    assert len(records) == 3 and len(crop['confirmed_values']) == 3
    expected = copy.deepcopy(before)
    expected[1]['text'] = 'Height'; expected[2]['text'] = 'mm'; expected[4]['text'] = 'SD'
    assert table_target.table_cells == expected
    assert table_target.table_cells is cell_list
    assert all(old is current for old,current in zip(cells,table_target.table_cells))
    assert table_target.panels == [] and table_target.table_header_rows == 2
    assert crop['result']['proposals'] == selected
    assert len(table_target.figure_schema.sources['semantic_capture']) == 3
    # A repeat edit updates only its own row/column confirmation.
    api.apply_proposals(table_target,crop,[table_proposal('Height revised')])
    expected[1]['text'] = 'Height revised'
    assert len(crop['confirmed_values']) == 3
    reopened = load_project(save_project(project,tmp_path/'table-header.sfeproj'))
    assert reopened.targets[0].table_cells == expected
    assert reopened.targets[0].semantic_attachments == table_target.semantic_attachments
    from app.workbench.history import verify_history
    assert verify_history(reopened)['valid']
    after_path = export_paper_workbook(reopened,tmp_path/'after-table.xlsx')
    before_book, after_book = load_workbook(baseline_path), load_workbook(after_path)
    try:
        old_sheet, new_sheet = before_book['Sheet1'], after_book['Sheet1']
        assert new_sheet['C5'].value == 'Height revised (mm)'
        assert new_sheet['D5'].value == 'Height revised-sd (mm)'
        assert old_sheet['C5'].value == 'Length (cm)'
        assert old_sheet['D5'].value == 'Length-se (cm)'
        old_values = [[old_sheet.cell(r,c).value for c in (3,4)] for r in (7,8)]
        new_values = [[new_sheet.cell(r,c).value for c in (3,4)] for r in (7,8)]
        assert old_values == new_values == [[7.123456789,0.314159],[12.875,0.271828]]
    finally:
        before_book.close(); after_book.close()


@pytest.mark.parametrize('bad', [table_proposal('no data edit','2','0'),
    table_proposal('missing row','8','0'), table_proposal('missing column','0','8'),
    table_proposal('negative','-1'), table_proposal('fraction','0.0'),
    table_proposal('integer typed',0), table_proposal('bool typed',False),
    table_proposal('missing index',''), table_proposal('bad column','0','NaN'),
    table_proposal('wrong binding',panel_id='p1')])
def test_table_header_rejects_invalid_binding_and_data_rows_atomically(table_target,bad):
    api = service(); crop = attachment(); table_target.semantic_attachments = [crop]
    before = copy.deepcopy(table_target.to_dict())
    assert api.proposal_current_value(table_target,bad) == ''
    assert api.proposal_binding_label(table_target,bad) == ''
    with pytest.raises(ValueError):
        api.apply_proposals(table_target,crop,[table_proposal('valid prefix'),bad])
    assert table_target.to_dict() == before and crop['status'] == 'captured'


def test_table_header_rejects_chart_duplicate_cells_and_duplicate_coordinates(target,table_target):
    api = service(); crop = attachment()
    with pytest.raises(ValueError):
        api.apply_proposals(target,crop,[table_proposal('not a table')])
    with pytest.raises(ValueError):
        api.apply_proposals(table_target,crop,[table_proposal('first'),table_proposal('second','00','00')])
    table_target.table_cells.append(copy.deepcopy(table_target.table_cells[1]))
    before = copy.deepcopy(table_target.to_dict())
    with pytest.raises(ValueError):
        api.apply_proposals(table_target,crop,[table_proposal('ambiguous')])
    assert table_target.to_dict() == before


def test_table_indexes_do_not_enable_extra_bindings_on_existing_fields(target):
    with pytest.raises(ValueError):
        service().apply_proposals(target,attachment(),[proposal('caption','new',row_index='0',column_index='0')])


def test_unbound_table_header_remains_editable_but_cannot_apply(table_target,monkeypatch):
    from app.vlm import runtime
    candidate = proposal('table_header','Height',row_index='',column_index='')
    monkeypatch.setattr(runtime,'vlm_call',lambda *args: {'text':'Height','proposals':[candidate]})
    api = service()
    result = api.recognize_attachment(attachment(),table_target,{}, {})
    assert result['proposals'] == [candidate] and result['warnings']
    assert api.proposal_current_value(table_target,candidate) == ''
    with pytest.raises(ValueError):
        api.apply_proposals(table_target,attachment(),result['proposals'])


def test_apply_clones_only_persisted_data_not_live_runtime_handles(target):
    class RuntimeHandle:
        def __deepcopy__(self, memo):
            raise AssertionError('runtime engine/image/project must not be copied')
    engine, project, image = RuntimeHandle(), RuntimeHandle(), RuntimeHandle()
    target._history_engine = engine; target._history_project = project; target._analysis_image = image
    panel = target.panels[0]; axis = panel.axis_groups[1]; series = panel.series[0]; point = series.points[0]
    before = protected_state(target)
    service().apply_proposals(target,attachment(),[proposal('axis_label','Height','p1','p1-y')])
    assert axis.label == 'Height'
    assert target.panels[0] is panel and panel.axis_groups[1] is axis
    assert panel.series[0] is series and series.points[0] is point
    assert target._history_engine is engine and target._history_project is project and target._analysis_image is image
    assert protected_state(target) == before


@pytest.mark.parametrize('required', [
    ('a1_semantic must be a short figure/table title',),
    ('replication must contain only the stated count or count range', 'without an n= prefix'),
    ('At most one proposal per unique',
     '(field, panel_id, axis_group_id, series_id, factor.name, row_index, column_index)'),
    ('Distinct X-axis categories must not become factor values shared by a whole panel or series',
     'retain the information only in text and add a warning', 'emit no proposal and never guess its scope'),
])
def test_recognition_prompt_contract_limits_semantic_scope(target, monkeypatch, required):
    """Check instructions actually sent across the VLM boundary, not source text."""
    from app.vlm import runtime
    sent = []
    raw = {'text':'Several X-axis categories; n=6; SD',
           'proposals':[proposal('a1_semantic','Response'), proposal('replication','6','p1'),
                        proposal('error_type','SD','p1')],
           'warnings':['Category-specific factors need an unsupported binding.']}
    def fake_call(name, prompt, version, image, cfg, cache):
        sent.append(prompt)
        return copy.deepcopy(raw)
    monkeypatch.setattr(runtime,'vlm_call',fake_call)
    before = copy.deepcopy(target.to_dict())
    result = service().recognize_attachment(attachment(),target,{}, {})
    assert result['proposals'] == raw['proposals'] and result['warnings'] == raw['warnings']
    assert result['text'] == raw['text'] and target.to_dict() == before
    assert len(sent) == 1
    instructions = sent[0].split('Inventory:\n',1)[0]
    for clause in required:
        assert clause in instructions


@pytest.mark.parametrize('values', [('C','D','O','DO'), ('C','C','C','C')])
def test_recognition_filters_entire_conflicting_binding_group_but_keeps_valid_metadata(target,monkeypatch,values):
    from app.vlm import runtime
    valid = [proposal('a1_semantic','Plant response'), proposal('replication','5','p1'),
             proposal('error_type','SD','p1')]
    raw = {'text':'C / D / O / DO; n=5; error bars SD',
           'proposals':valid + [proposal('factor',v,'p1',name='treatment') for v in values],
           'warnings':['Check the source crop.']}
    original = copy.deepcopy(raw)
    monkeypatch.setattr(runtime,'vlm_call',lambda *args:raw)
    crop = attachment(); old_crop = copy.deepcopy(crop); before = copy.deepcopy(target.to_dict())
    api = service(); result = api.recognize_attachment(crop,target,{}, {})
    assert result['proposals'] == valid
    assert not any(p['field']=='factor' for p in result['proposals'])
    assert result['raw_output'] == original and result['text'] == original['text'] and raw == original
    assert result['warnings'][0] == 'Check the source crop.'
    assert any('冲突' in w and 'factor' in w and 'treatment' in w for w in result['warnings'])
    assert target.to_dict() == before and crop == old_crop
    assert len(api.apply_proposals(target,crop,result['proposals'])) == 3
    assert target.figure_schema.a1_semantic == 'Plant response'
    assert api.proposal_current_value(target,proposal('replication','?','p1')) == '5'
    assert target.panels[0].series[0].points[0].extra['error_type'] == 'SD'


def test_recognition_keeps_same_factor_on_distinct_series_bindings(target,monkeypatch):
    from app.vlm import runtime
    candidates = [proposal('factor','warm','p1',series_id='p1-s1',name='temperature'),
                  proposal('factor','cold','p1',series_id='p1-s2',name='temperature'),
                  proposal('factor','field','p1',series_id='p1-s1',name='site'),
                  proposal('factor','warm','p2',series_id='p2-s1',name='temperature')]
    raw = {'text':'Explicit series metadata', 'proposals':candidates, 'warnings':[]}
    monkeypatch.setattr(runtime,'vlm_call',lambda *args:raw)
    api = service(); result = api.recognize_attachment(attachment(),target,{}, {})
    assert result['proposals'] == candidates and result['warnings'] == []
    assert len(api.apply_proposals(target,attachment(),result['proposals'])) == 4


def test_recognition_conflict_filter_preserves_unbound_table_headers_for_gui(table_target,monkeypatch):
    from app.vlm import runtime
    unbound = [table_proposal('Unbound title','',''), proposal('table_header','Another unbound title')]
    retained = [table_proposal('mm','1','0'), proposal('caption','Table caption')]
    raw = {'text':'Header transcription', 'proposals':unbound +
           [table_proposal('Height','0','0'),table_proposal('Length','00','00')] + retained,
           'warnings':[]}
    monkeypatch.setattr(runtime,'vlm_call',lambda *args:raw)
    result = service().recognize_attachment(attachment(),table_target,{}, {})
    assert result['proposals'] == unbound + retained
    assert result['raw_output'] == raw and result['text'] == raw['text']
    assert any('冲突' in w and 'table_header' in w for w in result['warnings'])
    assert sum('尚未绑定' in w for w in result['warnings']) == 2


def test_recognition_keeps_unbound_legend_candidates_for_human_binding(target,monkeypatch):
    from app.vlm import runtime
    candidates=[proposal('series_name','Control'),proposal('series_name','Treatment'),
                proposal('axis_label','Height'),proposal('axis_label','Length')]
    raw={'text':'Legend and axes','proposals':candidates,'warnings':[]}
    monkeypatch.setattr(runtime,'vlm_call',lambda *args:raw)
    result=service().recognize_attachment(attachment(),target,{}, {})
    assert result['proposals']==candidates
    assert sum('尚未绑定' in w for w in result['warnings'])==4
    assert not any('冲突' in w for w in result['warnings'])
