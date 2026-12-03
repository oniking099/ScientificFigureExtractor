"""2026-12-01 用户规则：列身份只对大小写和单位换算不敏感，名称里的其它字符一律敏感。

取点界面与 Excel 统一写法（A、Pn、Gs、Gsw、E、G、Ps；全称并入符号）；Ci 与 CI 是两个参数。
"""
from pathlib import Path

import pytest
from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication, QInputDialog

from app.io.exporter import export_paper_workbook
from app.io.paper_sheet import canonical_heading, canonical_metric, metric_identity
from app.workbench.figure_schema import FigureSchema
from app.workbench.models import AxisGroup, DataPoint, ExtractionTarget, Panel, Series, WorkbenchProject


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def panel(label, name, unit, value, treatment="ck"):
    group = AxisGroup(role="y", side="left", label=name, unit=unit)
    series = Series(name=treatment, axis_group_id=group.group_id,
                    points=[DataPoint(x_value=1, y_value=value, error=0.1, extra={"error_type": "SE"})])
    return Panel(label=label, axis_groups=[group], series=[series])


def paper(*panels, figure="Fig. 1"):
    return WorkbenchProject(targets=[ExtractionTarget(figure_no=figure, page_no=2, panels=list(panels),
                                                      figure_schema=FigureSchema())])


def sheet(project, tmp_path):
    path = export_paper_workbook(project, tmp_path / "paper.xlsx")
    ws = load_workbook(path).active
    rows = [[c.value for c in r[2:]] for r in ws.iter_rows(min_row=5)]
    return ws, [c.value for c in ws[4][2:]], [r for r in rows if any(v is not None for v in r)]


def column(header, rows, title):
    return [r[header.index(title)] for r in rows if len(r) > header.index(title) and r[header.index(title)] is not None]


def test_identity_ignores_only_case_units_and_spacing():
    for spelling in ("Gs", "gs", "GS", "Stomatal conductance", "Stomatal conductance (gs)"):
        assert metric_identity(spelling) == "gs"
    for spelling in ("A sat", "Asat", "Aₛₐₜ", "A_SAT (µmol m-2 s-1)", "ASAT(mmol.m-2.s-1)"):
        assert metric_identity(spelling) == "asat"
    assert metric_identity("A") == metric_identity("a") == metric_identity("Photosynthesis rate") == "a"
    assert metric_identity("PN") == metric_identity("pn") == "pn"
    # 后缀和衍生符号是不同参数，各自一列。
    names = ("A", "Alow", "Ahigh", "Asat", "Amax", "Pn", "Ps", "gs", "gsw", "gsc", "gsmax")
    assert len({metric_identity(n) for n in names}) == len(names)
    # 只有 Ci 与 CI 区分大小写。
    assert metric_identity("Ci") != metric_identity("CI")
    assert [canonical_metric(n) for n in ("gs", "PN", "gsw", "e", "g", "ps", "a")] == ["Gs", "Pn", "Gsw", "E", "G", "Ps", "A"]
    assert canonical_metric("Asat") == "Asat" and canonical_metric("Ci") == "Ci" and canonical_metric("NPK") == "NPK"
    assert canonical_heading("PN (umol m-2 s-1)") == "Pn (umol m-2 s-1)"
    assert canonical_heading("gsw-se (umol.m-2.s-1)") == "Gsw-se (umol.m-2.s-1)"
    assert canonical_heading("纵轴名称待确认(umol.m-2.s-1)") == "纵轴名称待确认(umol.m-2.s-1)"


def test_sub_names_stay_apart_while_case_variants_join(tmp_path):
    _, header, rows = sheet(paper(
        panel("a", "Ahigh", "umol.m-2.s-1", 10), panel("b", "Alow", "umol.m-2.s-1", 5),
        panel("c", "gs", "mol.m-2.s-1", .2), panel("d", "Gs", "mol.m-2.s-1", .3),
        panel("e", "gsw", "mol.m-2.s-1", .4), panel("f", "Stomatal conductance", "mol.m-2.s-1", .5)), tmp_path)
    assert header == ["n(leaves)", "treatment", "横轴名称待确认",
                      "Ahigh(umol.m-2.s-1)", "Ahigh-SE", "Alow(umol.m-2.s-1)", "Alow-SE",
                      "Gs(umol.m-2.s-1)", "Gs-SE", "Gsw(umol.m-2.s-1)", "Gsw-SE"]
    assert column(header, rows, "Ahigh(umol.m-2.s-1)") == [10]
    assert column(header, rows, "Alow(umol.m-2.s-1)") == [5]
    assert column(header, rows, "Gs(umol.m-2.s-1)") == [200000, 300000, 500000]
    assert column(header, rows, "Gsw(umol.m-2.s-1)") == [400000]


