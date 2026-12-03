"""Focused offline checks against the archived 18:00 project and the actual Fig. 4 pixels."""
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication, QInputDialog, QPushButton

from app.gui.workbench_window import WorkbenchWindow
from app.workbench.engine import BBox, TextItem
from app.workbench.project_store import load_project, materialize_project_source, save_project_pair
from app.workbench.history import replay_history
from app.workbench.models import ExtractionTarget
from app.vlm.propose import PanelCrop


@pytest.fixture
def chart(tmp_path):
    app = QApplication.instance() or QApplication([])
    evidence = Path(__file__).resolve().parents[1] / '测试产物/开发回归'
    files = list((evidence/'20261031_T1_R10').glob('2026-8 *.sfeproj'))
    if not files:
        pytest.skip('Requires the archived user project 8')
    project = load_project(files[0])
    config = SimpleNamespace(get={}.get, resolve_path=lambda value: tmp_path/'work')
    win = WorkbenchWindow(SimpleNamespace(config=config, compute=None))
    win.project = project
    engine = win._engine
    win._document = engine.load_document(materialize_project_source(project, tmp_path))
    target = next(t for t in project.targets if t.kind == 'chart')
    win._active_target = target
    win._active_panel_index = 1
    win._enter_panel_stage()
    image = engine.get_analysis_image(target)
    cached = evidence/'20261031_T1_R7'/('ocr_'+hashlib.sha256(image.tobytes()).hexdigest()+'.json')
    words = json.loads(cached.read_text('utf8'))
    # Same source pixels and real OCR tokens; present them through the text-layer interface.
    engine._pdf_text_items = lambda t,x,y,w,h: [
        TextItem(text=s, confidence=c, bbox=BBox(b[0]-x,b[1]-y,b[2]-x,b[3]-y))
        for s,c,b in words if x <= (b[0]+b[2])/2 <= x+w and y <= (b[1]+b[3])/2 <= y+h]
    engine._ocr_provider = None
    yield win, target, target.panels[1], image
    win._document.close()
    win.deleteLater()


def test_confirm_existing_points_opens_table_without_dispatch(chart):
    win, target, bottom, _ = chart
    before = deepcopy([p.to_dict() for p in target.panels])
    # A valid known crop must not make confirmation re-run extraction either.
    bottom.collection.pop('needs_region', None)
    bottom.points_need_reextract = True
    before[1] = deepcopy(bottom.to_dict())
    win._panel_jobs.submit = lambda *args: pytest.fail('unexpected automatic extraction')
    win.axis_page.btn_confirm.click()
    assert win.stack.currentWidget() is win.points_page
    assert win.points_page.table.rowCount() == 6 and win.points_page._panel is bottom
    assert all(a['series'] == [s.to_dict() for s in b.series] for a,b in zip(before,target.panels))


def test_reextract_matches_only_lower_frame(chart):
    win, target, bottom, image = chart
    expected = [(p.pixel_x,p.pixel_y) for s in bottom.series for p in s.points]
    stored = replay_history(win.project.operation_history, through=28)
    target = ExtractionTarget.from_dict(next(t for t in stored['targets'] if t['kind'] == 'chart'))
    bottom = target.panels[1]
    old = [p for s in bottom.series for p in s.points]
    assert len(old) == 8 and all(p.source == 'vlm_proposed' for p in old)
    assert sum(p.pixel_y < 403 for p in old) == 6
    top_before = deepcopy(target.panels[0].to_dict())
    assert win._engine._reextract_panel(target,bottom,image)
    pc = PanelCrop(bottom, image.shape)
    actual = [(p.pixel_x,p.pixel_y) for s in bottom.series for p in s.points]
    assert 403 < pc.y1 < 507 and 820 <= pc.y2 <= 830
    assert all(pc.x1 <= x <= pc.x2 and pc.y1 <= y <= pc.y2 for x,y in actual)
    # One-to-one match to the user's six subsequently clicked reference locations.
    remaining = list(actual)
    for xy in expected:
        nearest = min(remaining,key=lambda v: math.dist(v,xy))
        assert math.dist(nearest,xy) < 12
        remaining.remove(nearest)
    print('lower-frame checks:', pc.x1, pc.y1, pc.x2, pc.y2, 'matched',len(expected),'extra candidates',remaining)
    assert not remaining
    assert target.panels[0].to_dict() == top_before


def test_visual_proposal_receives_only_lower_pixels(chart,monkeypatch):
    import cv2
    import numpy as np
    from app.vlm import propose
    win,target,bottom,image=chart
    for s in bottom.series:
        s.points.clear()
    sent=[]
    def capture(task, xml, version, png, *args, **kwargs):
        sent.append(cv2.imdecode(np.frombuffer(png,np.uint8), cv2.IMREAD_COLOR))
        return None
    monkeypatch.setattr(propose,'vlm_call',capture)
    propose.propose_for_panel(target,bottom,win._engine,{'enabled': True},{})
    assert len(sent)==1 and np.array_equal(sent[0],image[428:824,170:969])


def test_ambiguous_region_never_scans_parent(chart):
    win, target, bottom, image = chart
    bottom.group('y').ticks.clear()
    assert not win._engine._reextract_panel(target,bottom,image)
    assert bottom.collection['needs_region']


def test_deleted_rows_can_be_replaced_without_selecting_series(chart, monkeypatch):
    win,target,bottom,_ = chart
    other = deepcopy(target.panels[0].to_dict())
    for s in bottom.series:
        s.points.clear()
    win._show_points()
    page = win.points_page
    monkeypatch.setattr(QInputDialog,'getItem',lambda *args: pytest.fail('series picker opened'))
    page.btn_add.click()
    page._on_image_click(452,641)
    assert len(page._ordered_rows()) == 1
    assert page._ordered_rows()[0][1].y_value == pytest.approx(2.592592592592594-641*.0031413612565445053)
    assert not any(b.text() == '系列…' for b in page.findChildren(QPushButton))
    assert other == target.panels[0].to_dict()


def test_series_cell_is_per_row_and_exported(chart,tmp_path):
    win,target,bottom,_=chart
    bottom.point_table['deleted'].remove('series')
    win._show_points()
    page=win.points_page
    s,p=page._ordered_rows()[0]
    old_name=s.name
    page.table.item(0,page._table_fields.index('series')).setText('人工处理名')
    assert p.extra['table_values']['series']=='人工处理名' and s.name==old_name
    assert all(q.extra.get('table_values',{}).get('series')!='人工处理名' for _,q in page._ordered_rows()[1:])
    path,xlsx=save_project_pair(win.project,tmp_path/'rows.sfeproj')
    restored=load_project(path)
    assert any(q.extra.get('table_values',{}).get('series')=='人工处理名' for t in restored.targets
               for a in t.panels for s in a.series for q in s.points)
    book=load_workbook(xlsx, read_only=True)
    assert sum(v=='人工处理名' for row in book.active.values for v in row)==1
    book.close()


def test_fit_annotations_are_not_table_factors(chart,tmp_path):
    win,target,_,_=chart
    target.figure_schema.experiment_factors.append({'name':'真实处理','levels':['对照'],
                                                   'value_source':'panel_title','panel_map':{'main':'对照'}})
    win.points_page._focus_mode=False
    win._show_points()
    assert 'factor:group' not in win.points_page._table_fields
    assert 'factor:真实处理' in win.points_page._table_fields
    _,xlsx=save_project_pair(win.project,tmp_path/'factors.sfeproj')
    book=load_workbook(xlsx,read_only=True)
    assert not any('AIC =' in str(v) or v=='group' for row in book.active.values for v in row)
    book.close()
