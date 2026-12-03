"""Offline ownership checks with the saved R7 project 8 and its embedded PDF."""
from copy import deepcopy
import math
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QPushButton

from app.workbench.project_store import load_project, materialize_project_source, save_project_pair
from app.workbench.semantic_capture import apply_automatic_proposals
from app.gui.workbench_window import WorkbenchWindow
from tests.test_t1r6_feedback import sheet_rows


def test_reextract_reports_zero_adopted_for_protected_real_series(tmp_path):
    from app.gui.panel_jobs import apply_panel_result
    from tests.real_bar_feedback import real_chart, extract_result

    with real_chart(80, tmp_path, event=211) as (project, engine):
        target = project.targets[0]
        panel = next(p for p in target.panels if p.panel_id == 'pan-2968456f')
        saved = [deepcopy(s.to_dict()) for s in panel.series]
        neighbours = [deepcopy(p.to_dict()) for p in target.panels if p is not panel]
        result = extract_result(project, target, panel, engine)
        assert result['success'], result.get('error')
        assert apply_panel_result(project, result)
        report = result.get('extraction_report', {})
        assert report.get('adopted') == 0 and report.get('retained') == 6, report
        assert report['detected'] >= 2 and report['conflicts'] == report['detected']
        assert [s.to_dict() for s in panel.series] == saved
        assert [p.to_dict() for p in target.panels if p is not panel] == neighbours
        assert not apply_panel_result(project, result)
        late = extract_result(project, target, panel, engine)
        target._scope_revision = getattr(target,'_scope_revision',0)+1
        assert not apply_panel_result(project, late)
        assert [s.to_dict() for s in panel.series] == saved

    from tests.real_bar_feedback import automatic_charts
    from app.workbench.models import ReviewState, WorkbenchProject
    with automatic_charts(82,[2],tmp_path) as (engine,targets):
        target = targets[0]
        panel = target.panels[0]
        panel.series = []
        assert engine._reextract_panel(target,panel,engine.get_analysis_image(target))
        black = next(s for s in panel.series if s.name == 'NFCs')
        black.review_state = ReviewState.CONFIRMED
        panel.series = [black]
        before = deepcopy(black.to_dict())
        project = WorkbenchProject(targets=[target])
        result = extract_result(project,target,panel,engine)
        assert apply_panel_result(project,result)
        retained = next(s for s in panel.series if s.series_id == black.series_id)
        assert retained.to_dict() == before
        assert result['extraction_report']['adopted'] == 3
        assert sorted((s.name,len(s.points)) for s in panel.series) == [('FCs',3),('NFCs',3)]
        grey = next(s for s in panel.series if s.name == 'FCs')
        grey.points.clear()
        grey.review_state = ReviewState.MANUAL_CORRECTED
        result = extract_result(project,target,panel,engine)
        assert apply_panel_result(project,result)
        assert [(s.series_id,len(s.points)) for s in panel.series if s.name == 'FCs'] == [(grey.series_id,0)]
        assert result['extraction_report']['adopted'] == 0


@pytest.fixture
def chart(tmp_path):
    app = QApplication.instance() or QApplication([])
    evidence = Path(__file__).resolve().parents[1] / '测试产物/开发回归/20261031_T1_R7'
    project = load_project(next(evidence.glob('2026-8 *.sfeproj')))
    config = SimpleNamespace(get={}.get, resolve_path=lambda value: tmp_path/'work')
    win = WorkbenchWindow(SimpleNamespace(config=config, compute=None), automation=False)
    win.project = project
    win._document = win._engine.load_document(materialize_project_source(project, tmp_path))
    target = next(t for t in project.targets if t.kind == 'chart')
    win._active_target = target
    win._enter_panel_stage()
    yield win, target
    win._document.close()
    win.deleteLater()


def test_select_edit_switch_save_reopen(chart, tmp_path):
    win, target = chart
    first, second = target.panels
    protected = deepcopy(first.to_dict())
    _, original_book = save_project_pair(win.project, tmp_path/'before.sfeproj')
    before_rows = sheet_rows(original_book)
    axis = win.axis_page
    axis.panel_selector.setCurrentIndex(axis.panel_selector.findData(target.panels[1].panel_id))
    assert axis._panel is second and axis.panel_selector.currentData() == second.panel_id
    assert '当前子图' in axis.panel_selector.accessibleName()
    x = second.group('x')
    cell = axis._group_widgets[x.group_id]['table'].item(0, 2)
    cell.setText(str(float(cell.text()) + .05))
    win._show_points()
    page = win.points_page
    assert page.panel_selector.currentData() == second.panel_id
    _, point = page._ordered_rows()[0]
    manual = point.y_value + 0.125
    page.table.item(0, page._table_fields.index('y_value')).setText(str(manual))
    assert point.y_value == pytest.approx(manual)
    assert first.to_dict() == protected
    path = tmp_path / Path(win.project.source_document_name).with_suffix('.sfeproj').name
    win._project_file_path = path
    assert win._save_project()
    book = path.with_suffix('.xlsx')
    reopened = load_project(path)
    chart_after = next(t for t in reopened.targets if t.kind == 'chart')
    assert chart_after.panels[0].to_dict() == protected
    assert reopened.view_state['panel_id'] == second.panel_id
    win.project = reopened
    win._restore_project_view()
    assert win._current_panel() is chart_after.panels[1] and win.points_page._panel is win._current_panel()
    after_rows = sheet_rows(book)
    assert len(before_rows) == len(after_rows)
    # Verify the first group's exported rows by its individual point values,
    # even if its display label or the workbook column layout changes.
    for series in first.series:
        for p in series.points:
            old = [i for i, row in enumerate(before_rows) if all(
                any(isinstance(v, (int, float)) and math.isclose(v, value, rel_tol=1e-13)
                    for v in row) for value in (p.x_value, p.y_value))]
            assert len(old) == 1 and after_rows[old[0]] == before_rows[old[0]]
    assert any(any(isinstance(v, float) and math.isclose(v, manual, rel_tol=1e-13) for v in r) for r in after_rows)


