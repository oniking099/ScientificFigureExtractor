from copy import deepcopy
from pathlib import Path

import pytest
from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from app.gui.pages.axis_page import AxisPage
from app.workbench.engine import WorkbenchEngine
from app.workbench.project_store import load_project, materialize_project_source, save_project_pair
from app.workbench.recalc import axis_model_of


ARCHIVE = Path(__file__).resolve().parents[1] / '测试产物/开发回归/20261101_T19/原始工程'
# Page points read independently from the bottom tick strokes in the embedded Fig. 1.
LEFT_TICKS = [118.125, 168.625, 219.0, 269.375]
RIGHT_TICKS = [320.0, 370.5, 420.875, 471.375]


@pytest.fixture
def original(tmp_path):
    files = list(ARCHIVE.glob('*.sfeproj'))
    if not files:
        pytest.skip('需归档的工程 5')
    gui = QApplication.instance() or QApplication([])
    project = load_project(files[0])
    engine = WorkbenchEngine()
    engine.load_document(materialize_project_source(project, tmp_path/'doc'))
    page = AxisPage(engine)
    target = project.targets[0]
    prior_y = deepcopy(target.panels[0].group('y').to_dict())
    page.load_panel(target, target.panels[0])
    assert target.panels[0].group('y').to_dict() == prior_y
    page.show()
    gui.processEvents()
    return gui, project, page, target


def test_upper_panel_uses_ticks_outside_saved_crop_and_roundtrips(original, tmp_path):
    gui, project, page, target = original
    panel = target.panels[0]
    assert target.page_no == 3 and target.bbox_pt[3] < 484
    siblings = [p.to_dict() for p in target.panels[1:]]
    others = deepcopy([t.to_dict() for t in project.targets[1:]])
    y_axis = deepcopy(panel.group('y').to_dict())
    actual_points = [p for s in panel.series for p in s.points]
    originals = deepcopy([p.to_dict() for p in actual_points])
    bounds = (panel.bbox_analysis, panel.isolation_bbox, panel.plot_bbox_analysis)
    failures = []
    def pick():
        dialog = gui.activeModalWidget()
        try:
            for row,x in enumerate(LEFT_TICKS):
                pos = dialog.image_view.mapFromScene(QPointF(x*dialog.scale, 484.75*dialog.scale))
                QTest.mouseClick(dialog.image_view.viewport(), Qt.LeftButton, pos=pos)
                gui.processEvents()
                assert dialog.values.rowCount() == row + 1, dialog.hint.text()
                editor = next(w for w in dialog.values.findChildren(QLineEdit) if w.isVisible())
                QTest.keyClicks(editor,str(row))
                QTest.keyClick(editor,Qt.Key_Return)
            dialog.apply_button.click()
            assert not dialog.isVisible(), dialog.hint.text()
        except BaseException as exc:
            failures.append(exc)
            dialog.reject()
    QTimer.singleShot(100,pick)
    page.btn_reference_x.click()
    if failures:
        raise failures[0]
    axis = panel.group('x')
    model = axis_model_of(axis)
    assert [t.text for t in axis.ticks] == ['0','1','2','3']
    assert [model.pixel_to_value(target.transform.page_to_analysis(x,484.75)[0])
            for x in LEFT_TICKS] == pytest.approx(range(4),abs=.025)
    for tick in axis.ticks:
        assert tick.image_position[1] == panel.plot_bbox_analysis[3]
        assert axis.reference_page_ticks[tick.tick_id][1] > target.bbox_pt[3]
    for before,point in zip(originals,actual_points):
        x_pt = target.transform.analysis_to_page(before['pixel_x'],before['pixel_y'])[0]
        expected = (x_pt-LEFT_TICKS[0])*3/(LEFT_TICKS[-1]-LEFT_TICKS[0])
        assert point.x_value == pytest.approx(expected,abs=.025)
        for key in ('point_id','pixel_x','pixel_y','y_value','error','error_lower','error_upper'):
            assert point.to_dict().get(key)==before.get(key)
    assert panel.group('y').to_dict()==y_axis
    assert (panel.bbox_analysis,panel.isolation_bbox,panel.plot_bbox_analysis)==bounds
    path,_ = save_project_pair(project,tmp_path/'reference.sfeproj')
    loaded=load_project(path)
    assert loaded.targets[0].panels[0].to_dict()==panel.to_dict()
    assert [p.to_dict() for p in loaded.targets[0].panels[1:]]==siblings
    assert [t.to_dict() for t in loaded.targets[1:]]==others


