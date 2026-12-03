"""Engineering 12/13 regressions exercised on copies of the reported projects."""
from copy import deepcopy
from datetime import datetime
import json
from math import isclose
import socket
from time import monotonic, sleep
from pathlib import Path
from shutil import copyfile
from zipfile import ZipFile

import pytest
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog

from app.axes.tick_detector import items_to_ticks
from app.core.compute_manager import ComputeManager
from app.gui.workbench_view import capture_position, restore_position
from app.ocr.ocr_engine import PaddleOCREngine
from app.utils.dates import date_from_seconds, parse_time
from app.workbench.engine import WorkbenchEngine
from app.workbench.history import replay_history
from app.workbench.models import ExtractionTarget, WorkbenchProject
from app.workbench.project_store import load_project, save_project
from tests.test_point_fill_20261123 import choose, click_graph
from tests.test_workbench_recovery_20261121 import qt, window


EVIDENCE = Path(__file__).resolve().parents[1] / '测试产物/人工验收/20261125_03_工程12与13/原始证据'


def feedback_source(number):
    source = next(EVIDENCE.glob(f'2026-{number} *.sfeproj'), None)
    if source is None:
        pytest.skip(f'本地需要工程 {number} 的实际反馈副本，路径为 {EVIDENCE}')
    return source


def open_feedback_case(window, tmp_path, number, through=None):
    source = feedback_source(number)
    path = tmp_path / source.name
    if through is None:
        copyfile(source, path)
    else:
        with ZipFile(source) as archive:
            manifest = json.loads(archive.read('manifest.json'))
            embedded = archive.read(manifest['_source']['entry'])
        history = manifest['operation_history']
        project = WorkbenchProject.from_dict(replay_history(history, through=through))
        project.operation_history = dict(history, events=history['events'][:through])
        project.source_document_bytes = embedded
        project.source_document_name = manifest['_source']['name']
        save_project(project, path)
    window.load_project_file(path)
    QApplication.processEvents()
    assert window._project_file_path == path
    return path


def _click_grid_cell(table, row, col):
    item = table.item(row, col)
    table.scrollToItem(item)
    QApplication.processEvents()
    QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=table.visualItemRect(item).center())
    QApplication.processEvents()


