"""Offline automatic metadata contracts; numeric data is never model output."""
from copy import deepcopy
import hashlib
import json

import pytest
from openpyxl import Workbook

from app.io.exporter import build_user_sheet
from app.workbench import semantic_capture as api
from app.workbench.figure_schema import FigureSchema, build_rule_schema
from app.workbench.models import (AxisGroup, AxisTick, DataPoint, ExtractionTarget, Panel,
                                  ReviewState, Series, WorkbenchProject)
from app.workbench.project_store import load_project, save_project
from test_semantic_capture import (attachment, proposal, protected_state, table_proposal,
                                   table_target, target)


def auto_apply(target, crop):
    assert callable(getattr(api, 'apply_automatic_proposals', None)), 'automatic service API missing'
    return api.apply_automatic_proposals(target, crop)


def crop_with(*proposals):
    crop = attachment()
    crop['result'] = {'text': 'Unabridged source transcription',
                      'proposals': deepcopy(list(proposals)),
                      'warnings': ['Retain this source warning'],
                      'raw_output': {'proposals': deepcopy(list(proposals)), 'extra': 'raw evidence'}}
    return crop


def numeric_digest(target):
    state = {'panels': protected_state(target), 'transform': target.to_dict()['transform'],
             'body': [c for c in target.table_cells if c['row'] >= target.table_header_rows]}
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def test_auto_fills_empty_explicit_bindings_without_numeric_changes_or_regrouping(target):
    target.figure_no = target.figure_schema.figure_no = target.caption = ''
    target.figure_schema.replication = ''
    panel = target.panels[0]
    axis, series, point = panel.axis_groups[1], panel.series[0], panel.series[0].points[0]
    axis.label = axis.unit = series.name = ''
    point.extra.pop('error_type')
    before = numeric_digest(target)
    selected = [proposal('figure_no', 'Fig. 9'), proposal('caption', 'Plant response caption'),
                proposal('a1_semantic', 'Plant response'), proposal('axis_label', 'Height', 'p1', 'p1-y'),
                proposal('axis_unit', 'mm', 'p1', 'p1-y'),
                proposal('series_name', 'Control', 'p1', series_id='p1-s1'),
                proposal('replication', '6', 'p1', series_id='p1-s1'),
                proposal('error_type', 'SE', 'p1', series_id='p1-s1'),
                proposal('factor', 'warm', 'p1', series_id='p1-s1', name='temperature')]
    crop = crop_with(*selected)
    raw = deepcopy(crop['result'])
    records = auto_apply(target, crop)
    assert [r['field'] for r in records] == [p['field'] for p in selected]
    assert target.figure_no == target.figure_schema.figure_no == 'Fig. 9'
    assert target.caption == 'Plant response caption' and target.figure_schema.a1_semantic == 'Plant response'
    assert (axis.label, axis.unit, series.name) == ('Height', 'mm', 'Control')
    assert point.extra['error_type'] == 'SE'
    assert target.figure_schema.scoped_metadata == {
        'p1': {'series': {'p1-s1': {'replication': '6', 'error_type': 'SE'}}}}
    factor = target.figure_schema.experiment_factors[0]
    assert factor['series_id_map'] == {'p1': {'p1-s1': 'warm'}} and 'panel_id_map' not in factor
    assert target.panels[1].axis_groups[1].label == 'Length'
    assert panel.series[1].name == 'same label' and panel.series[1].points[0].extra['error_type'] == 'Unknown'
    assert panel.series[0] is series and series.points[0] is point
    assert target.semantic_attachments == [] and numeric_digest(target) == before
    assert crop['result'] == raw and crop['status'] == 'automatic'
    assert crop['automatic_values'] == selected and not crop.get('confirmed_values')
    assert crop['applied_records'] == records and crop['skipped_proposals'] == []
    assert all(r['source'] == 'semantic_capture_automatic' and r['attachment_id'] == crop['id']
               and r['source_hash'] == 'pdf-hash' for r in records)
    assert all(r['source'] == 'semantic_capture_automatic'
               for r in target.figure_schema.sources['semantic_capture'].values())


