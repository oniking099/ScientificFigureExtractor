"""Developer Qt event checks; not a substitute for Windows user acceptance."""
import copy
import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QPushButton, QInputDialog

from app.gui.pages.document_page import DocumentPage
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import ExtractionTarget, Panel, AxisGroup, WorkbenchProject
from app.workbench.history import start_history, replay_history, verify_history
from app.workbench.project_store import save_project, load_project
from test_project_history_gui import make_window
from test_v4_review_b07_manual import panel_with_series


@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])


def fixture_window(tmp_path):
    good=panel_with_series()
    bad=Panel(label='b',bbox_analysis=(0,0,600,600),
              axis_groups=[AxisGroup(role='x'),AxisGroup(role='y',side='left')])
    target=ExtractionTarget(panels=[good,bad],bbox_pt=(0,0,144,144))
    target._analysis_image=np.full((600,600,3),255,dtype=np.uint8)
    project=WorkbenchProject(targets=[target])
    start_history(project,'test_start')
    win=make_window(project,tmp_path)
    win.resize(1500,950);win.show();QApplication.processEvents()
    return win,target


def test_direct_manual_crop_entry_is_visible_and_keeps_shared_crop(qapp):
    page=DocumentPage(WorkbenchEngine());page.resize(1050,700);page.show();qapp.processEvents()
    button=getattr(page,'btn_manual',None)
    assert button is not None, 'No visible manual crop entry'
    assert button.isVisible() and page.rect().contains(button.mapTo(page,button.rect().center()))
    assert page.extraction_mode_combo.currentData()=='auto'
    QTest.mouseClick(button,Qt.LeftButton)
    assert page.extraction_mode_combo.currentData()=='manual'
    assert page.btn_select.isChecked()
    page.close()


@pytest.mark.parametrize('action',['enter','later','close'])
def test_calibration_prompt_can_exit_without_nested_axis_dialog(qapp,tmp_path,monkeypatch,action):
    win,target=fixture_window(tmp_path)
    calls=[]
    monkeypatch.setattr(QInputDialog,'getItem',lambda *a,**k:(calls.append('nested') or ('',False)))
    win._maybe_prompt_manual_calibration(target);qapp.processEvents()
    dialog=next(d for d in win.findChildren(QDialog) if d.isVisible() and '需要手动定标' in d.windowTitle())
    if action=='close': dialog.close()
    else:
        label='现在进入手动定标' if action=='enter' else '稍后再说'
        QTest.mouseClick(next(b for b in dialog.findChildren(QPushButton) if b.text()==label),Qt.LeftButton)
    qapp.processEvents()
    assert not dialog.isVisible()
    assert QApplication.activeModalWidget() is None
    assert not calls, 'Entering calibration opened a second blocking dialog'
    if action=='enter':
        assert win._active_panel_index==1
        assert win.axis_page._panel is target.panels[1]
    path=save_project(win.project,tmp_path/'incomplete.sfeproj')
    assert verify_history(load_project(path))['valid']
    win.close()


def test_manual_takeover_preserves_automatic_points_and_history(qapp,tmp_path):
    win,target=fixture_window(tmp_path)
    before=copy.deepcopy(target.to_dict())
    button=getattr(win,'btn_manual_current',None)
    assert button is not None, 'No manual takeover for an existing automatic result'
    QTest.mouseClick(button,Qt.LeftButton);qapp.processEvents()
    assert target.extraction_mode=='manual'
    assert target.to_dict()['panels']==before['panels']
    assert replay_history(win.project.operation_history,0)['targets'][0]==before
    assert verify_history(win.project)['valid']
    win.close()


def test_restart_manual_preserves_previous_result_in_project_history(qapp,tmp_path):
    win,target=fixture_window(tmp_path)
    before=copy.deepcopy(target.to_dict())
    restart=getattr(win,'_restart_manual_target',None)
    assert restart is not None, 'No from-zero path for failed panel recognition'
    restart()
    assert len(win.project.targets)==1
    current=win.project.targets[0]
    assert current.extraction_mode=='manual' and len(current.panels)==1
    assert not any(s.points for p in current.panels for s in p.series)
    restored=load_project(save_project(win.project,tmp_path/'restarted.sfeproj'))
    assert replay_history(restored.operation_history,0)['targets'][0]==before
    assert verify_history(restored)['valid']
    win.close()
