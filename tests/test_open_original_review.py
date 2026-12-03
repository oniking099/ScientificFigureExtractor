from copy import deepcopy

from PySide6.QtWidgets import QApplication, QInputDialog

from app.gui.widgets.problem_center import collect_problems
from tests.test_document_target_delete import open_copy


def test_original_open_shows_axis_correction_and_explicit_accept_is_undoable(tmp_path,monkeypatch):
    app = QApplication.instance() or QApplication([])
    win = open_copy(41,tmp_path)
    path = win._project_file_path
    win.load_project_file(path)
    target = win.project.targets[0];panel = target.panels[0]
    old = deepcopy(panel.to_dict())
    problem = next(p for p in collect_problems(target) if p.code=='PRINTED_CONTINUOUS_Y')
    assert problem.actionable and win.problem_center.axis_notice.text().endswith('查看原图建议')
    monkeypatch.setattr(QInputDialog,'getItem',lambda *args:('',False))
    win._locate_problem(problem)
    assert panel.to_dict()==old
    monkeypatch.setattr(QInputDialog,'getItem',lambda _w,_t,_l,choices,*args:(choices[0],True))
    win._locate_problem(problem)
    pts = sorted((q for s in panel.series for q in s.points),key=lambda p:p.pixel_x)
    assert len(pts)==6 and 16.5<pts[0].y_value<17.5 and 7<pts[-1].y_value<8
    win.btn_undo.click()
    assert win.project.targets[0].panels[0].to_dict()==old
    win.close()