def test_auto_preserves_all_nonempty_manual_metadata_and_types(target):
    target.chart_type = 'scatter'
    target.figure_schema.a1_semantic = 'Reviewed title'
    target.figure_schema.experiment_factors = [
        {'name': 'temperature', 'levels': ['cold'], 'value_source': 'semantic_capture',
         'series_id_map': {'p1': {'p1-s1': 'cold'}}}]
    target.panels[0].series[0].points[0].extra.update(error_type='CI', manual_error_type=True)
    before = deepcopy(target.to_dict())
    crop = crop_with(proposal('figure_no', 'Fig. 99'), proposal('caption', 'Replacement'),
                     proposal('a1_semantic', 'Replacement'), proposal('axis_label', 'Height', 'p1', 'p1-y'),
                     proposal('axis_unit', 'mm', 'p1', 'p1-y'),
                     proposal('series_name', 'Replacement', 'p1', series_id='p1-s1'),
                     proposal('replication', '6', 'p1'), proposal('error_type', 'SE', 'p1'),
                     proposal('factor', 'warm', 'p1', series_id='p1-s1', name='temperature'),
                     proposal('chart_type', 'bar'), proposal('kind', 'table'))
    assert auto_apply(target, crop) == []
    assert target.to_dict() == before
    assert len(crop['skipped_proposals']) == 11
    assert {p['reason'] for p in crop['skipped_proposals']} == {'existing_value', 'invalid'}
    assert not crop.get('confirmed_values') and crop['status'] == 'automatic'


@pytest.mark.parametrize('field', ['error_type', 'replication', 'factor'])
def test_panel_auto_preserves_existing_series_scoped_values(target, field):
    target.figure_schema.replication = ''
    for series in target.panels[0].series:
        for point in series.points:
            point.extra.pop('error_type', None)
    if field == 'factor':
        target.figure_schema.experiment_factors = [
            {'name': 'site', 'levels': ['field'], 'value_source': 'semantic_capture',
             'series_id_map': {'p1': {'p1-s1': 'field'}}}]
        candidate = proposal(field, 'greenhouse', 'p1', name='site')
    else:
        target.figure_schema.scoped_metadata = {'p1': {'series': {'p1-s1': {field: 'SE' if field == 'error_type' else '4'}}}}
        candidate = proposal(field, 'SD' if field == 'error_type' else '6', 'p1')
    before = deepcopy(target.to_dict())
    crop = crop_with(candidate, proposal('a1_semantic', 'Supported title'))
    assert [r['field'] for r in auto_apply(target, crop)] == ['a1_semantic']
    after = deepcopy(target.to_dict())
    after['figure_schema']['a1_semantic'] = before['figure_schema']['a1_semantic']
    after['figure_schema']['sources'] = before['figure_schema']['sources']
    assert after == before and crop['skipped_proposals'][0]['reason'] == 'existing_value'


def test_auto_protects_schema_figure_number_and_global_error_type(target):
    target.figure_no = ''
    target.figure_schema.error_notation = {'type': 'CI'}
    for series in target.panels[0].series:
        for point in series.points:
            point.extra.pop('error_type', None)
    before = deepcopy(target.to_dict())
    assert auto_apply(target, crop_with(proposal('figure_no', 'Fig. 7'),
                                      proposal('error_type', 'SD', 'p1'))) == []
    assert target.to_dict() == before


def test_auto_ignores_unbound_uncertain_and_malformed_rows_independently(target):
    invalid = [None, {'field': 'caption', 'value': {'text': 'nested'}},
               proposal('x_value', '100'), proposal('caption', 'unsafe', x='1'),
               proposal('axis_unit', 'mm', 'p2', 'p1-y'),
               proposal('series_name', 'Control'), proposal('axis_label', 'Height', 'p1'),
               proposal('factor', 'warm', name='temperature'),
               proposal('axis_unit', '?', 'p1', 'p1-y'),
               {**proposal('axis_label', 'Height', 'p2', 'p2-y'), 'evidence': ''},
               {**proposal('series_name', 'Treatment', 'p2', series_id='p2-s1'),
                'evidence': 'Possibly this series; binding is uncertain'}]
    crop = crop_with(*invalid, proposal('a1_semantic', 'Supported title'))
    before = deepcopy(crop['result'])
    records = auto_apply(target, crop)
    assert [r['field'] for r in records] == ['a1_semantic']
    assert target.figure_schema.a1_semantic == 'Supported title'
    assert len(crop['skipped_proposals']) == len(invalid)
    assert [r['index'] for r in crop['skipped_proposals']] == list(range(len(invalid)))
    assert {'invalid', 'unbound', 'uncertain'} <= {r['reason'] for r in crop['skipped_proposals']}
    assert crop['result'] == before


