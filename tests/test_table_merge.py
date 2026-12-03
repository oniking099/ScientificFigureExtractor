"""【批2·项5 证据】跨页表格对齐合并：列结构对齐/表头可选去重/行续接。"""

from __future__ import annotations

import pytest

from app.tables.table_merge import merge_table_targets


def _cells(rows: list[list[str]], x_base=100.0):
    out = []
    for r, row in enumerate(rows):
        for c, t in enumerate(row):
            out.append({"row": r, "col": c, "text": t,
                        "x": x_base + c * 80, "y": 100 + r * 30})
    return out


MAIN = [["treatment", "A", "A-sd"],
        ["Amb", "12.5", "1.2"],
        ["ECO2", "13.1", "1.4"]]


def test_merge_without_header_repeat():
    """跨页不重复表头（用户钦定场景）：续段全部行按数据续接。"""
    cont = [["EO", "11.9", "1.0"], ["EO+CO2", "12.2", "0.9"]]
    merged, notes = merge_table_targets(_cells(MAIN), 1, _cells(cont), 1)
    rows = max(c["row"] for c in merged) + 1
    assert rows == 5  # 3 主 + 2 续
    assert any("无重复表头" in n for n in notes)
    eo = [c for c in merged if c["text"] == "EO"]
    assert eo and eo[0]["row"] == 3  # 续段行号接在主段后


def test_merge_with_header_repeat_dedup():
    cont = [["treatment", "A", "A-sd"], ["EO", "11.9", "1.0"]]
    merged, notes = merge_table_targets(_cells(MAIN), 1, _cells(cont), 1)
    assert any("重复" in n and "去重" in n for n in notes)
    texts = [(c["row"], c["text"]) for c in merged]
    # 表头只出现一次（row 0），续段数据行接在 row 3
    assert sum(1 for r, t in texts if t == "treatment") == 1
    assert any(r == 3 and t == "EO" for r, t in texts)


def test_column_count_mismatch_keeps_independent_tables():
    cont = [["EO", "11.9"], ["EO+CO2", "12.2"]]
    with pytest.raises(ValueError,match="列数不一致"):
        merge_table_targets(_cells(MAIN), 1, _cells(cont), 1)


def test_column_drift_without_repeated_headers_keeps_independent_tables():
    cont = [["EO", "11.9", "1.0"], ["EO+CO2", "12.2", "0.9"]]
    with pytest.raises(ValueError,match="偏移"):
        merge_table_targets(_cells(MAIN), 1, _cells(cont, x_base=500.0), 1)


def test_empty_segments():
    merged, notes = merge_table_targets([], 1, _cells(MAIN), 1)
    assert merged == _cells(MAIN)
    merged2, notes2 = merge_table_targets(_cells(MAIN), 1, [], 1)
    assert merged2 == _cells(MAIN)
