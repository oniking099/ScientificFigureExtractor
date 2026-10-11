"""Phase 4 坐标轴体系测试：用合成图 GT 驱动（精确像素/数值对）。"""

from __future__ import annotations

import numpy as np
import pytest

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.generator import ChartFactory  # noqa: E402

from app.axes.axis_calibrator import AxisCalibrator  # noqa: E402
from app.axes.axis_model import AxisType, Tick  # noqa: E402
from app.axes.tick_ocr import parse_tick  # noqa: E402
from app.ocr.ocr_result import OCRItem  # noqa: E402
from app.models.schemas import BBox  # noqa: E402
from app.reconstruction.coordinate_mapper import CoordinateMapper  # noqa: E402
from app.utils.dates import parse_time  # noqa: E402


def _tick_from_gt(gt_tick: dict, axis: str, kind="numeric") -> Tick:
    return Tick(
        raw_text=gt_tick["text"], text=gt_tick["text"].replace("−", "-"),
        pixel=gt_tick["pixel"], value=gt_tick["value"], kind=kind,
        bbox=BBox(0, 0, 1, 1),
    )


def _gt_ticks(gt, axis: str, kind="numeric", value_override=None) -> list[Tick]:
    ticks = []
    for t in gt.axes[axis]["ticks"]:
        tick = _tick_from_gt(t, axis, kind)
        if value_override is not None:
            tick = Tick(tick.raw_text, tick.text, tick.pixel, value_override(t), kind, 1.0, tick.bbox)
        ticks.append(tick)
    return ticks


# ---------------------------------------------------------------- 语义解析

def test_parse_tick_variants():
    assert parse_tick("12.5") == ("numeric", 12.5, "12.5")
    assert parse_tick("−2")[0] == "numeric" and parse_tick("−2")[1] == -2
    assert parse_tick("-1,234")[1] == -1234
    assert parse_tick("1e-3")[1] == 0.001
    assert parse_tick("1999-03")[0] == "full-date"
    assert parse_tick("Mar 1999")[0] == "full-date"
    assert parse_tick("1999")[0] == "year"
    assert parse_tick("Jan")[0] == "month"
    assert parse_tick("Q2") == ("quarter", 2.0, "Q2")
    assert parse_tick("Day 3") == ("ordinal", 3.0, "Day 3")
    assert parse_tick("Control") is None       # 分类文本
    assert parse_tick("O3-40") is None         # 含字母分类


def test_parse_time_rejects_fake_years():
    assert parse_time("1999").kind == "year"
    assert parse_time("250") is None    # 非年份区间
    assert parse_time("202") is None    # 3 位数字不是年份


# ---------------------------------------------------------------- 线性拟合

def test_linear_axes_from_gt():
    factory = ChartFactory()
    _, gt = factory.line_chart([0, 2, 4, 6, 8, 10], [("A", [1, 3, 2, 5, 4, 6], {"color": "b", "marker": "o"})])
    calibrator = AxisCalibrator()
    x_model = calibrator.fit("x", _gt_ticks(gt, "x"))
    y_model = calibrator.fit("y", _gt_ticks(gt, "y"))

    assert x_model.axis_type == AxisType.LINEAR
    assert x_model.fit_error.normalized_rmse < 1e-6
    assert x_model.confidence >= 0.9
    assert y_model.axis_type == AxisType.LINEAR

    # Y 方向翻转：数据值越大 → 像素 y 越小（第十六节）
    assert y_model.a < 0
    point = gt.series[0]["points"][0]
    mapper = CoordinateMapper(x_model, y_model)
    mapped = mapper.map(__import__("app.models.schemas", fromlist=["Point"]).Point(point["px"], point["py"]))
    assert mapped.x == pytest.approx(point["x"], abs=0.15)
    assert mapped.y == pytest.approx(point["y"], abs=0.15)


def test_log10_axis_selected():
    factory = ChartFactory()
    _, gt = factory.line_chart([1, 10, 100, 1000], [("L", [1, 10, 100, 1000], {"color": "r", "marker": "^"})],
                               y_type="log10", x_type="linear")
    calibrator = AxisCalibrator()
    y_model = calibrator.fit("y", _gt_ticks(gt, "y"))
    assert y_model.axis_type == AxisType.LOG10
    # GT 值本身是原值；验证像素反解：log10 tick 像素反推应得原值
    for tick in gt.axes["y"]["ticks"]:
        assert y_model.pixel_to_value(tick["pixel"]) == pytest.approx(tick["value"], rel=1e-6)