@pytest.mark.parametrize('values', [('warm', 'cold'), ('warm', 'warm')])
@pytest.mark.parametrize('reverse', [False, True])
def test_auto_filters_entire_duplicate_binding_group_without_choosing_a_winner(target, values, reverse):
    rows = [proposal('factor', v, 'p1', name='temperature') for v in values]
    rows += [proposal('factor', 'field', 'p1', series_id='p1-s1', name='site'),
             proposal('a1_semantic', 'Plant response')]
    crop = crop_with(*(list(reversed(rows)) if reverse else rows))
    records = auto_apply(target, crop)
    assert {(r['field'], r['value']) for r in records} == {('factor', 'field'), ('a1_semantic', 'Plant response')}
    assert [f['name'] for f in target.figure_schema.experiment_factors] == ['site']
    assert [r['reason'] for r in crop['skipped_proposals']] == ['duplicate_binding'] * 2


def test_auto_keeps_distinct_series_factor_values_local(target):
    crop = crop_with(proposal('factor', 'warm', 'p1', series_id='p1-s1', name='temperature'),
                     proposal('factor', 'cold', 'p1', series_id='p1-s2', name='temperature'))
    assert len(auto_apply(target, crop)) == 2
    factor = target.figure_schema.experiment_factors[0]
    assert factor['series_id_map'] == {'p1': {'p1-s1': 'warm', 'p1-s2': 'cold'}}
    assert 'panel_id_map' not in factor
    assert api.proposal_current_value(target, proposal('factor', '?', 'p2', series_id='p2-s1', name='temperature')) == ''


@pytest.mark.parametrize('name', ['Unknown Series', 'Series 1'])
def test_auto_supplements_generated_series_placeholder_with_only_unreviewed_auto_points(target, name):
    series = Series(series_id='generated', name=name, points=[DataPoint(source='auto', x_value=1, y_value=2)])
    target.panels[0].series.append(series)
    crop = crop_with(proposal('series_name', 'Control', 'p1', series_id='generated'))
    before = numeric_digest(target)
    records = auto_apply(target, crop)
    assert len(records) == 1 and records[0]['previous_value'] == name
    assert series.name == 'Control' and numeric_digest(target) == before


@pytest.mark.parametrize('protection', ['series_review', 'point_review', 'manual_source',
                                      'manual_fields', 'human_record', 'legacy_record', 'no_points', 'generic'])
def test_auto_preserves_generic_names_without_unambiguous_automatic_origin(target, protection):
    point = DataPoint(source='auto')
    series = Series(series_id='guarded', name='Series 1', points=[point])
    target.panels[0].series.append(series)
    candidate = proposal('series_name', 'Control', 'p1', series_id='guarded')
    if protection == 'series_review':
        series.review_state = ReviewState.CONFIRMED
    elif protection == 'point_review':
        point.review_state = ReviewState.MANUAL_CORRECTED
    elif protection == 'manual_source':
        point.source = 'manual'
    elif protection == 'manual_fields':
        point.extra['manual_fields'] = ['series']
    elif protection in {'human_record', 'legacy_record'}:
        api.apply_proposals(target, attachment(), [{**candidate, 'value': 'Series 1'}])
        if protection == 'legacy_record':
            for record in target.figure_schema.sources['semantic_capture'].values():
                record.pop('source')
    elif protection == 'no_points':
        series.points = []
    else:
        series.name = 'Series treatment'
    before = deepcopy(target.to_dict())
    crop = crop_with(candidate)
    assert auto_apply(target, crop) == []
    assert target.to_dict() == before and crop['skipped_proposals'][0]['reason'] == 'existing_value'


