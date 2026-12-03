"""UI wiring checks, not a claim of human desktop acceptance."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton
from app.gui.workbench_window import WorkbenchFlowBar
from app.gui.widgets.problem_center import collect_problems,ProblemCenter
from app.workbench.models import Panel,ExtractionTarget,WorkbenchProject
from test_bar_ui_axis_guard import axis,bad_y
from test_project_history_gui import make_window


@pytest.fixture(scope='module')
def qapp():
    return QApplication.instance() or QApplication([])


def test_three_stage_navigation_routes_existing_workflow(qapp):
    flow=WorkbenchFlowBar();clicked=[];flow.step_clicked.connect(clicked.append)
    flow.show();qapp.processEvents()
    assert len(flow._labels)==3
    for label in flow._labels:QTest.mouseClick(label,Qt.LeftButton)
    assert clicked==[1,4,6]
    for old_step in [1,2,3,4,5,6,7,8,9,10]:flow.set_step(old_step)
    flow.close()


def test_panel_warnings_not_multiplied_by_axes_and_critical_axis_visible(qapp):
    panel=Panel(label='C',axis_groups=[axis('x'),bad_y()],warnings=[{'code':'ONE','level':'INFO','message':'one'}])
    target=ExtractionTarget(panels=[panel]);problems=collect_problems(target)
    assert sum(p.code=='ONE' for p in problems)==1
    assert any(p.code=='AXIS_INVALID' for p in problems)
    center=ProblemCenter();center.set_problems(problems);center.show();qapp.processEvents()
    assert not center.table.isVisible()
    assert center.axis_notice.isVisible()
    located=[];center.locate_requested.connect(located.append)
    QTest.mouseClick(center.axis_notice,Qt.LeftButton)
    assert located[0].panel_id==panel.panel_id
    QTest.mouseClick(center.header,Qt.LeftButton)
    assert center.table.isVisible()
    center.close()


def test_top_toolbar_has_direct_save_and_configuration_actions(qapp,tmp_path):
    window=make_window(WorkbenchProject(),tmp_path)
    window.show();qapp.processEvents()
    assert window.btn_open.text()=='打开…' and window.btn_save.text()=='保存'
    assert window.btn_save_as.isVisible() and window.btn_llm.isVisible()
    assert window.btn_llm.text() == '智能辅助设置…'
    assert not hasattr(window, 'btn_more') and not hasattr(window, 'btn_toggle_refs')
    assert not hasattr(window, 'btn_resume')
    assert window.doc_page.btn_select.isVisible()
    window.close()


def test_chart_stage_visible_controls(qapp, tmp_path):
    import numpy as np
    from test_v4_review_b07_manual import panel_with_series

    target = ExtractionTarget(kind='chart', panels=[panel_with_series()])
    target._analysis_image = np.zeros((800, 1000, 3), dtype=np.uint8)
    window = make_window(WorkbenchProject(targets=[target]), tmp_path)
    try:
        window._switch_stage('document')
        window.show()
        qapp.processEvents()
        assert window.btn_del_target.isVisible()
        assert '补充图例' not in {b.text() for b in window.findChildren(QPushButton) if b.isVisible()}

        window._goto_step(4)
        menu = window.axis_page.btn_axis.menu()
        menu.aboutToShow.emit()
        visible = {a.text() for a in menu.actions() if a.isVisible()}
        assert {'开始新一组定标', '显示数值'} <= visible
        assert not visible & {'仅调整取点区域', '引用共享 X 刻度…', '查看已有点和问题'}

        window._goto_step(6)
        qapp.processEvents()
        page = window.points_page
        buttons = {b.text(): b for b in page.findChildren(QPushButton) if b.isVisible()}
        assert not buttons.keys() & {'更多', '识别图例与单位', '查看图例与单位建议'}
        row = [buttons['当前子图明细'], buttons['智能补点'], buttons['删除当前子图…'],
               buttons['按当前定标重新取点'], buttons['显示数值']]
        rects = [button.geometry() for button in row]
        assert len({rect.center().y() for rect in rects}) == 1
        assert all(left.right() < right.left() for left, right in zip(rects, rects[1:]))
        page.chk_labels.click()
        assert page.chk_labels.isChecked() and page.chk_labels.text() == '隐藏数值'
        page.chk_labels.click()
        assert not page.chk_labels.isChecked() and page.chk_labels.text() == '显示数值'
    finally:
        window.deleteLater()


def test_summary_hides_diagnostics_and_continuous_tool_clears_hint_when_stopped(qapp):
    from test_v4_review_b07_manual import panel_with_series,make_page
    page=make_page(panel_with_series())
    page._focus_mode=False;page._reload_table()
    visible=[page.table.horizontalHeaderItem(i).text() for i in range(page.table.columnCount())
             if not page.table.isColumnHidden(i)]
    assert len(visible)==4
    assert not {'误差类型','置信度','状态'} & set(visible)
    page._focus_mode=True;page._reload_table()
    assert all(not page.table.isColumnHidden(i) for i in range(4))
    page.btn_add.setChecked(True)
    assert page.btn_add.isChecked() and '连续' in page.edit_hint.text()
    page.btn_add.setChecked(False)
    assert not page.edit_hint.text()
    page.close()
