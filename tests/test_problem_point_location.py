from copy import deepcopy
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.gui.widgets.problem_center import collect_problems
from app.workbench.models import WorkbenchProject
from test_project_history_gui import make_window


@pytest.fixture
def workbench(tmp_path):
    archive = Path(__file__).resolve().parents[1] / "测试产物/开发回归/20261101_T21/原始工程"
    source = next(archive.glob("*.sfeproj"), None)
    if source is None:
        pytest.skip("需要 T21 归档的真实工程 5")
    app = QApplication.instance() or QApplication([])
    window = make_window(WorkbenchProject(), tmp_path)
    window.resize(1200, 840)
    window.show()
    window.load_project_file(source)
    assert window._project_file_path == source
    app.processEvents()
    QTest.mouseClick(window.problem_center.header, Qt.LeftButton)
    yield window
    window.hide()
    window.deleteLater()


def click_item(tree, item):
    tree.scrollToItem(item)
    QApplication.processEvents()
    QTest.mouseClick(tree.viewport(), Qt.LeftButton, pos=tree.visualItemRect(item).center())


def point_group(tree, panel):
    return next(group for i in range(tree.topLevelItemCount())
                if (group := tree.topLevelItem(i)).childCount()
                and group.child(0).data(0, Qt.UserRole).panel_id == panel.panel_id)


def assert_selection(window, panel, point_id):
    page = window.points_page
    assert window._current_panel() is page._panel is panel
    selected = page.table.selectedItems()
    assert len(selected) == 1
    series_id, actual_id = selected[0].data(Qt.UserRole)
    assert actual_id == point_id
    point = next(p for s in panel.series if s.series_id == series_id for p in s.points if p.point_id == point_id)
    assert page.table.viewport().rect().intersects(page.table.visualItemRect(selected[0]))
    assert set(page._guide_rings) == {point_id}
    ring = page._guide_rings[point_id]
    assert (ring.x(), ring.y()) == (point.pixel_x, point.pixel_y)
    assert len(page._guide_lines) == 2


def test_real_group_and_single_point_navigation_is_read_only(workbench):
    window = workbench
    page, tree = window.points_page, window.problem_center.table
    target = window.project.targets[0]
    before = deepcopy(target.to_dict())
    history = deepcopy(window.project.operation_history)
    panel = target.panels[3]
    assert panel.label == target.panels[2].label == 'd'
    group = point_group(tree, panel)
    click_item(tree, group)
    assert group.isExpanded() and window._current_panel() is target.panels[0]
    # A refresh after navigating must keep the group usable.
    window._refresh_problems()
    group = point_group(tree, panel)
    assert group.isExpanded() and group.childCount() == 7
    leaf = group.child(5)
    point_id = leaf.data(0, Qt.UserRole).point_id
    click_item(tree, leaf)
    assert_selection(window, panel, point_id)
    page.image_view.zoom_in()
    zoom = page.image_view.current_zoom()
    click_item(tree, group.child(1))
    assert_selection(window, panel, group.child(1).data(0, Qt.UserRole).point_id)
    assert page.image_view.current_zoom() == zoom
    single = next(item for i in range(tree.topLevelItemCount())
                  if not (item := tree.topLevelItem(i)).childCount()
                  and item.data(0, Qt.UserRole).point_id
                  and item.data(0, Qt.UserRole).panel_id == target.panels[0].panel_id)
    click_item(tree, single)
    assert_selection(window, target.panels[0], single.data(0, Qt.UserRole).point_id)
    assert target.to_dict() == before and window.project.operation_history == history


def test_equal_values_column_changes_and_deleted_point(workbench):
    window = workbench
    target = window.project.targets[0]
    panel = target.panels[2]
    series = next(s for s in panel.series if len(s.points) >= 2)
    first, chosen = series.points[:2]
    chosen.x_value, chosen.y_value = first.x_value, first.y_value
    series.points.reverse()
    panel.point_table['deleted'] = ['y_value']
    tree = window.problem_center.table
    group = point_group(tree, panel)
    click_item(tree, group)
    item = next(group.child(i) for i in range(group.childCount())
                if group.child(i).data(0, Qt.UserRole).point_id == chosen.point_id)
    click_item(tree, item)
    assert_selection(window, panel, chosen.point_id)
    # The old issue is still on screen after the data has gone.
    series.points.remove(chosen)
    window._open_work_item(target.target_id, target.panels[0].panel_id)
    click_item(tree, item)
    assert window._current_panel() is target.panels[0]
    assert '已移除' in window.statusBar().currentMessage()
    panel.warnings.append(dict(code='MANUAL_POINTS_OUTSIDE_PANEL', level='WARNING',
                               message='范围外', point_ids=[first.point_id, chosen.point_id]))
    assert [p.point_id for p in collect_problems(target)
            if p.code == 'MANUAL_POINTS_OUTSIDE_PANEL' and p.panel_id == panel.panel_id] == [first.point_id]