def test_auto_same_value_records_evidence_without_relabeling_human_confirmation(target):
    crop = crop_with(proposal('a1_semantic', 'Reviewed title'))
    old_records = api.apply_proposals(target, crop, crop['result']['proposals'])
    historical = deepcopy(target.figure_schema.sources['semantic_capture'])
    confirmations = deepcopy(crop['confirmed_values'])
    records = auto_apply(target, crop)
    assert len(records) == 1 and records[0]['previous_value'] == records[0]['value'] == 'Reviewed title'
    assert records[0]['source'] == 'semantic_capture_automatic'
    assert old_records[0]['source'] == 'semantic_capture_confirmed'
    assert crop['confirmed_values'] == confirmations and crop['applied_records'] == old_records + records
    assert target.figure_schema.sources['semantic_capture'] == historical
    assert len(auto_apply(target, crop_with(proposal('axis_label', 'Length', 'p1', 'p1-y')))) == 1


def test_auto_headers_only_fills_empty_bound_header_and_preserves_body(table_target):
    before = deepcopy(table_target.table_cells)
    digest = numeric_digest(table_target)
    crop = crop_with(table_proposal('Height'), table_proposal('mm', '1', '0'),
                     table_proposal('SD', '0', '1'), table_proposal('cm', '1', '1'),
                     table_proposal('999', '2', '0'), table_proposal('Unbound', '', ''))
    records = auto_apply(table_target, crop)
    assert len(records) == 1 and records[0]['row_index'] == '1' and records[0]['column_index'] == '1'
    before[5]['text'] = 'cm'
    assert table_target.table_cells == before and numeric_digest(table_target) == digest
    assert len(crop['skipped_proposals']) == 5 and table_target.kind == 'table'


def test_auto_normalizes_table_coordinates_for_duplicate_filter(table_target):
    crop = crop_with(table_proposal('cm', '1', '1'), table_proposal('cm', '01', '01'),
                     proposal('a1_semantic', 'Supported title'))
    assert [r['field'] for r in auto_apply(table_target, crop)] == ['a1_semantic']
    assert table_target.table_cells[5]['text'] == ''
    assert [r['reason'] for r in crop['skipped_proposals']] == ['duplicate_binding'] * 2


def test_auto_persists_raw_text_skips_and_both_provenances_in_sfeproj(target, tmp_path):
    crop = crop_with(proposal('a1_semantic', 'Plant response'), proposal('axis_label', 'Unbound'),
                     proposal('caption', 'Conflicting caption'))
    target.semantic_attachments.append(crop)
    api.apply_proposals(target, crop, [proposal('figure_no', 'Fig. 2')])
    original = deepcopy(crop['result'])
    auto_apply(target, crop)
    project = WorkbenchProject(targets=[target])
    reopened = load_project(save_project(project, tmp_path / 'automatic.sfeproj')).targets[0]
    assert reopened.semantic_attachments == target.semantic_attachments
    assert reopened.semantic_attachments[0]['result'] == original
    assert {r['source'] for r in reopened.semantic_attachments[0]['applied_records']} == {
        'semantic_capture_confirmed', 'semantic_capture_automatic'}
    assert reopened.figure_schema.sources == target.figure_schema.sources
    assert len(reopened.semantic_attachments[0]['skipped_proposals']) == 2
    assert numeric_digest(reopened) == numeric_digest(target)


def test_auto_no_candidates_retains_raw_without_creating_schema_or_confirmations():
    target = ExtractionTarget()
    crop = crop_with()
    before = deepcopy(target.to_dict())
    assert auto_apply(target, crop) == []
    assert target.to_dict() == before and crop['result']['raw_output'] == {'proposals': [], 'extra': 'raw evidence'}
    assert not crop.get('confirmed_values') and crop['skipped_proposals'] == []


def test_auto_batch_stages_before_publishing_target_or_attachment(target, monkeypatch):
    crop = crop_with(proposal('a1_semantic', 'Plant response'),
                     proposal('factor', 'warm', 'p1', name='temperature'))
    before, old_crop = deepcopy(target.to_dict()), deepcopy(crop)
    apply_one = api._apply_metadata
    def fail_second(staged, candidate):
        if candidate['field'] == 'factor':
            raise ValueError('simulated staging failure')
        return apply_one(staged, candidate)
    monkeypatch.setattr(api, '_apply_metadata', fail_second)
    assert callable(getattr(api, 'apply_automatic_proposals', None)), 'automatic service API missing'
    with pytest.raises(ValueError, match='simulated staging failure'):
        api.apply_automatic_proposals(target, crop)
    assert target.to_dict() == before and crop == old_crop


