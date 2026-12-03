"""V5: molar shorthand in column names, twin/tick-less Y axes and the caption's project file name."""
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog

from app.workbench.models import AxisGroup, AxisTick, DataPoint, ExtractionTarget, Panel, Series, WorkbenchProject
from app.workbench.figure_schema import FigureSchema


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def molar_shorthand():
    from app.workbench.metric_units import complete_metric_heading as complete
    assert complete('Amol') == complete('A mol') == 'A(mol.m-2.s-1)'
    assert complete('Aumol') == complete('A umol') == complete('A µmol') == 'A(umol.m-2.s-1)'
    assert complete('Ammol') == complete('A mmol') == 'A(mmol.m-2.s-1)'
    assert complete('Asatmol') == 'Asat(mol.m-2.s-1)'
    assert complete('Amaxmol') == 'Amax(mol.m-2.s-1)'
    # gs 统一写作 Gs（2026-12-01 用户确认的规范写法）。
    assert complete('gsmol') == 'Gs(mol.m-2.s-1)' and complete('gs umol') == 'Gs(umol.m-2.s-1)'
    assert complete('A umol m-2 s-1') == 'A(umol.m-2.s-1)'
    # A bare name, a stated unit and a bare unit stay as typed.
    for text in ('Asat', 'A(mol.m-2.s-1)', 'gs（mmolm.-2 s-1）', 'mol', 'umol', '', 'A (mg)', ' Ci'):
        assert complete(text) == text


def panel_with(groups, series):
    return Panel(label='a · 第2组', axis_groups=groups, series=series)


def ticks(values, step=40.0, top=600.0):
    return [AxisTick(value=value, pixel=top - step * value) for value in values]


def page_for(target, panel):
    from app.gui.pages.points_page import PointsPage
    from app.workbench.engine import WorkbenchEngine
    page = PointsPage(WorkbenchEngine())
    page._target, page._panel = target, panel
    page._reload_table()
    return page


def y_header(page):
    return page.table.horizontalHeaderItem(page._table_fields.index('y_value')).text()


def test_molar_shorthand_completes_only_a_trailing_unit():
    molar_shorthand()


def test_point_page_column_name_accepts_molar_shorthand(qapp, monkeypatch):
    group = AxisGroup(role='y', side='left', label='old', unit='mol.m-2.s-1')
    series = Series(name='control', axis_group_id=group.group_id,
                    points=[DataPoint(x_value=1, y_value=2, error=.5, extra={'error_type': 'SE'})])
    target = ExtractionTarget(panels=[panel_with([group], [series])],
                              figure_schema=FigureSchema(metrics=[{'name': 'old', 'unit': 'mol.m-2.s-1', 'axis': 'Y(left)'}]))
    page = page_for(target, target.panels[0])
    column = page._table_fields.index('y_value')
    for typed, expected in (('Aumol', ('A', 'umol.m-2.s-1')), ('gs mol', ('Gs', 'mol.m-2.s-1')),
                            ('Asat', ('Asat', 'mol.m-2.s-1'))):
        monkeypatch.setattr(QInputDialog, 'getText', lambda *a, typed=typed, **k: (typed, True))
        page._rename_table_header(column)
        from app.workbench.metric_units import series_metric
        metric = series_metric(target, target.panels[0])
        assert (metric['name'], metric['unit']) == expected
        assert y_header(page).startswith(expected[0])
    # The X column is not a molar flux header.
    monkeypatch.setattr(QInputDialog, 'getText', lambda *a, **k: ('Ci mol', True))
    page._rename_table_header(page._table_fields.index('x_value'))
    assert target.panels[0].point_table['headers']['x_value'] == 'Ci mol'
    page.close()