def test_two_ticks_low_confidence():
    calibrator = AxisCalibrator()
    ticks = [
        Tick("0", "0", 100.0, 0.0, "numeric"), Tick("5", "5", 200.0, 5.0, "numeric"),
    ]
    model = calibrator.fit("y", ticks)
    assert model.axis_type == AxisType.LINEAR
    assert model.confidence <= 0.7  # 第十五节：两点模型降置信
    assert model.pixel_to_value(150.0) == pytest.approx(2.5)


def test_category_axis():
    factory = ChartFactory()
    _, gt = factory.category_line_chart(["Control", "O3-40", "O3-80", "O3-120"], [1, 2, 3, 4])
    calibrator = AxisCalibrator()
    ticks = [_tick_from_gt(t, "x", kind="category") for t in gt.axes["x"]["ticks"]]
    ticks = [Tick(t.raw_text, t.raw_text, t.pixel, float("nan"), "category", 1.0, None) for t in ticks]
    model = calibrator.fit("x", ticks)
    assert model.axis_type == AxisType.CATEGORY
    assert model.category_label(model.pixel_to_value(gt.axes["x"]["ticks"][2]["pixel"])) == "O3-80"


def test_datetime_axis():
    from datetime import datetime

    factory = ChartFactory()
    _, gt = factory.date_line_chart(
        [datetime(1999, m, 1) for m in (3, 4, 5, 6)], [3.2, 4.1, 3.8, 4.4]
    )
    calibrator = AxisCalibrator()
    x_ticks = []
    for t in gt.axes["x"]["ticks"]:
        parsed = parse_time(t["text"])
        if parsed:
            x_ticks.append(Tick(t["text"], parsed.normalized, t["pixel"], parsed.sortable, parsed.kind))
    model = calibrator.fit("x", x_ticks)
    assert model.axis_type == AxisType.DATETIME
    # 反解某刻度像素 → timestamp → 日期吻合
    from datetime import datetime as dt

    value = model.pixel_to_value(x_ticks[1].pixel)
    assert dt.fromtimestamp(value).strftime("%Y-%m") == x_ticks[1].text


def test_broken_axis_detection():
    """像素-值关系在中间断开（双段线性）→ 识别 broken，不分段则残差大。"""
    calibrator = AxisCalibrator()
    pixels = [100, 150, 200, 250, 400, 450, 500, 550]
    values = [0.0, 1.0, 2.0, 3.0, 70.0, 80.0, 90.0, 100.0]  # 断点在 250→400
    ticks = [Tick(str(v), str(v), p, v, "numeric") for p, v in zip(pixels, values)]
    model = calibrator.fit("x", ticks)
    assert model.broken and len(model.segments) == 2
    assert model.pixel_to_value(200.0) == pytest.approx(2.0, abs=0.01)
    assert model.pixel_to_value(500.0) == pytest.approx(90.0, abs=0.01)


def test_non_monotonic_rejected():
    calibrator = AxisCalibrator()
    ticks = [
        Tick("1", "1", 100.0, 1.0, "numeric"), Tick("5", "5", 150.0, 5.0, "numeric"),
        Tick("2", "2", 200.0, 2.0, "numeric"), Tick("9", "9", 250.0, 9.0, "numeric"),
        Tick("3", "3", 300.0, 3.0, "numeric"),
    ]
    model = calibrator.fit("x", ticks)
    assert model.confidence < 0.5  # 单调性破坏 → 低置信（进入人工审核）


def test_axis_model_json_roundtrip():
    calibrator = AxisCalibrator()
    model = calibrator.fit("y", [
        Tick("0", "0", 100.0, 0.0, "numeric"), Tick("5", "5", 200.0, 5.0, "numeric"),
        Tick("10", "10", 300.0, 10.0, "numeric"),
    ])
    data = model.to_dict()
    from app.axes.axis_model import AxisModel

    loaded = AxisModel.from_dict(data)
    assert loaded.pixel_to_value(250.0) == pytest.approx(model.pixel_to_value(250.0))
    assert [t.text for t in loaded.ticks] == ["0", "5", "10"]