def test_recognition_keeps_valid_rows_after_malformed_and_wrong_binding_rows(target, monkeypatch):
    from app.vlm import runtime
    valid = proposal('a1_semantic', 'Plant response')
    raw = {'text': 'Original source', 'warnings': [],
           'proposals': [None, proposal('x_value', '42'), valid,
                         proposal('axis_unit', 'mm', 'p2', 'p1-y')]}
    monkeypatch.setattr(runtime, 'vlm_call', lambda *args: deepcopy(raw))
    crop = attachment()
    result = api.recognize_attachment(crop, target, {}, {})
    assert result['proposals'] == [valid] and result['raw_output'] == raw
    assert len(result['skipped_proposals']) == 3
    crop['result'] = result
    assert [r['field'] for r in auto_apply(target, crop)] == ['a1_semantic']
    assert crop['skipped_proposals'] == result['skipped_proposals']


def test_recognition_prompt_requests_automatic_all_field_classification_without_user_selection(target, monkeypatch):
    from app.vlm import runtime
    prompts = []
    def recognize(name, prompt, version, image, config, cache):
        prompts.append(prompt)
        return {'text': 'Unknown binding', 'proposals': [proposal('series_name', 'Control')], 'warnings': []}
    monkeypatch.setattr(runtime, 'vlm_call', recognize)
    result = api.recognize_attachment(attachment(), target, {}, {})
    instructions = prompts[0].split('Inventory:\n', 1)[0].lower()
    assert 'automatically' in instructions and 'any screenshot' in instructions
    assert all(field in instructions for field in api.FIELDS)
    assert 'for human review' not in instructions and 'choose' not in instructions
    assert 'distinct x-axis categories must not become factor values shared by a whole panel or series' in instructions
    assert not any('请选择' in warning or '请用户' in warning for warning in result['warnings'])


@pytest.fixture
def automatic_chart():
    return ExtractionTarget(target_id='auto-chart', figure_schema=FigureSchema(), panels=[
        Panel(panel_id='p', axis_groups=[AxisGroup(group_id='x', role='x'),
                                        AxisGroup(group_id='y', role='y')],
              series=[Series(series_id='s', name='Series 1', axis_group_id='y', points=[
                  DataPoint(source='auto', x_value=2.125, y_value=7.00012345,
                            error=.3, error_lower=.3, error_upper=.3)])])])


def workbook_values(target):
    book = Workbook()
    sheet = build_user_sheet(book, WorkbenchProject(targets=[target]))
    values = list(sheet.values)
    book.close()
    return values


@pytest.mark.parametrize('case', ['inline_y', 'inline_x', 'schema_unit', 'schema_inline_unit',
                                  'label_vs_y_unit', 'label_vs_x_unit', 'label_vs_schema_unit',
                                  'label_vs_schema_name'])
def test_auto_rejects_axis_conflicts_with_existing_semantics_and_preserves_excel(automatic_chart, case):
    target = automatic_chart
    axis = target.panels[0].axis_groups[0 if case in {'inline_x', 'label_vs_x_unit'} else 1]
    axis.review_state = ReviewState.MANUAL_CORRECTED
    if case.startswith('inline_'):
        axis.label = 'Length (cm)'
    elif case.startswith('label_vs_'):
        if case in {'label_vs_y_unit', 'label_vs_x_unit'}:
            axis.unit = 'cm'
    else:
        axis.label = 'Length'
    if case in {'schema_unit', 'schema_inline_unit', 'label_vs_schema_unit', 'label_vs_schema_name'}:
        target.figure_schema.metrics = [
            {'name': 'Length (cm)' if case == 'schema_inline_unit' else 'Length',
             'unit': '' if case == 'schema_inline_unit' else 'cm',
             'panel_id': 'p', 'axis_group_id': 'y', 'axis': 'Y(left)'}]
        target.figure_schema.sources['metrics'] = 'manual'
    candidate = (proposal('axis_label', 'Height' if case == 'label_vs_schema_name' else 'Length (mm)',
                          'p', axis.group_id) if case.startswith('label_vs_') else
                 proposal('axis_unit', 'mm', 'p', axis.group_id))
    before, excel, digest = deepcopy(target.to_dict()), workbook_values(target), numeric_digest(target)
    crop = crop_with(candidate)
    assert auto_apply(target, crop) == []
    assert target.to_dict() == before and workbook_values(target) == excel
    assert numeric_digest(target) == digest
    assert crop['skipped_proposals'][0]['reason'] == 'existing_value'