def test_clicks_locate_measurement_error_and_tick_at_manual_zoom(window, tmp_path, qt):
    open_feedback_case(window, tmp_path, 12)
    points = window.points_page
    view = points.image_view
    view.zoom_in(6)
    scale = view.transform()
    before = deepcopy(points._panel.to_dict())
    for row, field in ((16, 'y_value'), (20, 'error')):
        series, point = points._ordered_rows()[row]
        x, y = (points._error_locations(series, point)[0] if field == 'error'
                else (point.pixel_x, point.pixel_y))
        view.centerOn(5, 5)
        assert not view.viewport().rect().contains(view.mapFromScene(QPointF(x, y)))
        _click_grid_cell(points.table, row, points._table_fields.index(field))
        assert view.transform() == scale
        assert view.viewport().rect().contains(view.mapFromScene(QPointF(x, y)))
    assert points._panel.to_dict() == before

    window._goto_step(4)
    qt.processEvents()
    axis = window.axis_page
    group = axis._panel.group('x')
    axis.tabs.setCurrentIndex(axis._panel.axis_groups.index(group))
    refs = axis._group_widgets[group.group_id]
    marker, _, tick = next((marker, owner, tick) for marker, owner, tick in axis._tick_markers
                           if owner is group and tick is group.ticks[len(group.ticks) // 2])
    axis.image_view.zoom_in(6)
    axis.image_view.centerOn(5, 5)
    scale = axis.image_view.transform()
    pos = marker.scenePos()
    assert not axis.image_view.viewport().rect().contains(axis.image_view.mapFromScene(pos))
    _click_grid_cell(refs['table'], refs['rows'].index(tick), refs['fields'].index('value'))
    assert axis.image_view.transform() == scale
    assert axis.image_view.viewport().rect().contains(axis.image_view.mapFromScene(pos))


def _feedback_live_points(page):
    return {p.point_id: p for s in page._panel.series for p in s.points}


def _feedback_row(page, pid):
    return next(i for i, (_, p) in enumerate(page._ordered_rows()) if p.point_id == pid)


def _feedback_insert(page):
    row = page.table.rowCount()
    before = {p.point_id for _, p in page._ordered_rows()}
    page._insert_table_row(row - 1, 'below')
    added, = {p.point_id for _, p in page._ordered_rows()} - before
    return added


def test_project12_empty_dimensions_lifecycle(window, tmp_path, monkeypatch):
    from app.workbench.models import Series
    from app.workbench.point_rows import compact_point_drafts, insert_row
    source = next(EVIDENCE.glob('2026-13 *.sfeproj'))
    with ZipFile(source) as archive:
        original = WorkbenchProject.from_dict(json.loads(archive.read('manifest.json')))
    untouched = next(panel for target in original.targets for panel in target.panels
                     if 'row_order' not in panel.point_table and not any(s.points for s in panel.series))
    keys = ('row_order', 'row_sort', 'pending_first_sort', 'sort_notice')
    original_sort = {k: untouched.point_table[k] for k in keys if k in untouched.point_table}
    insert_row(untouched, 0, Series(name=''))
    compact_point_drafts(untouched)
    assert {k: untouched.point_table[k] for k in keys if k in untouched.point_table} == original_sort
    path = open_feedback_case(window, tmp_path, 12, through=157)
    page = window.points_page
    if window.stack.currentWidget() is not page:
        window._show_points()
    live = set(_feedback_live_points(page))
    names = iter(['记录', '备用'])
    def column_name(parent, title, label, **kwargs):
        assert title == '添加列'
        return next(names), True
    monkeypatch.setattr(QInputDialog, 'getText', column_name)
    prior_sort = {k: deepcopy(page._panel.point_table[k]) for k in keys if k in page._panel.point_table}
    anchor = page._ordered_rows()[1][1].point_id
    page._insert_table_row(1, 'above')
    zero = page._ordered_rows()[1][1].point_id
    assert zero not in live
    text, unused = [_feedback_insert(page) for _ in range(2)]
    assert {k: page._panel.point_table[k] for k in keys if k in page._panel.point_table} == prior_sort
    for _ in range(2):
        page._insert_table_column(0, 'right')
    first, second = [c['id'] for c in page._panel.point_table['custom_columns'][-2:]]
    for key in (zero, text, unused):
        assert all(not page.table.item(_feedback_row(page,key), c).text() for c in range(page.table.columnCount()))
    page.table.item(_feedback_row(page,zero), page._table_fields.index('y_value')).setText('0')
    page.table.item(_feedback_row(page,text), page._table_fields.index(first)).setText('试验备注')
    page.load_panel(page._target, page._panel)
    assert window._autosave.save()
    assert set(_feedback_live_points(page)) == live
    assert second in page._table_fields and unused in {p.point_id for _, p in page._ordered_rows()}
    assert window._save_project()
    assert second not in page._table_fields and unused not in page._panel.point_table['draft_rows']
    from openpyxl import load_workbook
    workbook = load_workbook(path.with_suffix('.xlsx'), read_only=True)
    try:
        sheet = workbook.active
        headers = [cell.value for cell in sheet[4]]
        assert '记录' in headers and '备用' not in headers
        note_column = headers.index('记录')
        saved_rows = list(sheet.iter_rows(min_row=5, values_only=True))
        note_row, = [row for row in saved_rows if row[note_column] == '试验备注']
        assert [value for value in note_row if value is not None] == ['试验备注']
        assert any([value for value in row if value is not None] == [0] for row in saved_rows)
    finally:
        workbook.close()
    again = _feedback_insert(page)
    window._switch_stage('axis')
    assert again not in page._panel.point_table['draft_rows']
    window.load_project_file(path)
    window._show_points()
    assert _feedback_row(page, zero) + 1 == _feedback_row(page, anchor)
    assert page.table.item(_feedback_row(page,zero), page._table_fields.index('y_value')).text() == '0'
    assert page.table.item(_feedback_row(page,text), page._table_fields.index(first)).text() == '试验备注'
    assert set(_feedback_live_points(page)) == live


def test_project12_final_bar_pick_and_selection_intent(window, tmp_path, monkeypatch):
    open_feedback_case(window, tmp_path, 12, through=157)
    page = window.points_page
    if window.stack.currentWidget() is not page:
        window._show_points()
    old = _feedback_live_points(page)
    prior = old['pt-216f4860']
    prior_x = prior.pixel_x
    row = _feedback_row(page, prior.point_id)
    choose(page, row, 'y_value')
    page.btn_add.setChecked(True)
    page.image_view.zoom_to(4)
    page.image_view.centerOn(949, 498)
    _, clicked_y = click_graph(page, 949, 498)
    assert prior.pixel_x == prior_x and prior.pixel_y == pytest.approx(clicked_y)
    assert set(_feedback_live_points(page)) == set(old)
    after = {key: deepcopy(p.to_dict()) for key, p in old.items()}
    state = capture_position(window, 'points')
    restore_position(window, 'points', state)
    assert page._input_cell() is None
    click_graph(page, 949, 498)
    assert len(_feedback_live_points(page)) == len(old) + 1
    page.btn_add.setChecked(False)
    monkeypatch.setattr(QInputDialog, 'getText', lambda *a, **kw: pytest.fail('插行不得弹窗'))
    for field in ('x_value', 'y_value'):
        key = _feedback_insert(page)
        row = _feedback_row(page, key)
        choose(page, row, field)
        page.btn_add.setChecked(True)
        pos = click_graph(page, 950, 498)
        page.btn_add.setChecked(False)
        new = _feedback_live_points(page)[key]
        assert (new.pixel_x, new.pixel_y) == pytest.approx(pos)
        assert page.table.item(row, page._table_fields.index('x_value')).text() == 'L81'
        assert 151 < new.y_value < 160 and new.extra.get('manual_added')
    assert all(p.to_dict() == after[k] for k, p in old.items())


def test_axis_empty_dimensions_survive_until_finished(window, tmp_path, monkeypatch):
    path = open_feedback_case(window, tmp_path, 13)
    page = window.axis_page
    target = next(t for t in window.project.targets if t.panels)
    panel = target.panels[0]
    page.load_panel(target, panel)
    group = panel.axis_groups[0]
    titles = iter(('保留列', '临时列'))
    def ask_column_name(parent, title, label):
        assert label == '列名'
        return next(titles), True
    monkeypatch.setattr(QInputDialog, 'getText', ask_column_name)
    for i in range(3):
        page._insert_tick_row(group, i)
    for _ in range(2):
        page._prompt_tick_column(group, 1)
    drafts = list(group.draft_ticks[-3:])
    keys = [s['id'] for s in group.table_columns[-2:]]
    page.load_panel(target, panel)
    refs = page._group_widgets[group.group_id]
    for draft in drafts:
        row = refs['rows'].index(draft)
        assert all(not refs['table'].item(row, col).text() for col in range(refs['table'].columnCount()))
    page._edit_tick_cells(group, [(refs['rows'].index(drafts[0]), refs['fields'].index('pixel'), '0'),
                                  (refs['rows'].index(drafts[1]), refs['fields'].index(keys[0]), '文字')], single=False)
    page._populate_tables(group)
    assert all(d in refs['rows'] for d in drafts) and all(k in refs['fields'] for k in keys)
    assert window._autosave.save()
    assert drafts[2] in refs['rows'] and keys[1] in refs['fields']
    assert window._save_project()
    assert drafts[0] in group.draft_ticks and drafts[0].pixel == 0
    assert drafts[1] in group.draft_ticks and drafts[1].inputs[keys[0]] == '文字'
    assert drafts[2] not in group.draft_ticks and keys[1] not in refs['fields']
    saved = load_project(path).targets[0].panels[0].group('x')
    assert [t.to_dict() for t in saved.draft_ticks] == [t.to_dict() for t in group.draft_ticks]
    page._insert_tick_row(group, 0)
    blank = group.draft_ticks[-1]
    window._switch_stage('document')
    assert blank not in group.draft_ticks


def test_axis_range_locks_and_constrains_edits(window, tmp_path):
    open_feedback_case(window, tmp_path, 13)
    page = window.axis_page
    target = next(t for t in window.project.targets if t.panels)
    panel = target.panels[0]
    page.load_panel(target, panel)
    view = page.image_view
    view.reset_zoom()
    QApplication.processEvents()

    def drag(start, end):
        viewport = view.viewport()
        start, end = view.mapFromScene(start), view.mapFromScene(end)
        assert viewport.rect().contains(start) and viewport.rect().contains(end)
        QTest.mousePress(viewport, Qt.LeftButton, pos=start)
        QTest.mouseMove(viewport, (start + end) / 2)
        QTest.mouseMove(viewport, end)
        QTest.mouseRelease(viewport, Qt.LeftButton, pos=end)
        QApplication.processEvents()

    original = QRectF(page._crop_rect_item.rect())
    axes = [g.to_dict() for g in panel.axis_groups]
    corner = original.bottomRight() - QPointF(2, 2)
    inward = corner - QPointF(100, 260)
    assert page._crop_rect_item.acceptedMouseButtons() == Qt.NoButton
    drag(corner, inward)
    assert not page.has_pending_region() and page._crop_rect_item.rect() == original
    page.action_isolation.trigger()
    assert page.btn_confirm_secondary_region.isEnabled() and page.has_pending_region()
    drag(original.center(), original.center() + QPointF(20, 30))
    assert page._crop_rect_item.rect() == original
    drag(corner, inward)
    smaller = QRectF(page._crop_rect_item.rect())
    assert original.contains(smaller) and smaller != original
    page.btn_cancel_crop.click()
    assert page._crop_rect_item.rect() == original and page._crop_rect_item.acceptedMouseButtons() == Qt.NoButton
    page.action_isolation.trigger()
    drag(corner, inward)
    page.btn_confirm_secondary_region.click()
    assert not page.has_pending_region() and page._crop_rect_item.acceptedMouseButtons() == Qt.NoButton
    assert panel.isolation_bbox == (smaller.left(), smaller.top(), smaller.right(), smaller.bottom())
    assert [g.to_dict() for g in panel.axis_groups] == axes
    page.restore_pending_crop(smaller.adjusted(2, 2, -2, -2))
    assert page.has_pending_region() and page._crop_rect_item.acceptedMouseButtons() == Qt.NoButton
    page.action_isolation.trigger()
    assert page.btn_confirm_secondary_region.isEnabled() and page._crop_rect_item.acceptedMouseButtons() == Qt.LeftButton
    page.btn_cancel_crop.click()
    assert page._crop_rect_item.rect() == smaller


def test_project13_real_auto_then_confirmed_axes(window, tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        raise AssertionError("offline regression attempted a network connection")
    monkeypatch.setattr(socket.socket, 'connect', offline)
    artifact = feedback_source(13)
    with ZipFile(artifact) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        history = manifest['operation_history']
        pdf = tmp_path / 'source.pdf'
        pdf.write_bytes(archive.read('source.pdf'))
    engine = WorkbenchEngine(lambda: PaddleOCREngine(ComputeManager('cpu')))
    engine.load_document(pdf)
    try:
        fresh = ExtractionTarget.from_dict(history['events'][1]['details']['input'])
        engine.analyze_target(fresh)
        assert len(fresh.panels) == 2 and all(any(s.points for s in p.series) for p in fresh.panels)
        target = WorkbenchProject.from_dict(replay_history(history, 18)).targets[0]
        panel = target.panels[0]
        axes = [g.to_dict() for g in panel.axis_groups]
        image = engine.get_analysis_image(target)
        words = engine._ocr_page(image, target.page_no).items
        labels = [i for i in words if i.text in ('0','500','1000','1500') and i.bbox.y2 < image.shape[0]/2]
        assert {t.value for t in items_to_ticks(labels, axis='y')} >= {500,1000,1500}
        assert engine._reextract_panel(target, panel, image)
        assert [g.to_dict() for g in panel.axis_groups] == axes
        points = [p for s in panel.series for p in s.points]
        assert points and all(p.pixel_y < image.shape[0]/2 for p in points)
        assert tuple(panel.isolation_bbox) == (208.5, 81, 782, 658)
        saved_target = WorkbenchProject.from_dict(manifest).targets[0]
        saved_panel = saved_target.panels[0]
        saved_axes = [g.to_dict() for g in saved_panel.axis_groups]
        assert saved_panel.calibration_mode == 'auto'
        assert engine._reextract_panel(saved_target, saved_panel, image)
        assert saved_panel.isolation_bbox == panel.isolation_bbox
        assert [g.to_dict() for g in saved_panel.axis_groups] == saved_axes
        assert sorted((p.pixel_x, p.pixel_y) for s in saved_panel.series for p in s.points) == sorted(
            (p.pixel_x, p.pixel_y) for p in points)
        from dataclasses import replace
        four_digits = [replace(labels[0], text=str(n), raw_text=str(n)) for n in (1500, 1600, 1700)]
        for model_type in ('linear', 'log10', 'ln'):
            assert [t.value for t in items_to_ticks(four_digits, axis='y', model_type=model_type)] == [1500, 1600, 1700]
        assert all(t.kind == 'year' for t in items_to_ticks(four_digits, axis='x', model_type='datetime'))
        # Replay an explicit orange-box confirmation on the original, uncropped group.
        frame = (209, 82, 781, 657)
        open_feedback_case(window, tmp_path, 13, through=18)
        window._engine._ocr_provider = engine._ocr_provider
        page, panel = window.axis_page, window._current_panel()
        page.action_isolation.trigger()
        page._on_crop_edited(QRectF(frame[0], frame[1], frame[2]-frame[0], frame[3]-frame[1]))
        page.btn_confirm_secondary_region.click()
        completed = []
        window._panel_jobs.finished.connect(completed.append)
        assert page.btn_confirm.isEnabled()
        QTest.mouseClick(page.btn_confirm, Qt.LeftButton)
        deadline = monotonic() + 60
        while not completed and monotonic() < deadline:
            QApplication.processEvents()
            sleep(.02)
        assert completed and completed[0].get('outcome_status') == '完成', page.operation_status.text()
        points = [p for s in panel.series for p in s.points]
        assert f'采用 {len(points)}' in page.operation_status.text()
        assert points and all(frame[0] <= p.pixel_x <= frame[2] and frame[1] <= p.pixel_y <= frame[3] for p in points)
        assert [g.to_dict() for g in panel.axis_groups] == axes
        for point in points:
            for axis in panel.axis_groups:
                first, last = axis.ticks
                pixel = getattr(point, 'pixel_' + axis.role)
                expected = first.value + (last.value-first.value)*(pixel-first.pixel)/(last.pixel-first.pixel)
                assert isclose(getattr(point, axis.role + '_value'), expected, abs_tol=1e-8)
        for label in ('1500', '1600-02-29', '2020-03-04'):
            date = parse_time(label)
            assert date_from_seconds(date.sortable) == date.value
        modern = datetime(2020, 3, 4)
        assert parse_time('2020-03-04').sortable == modern.timestamp()
        proof = dict(ocr_items=len(words), fresh_panel_candidates=[
            sum(len(s.points) for s in p.series) for p in fresh.panels],
            recovered_frame=list(saved_panel.isolation_bbox), confirmed_frame=list(frame),
            axes_unchanged=True, task_result=page.operation_status.text(),
            points=[dict(x_px=p.pixel_x, y_px=p.pixel_y, x=p.x_value, y=p.y_value) for p in points])
        (tmp_path / '工程13真实取点.json').write_text(json.dumps(proof, ensure_ascii=False, indent=2), 'utf-8')
    finally:
        engine.document.close()