def test_twin_y_axes_are_one_axis_when_naming_the_column(qapp, monkeypatch):
    from app.workbench.metric_units import series_metric
    from app.workbench.point_table import header_y_axes, same_y_scale
    left = AxisGroup(role='y', side='left', label='', unit='', model_type='linear', ticks=ticks((0, 1, 2, 3)))
    right = AxisGroup(role='y', side='right', label='', unit='', model_type='linear',
                      ticks=ticks((0, 1, 2, 3), step=39.5, top=597.0))
    other = AxisGroup(role='y', side='right', label='', unit='', model_type='linear', ticks=ticks((0, 5, 10)))
    labelled = AxisGroup(role='y', side='right', label='gs', unit='', model_type='linear', ticks=ticks((0, 1, 2, 3)))
    categories = [AxisGroup(role='y', side='left', model_type='category',
                            ticks=[AxisTick(value=i, text=text) for i, text in enumerate(names)])
                  for names in (('CK', 'drought'), ('CK', 'flood'))]
    assert same_y_scale(left, right) and not same_y_scale(left, other) and not same_y_scale(left, labelled)
    assert not same_y_scale(*categories)
    series = Series(name='control', axis_group_id=right.group_id,
                    points=[DataPoint(x_value=1, y_value=1.5, error=.2, extra={'error_type': 'SE'})])
    panel = panel_with([left, right], [series])
    target = ExtractionTarget(panels=[panel], figure_schema=FigureSchema())
    page = page_for(target, panel)
    column = page._table_fields.index('y_value')
    assert y_header(page) == '纵轴名称待确认(umol.m-2.s-1)'
    # No "which axis" prompt: both twins receive the name, so the column shows one metric.
    monkeypatch.setattr(QInputDialog, 'getItem', lambda *a, **k: pytest.fail('twin axes must not prompt'))
    monkeypatch.setattr(QInputDialog, 'getText', lambda *a, **k: ('gsmol', True))
    page._rename_table_header(column)
    settings = panel.point_table
    assert settings['axis_y_headers'] == {left.group_id: 'Gs(mol.m-2.s-1)', right.group_id: 'Gs(mol.m-2.s-1)'}
    assert y_header(page) == 'Gs(mol.m-2.s-1)'
    assert page.table.horizontalHeaderItem(page._table_fields.index('error')).text() == 'Gs-error'
    assert series_metric(target, panel, series) == {'name': 'Gs', 'unit': 'mol.m-2.s-1'}
    # Pixels of both axes are untouched: the measured value keeps its own axis mapping.
    assert [t.pixel for t in right.ticks] == [597.0, 557.5, 518.0, 478.5] and len(header_y_axes(panel)) == 2
    page.close()


