"""One crop confirmation, no metadata picker, no numerical changes."""
import copy
import pytest
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit
from PySide6.QtCore import Qt
from test_project_history_gui import setup_page, make_window


@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])


def ready(tmp_path):
    import pymupdf
    from app.io.document import Document
    pdf = tmp_path / 'source.pdf'
    doc = pymupdf.open()
    for text in ['Fig. 7. Yield (n=5). SD.', 'Additional description.']:
        doc.new_page(width=240, height=220).insert_text((20,80), text)
    doc.save(pdf)
    doc.close()
    project, _, panel = setup_page()
    win = make_window(project, tmp_path)
    win._document = Document(pdf)
    win.doc_page.load_document(win._document)
    win.axis_page.load_panel(project.targets[0], panel)
    win.points_page.load_panel(project.targets[0], panel)
    win.show()
    win._switch_stage('points')
    return project, panel, win


def crop(win, box=(10,60,235,95)):
    assert win.doc_page._information_mode
    scale = win.doc_page._view_dpi / 72
    win.doc_page._on_rubber(*(n*scale for n in box))


@pytest.mark.parametrize('stage', ['points', 'axis'])
def test_click_direct_to_pdf_and_cancel_restores_origin(qapp,tmp_path,stage):
    project, panel, win = ready(tmp_path)
    win._switch_stage(stage)
    win._toggle_refs(False)
    before = copy.deepcopy(project.to_dict())
    win.semantic_capture.open()
    assert win.doc_page._information_mode
    assert win.doc_page.isVisible()
    assert not any(d.isVisible() for d in win.findChildren(QDialog))
    assert win.doc_page.btn_information_confirm.isVisible()
    assert not win.doc_page.btn_information_confirm.isEnabled()
    crop(win)
    assert project.to_dict() == before
    win.doc_page.btn_information_cancel.click()
    assert win.stack.currentWidget() is getattr(win, stage+'_page')
    assert win.stack.isVisible() and not win.doc_page.isVisible()
    assert not win._left_panel.isVisible()
    assert project.to_dict() == before
    win.close()


def test_cancel_after_navigation_restores_actual_panel_binding(qapp,tmp_path):
    from app.workbench.models import Panel
    project,panel,win=ready(tmp_path)
    other=Panel.from_dict(copy.deepcopy(panel.to_dict()))
    other.panel_id='other';other.label='b'
    project.targets[0].panels.append(other)
    win._active_panel_index=1
    win.axis_page.load_panel(project.targets[0],other)
    win._switch_stage('axis')
    win.semantic_capture.open()
    win._enter_panel_stage()
    assert win.axis_page._panel is panel
    win.doc_page.btn_information_cancel.click()
    assert win._current_panel() is other
    assert win.axis_page._panel is other
    win.close()


def test_metadata_refresh_keeps_error_pick_and_zoom(qapp,tmp_path):
    project,panel,win=ready(tmp_path)
    page=win.points_page
    page.table.setCurrentCell(0,3)
    page.btn_add_error.setChecked(True)
    page.image_view.scale(1.5,1.5)
    zoom=page.image_view.transform()
    win.semantic_capture._refresh_metadata(project.targets[0])
    assert page._error_mode and page.btn_add_error.isChecked()
    assert page.table.currentColumn()==3 and len(page.table.selectedIndexes())==1
    assert page.image_view.transform()==zoom
    point=panel.series[0].points[0]
    page._on_image_click(201,180)
    assert point.error==pytest.approx(20)
    win.close()


def test_cancel_restores_target_list_so_delete_uses_displayed_target(qapp,tmp_path):
    from app.workbench.models import ExtractionTarget
    project,panel,win=ready(tmp_path)
    original=project.targets[0]
    other=ExtractionTarget.from_dict(copy.deepcopy(original.to_dict()))
    other.target_id='another-target'
    project.targets.append(other)
    win._refresh_target_list()
    win.semantic_capture.open()
    win._enter_panel_stage()
    win.target_list.setCurrentRow(1)
    win._open_target(1)
    win.doc_page.btn_information_cancel.click()
    assert win._active_target is original
    assert win.target_list.currentRow()==0
    win._delete_target()
    assert project.targets==[other]
    win.close()


@pytest.mark.parametrize('status',['recognizing','failed','captured','stale'])
def test_saved_unfinished_capture_can_retry_without_recrop(qapp,tmp_path,monkeypatch,status):
    from app.workbench.project_store import save_project,load_project
    project,panel,win=ready(tmp_path)
    project.targets[0].semantic_attachments=[{'id':'retained','status':status,'image_png_b64':'retained'}]
    project.source_document_bytes=(tmp_path/'source.pdf').read_bytes()
    project.source_document_name='source.pdf'
    restored=load_project(save_project(project,tmp_path/'unfinished.sfeproj'))
    win.project=restored
    win._restore_project_view()
    assert win.semantic_capture.retry_button.isVisible()
    calls=[]
    monkeypatch.setattr(win.semantic_capture,'_recognize',lambda *a,**kw:calls.append((a,kw)))
    win.semantic_capture.retry_button.click()
    assert calls[0][0]==('retained',)
    assert calls[0][1]['project'] is restored
    assert len(restored.targets[0].semantic_attachments)==1
    win.close()


