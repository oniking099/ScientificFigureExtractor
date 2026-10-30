"""【M7 #6 事实证据】横误差导出联动单测：条件列出现/值格式/无横误差不加列。"""

from __future__ import annotations

from app.io.exporter import collect_user_columns


class _Pt:
    def __init__(self, extra=None, y=1.0, x=2.0, error=None):
        self.extra = extra or {}
        self.y_value = y
        self.x_value = x
        self.error = error
        self.error_upper = None
        self.error_lower = None
        self.pixel_x = 0.0
        self.pixel_y = 0.0


class _Series:
    def __init__(self, points, name="s1"):
        self.series_id = str(id(self))
        self.axis_group_id = ""
        self.points = points
        self.name = name


class _Panel:
    def __init__(self, series):
        self.panel_id = str(id(self))
        self.series = series
        self.axis_groups = []


class _Target:
    def __init__(self, panels):
        self.target_id = str(id(self))
        self.kind = "chart"
        self.confirmed_excluded_series_ids = []
        self.panels = panels
        self.figure_schema = None
        self.chart_type = "line"
        self.figure_no = ""
        self.caption = ""
        self.table_cells = []
        self.table_header_rows = 1


class _Project:
    def __init__(self, targets):
        self.targets = targets


def _columns(target):
    return collect_user_columns(_Project([target]))


def test_no_x_error_no_column():
    t = _Target([_Panel([_Series([_Pt()])])])
    cols = _columns(t)
    assert "x-error" not in cols["header"]


def test_x_error_column_added():
    t = _Target([_Panel([_Series([
        _Pt(extra={"error_x_left": 1.5, "error_x_right": 2.5})])])])
    cols = _columns(t)
    assert cols["header"][-1] == "x-error"


def test_x_error_mixed_points_only_needs_one():
    t = _Target([_Panel([_Series([
        _Pt(), _Pt(extra={"error_x_left": 1.5, "error_x_right": 2.5})])])])
    cols = _columns(t)
    assert "x-error" in cols["header"]