def test_unused_or_tick_less_y_axis_is_neither_listed_nor_shown(qapp, monkeypatch):
    from app.workbench.point_table import header_y_axes, point_base_columns
    # 2026-44: a calibrated axis with points, an empty right axis, and the per-axis
    # name the old prompt left behind for the calibrated axis.
    left = AxisGroup(role='y', side='left', label='', unit='', model_type='linear', ticks=ticks((0, 5, 10)))
    empty = AxisGroup(role='y', side='right', label='', unit='', manual_model_type='linear')
    series = Series(name='control', axis_group_id=left.group_id,
                    points=[DataPoint(x_value=1, y_value=5, error=.5, extra={'error_type': 'SE'})])
    panel = panel_with([left, empty], [series])
    panel.point_table = {'axis_y_headers': {left.group_id: 'Asat'}, 'manual_headers': ['y_value']}
    target = ExtractionTarget(panels=[panel], figure_schema=FigureSchema())
    assert header_y_axes(panel) == [left]
    columns = dict(point_base_columns(target, panel, focus=False))
    # Only the calibrated axis names the column; a manual name derives the plain "-error" heading.
    assert columns['y_value'] == 'Asat(umol.m-2.s-1)' and columns['error'] == 'Asat-error'
    page = page_for(target, panel)
    monkeypatch.setattr(QInputDialog, 'getItem', lambda *a, **k: pytest.fail('an empty axis must not prompt'))
    monkeypatch.setattr(QInputDialog, 'getText', lambda *a, **k: ('gsmol', True))
    page._rename_table_header(page._table_fields.index('y_value'))
    assert panel.point_table['header_unit_axis'] == left.group_id
    # The stale per-axis name no longer hides the new column name.
    assert 'axis_y_headers' not in panel.point_table and y_header(page) == 'Gs(mol.m-2.s-1)'
    page.close()
    # 2026-125: a named axis with data and a calibrated but unnamed axis without data.
    named = AxisGroup(role='y', side='left', label='2', unit='', model_type='linear', ticks=ticks((0, 5)))
    spare = AxisGroup(role='y', side='right', label='', unit='', model_type='linear', ticks=ticks((0, 10)))
    used, waiting = (Series(name='a', axis_group_id=named.group_id,
                            points=[DataPoint(x_value=1, y_value=5, error=.5, extra={'error_type': 'SE'})]),
                     Series(name='b', axis_group_id=spare.group_id, points=[]))
    dual = panel_with([named, spare], [used, waiting])
    target = ExtractionTarget(panels=[dual], figure_schema=FigureSchema())
    assert dict(point_base_columns(target, dual, focus=False))['y_value'] == '2(umol.m-2.s-1)'
    page = page_for(target, dual)
    monkeypatch.setattr(QInputDialog, 'getItem', lambda *a, **k: pytest.fail('one axis with data must not prompt'))
    page._rename_table_header(page._table_fields.index('y_value'))
    assert dual.point_table['axis_y_headers'] == {named.group_id: 'Gs(mol.m-2.s-1)'}
    assert y_header(page) == 'Gs(mol.m-2.s-1)'
    # Data arriving on the second axis brings its heading back, and then the choice is real.
    waiting.points.append(DataPoint(x_value=1, y_value=10, error=.2, extra={'error_type': 'SE'}))
    page._reload_table()
    assert y_header(page) == 'Gs(mol.m-2.s-1) / 纵轴名称待确认(umol.m-2.s-1)'
    asked = []
    monkeypatch.setattr(QInputDialog, 'getItem', lambda *a, **k: (asked.append(a[3]), (a[3][1], True))[1])
    page._rename_table_header(page._table_fields.index('y_value'))
    assert asked and set(dual.point_table['axis_y_headers']) == {named.group_id, spare.group_id}
    page.close()


def test_opening_a_project_shares_a_manual_name_with_its_twin():
    from app.workbench.history import start_history
    from app.workbench.point_table import share_twin_axis_headers
    from app.workbench.project_store import _share_twin_axis_headers
    left = AxisGroup(role='y', side='left', model_type='linear', ticks=ticks((0, 1, 2, 3)))
    right = AxisGroup(role='y', side='right', model_type='linear', ticks=ticks((0, 1, 2, 3), top=590.0))
    scale = AxisGroup(role='y', side='right', model_type='linear', ticks=ticks((0, 5, 10, 15)))
    twin = panel_with([left, right], [])
    twin.point_table = {'axis_y_headers': {left.group_id: 'gs(mol.m-2.s-1)'}, 'header_source_units': {left.group_id: 'mol.m-2.s-1'}}
    dual = panel_with([left.__class__(**{**left.__dict__, 'group_id': 'axg-dual'}), scale], [])
    dual.point_table = {'axis_y_headers': {'axg-dual': 'A(umol.m-2.s-1)'}}
    project = WorkbenchProject(targets=[ExtractionTarget(panels=[twin, dual], figure_schema=FigureSchema())])
    start_history(project)
    assert share_twin_axis_headers(project) == [(twin.panel_id, right.group_id)]
    assert twin.point_table['axis_y_headers'] == {left.group_id: 'gs(mol.m-2.s-1)', right.group_id: 'gs(mol.m-2.s-1)'}
    assert twin.point_table['header_source_units'] == {left.group_id: 'mol.m-2.s-1', right.group_id: 'mol.m-2.s-1'}
    assert dual.point_table['axis_y_headers'] == {'axg-dual': 'A(umol.m-2.s-1)'}
    # Idempotent: a second open changes nothing and records no event.
    before = len(project.operation_history['events'])
    _share_twin_axis_headers(project)
    assert len(project.operation_history['events']) == before
    lone_left = AxisGroup(role='y', side='left', model_type='linear', ticks=ticks((0, 1, 2, 3)))
    lone_right = AxisGroup(role='y', side='right', model_type='linear', ticks=ticks((0, 1, 2, 3), top=590.0))
    lone = panel_with([lone_left, lone_right], [])
    lone.point_table = {'axis_y_headers': {lone_left.group_id: 'gs(mol.m-2.s-1)'}}
    fresh = WorkbenchProject(targets=[ExtractionTarget(panels=[lone], figure_schema=FigureSchema())])
    start_history(fresh)
    _share_twin_axis_headers(fresh)
    assert [e['action'] for e in fresh.operation_history['events']][-1] == 'point.table.header.twin.recover'
    assert lone.point_table['axis_y_headers'][lone_right.group_id] == 'gs(mol.m-2.s-1)'


