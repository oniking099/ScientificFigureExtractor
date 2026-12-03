from copy import deepcopy
from pathlib import Path

from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication

from app.workbench.point_rows import sort_rows, table_rows
from app.workbench.project_store import load_project, save_project_pair
from tests.test_editable_point_row_order import choose_row_action, ids, page_for


SOURCE = (Path(__file__).resolve().parents[1] / '测试产物/开发回归/20261123_01_工程6分类柱图行序'
          / '原始副本/2026-6 Tarannum, N et al.2026.sfeproj')
X_FIRST = '自动排序：先 X，再系列'
SERIES_FIRST = '自动排序：先系列，再 X'


def test_right_panel_menu_pixels_reopen_and_excel(tmp_path):
    qt = QApplication.instance() or QApplication([])
    project = load_project(SOURCE)
    target = project.targets[0]
    page = page_for(project, 0, tmp_path)
    page.show()
    try:
        qt.processEvents()
        old = ids(page)
        assert len(old) == 15
        series = deepcopy([s.to_dict() for s in page._panel.series])
        neighbor = deepcopy(target.panels[1].to_dict())
        # Original physical left-to-right order for each of the four cultivars.
        expected = [old[i-1] for i in (1,4,3,2, 5,7,6, 8,11,10,9, 12,15,14,13)]
        choose_row_action(page, X_FIRST)
        assert ids(page) == expected
        saved, excel = save_project_pair(project, tmp_path / '排序副本.sfeproj')
        restored = load_project(saved).targets[0]
        assert [p.point_id for _, p in table_rows(restored.panels[0])] == expected
        assert [s.to_dict() for s in restored.panels[0].series] == series
        assert restored.panels[1].to_dict() == neighbor
        book = load_workbook(excel)
        try:
            exported = [c.comment.text.split('point_id=')[1].splitlines()[0]
                        for row in book.active for c in row if c.comment and 'point_id=' in c.comment.text]
            assert exported == expected
        finally:
            book.close()
    finally:
        page.close()


def test_named_left_panel_treatment_then_x_and_back(tmp_path):
    qt = QApplication.instance() or QApplication([])
    project = load_project(SOURCE)
    page = page_for(project, 1, tmp_path)
    page.show()
    try:
        qt.processEvents()
        old = ids(page)
        assert len(old) == 16
        series = deepcopy([s.to_dict() for s in page._panel.series])
        choose_row_action(page, SERIES_FIRST)
        assert ids(page) == [old[i] for j in range(4) for i in range(j,16,4)]
        choose_row_action(page, X_FIRST)
        assert ids(page) == old
        assert [s.to_dict() for s in page._panel.series] == series
    finally:
        page.close()


def test_unassigned_treatment_and_exact_pixel_tie(tmp_path):
    qt = QApplication.instance() or QApplication([])
    project = load_project(SOURCE)
    page = page_for(project, 0, tmp_path)
    page.show()
    try:
        qt.processEvents()
        old = ids(page)
        choose_row_action(page, SERIES_FIRST)
        assert ids(page) == old and '4 行' in page.edit_hint.text()
        # Deliberately coincident centers in memory: retain the incoming order
        # even across an identified style and an unidentified treatment.
        rows = table_rows(page._panel)
        by_id = {p.point_id:p for _,p in rows}
        by_id[old[3]].pixel_x = by_id[old[0]].pixel_x
        page._panel.point_table['row_order'] = [old[3], *old[:3], *old[4:]]
        sort_rows(page._panel, 'x', target=page._target)
        assert [p.point_id for _,p in table_rows(page._panel)][:2] == [old[3], old[0]]
    finally:
        page.close()