def test_only_confirm_saves_latest_crop_and_starts_automatic_read(qapp,tmp_path,monkeypatch):
    project, panel, win = ready(tmp_path)
    calls=[]
    monkeypatch.setattr(win.semantic_capture,'_recognize',lambda *a,**kw:calls.append((a,kw)))
    win.semantic_capture.open()
    crop(win)
    crop(win,(25,65,220,100))
    assert not calls and not project.targets[0].semantic_attachments
    win.doc_page.btn_information_confirm.click()
    assert len(calls)==1
    assert len(project.targets)==1
    att=project.targets[0].semantic_attachments[0]
    assert att['page_no']==1 and att['bbox_pt']==[25,65,220,100]
    assert att['role']=='自动识别补充信息'
    assert att['panel_id']==panel.panel_id
    assert win.stack.currentWidget() is win.points_page and win.stack.isVisible()
    assert not any(d.isVisible() for d in win.findChildren(QDialog))
    win.close()


def test_page_change_requires_new_crop(qapp,tmp_path,monkeypatch):
    project,panel,win=ready(tmp_path)
    monkeypatch.setattr(win.semantic_capture,'_recognize',lambda *a,**kw:None)
    win.semantic_capture.open()
    crop(win)
    win.doc_page._goto(2)
    assert not win.doc_page.btn_information_confirm.isEnabled()
    win.doc_page.btn_information_confirm.click()
    assert not project.targets[0].semantic_attachments
    crop(win)
    win.doc_page.btn_information_confirm.click()
    assert project.targets[0].semantic_attachments[0]['page_no']==2
    win.close()


def test_auto_result_applies_metadata_without_opening_dialog_or_changing_numbers(qapp,tmp_path):
    from app.gui.semantic_capture_controller import target_digest
    from app.workbench.history import transaction,verify_history
    project,panel,win=ready(tmp_path)
    target=project.targets[0]
    with transaction(project,'test.capture','human'):
        target.semantic_attachments=[{'id':'a','status':'recognizing'}]
    before=[p.to_dict() for s in panel.series for p in s.points]
    win.semantic_capture._recognized({'project':project,'target':target,'attachment_id':'a',
        'before':target_digest(target),'cache':{},'model':{},'result':{'raw_output':{},
        'text':'Yield','proposals':[{'field':'a1_semantic','value':'Yield','evidence':'Yield'}]}})
    assert target.figure_schema.a1_semantic=='Yield'
    assert [p.to_dict() for s in panel.series for p in s.points]==before
    assert win.stack.currentWidget() is win.points_page
    assert not any(d.isVisible() for d in win.findChildren(QDialog))
    assert verify_history(project)['valid']
    assert next(e for e in project.operation_history['events'] if e['action']=='semantic.attachment.apply')['actor']=='model'
    win.close()


def test_active_point_editor_survives_background_completion(qapp,tmp_path):
    from app.gui.semantic_capture_controller import target_digest
    project,panel,win=ready(tmp_path)
    target=project.targets[0]
    target.semantic_attachments=[{'id':'a','status':'recognizing'}]
    payload={'project':project,'target':target,'attachment_id':'a','before':target_digest(target),
             'cache':{},'model':{},'result':{'raw_output':{},'text':'Yield','proposals':[
                 {'field':'a1_semantic','value':'Yield','evidence':'Yield'}]}}
    table=win.points_page.table
    table.editItem(table.item(0,2))
    editor=table.findChild(QLineEdit)
    assert editor is not None
    editor.setText('210')
    win.semantic_capture._recognized(payload)
    assert table.findChild(QLineEdit) is editor and editor.text()=='210'
    assert target.figure_schema is None or target.figure_schema.a1_semantic!='Yield'
    from PySide6.QtTest import QTest
    QTest.keyClick(editor, Qt.Key.Key_Return)
    qapp.processEvents()
    win.semantic_capture._flush_deferred()
    assert target.semantic_attachments[0]['status']=='stale'
    assert panel.series[0].points[0].y_value==210
    win.close()


def test_failed_read_keeps_crop_and_offers_inline_retry(qapp,tmp_path):
    from app.gui.semantic_capture_controller import target_digest
    project,panel,win=ready(tmp_path)
    target=project.targets[0]
    target.semantic_attachments=[{'id':'a','status':'recognizing','image_png_b64':'retained'}]
    win.semantic_capture._recognized({'project':project,'target':target,'attachment_id':'a',
        'before':target_digest(target),'cache':{},'model':{},'error':'Connection failed'})
    assert target.semantic_attachments[0]['image_png_b64']=='retained'
    assert target.semantic_attachments[0]['status']=='failed'
    assert win.semantic_capture.retry_button.isVisible()
    assert not any(d.isVisible() for d in win.findChildren(QDialog))
    win.close()


def test_ref_panel_visibility_and_table_cell_restore(qapp,tmp_path):
    project,panel,win=ready(tmp_path)
    win._toggle_refs(True)
    win.points_page.table.setCurrentCell(0,3)
    win.semantic_capture.open()
    win.doc_page.btn_information_cancel.click()
    assert win.doc_page.isVisible() and win.stack.isVisible()
    assert win.points_page.table.currentColumn()==3
    assert win.points_page.table.currentRow()==0
    win.close()


def test_confirm_after_document_replacement_does_not_attach_to_other_project(qapp,tmp_path,monkeypatch):
    project,panel,win=ready(tmp_path)
    calls=[]
    monkeypatch.setattr(win.semantic_capture,'_recognize',lambda *a,**kw:calls.append(1))
    win.semantic_capture.open()
    crop(win)
    original_doc=win._document
    win._document=object()
    win.doc_page.btn_information_confirm.click()
    assert not project.targets[0].semantic_attachments and not calls
    win._document=original_doc
    win.close()