def test_late_target_wide_response_after_scope_change(chart):
    from app.workbench.history import prepare_candidate
    win, target = chart
    first = target.panels[0]
    before = deepcopy(first.to_dict())
    candidate = prepare_candidate(win.project, target)
    candidate._metadata_response_only = True
    win.axis_page.panel_selector.setCurrentIndex(win.axis_page.panel_selector.findData(target.panels[1].panel_id))
    win._on_llm_semantics_ready(candidate, {'units': ['old response']})
    assert first.to_dict() == before


def test_pending_panel_result_cannot_modify_a_saved_group(chart, tmp_path):
    from app.gui.panel_jobs import apply_panel_result
    win, target = chart
    first = target.panels[0]
    pending = dict(project=win.project, target=target, panel=first,
                   before=deepcopy(first.to_dict()), candidate=deepcopy(first),
                   operation='extract', context={}, save_revision=0)
    pending['candidate'].series[0].points.clear()
    win._project_file_path = tmp_path / Path(win.project.source_document_name).with_suffix('.sfeproj').name
    assert win._save_project()
    win.axis_page.panel_selector.setCurrentIndex(win.axis_page.panel_selector.findData(target.panels[1].panel_id))
    assert not apply_panel_result(win.project, pending)
    assert first.to_dict() == pending['before']


def test_stale_followup_cannot_reextract_previous_panel(chart):
    win, target = chart
    first, second = target.panels
    win._show_points()
    win.points_page.btn_confirm.click()
    dlg = win.findChild(QDialog)
    assert dlg is not None
    win.points_page.panel_selector.setCurrentIndex(win.points_page.panel_selector.findData(target.panels[1].panel_id))
    assert win._current_panel() is second
    writes = []
    win._panel_jobs.submit = lambda *args: writes.append(args)
    next(b for b in dlg.findChildren(QPushButton) if '重新取点' in b.text()).click()
    assert not writes


def test_crop_switch_during_edit_cannot_apply_to_new_panel(chart):
    from PySide6.QtCore import QRectF
    win, target = chart
    first, second = target.panels
    before = deepcopy(second.to_dict())
    x1, y1, x2, y2 = first.isolation_bbox
    win.axis_page.action_isolation.trigger()
    win.axis_page._on_crop_edited(QRectF(x1, y1, x2-x1, y2-y1))
    win.axis_page.panel_selector.setCurrentIndex(win.axis_page.panel_selector.findData(second.panel_id))
    assert win._current_panel() is first
    win.axis_page.btn_confirm_secondary_region.click()
    win.axis_page.panel_selector.setCurrentIndex(win.axis_page.panel_selector.findData(second.panel_id))
    assert win._current_panel() is second and second.to_dict() == before


def test_legend_selection_only_updates_its_origin_panel(chart, monkeypatch):
    from app.legends.legend_detector import LegendDetector, LegendParser
    win, target = chart
    first, second = target.panels
    before = deepcopy(first.to_dict())
    win.axis_page.panel_selector.setCurrentIndex(win.axis_page.panel_selector.findData(target.panels[1].panel_id))
    win._start_legend_selection()
    # Isolate scope from detection accuracy: supply one recognized legend word.
    monkeypatch.setattr(win._engine, '_pdf_text_items', lambda *args: ['label', 'key'])
    monkeypatch.setattr(LegendDetector, 'detect', lambda *args: (0, 0, 60, 12))
    monkeypatch.setattr(LegendParser, 'parse', lambda *args: [SimpleNamespace(name='核对系列', color_bgr=(0,0,0))])
    win._on_legend_box(target.page_no, target.bbox_pt)
    assert second.series[0].name == '核对系列'
    assert first.to_dict() == before


def test_attachment_cannot_write_a_sibling_axis(chart):
    _, target = chart
    first, second = target.panels
    before = deepcopy(first.to_dict())
    def label_for(panel):
        return dict(field='axis_label', value='dose', evidence='dose',
                    panel_id=panel.panel_id, axis_group_id=panel.group('x').group_id, series_id='')
    capture = dict(id='local-test', panel_id=second.panel_id,
                   result={'proposals':[label_for(first), label_for(second)]})
    apply_automatic_proposals(target, capture)
    assert second.group('x').label == 'dose'
    assert first.to_dict() == before