@pytest.mark.parametrize('unit,replacement', [('g m-2', 'kg m-2'), ('%', 'ppm'),
                                             ('umol CO2 m-2 s-1', 'mol CO2 m-2 s-1')])
def test_auto_protects_bound_schema_units_using_common_scientific_unit_parser(automatic_chart, unit, replacement):
    target = automatic_chart
    target.panels[0].axis_groups[1].label = 'Response'
    target.figure_schema.metrics = [{'name': f'Response [{unit}]', 'panel_id': 'p',
                                     'axis_group_id': 'y', 'axis': 'Y(left)'}]
    before = workbook_values(target)
    assert auto_apply(target, crop_with(proposal('axis_unit', replacement, 'p', 'y'))) == []
    assert workbook_values(target) == before


@pytest.mark.parametrize('scope', ['global', 'other_panel', 'other_axis', 'wrong_side', 'wrong_name'])
def test_auto_does_not_assign_unrelated_schema_units_to_current_axis(automatic_chart, scope):
    target = automatic_chart
    axis = target.panels[0].axis_groups[1]
    axis.label = 'Length'
    metric = {'name': 'Length (cm)', 'panel_id': 'p', 'axis_group_id': 'y', 'axis': 'Y(left)'}
    if scope == 'global':
        metric.pop('panel_id'); metric.pop('axis_group_id')
    elif scope == 'other_panel':
        metric['panel_id'] = 'other'
    elif scope == 'other_axis':
        metric['axis_group_id'] = 'other'
    elif scope == 'wrong_side':
        metric['axis'] = 'Y(right)'
    else:
        metric['name'] = 'Mass (g)'
    target.figure_schema.metrics = [metric]
    records = auto_apply(target, crop_with(proposal('axis_unit', 'mm', 'p', 'y')))
    assert len(records) == 1 and axis.unit == 'mm'


@pytest.mark.parametrize('origin', ['direct', 'schema'])
def test_auto_allows_label_that_agrees_with_existing_unit(automatic_chart, origin):
    target = automatic_chart
    axis = target.panels[0].axis_groups[1]
    if origin == 'direct':
        axis.unit = 'cm'
    else:
        target.figure_schema.metrics = [{'name': 'Length [cm]', 'panel_id': 'p',
                                         'axis_group_id': 'y', 'axis': 'Y(left)'}]
    assert len(auto_apply(target, crop_with(proposal('axis_label', 'Length (cm)', 'p', 'y')))) == 1
    assert axis.label == 'Length (cm)' and 'Length (cm)' in workbook_values(target)[3]


@pytest.mark.parametrize('reverse', [False, True])
def test_auto_filters_conflicting_inline_and_separate_units_in_one_batch(automatic_chart, reverse):
    target = automatic_chart
    rows = [proposal('axis_label', 'Length (cm)', 'p', 'y'), proposal('axis_unit', 'mm', 'p', 'y')]
    if reverse:
        rows.reverse()
    crop = crop_with(*rows, proposal('a1_semantic', 'Supported title'))
    records = auto_apply(target, crop)
    assert [r['field'] for r in records] == ['a1_semantic']
    axis = target.panels[0].axis_groups[1]
    assert axis.label == axis.unit == '' and len(crop['skipped_proposals']) == 2


@pytest.mark.parametrize('factor_count', [1, 2])
def test_auto_keeps_placeholder_when_existing_factors_depend_on_series_name(automatic_chart, factor_count):
    target = automatic_chart
    target.figure_schema.experiment_factors = [
        {'name': f'treatment{i}', 'levels': ['Series 1'], 'source': 'manual'} for i in range(factor_count)]
    before, excel = deepcopy(target.to_dict()), workbook_values(target)
    crop = crop_with(proposal('series_name', 'Control', 'p', series_id='s'))
    assert auto_apply(target, crop) == []
    assert target.to_dict() == before and workbook_values(target) == excel
    assert crop['skipped_proposals'][0]['reason'] == 'existing_value'
    assert len(auto_apply(target, crop_with(proposal('series_name', 'Series 1', 'p', series_id='s')))) == 1


