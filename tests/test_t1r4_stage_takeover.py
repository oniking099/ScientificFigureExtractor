"""Nine bounded, offline developer checks; never human UI acceptance."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import zipfile

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox, QInputDialog
from app.gui.pages.axis_page import AxisPage
from app.workbench.models import AxisTick, ExtractionTarget, WorkbenchProject
from app.workbench.recalc import RecalcEngine, validate_axis_group
from tests.test_v4_review_b07_manual import make_page, panel_with_series


@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    import socket
    def deny(*args, **kwargs):
        raise AssertionError('No network permitted in this check')
    monkeypatch.setattr(socket.socket, 'connect', deny)
    monkeypatch.setattr(socket, 'getaddrinfo', deny)


def editor():
    pp = make_page(panel_with_series())
    page = AxisPage(pp._engine)
    page.load_panel(pp._target, pp._panel)
    return page, pp


def saved_five():
    path = Path(__file__).parents[1]/'测试产物/开发回归/20261030_T1_R4/2026-5 Martins T S et al.2026.sfeproj'
    with zipfile.ZipFile(path) as archive:
        return WorkbenchProject.from_dict(json.loads(archive.read('manifest.json')))


def test_delete_x_keeps_table_and_can_add_again(qapp, monkeypatch):
    page, pp = editor(); panel = pp._panel; x = panel.group('x')
    y = copy.deepcopy(panel.group('y').to_dict())
    monkeypatch.setattr(QMessageBox, 'question', lambda *a, **k: QMessageBox.Yes)
    page.tabs.setCurrentIndex(0); page._delete_axis()
    assert panel.group('x') is x and x.ticks == [] and x.model_params == {}
    assert page._group_widgets[x.group_id]['table'].columnCount() == 5
    assert panel.group('y').to_dict() == y
    monkeypatch.setattr(QInputDialog, 'getText', lambda *a, **k: ('0', True))
    page.btn_add_tick.setChecked(True); page._on_image_click(100, 700)
    assert len(x.ticks) == 1 and x.ticks[0].pixel == 100
    old = saved_five().targets[1]; page.load_panel(old, old.panels[0])
    assert old.panels[0].group('x') is not None


def test_manual_calibration_only_clears_current_axes_and_reload_is_safe(qapp):
    page, pp = editor(); panel = pp._panel
    other = panel_with_series(); pp._target.panels.append(other)
    untouched = copy.deepcopy(other.to_dict()); columns = copy.deepcopy(panel.point_table)
    ids = [g.group_id for g in panel.axis_groups]
    point = panel.series[0].points[0]
    page.chk_manual.setChecked(True)
    assert [g.group_id for g in panel.axis_groups] == ids
    assert all(not g.ticks and not g.model_params for g in panel.axis_groups)
    assert panel.point_table == columns and other.to_dict() == untouched
    assert (point.pixel_x, point.pixel_y) == (200, 200)
    assert point.x_value is None and point.y_value is None
    panel.group('x').ticks.append(AxisTick(pixel=12, value=2))
    page.load_panel(pp._target, panel)
    assert len(panel.group('x').ticks) == 1 and page.chk_manual.isChecked()
    assert panel.points_need_reextract and panel.point_mode != 'manual'
    from app.vlm.propose import axis_ticks_rescue
    assert axis_ticks_rescue(pp._target,panel,object(),{}, {}) is None
    assert not page.btn_panel.isHidden()
    from app.workbench.engine import WorkbenchEngine
    engine = WorkbenchEngine.__new__(WorkbenchEngine)
    engine.get_analysis_image = pp._engine.get_analysis_image
    panel.points_need_reextract = False
    engine.update_manual_panel_bounds(pp._target,panel,(100,100,500,350))
    assert panel.bbox_analysis == (100,100,500,350)
    assert panel.points_need_reextract
    assert len(panel.group('x').ticks)==1 and other.to_dict()==untouched


def test_manual_points_keeps_axes_columns_and_blocks_reextract(qapp, monkeypatch):
    from app.workbench.engine import WorkbenchEngine
    pp = make_page(panel_with_series()); panel = pp._panel
    axes = copy.deepcopy([g.to_dict() for g in panel.axis_groups])
    columns = copy.deepcopy(panel.point_table); fields = pp._table_fields[:]
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.Yes)
    pp.chk_manual.setChecked(True)
    assert all(not s.points for s in panel.series) and len(panel.series) == 2
    assert [g.to_dict() for g in panel.axis_groups] == axes
    assert panel.point_table == columns and pp._table_fields == fields and pp.table.rowCount() == 0
    assert WorkbenchEngine._reextract_panel(pp._engine, pp._target, panel, None) is None
    from app.vlm.propose import propose_for_panel
    from app.vlm.autofix import autofix_target
    assert propose_for_panel(pp._target,panel,object(),{}, {}) is None
    assert autofix_target(pp._target,object(),{}, {}) is None
    pp.input_y_axis.setCurrentIndex(1); pp.btn_add.setChecked(True); pp._on_image_click(250, 275)
    assert panel.series[0].points[0].y_value == pytest.approx(275)
    pp.load_panel(pp._target, panel)
    assert len(panel.series[0].points) == 1 and pp.chk_manual.isChecked()


def test_selected_tick_moves_between_axes_using_full_click_position(qapp, monkeypatch):
    page, pp = editor(); x = pp._panel.group('x'); y = pp._panel.group('y')
    x.ticks.clear(); y.ticks.clear(); page._build_tabs()
    page.tabs.setCurrentIndex(1); page.btn_add_tick.setChecked(True)
    monkeypatch.setattr(QInputDialog, 'getText', lambda *a, **k: ('2', True))
    page._on_image_click(320, 640)
    tick = y.ticks[0]
    table = page._group_widgets[y.group_id]['table']; table.setCurrentCell(0, 2)
    page._move_selected_ticks(y, 'x', 'bottom')
    assert y.ticks == [] and x.ticks == [tick] and tick.pixel == 320
    assert tick.value == 2 and tuple(tick.image_position) == (320, 640)
    page._group_widgets[x.group_id]['table'].setCurrentCell(0, 2)
    page._move_selected_ticks(x, 'y', 'left')
    assert y.ticks == [tick] and tick.pixel == 640
    assert AxisTick.from_dict(tick.to_dict()).image_position == tick.image_position


def test_legacy_wrong_axis_row_keeps_value_but_missing_coordinate_is_blank(qapp):
    page, pp = editor(); target = saved_five().targets[1]; panel = target.panels[0]
    page.load_panel(target, panel); y = panel.group('y')
    tick = next(t for t in y.ticks if t.value == 3)
    table = page._group_widgets[y.group_id]['table']
    row = next(i for i,t in enumerate(y.ticks) if t is tick)
    table.setCurrentCell(row,2); old_count = len(y.ticks)
    page._move_selected_ticks(y,'x','bottom')
    assert len(y.ticks) == old_count - 1 and tick in panel.group('x').ticks
    assert tick.value == 3 and tick.pixel is None
    assert not validate_axis_group(panel.group('x'))[0]


def test_new_document_selection_is_auto_without_pipeline_controls(qapp, monkeypatch):
    from app.gui.pages.document_page import DocumentPage
    class Engine:
        @staticmethod
        def create_manual_target(page_no, bbox_pt, kind):
            return ExtractionTarget(page_no=page_no,bbox_pt=bbox_pt,kind=kind)
    page=DocumentPage(Engine()); page._doc=object(); page._page_no=3
    emitted=[]; page.target_created.connect(emitted.append)
    monkeypatch.setattr('app.gui.pages.document_page._ask_crop_identity', lambda *_: ('chart', '2', None))
    page._on_rubber(20,30,400,600)
    assert emitted[0].extraction_mode == 'auto'
    assert not hasattr(page,'extraction_mode_combo') and not hasattr(page,'btn_manual')


def test_failed_automatic_chart_has_empty_editable_axes_without_fabricated_points():
    from app.workbench.manual_stages import ensure_editable_target, is_manual
    import numpy as np
    target=ExtractionTarget(); image=np.zeros((100,200,3),dtype=np.uint8)
    assert ensure_editable_target(target,image)
    panel=target.panels[0]
    assert panel.group('x') and panel.group('y') and all(not g.ticks for g in panel.axis_groups)
    assert all(not s.points for s in panel.series) and panel.warnings[0]['code']=='EMPTY_AXIS_TEMPLATE'
    assert not is_manual(target,panel,'points') and not is_manual(target,panel,'calibration')
    assert not ensure_editable_target(target,image) and len(target.panels)==1


def test_axis_confirmation_automatically_extracts_only_current_automatic_panel(qapp):
    from app.gui.workbench_window import WorkbenchWindow
    from app.workbench.manual_stages import set_manual_calibration
    panel=panel_with_series(); other=panel_with_series(); target=ExtractionTarget(panels=[panel,other])
    calls=[]
    class Engine:
        def get_analysis_image(self,target): return object()
        def _reextract_panel(self,t,p,image): calls.append(p.panel_id); return True
    fake=SimpleNamespace(_active_target=target,_engine=Engine(),_current_panel=lambda:panel,
        _switch_stage=lambda s:None,flow=SimpleNamespace(set_step=lambda n:None),
        points_page=SimpleNamespace(load_panel=lambda t,p:None),
        statusBar=lambda:SimpleNamespace(showMessage=lambda *a:None))
    set_manual_calibration(target,panel,True)
    WorkbenchWindow._axis_confirmed(fake)
    assert calls == [panel.panel_id] and not panel.points_need_reextract
    panel.point_mode='manual'; panel.points_need_reextract=True
    WorkbenchWindow._axis_confirmed(fake)
    assert calls == [panel.panel_id]


def test_real_project_five_node_modes_and_empty_points_roundtrip_pair(qapp,tmp_path):
    from app.workbench.manual_stages import set_manual_points
    from app.workbench.project_store import save_project_pair,load_project
    from openpyxl import load_workbook
    project=saved_five(); project.document_path=str(Path(r'D:\project\ACP文献\高亮标记PDF\2026-5 Martins T S et al.2026.pdf'))
    target=project.targets[0]; panel=target.panels[0]; axes=copy.deepcopy([g.to_dict() for g in panel.axis_groups])
    other=copy.deepcopy(target.panels[1].to_dict())
    set_manual_points(target,panel,True)
    assert [g.to_dict() for g in panel.axis_groups]==axes and target.panels[1].to_dict()==other
    path=tmp_path/'paper5.sfeproj'; save_project_pair(project,path)
    restored=load_project(path).targets[0].panels[0]
    assert restored.point_mode=='manual' and all(not s.points for s in restored.series)
    assert [g.to_dict() for g in restored.axis_groups]==axes
    workbook=load_workbook(path.with_suffix('.xlsx'))
    sheet=workbook.active
    assert sheet.max_row-4 == sum(len(s.points) for t in project.targets for p in t.panels for s in p.series)
    assert not any('子图 a left' in str(cell.value) for cell in sheet[4])