def test_wrong_column_and_cancel_do_not_change_project(original):
    gui,project,page,_ = original
    assert hasattr(page,'btn_reference_x')
    before=deepcopy([t.to_dict() for t in project.targets])
    failures=[]
    def cancel():
        dialog=gui.activeModalWidget()
        try:
            dialog.pick(RIGHT_TICKS[0]*dialog.scale,484.75*dialog.scale)
            assert dialog.values.rowCount()==0
            dialog.pick(LEFT_TICKS[0]*dialog.scale,484.75*dialog.scale)
            dialog.values.item(0,1).setText('0')
            dialog.apply_button.click()
            assert dialog.isVisible()
        except BaseException as exc:
            failures.append(exc)
        finally:
            dialog.reject()
    QTimer.singleShot(100,cancel)
    page.btn_reference_x.click()
    assert not failures, failures
    assert [t.to_dict() for t in project.targets]==before


def test_reference_uses_crop_coordinates_scale_and_preserves_manual_point():
    from app.workbench.models import AxisGroup, CropTransform, DataPoint, ExtractionTarget, Panel, Series
    from app.workbench.reference_axis import apply_reference_x, fit_reference_x
    from app.workbench.recalc import RecalcEngine
    transform = CropTransform(2,(50,60,180,130),144,clip_pt=(51,60,180,130))
    target = ExtractionTarget(page_no=2,bbox_pt=transform.bbox_pt,transform=transform)
    point = DataPoint(pixel_x=80,extra={'manual_x_value':0},y_value=3,error=1)
    bar = DataPoint(pixel_x=75,extra={'bar_group_x_pixel':120},y_value=5)
    panel = Panel(plot_bbox_analysis=(10,5,180,95),axis_groups=[AxisGroup(role='x',label='Dose')],
                  series=[Series(name='test',points=[point,bar])])
    target.panels=[panel]
    group_id=panel.group('x').group_id
    obs=[(61,260,'100'),(111,260,'10')]
    before=deepcopy(panel.to_dict())
    with pytest.raises(ValueError):
        fit_reference_x(RecalcEngine(),target,panel,[obs[0],obs[0]],'log10')
    assert panel.to_dict()==before
    axis=fit_reference_x(RecalcEngine(),target,panel,obs,'log10')
    apply_reference_x(panel,axis)
    assert axis.group_id==group_id and axis.label=='Dose'
    assert [t.pixel for t in axis.ticks]==[20,120]
    assert (point.x_value,point.y_value,point.error)==(0,3,1)
    assert bar.x_value==pytest.approx(10)
    again=fit_reference_x(RecalcEngine(),target,panel,obs,'log10')
    assert again.reference_page_ticks==axis.reference_page_ticks
def test_reference_axis_moves_typed_x_and_suspends_category_binding():
    from app.workbench.category_axis import bind_manual_category, displayed_x
    from app.workbench.models import AxisTick, AxisGroup, DataPoint, Panel, Series
    from app.workbench.recalc import RecalcEngine
    from app.workbench.reference_axis import apply_reference_x
    recalc = RecalcEngine()
    old = AxisGroup(role='x',manual_model_type='category',model_type='category',
                    ticks=[AxisTick(pixel=10,text='A',value=0),AxisTick(pixel=20,text='B',value=1)])
    recalc.refit_axis_group(old)
    label = DataPoint(pixel_x=10,x_value=0)
    bind_manual_category(label,old,'A')
    typed = DataPoint(pixel_x=14,x_value=4,extra={'manual_x_value':4})
    axis = AxisGroup(role='x',group_id=old.group_id,manual_model_type='linear',
                     ticks=[AxisTick(pixel=10,text='0',value=0),AxisTick(pixel=30,text='4',value=4)])
    recalc.refit_axis_group(axis)
    panel = Panel(axis_groups=[old],bbox_analysis=(0,0,100,100), series=[Series(points=[typed,label])])
    typed.error_pixel_upper = 20
    typed.error = 2
    panel.series[0].points.append(DataPoint(pixel_x=30,pixel_y=12))
    apply_reference_x(panel,axis)
    assert typed.pixel_x == pytest.approx(30)
    assert typed.error == 2 and typed.error_pixel_upper == 20
    assert displayed_x(axis,label) == pytest.approx(0)
    assert label.pixel_x == 10 and label.extra['category_binding']['text']=='A'