def test_spelled_out_name_is_its_symbol_and_pn_stays_apart(tmp_path):
    _, header, rows = sheet(paper(
        panel("a", "PN", "umol.m-2.s-1", 1), panel("b", "A", "umol.m-2.s-1", 2),
        panel("c", "Photosynthesis rate", "umol.m-2.s-1", 3), panel("d", "A sat", "umol.m-2.s-1", 4),
        panel("e", "Asat", "umol.m-2.s-1", 5)), tmp_path)
    assert header == ["n(leaves)", "treatment", "横轴名称待确认", "Pn(umol.m-2.s-1)", "Pn-SE",
                      "A(umol.m-2.s-1)", "A-SE", "Asat(umol.m-2.s-1)", "Asat-SE"]
    assert column(header, rows, "Pn(umol.m-2.s-1)") == [1]
    assert column(header, rows, "A(umol.m-2.s-1)") == [2, 3]
    assert column(header, rows, "Asat(umol.m-2.s-1)") == [4, 5]


def test_subplots_share_a_column_units_convert_but_ci_and_ci_do_not_merge(tmp_path):
    unnamed = lambda label, value: panel(label, "", "", value)  # noqa: E731
    _, header, rows = sheet(paper(
        panel("a", "Ci", "umol mol-1", 280), panel("b", "Ci", "umol mol-1", 281),
        panel("c", "CI", "umol mol-1", 95), panel("d", "Asat", "mmol.m-2.s-1", 10),
        panel("e", "ASAT", "umol.m-2.s-1", 5000), unnamed("f", 1), unnamed("g", 2)), tmp_path)
    assert header == ["n(leaves)", "treatment", "横轴名称待确认",
                      "Asat(umol.m-2.s-1)", "Asat-SE", "Ci(umol mol-1)", "Ci-SE", "CI(umol mol-1)", "CI-SE",
                      "纵轴名称待确认(umol.m-2.s-1)", "纵轴名称待确认-error",
                      "纵轴名称待确认(umol.m-2.s-1)", "纵轴名称待确认-error"]
    assert column(header, rows, "Ci(umol mol-1)") == [280, 281]
    assert column(header, rows, "CI(umol mol-1)") == [95]
    assert column(header, rows, "Asat(umol.m-2.s-1)") == [10000, 5000]
    # 没有名字的纵轴不是参数：两个子图的占位列各自保留。
    assert sum(1 for r in rows if r[9] is not None) + sum(1 for r in rows if r[11] is not None) == 2


def test_point_page_shows_the_agreed_spelling(qapp, monkeypatch):
    from app.gui.pages.points_page import PointsPage
    from app.workbench.engine import WorkbenchEngine

    target = paper(panel("a", "PN", "umol.m-2.s-1", 3), figure="Fig. 2").targets[0]
    page = PointsPage(WorkbenchEngine())
    page._target, page._panel = target, target.panels[0]
    page._reload_table()
    y = page._table_fields.index("y_value")
    assert page.table.horizontalHeaderItem(y).text() == "Pn(umol.m-2.s-1)"
    # 误差列名跟着参数写法走；SE 后缀是取点表原有的规则。
    assert page.table.horizontalHeaderItem(page._table_fields.index("error")).text() == "Pn-SE"
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("gswmol", True))
    page._rename_table_header(y)
    assert page.table.horizontalHeaderItem(y).text() == "Gsw(mol.m-2.s-1)"
    # 人工改过名字的列，误差列名按原有规则是“参数-error”。
    assert page.table.horizontalHeaderItem(page._table_fields.index("error")).text() == "Gsw-error"
    # 工程里保存的仍是输入的名称，统一写法只在显示时套上。
    assert target.panels[0].point_table["headers"]["y_value"] == "Gsw(mol.m-2.s-1)"
    page.close()


def test_condition_text_reaches_excel_verbatim(tmp_path):
    ws, header, rows = sheet(paper(
        panel("a", "A", "umol.m-2.s-1", 1, treatment="air  75"), panel("b", "A", "umol.m-2.s-1", 2, treatment="2-4"),
        panel("c", "A", "umol.m-2.s-1", 3, treatment="=2-4"), panel("d", "A", "umol.m-2.s-1", 4, treatment="05")), tmp_path)
    at = header.index("treatment") + 3
    cells = sorted((r for r in range(5, ws.max_row + 1) if ws.cell(r, at).value is not None), key=lambda r: ws.cell(r, 2).value or r)
    written = [(ws.cell(r, at).value, ws.cell(r, at).data_type) for r in cells]
    assert sorted(written, key=lambda pair: str(pair[0])) == [("05", "s"), ("2-4", "s"), ("=2-4", "s"), ("air  75", "s")]
    assert column(header, rows, "A(umol.m-2.s-1)") == [1, 2, 3, 4]
