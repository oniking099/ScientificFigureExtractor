import copy
from types import SimpleNamespace
import pytest
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
from app.workbench.models import WorkbenchProject
from test_project_history_gui import setup_page, make_window

@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])

def test_entry_remains_visible_with_reference_bar_hidden(qapp, tmp_path):
    project, page, panel = setup_page()
    win = make_window(project, tmp_path)
    win.show()
    win._switch_stage('axis')
    win._toggle_refs(False)
    assert win.btn_more.isVisible()
    action=next(a for a in win.btn_more.menu().actions() if a.text()=='框选补充信息')
    assert action.isEnabled()
    win._switch_stage('points')
    assert win.btn_more.isVisible() and action.isEnabled()
    assert not win._left_panel.isVisible()
    win.close()

def test_information_crop_does_not_create_extraction_target(qapp, tmp_path):
    project, page, panel = setup_page()
    win = make_window(project, tmp_path)
    doc_page = win.doc_page
    doc_page._doc = object()
    doc_page._page_no = 3
    selected, targets = [], []
    doc_page.information_selected.connect(lambda p,b: selected.append((p,b)))
    doc_page.target_created.connect(targets.append)
    doc_page.enter_information_mode('图注')
    scale = doc_page._view_dpi / 72
    doc_page._on_rubber(10*scale,20*scale,70*scale,90*scale)
    assert selected == []
    doc_page.btn_information_confirm.click()
    assert selected == [(3,(10,20,70,90))]
    assert targets == []
    assert not doc_page.btn_select.isChecked()
    win.close()

def test_cancel_capture_leaves_regular_selection_available(qapp,tmp_path):
    project,page,panel=setup_page()
    win=make_window(project,tmp_path)
    cancelled=[]
    win.doc_page.information_cancelled.connect(lambda:cancelled.append(True))
    win.doc_page.enter_information_mode('图例')
    win.doc_page.btn_select.setChecked(False)
    assert cancelled == [True]
    assert not win.doc_page._information_mode
    win.close()

def test_review_never_preselects_overwrite_and_edited_value_is_used(qapp,tmp_path):
    from app.gui.dialogs.semantic_capture_dialog import SemanticCaptureDialog
    project,page,panel=setup_page()
    target=project.targets[0]
    target.figure_no='Fig. 1'
    att={'id':'att-1','role':'图注','page_no':1,'bbox_pt':[0,0,10,10],
         'status':'recognized','result':{'text':'Fig. 2. Result','proposals':[
             {'field':'figure_no','value':'Fig. 2','evidence':'Fig. 2.'}], 'warnings':[]}}
    target.semantic_attachments=[att]
    dlg=SemanticCaptureDialog(target,panel.panel_id)
    assert dlg.table.item(0,0).checkState()==Qt.CheckState.Unchecked
    dlg.table.item(0,4).setText('Fig. 3')
    dlg.table.item(0,0).setCheckState(Qt.CheckState.Checked)
    assert dlg.selected_proposals()[0]['value']=='Fig. 3'
    assert target.figure_no=='Fig. 1'
    dlg.close()

def test_late_model_response_keeps_manual_values(qapp,tmp_path):
    project,page,panel=setup_page()
    win=make_window(project,tmp_path)
    controller=win.semantic_capture
    target=project.targets[0]
    target.semantic_attachments=[{'id':'att-1','status':'recognizing'}]
    from app.gui.semantic_capture_controller import target_digest
    payload={'project':project,'target':target,'attachment_id':'att-1',
             'before':target_digest(target),'cache':{},'model':{},
             'result':{'text':'Fig. 9','proposals':[{'field':'figure_no','value':'Fig. 9'}]}}
    panel.series[0].points[0].y_value=123.456
    controller._recognized(payload)
    assert target.figure_no != 'Fig. 9'
    assert panel.series[0].points[0].y_value==123.456
    assert target.semantic_attachments[0]['status']=='stale'
    win.close()

def test_response_from_old_project_does_not_touch_current_project(qapp,tmp_path):
    project,page,panel=setup_page()
    win=make_window(project,tmp_path)
    old=copy.deepcopy(project)
    target=old.targets[0]
    target.semantic_attachments=[{'id':'old','status':'recognizing'}]
    before=copy.deepcopy(project.to_dict())
    win.semantic_capture._recognized({'project':old,'target':target,'attachment_id':'old',
        'before':'irrelevant','result':{'text':'old'},'cache':{},'model':{}})
    assert project.to_dict()==before
    win.close()

def test_series_scoped_replication_binding_not_broadened(qapp):
    from app.gui.dialogs.semantic_capture_dialog import SemanticCaptureDialog
    project,page,panel=setup_page()
    target=project.targets[0]
    series=panel.series[0]
    target.semantic_attachments=[{'id':'series','status':'recognized','result':{'proposals':[
        {'field':'replication','value':'6','panel_id':panel.panel_id,'series_id':series.series_id}]}}]
    dlg=SemanticCaptureDialog(target,panel.panel_id)
    assert dlg.selected_proposals()[0]['series_id']==series.series_id
    dlg.close()

def test_factor_name_edit_rechecks_existing_value(qapp):
    from app.gui.dialogs.semantic_capture_dialog import SemanticCaptureDialog
    from app.workbench.figure_schema import FigureSchema
    project,page,panel=setup_page()
    target=project.targets[0]
    target.figure_schema=FigureSchema(experiment_factors=[{
        'name':'existing','levels':['manual'],'value_source':'semantic_capture',
        'panel_id_map':{panel.panel_id:'manual'}}])
    target.semantic_attachments=[{'id':'factor','status':'recognized','result':{'proposals':[
        {'field':'factor','name':'new','value':'model','panel_id':panel.panel_id}]}}]
    dlg=SemanticCaptureDialog(target,panel.panel_id)
    dlg.table.item(0,1).setText('existing')
    assert dlg.table.item(0,3).text()=='manual'
    assert dlg.table.item(0,0).checkState()==Qt.CheckState.Unchecked
    dlg.close()