@pytest.mark.parametrize('binding', ['panel', 'series'])
def test_auto_can_rename_placeholder_when_factor_value_uses_ids_not_names(automatic_chart, binding):
    target = automatic_chart
    factor = {'name': 'site', 'levels': ['Series 1'], 'source': 'manual'}
    if binding == 'panel':
        factor['panel_id_map'] = {'p': 'field'}
    else:
        factor['series_id_map'] = {'p': {'s': 'field'}}
    target.figure_schema.experiment_factors = [factor]
    assert len(auto_apply(target, crop_with(proposal('series_name', 'Control', 'p', series_id='s')))) == 1
    assert target.figure_schema.experiment_factors == [factor]
    values = workbook_values(target)
    assert 'Control' in values[4] and 'field' in values[4]


def test_auto_same_value_placeholder_trace_allows_later_supplement_after_reopen_and_rebuild(automatic_chart, tmp_path):
    target = automatic_chart
    crop = crop_with(proposal('series_name', 'Series 1', 'p', series_id='s'))
    target.semantic_attachments.append(crop)
    first = auto_apply(target, crop)
    assert len(first) == 1 and first[0]['previous_value'] == first[0]['value'] == 'Series 1'
    reopened = load_project(save_project(WorkbenchProject(targets=[target]), tmp_path / 'same-auto.sfeproj')).targets[0]
    reopened.figure_schema = build_rule_schema(reopened)
    crop = reopened.semantic_attachments[0]
    crop['result']['proposals'] = [proposal('series_name', 'Control', 'p', series_id='s')]
    before = numeric_digest(reopened)
    records = auto_apply(reopened, crop)
    assert len(records) == 1 and records[0]['previous_value'] == 'Series 1'
    assert reopened.panels[0].series[0].name == 'Control'
    assert 'Control' in workbook_values(reopened)[4] and numeric_digest(reopened) == before
    assert len(crop['applied_records']) == 2 and not crop.get('confirmed_values')
    assert all(r['source'] == 'semantic_capture_automatic' for r in crop['applied_records'])


@pytest.mark.parametrize('protection', ['human_record', 'legacy_record', 'manual_fields',
                                      'confirmed_series', 'stale_automatic_record'])
def test_auto_same_value_trace_does_not_bypass_later_manual_protection(automatic_chart, protection):
    target = automatic_chart
    series = target.panels[0].series[0]
    same = proposal('series_name', 'Series 1', 'p', series_id='s')
    crop = crop_with(same)
    auto_apply(target, crop)
    if protection in {'human_record', 'legacy_record'}:
        api.apply_proposals(target, crop, [same])
        if protection == 'legacy_record':
            next(iter(target.figure_schema.sources['semantic_capture'].values())).pop('source')
        auto_apply(target, crop)  # Same-value automatic observation must not erase human ownership.
    elif protection == 'manual_fields':
        series.points[0].extra['manual_fields'] = ['series']
    elif protection == 'confirmed_series':
        series.review_state = ReviewState.CONFIRMED
    else:
        series.name = 'Series 2'  # Stored automatic value no longer proves ownership.
    before = deepcopy(target.to_dict())
    candidate = crop_with(proposal('series_name', 'Control', 'p', series_id='s'))
    assert auto_apply(target, candidate) == [] and target.to_dict() == before


def set_categories(target, labels, occupied=None):
    axis = target.panels[0].axis_groups[0]
    axis.model_type = 'category'
    # Mixed legacy tick kinds and duplicate numeric values must not hide categories.
    axis.ticks = [AxisTick(pixel=100 + i * 100, value=4, text=label,
                           kind='category' if i == len(labels) - 1 else 'numeric')
                  for i, label in enumerate(labels)]
    source = target.panels[0].series[0].points[0]
    target.panels[0].series[0].points = []
    for i in range(len(labels)) if occupied is None else occupied:
        point = deepcopy(source)
        point.point_id = f'category-point-{i}'
        point.pixel_x = 100 + i * 100 + 15  # Grouped bars need not sit on tick centers.
        point.x_value = i + .15
        target.panels[0].series[0].points.append(point)


