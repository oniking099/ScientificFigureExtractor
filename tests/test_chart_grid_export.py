from copy import deepcopy
from pathlib import Path

from openpyxl import load_workbook
import pytest

from app.io.exporter import preview_user_sheet
from app.io.paper_sheet import canonical_heading
from app.workbench.project_store import load_project, save_project_pair


DIRECTORY = Path(r"D:\project\ACP文献\工程文件\高亮标记邓")


def source(number):
    path = next(DIRECTORY.glob(f"2026-{number} *.sfeproj"), None)
    if path is None:
        pytest.skip(f"缺少真实工程 {number}")
    return path


def contents(path):
    with path.open("rb") as stream:
        book = load_workbook(stream, data_only=True)
        try:
            assert book.sheetnames == ["Sheet1"]
            return [[(c.value, c.data_type, c.number_format) for c in row] for row in book.active.rows]
        finally:
            book.close()


def test_two_panels_keep_unnamed_values_and_original_left_cells(tmp_path):
    src = source(42)
    original = contents(src.with_suffix(".xlsx"))
    project = load_project(src)
    before = deepcopy(project.targets[0].to_dict())
    panel = project.targets[0].panels[1]
    points = sorted((p for s in panel.series for p in s.points), key=lambda p: p.pixel_x)
    assert len(points) == 4 and all(p.error is not None for p in points)
    saved, xlsx = save_project_pair(project, tmp_path / src.name)
    result = contents(xlsx)
    assert len(result) == len(original) == 8 and len(result[3]) == 9
    for row, expected in zip(result, original):
        assert row[:7] == expected
    assert [c[0] for c in result[3][7:]] == ["纵轴名称待确认(umol.m-2.s-1)", "纵轴名称待确认-error"]
    preview = preview_user_sheet(project)
    assert preview['header'] == [c[0] for c in result[3][2:]]
    for row, point in zip(result[4:], points):
        assert [c[0] for c in row[7:]] == pytest.approx([point.y_value, point.error], rel=1e-14)
        assert all(c[1] == 'n' for c in row[7:])
    assert load_project(saved).targets[0].to_dict() == before
    assert project.targets[0].to_dict() == before


def test_focus_keeps_only_visible_dimensions_and_all_44_values(tmp_path):
    src = source(37)
    original = contents(src.with_suffix(".xlsx"))
    project = load_project(src)
    assert project.view_state["points_focus_mode"]
    before = deepcopy(project.targets[0].to_dict())
    saved, xlsx = save_project_pair(project, tmp_path / src.name)
    result = contents(xlsx)
    assert len(result) == len(original) == 48
    assert all(row == [old[i] for i in (0, 1, 2, 3, 7, 8)] for row, old in zip(result[:3] + result[4:], original[:3] + original[4:]))
    # 列名按 2026-12-01 约定写作 Gs；原工作簿保存时写作 gs，其余逐格相同。
    assert result[3] == [(canonical_heading(v) if isinstance(v, str) else v, kind, fmt)
                         for v, kind, fmt in (original[3][i] for i in (0, 1, 2, 3, 7, 8))]
    assert result[3][2][0] == "n(leaves)" and result[4][4][0] == "T1"
    assert load_project(saved).targets[0].to_dict() == before
    project.view_state["points_focus_mode"] = False
    _, detailed = save_project_pair(project, tmp_path / "detail.sfeproj")
    detail = contents(detailed)
    assert [c[0] for c in detail[3][2:]]==["n(leaves)","treatment","O3 concentration","exposure time",
                                          "measurement term","Gs(umol.m-2.s-1)"]
    for row,old in zip(detail[4:],original[4:]):
        assert [row[i] for i in (2,3,6,7)]==[old[i] for i in (2,3,7,8)]
        if 'ppb' in old[3][0]:
            assert 'ppb' in row[4][0] and 'min' in row[5][0]


def test_sample_header_is_case_insensitive_without_changing_data(tmp_path):
    src = source(37)
    project = load_project(src)
    panel = project.targets[0].panels[0]
    key = "custom:sample-count"
    panel.point_table["custom_columns"] = [{"id": key, "name": "N"}]
    for series in panel.series:
        for point in series.points:
            point.extra.setdefault("table_values", {})[key] = 0
    for name in ("N", "n"):
        panel.point_table["custom_columns"][0]["name"] = name
        _, path = save_project_pair(project, tmp_path / "sample.sfeproj")
        grid = contents(path)
        assert [c[0] for c in grid[3][2:]] == [
            "n(leaves)", "treatment", "measurement term", "Gs(umol.m-2.s-1)"]
        assert all(row[2][:2] == (0, "n") for row in grid[4:])
        assert grid[4][4][0] == "T1"


def test_edited_table_sample_column_uses_c4_without_rewriting_grid(tmp_path):
    project = load_project(source(33))
    target = project.targets[0]
    # A retained table can omit the sample column or move and rename it.
    cells = [
        dict(row=0, col=0, text="O3 level", row_role="header", table_role="identifier"),
        dict(row=1, col=0, text="NF", row_role="observation"),
    ]
    target.table_output = dict(cells=cells, header_rows=1)
    for with_sample in (False, True):
        if with_sample:
            cells.extend([dict(row=0, col=1, text="N", row_role="header", table_role="identifier"),
                          dict(row=1, col=1, text=4, row_role="observation"),
                          dict(row=0, col=2, text="n(leaves)", row_role="header", is_leaf_count=True),
                          dict(row=1, col=2, text=None, row_role="observation")])
        before = deepcopy(cells)
        preview = preview_user_sheet(project)
        assert preview["header"] == ["n(leaves)", "O3 level"]
        assert preview["rows"] == [[4 if with_sample else None, "NF"]]
        assert cells == before


def test_reopening_on_document_page_keeps_saved_point_view(tmp_path):
    from PySide6.QtWidgets import QApplication
    from tests.test_document_target_delete import open_copy
    app = QApplication.instance() or QApplication([])
    win = open_copy(37, tmp_path)
    win.points_page._focus_mode = False
    assert win._save_project()
    path = win._project_file_path
    full = contents(path.with_suffix(".xlsx"))
    assert full[3][4][0] == "O3 concentration" and full[3][6][0]=="measurement term"
    win.close()
    other = open_copy(42, tmp_path)
    other.load_project_file(path)
    assert not other.points_page._focus_mode
    assert other._save_project()
    assert contents(path.with_suffix(".xlsx")) == full
    other.close()
