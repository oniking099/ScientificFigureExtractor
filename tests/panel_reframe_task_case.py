"""Developer regression for an old worker returning after a human range edit."""
from copy import deepcopy
from threading import Event
from time import monotonic, sleep

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from tests.test_axis_scope_real_feedback import press, move, release
from tests.test_document_target_delete import open_copy


def test_reframe_owns_panel_during_and_after_late_worker(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    window = open_copy(51, tmp_path, through=3)
    target = window.project.targets[0]
    panel = target.panels[0]
    window._open_work_item(target.target_id, panel.panel_id)
    window._goto_step(4)
    window.show()
    app.processEvents()
    entered, finish = Event(), Event()
    delivered = []

    def delayed_measurement(worker, detached_target, operation, detached_panel, **kwargs):
        entered.set()
        assert finish.wait(20), "test worker never released"
        detached_panel.title = '来自旧范围的结果'
        return True, True

    monkeypatch.setattr('app.workbench.isolated_analysis.isolated_crop', delayed_measurement)
    window._panel_jobs.finished.connect(delivered.append)
    try:
        assert window._panel_jobs.submit(window.project, target, panel, window._engine, 'extract')
        assert entered.wait(5)
        page = window.axis_page
        before = deepcopy([p.to_dict() for p in target.panels])
        assert page.btn_confirm_crop.isEnabled(), '当前子图计算时应允许人工原位重框'
        commit = window._operation_status.begin('保存快照', target, panel, exclusive=False, synchronous=True)
        window._operation_status.tasks[commit].control.begin_commit()
        QTest.mouseClick(page.btn_confirm_crop, Qt.LeftButton)
        assert window.panel_reframe.queued and not page.is_panel_reframing()
        window._operation_status.finish(commit, '完成')
        deadline = monotonic() + 3
        while not page.is_panel_reframing() and monotonic() < deadline:
            app.processEvents()
            sleep(.01)
        assert page.is_panel_reframing() and page.image_view.isEnabled()
        start, end = (752, 539), (28, 13)
        press(page, start)
        move(page, end)
        release(page, end)
        from app.workbench.models import ExtractionTarget
        other = ExtractionTarget(kind='table', page_no=target.page_no, bbox_pt=target.bbox_pt, figure_no='T1')
        window._register_analyzed_target(other, False, '后台表格分析完成')
        assert other in window.project.targets and window._current_panel() is panel
        assert page.is_panel_reframing()
        QTest.mouseClick(page.btn_confirm_crop, Qt.LeftButton)
        assert panel.bbox_analysis[2] > 740
        QTest.mouseClick(window.btn_undo, Qt.LeftButton)
        assert [p.to_dict() for p in target.panels] == before
        finish.set()
        deadline = monotonic() + 5
        while not delivered and monotonic() < deadline:
            app.processEvents()
            sleep(.01)
        assert delivered and delivered[0].get('invalidated')
        assert window._current_panel() is panel and window.stack.currentWidget() is page
        assert [p.to_dict() for p in target.panels] == before
        assert window._save_project()
        from app.workbench.project_store import load_project
        assert load_project(window._project_file_path).targets[0].to_dict() == target.to_dict()
    finally:
        finish.set()
        window.hide()
        window.project._session_undo.close()
        window._document.close()
        window.deleteLater()