def test_title_project_label_flows_only_when_the_name_does_not_fit(qapp, monkeypatch):
    from PySide6.QtWidgets import QWidget
    from app.gui.workbench_presentation import TitleProjectLabel
    # The offscreen backend has no fonts here: measure every character as 12 px.
    monkeypatch.setattr(TitleProjectLabel, '_measure', lambda self: 12.0 * len(self._text))
    host = QWidget()
    label = TitleProjectLabel(host)
    label.set_band(400, 2, 300, 28)
    assert not label.isVisible() and not label.flowing()
    label.setText('短工程.sfeproj')
    assert not label.isVisible()   # the workbench itself has not been shown yet
    label.set_active(True)
    host.show()
    assert label.text() == '短工程.sfeproj' and not label.flowing()
    label.setText('很长' * 30 + '.sfeproj')
    # The width belongs to the current name (68 characters), not to the previous one.
    assert label._width == 12.0 * 68 > label.width() and label.flowing()
    first = label._offset
    QTest.qWait(90)   # the 30 ms timer moves the name rightwards within one repeat period
    assert -label._period() <= first < label._offset < 0
    label.set_active(False)   # inactive or minimized workbench: no timer work
    assert not label.flowing()
    label.set_active(True)
    assert label.flowing()
    label.hide()
    assert not label.flowing()
    label.setText('')
    assert label.isHidden() and not label.flowing()
    host.close()


def test_caption_project_name_follows_the_project_file(qapp, monkeypatch, tmp_path):
    from app.core.config_manager import ConfigManager
    from app.gui.workbench_window import WorkbenchWindow
    monkeypatch.setattr(QApplication, 'platformName', lambda: 'windows')
    cfg = ConfigManager(Path(__file__).resolve().parents[1] / 'config/default.yaml', tmp_path / 'user.yaml')
    cfg.save_user_section('llm.enabled', False)
    win = WorkbenchWindow(SimpleNamespace(config=cfg, compute=None), automation=True)
    try:
        label = win._presentation.project_label
        assert label is not None and label.isHidden()
        win._presentation.platform_window = SimpleNamespace(caption_metrics=lambda: (48, 72))
        win.create()
        win._presentation._layout_title()
        win._project_file_path = Path('D:/文献/2026-88 Haikio et al.2009-10.1007.sfeproj')
        assert win._project_file_path.name == '2026-88 Haikio et al.2009-10.1007.sfeproj'
        assert label.text() == '2026-88 Haikio et al.2009-10.1007.sfeproj' and not label.isHidden()
        status = win.flow.mode_label
        # Between the system caption text and the status button; never on either.
        caption = round(8 + 16 + 14 + win.fontMetrics().horizontalAdvance(win.windowTitle()) + 24)
        assert label.x() == caption >= 62 and label.geometry().right() <= status.geometry().left() - 8
        assert label.geometry().top() == status.geometry().top() and label.height() == status.height()
        win._project_file_path = None
        assert label.text() == '' and label.isHidden()
    finally:
        win.project._session_undo.close()
        win.hide()
        win.deleteLater()
        QApplication.instance().processEvents()
