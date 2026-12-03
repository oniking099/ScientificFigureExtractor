from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from app.gui.workbench_window import WorkbenchWindow


@pytest.fixture
def workbench(tmp_path):
    archive = Path(__file__).resolve().parents[1] / '测试产物/开发回归/20261031_T14/原始工程'
    files = list(archive.glob('*.sfeproj'))
    if not files:
        pytest.skip('Requires the Engela installed-app test project')
    app = QApplication.instance() or QApplication([])
    config = SimpleNamespace(get={}.get, resolve_path=lambda _:tmp_path/'cache')
    win = WorkbenchWindow(SimpleNamespace(config=config, compute=None))
    win.load_project_file(files[0])
    win._project_file_path = tmp_path/files[0].name
    yield win
    win.deleteLater()


def test_rectangular_crop_guides_at_two_zooms(workbench):
    win = workbench
    win._goto_step(4)
    axis = win.axis_page
    table = axis._group_widgets[axis._panel.group('y').group_id]['table']
    table.selectRow(0)
    width, height = axis.image_view.image_size()
    assert width != height
    line = axis._guide_lines[0]
    assert (line.line().x1(), line.line().x2()) == (0, width)
    win._show_points()
    page = win.points_page
    series, point = page._ordered_rows()[0]
    for zoom in (.5, 2):
        page.image_view.zoom_to(zoom)
        page._select_cell(series, point, 'y_value')
        vertical, horizontal = page._guide_pairs[point.point_id]
        assert (vertical.line().y1(), vertical.line().y2()) == (0, height)
        assert (horizontal.line().x1(), horizontal.line().x2()) == (0, width)
        for item in (line, vertical, horizontal):
            pen = item.pen()
            assert pen.isCosmetic() and pen.widthF() == 1 and pen.color().alpha() == 128
            assert pen.style() == Qt.PenStyle.DashLine


def test_close_distinguishes_saved_from_edited(workbench, monkeypatch):
    win = workbench
    prompts = []
    def cancel(*args):
        prompts.append(args[1])
        return QMessageBox.StandardButton.Cancel
    monkeypatch.setattr(QMessageBox, 'question', cancel)
    assert win._save_project()
    win._current_panel().series[0].points[0].y_value += .001
    assert not win.close() and prompts == ['保存工程？']
    assert win._save_project()
    assert win.close() and prompts == ['保存工程？']


def test_switch_document_cancel_or_failed_save_keeps_current_work(workbench, monkeypatch):
    win = workbench
    before = win.project
    document = win._document
    point = win._current_panel().series[0].points[0]
    point.y_value += .001
    answers = iter([QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Yes])
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: next(answers))
    errors = []
    monkeypatch.setattr(QMessageBox, 'critical', lambda _, title, message: errors.append(message))

    def fail_pair(*args, **kwargs):
        raise PermissionError('工作簿正在使用')

    monkeypatch.setattr('app.gui.workbench_window.save_project_pair', fail_pair)
    assert not win.open_document(document.path)
    assert not win.open_document(document.path)
    assert win.project is before and win._document is document
    assert win._current_panel().series[0].points[0] is point
    assert len(errors) == 1 and '工作簿正在使用' in errors[0]


def test_switch_to_same_project_reads_saved_edit_and_skips_prompt_when_clean(workbench, monkeypatch):
    win = workbench
    path = win._project_file_path
    assert win._save_project()
    expected = win._current_panel().series[0].points[0].y_value + .001
    win._current_panel().series[0].points[0].y_value = expected
    prompts = []

    def save_first(*args):
        prompts.append(args[1])
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, 'question', save_first)
    win.load_project_file(path)
    assert win._current_panel().series[0].points[0].y_value == expected
    assert win.open_document(win._document.path)
    assert not win.project.targets and prompts == ['保存工程？']