@pytest.mark.parametrize('labels,value', [
    (['C', 'D', 'O', 'DO'], 'C control, D drought, O ozone, DO combined drought and ozone'),
    (['Alpha', 'Beta', 'Gamma'], 'Alpha: ambient; Beta: shaded; Gamma: heated'),
    (['Low', 'High'], 'Low = untreated / High = treated'),
    (['North Plot', 'South Plot'], 'North Plot - wet\nSouth Plot - dry'),
    (['Wet', 'Dry'], 'Wet | Dry'),
    (['处理甲', '处理乙'], '处理甲：对照、处理乙：胁迫'),
    (['A', 'A1'], 'A=ambient, A1=heated'),
])
@pytest.mark.parametrize('scope', ['panel', 'series'])
def test_auto_rejects_category_dictionary_as_shared_factor(automatic_chart, labels, value, scope):
    target = automatic_chart
    set_categories(target, labels)
    bad = proposal('factor', value, 'p', series_id='s' if scope == 'series' else '', name='Treatment')
    bad['evidence'] = value
    crop = crop_with(bad, proposal('a1_semantic', 'Supported title'))
    raw, digest, excel = deepcopy(crop['result']), numeric_digest(target), workbook_values(target)
    records = auto_apply(target, crop)
    assert [r['field'] for r in records] == ['a1_semantic']
    assert crop['skipped_proposals'] == [{'index': 0, 'proposal': bad, 'reason': 'category_specific'}]
    assert crop['result'] == raw and target.figure_schema.experiment_factors == []
    assert numeric_digest(target) == digest and workbook_values(target)[3:] == excel[3:]


@pytest.mark.parametrize('value', ['greenhouse', 'cold outdoor conditions', 'DO combined exposure'])
def test_auto_allows_one_common_factor_without_substring_category_matches(automatic_chart, value):
    target = automatic_chart
    set_categories(target, ['C', 'D', 'O', 'DO'])
    candidate = proposal('factor', value, 'p', name='Environment')
    candidate['evidence'] = 'All C, D, O and DO categories share this environment.'
    records = auto_apply(target, crop_with(candidate))
    assert len(records) == 1 and records[0]['value'] == value


@pytest.mark.parametrize('occupied,value,accepted', [
    ([0], 'Alpha: ambient growth', True),
    ([1], 'Beta = heated growth', True),
    ([0], 'Beta: heated growth', False),
    ([0], 'Alpha: ambient; Beta: heated', False),
    ([0, 1], 'Alpha: ambient growth', False),
])
def test_auto_checks_category_definition_against_bound_series_scope(automatic_chart, occupied, value, accepted):
    target = automatic_chart
    set_categories(target, ['Alpha', 'Beta'], occupied)
    crop = crop_with(proposal('factor', value, 'p', series_id='s', name='Condition'))
    before = numeric_digest(target)
    records = auto_apply(target, crop)
    assert bool(records) is accepted and numeric_digest(target) == before
    if accepted:
        assert target.figure_schema.experiment_factors[0]['series_id_map'] == {'p': {'s': value}}
    else:
        assert crop['skipped_proposals'][0]['reason'] == 'category_specific'


def test_auto_category_guard_is_local_to_bound_panel(automatic_chart):
    target = automatic_chart
    other = deepcopy(target.panels[0])
    other.panel_id = 'other'
    set_categories(target, ['Alpha', 'Beta'])
    target.panels.append(other)
    crop = crop_with(proposal('factor', 'Alpha / Beta mixture', 'other', name='Composition'))
    assert len(auto_apply(target, crop)) == 1


def test_auto_category_skip_and_original_dictionary_survive_project_reopen(automatic_chart, tmp_path):
    target = automatic_chart
    set_categories(target, ['Oak', 'Pine'])
    crop = crop_with(proposal('factor', 'Oak: broadleaf; Pine: conifer', 'p', name='Species'))
    target.semantic_attachments.append(crop)
    assert auto_apply(target, crop) == []
    reopened = load_project(save_project(WorkbenchProject(targets=[target]), tmp_path / 'category-skip.sfeproj')).targets[0]
    assert reopened.semantic_attachments == [crop]
    assert crop['skipped_proposals'][0]['reason'] == 'category_specific'
    assert reopened.figure_schema.experiment_factors == []
