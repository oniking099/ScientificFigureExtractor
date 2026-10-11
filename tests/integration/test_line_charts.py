"""Phase 5 折线图全链路测试（真实 PaddleOCR → 解析 → 重建）。"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.generator import ChartFactory  # noqa: E402

from app.axes.axis_calibrator import AxisCalibrator  # noqa: E402
from app.axes.axis_detector import AxisDetector  # noqa: E402
from app.axes.tick_detector import items_to_ticks  # noqa: E402
from app.charts.base_parser import ParseContext  # noqa: E402
from app.charts.line_chart_parser import LineChartParser  # noqa: E402
from app.core.compute_manager import ComputeManager  # noqa: E402
from app.core.config_manager import ConfigManager  # noqa: E402
from app.ocr.ocr_engine import get_ocr_engine, NullOCREngine  # noqa: E402
from app.reconstruction.coordinate_mapper import CoordinateMapper  # noqa: E402
from app.reconstruction.value_reconstructor import ValueReconstructor  # noqa: E402
from app.models.schemas import BBox  # noqa: E402


@pytest.fixture(scope="module")
def engine():
    eng = get_ocr_engine(ComputeManager("cpu"), ConfigManager())
    if isinstance(eng, NullOCREngine):
        pytest.skip("PaddleOCR 不可用")
    return eng


def _parse(canvas, engine, figure_id="fig1"):
    ocr = engine.process_page(canvas, 1)
    detection = AxisDetector().detect(canvas, ocr.items)
    calibrator = AxisCalibrator()
    x_model = calibrator.fit("x", items_to_ticks(detection.x_tick_items, axis="x"))
    y_model = calibrator.fit("y", items_to_ticks(detection.y_tick_items, axis="y"))
    ctx = ParseContext(
        image=canvas, region_bbox=BBox(0, 0, canvas.shape[1], canvas.shape[0]),
        page=1, source_file="synthetic.png", figure_id=figure_id,
        items=ocr.items, axis_detection=detection,
        x_model=x_model, y_model=y_model, mapper=CoordinateMapper(x_model, y_model),
    )
    raw = LineChartParser().parse(ctx)
    records = ValueReconstructor().reconstruct(ctx, raw)
    return ctx, raw, records


def test_simple_line_values(engine):
    factory = ChartFactory()
    ys = [1.0, 3.5, 2.2, 5.1, 4.3, 6.0]
    canvas, gt = factory.line_chart([0, 2, 4, 6, 8, 10], [("Solo", ys, {"color": "tab:blue", "marker": "o"})])
    ctx, raw, records = _parse(canvas, engine)

    assert len(records) == 6  # marker 检测 100%
    y_range = gt.axes["y"]["ylim"][1] - gt.axes["y"]["ylim"][0]
    by_x = {round(r.x_value): r for r in records}
    for point in gt.series[0]["points"]:
        record = by_x[round(point["x"])]
        assert abs(record.y_value - point["y"]) <= 0.02 * y_range + 0.06
    assert all(r.confidence > 0.4 for r in records)


def test_multi_series_with_legend(engine):
    factory = ChartFactory()
    canvas, gt = factory.line_chart(
        [0, 2, 4, 6, 8, 10],
        [("A", [1.0, 3.5, 2.2, 5.1, 4.3, 6.0], {"color": "tab:blue", "marker": "o"}),
         ("B", [0.5, 1.2, 1.8, 2.4, 3.0, 3.6], {"color": "tab:red", "marker": "s", "linestyle": "--"})],
    )
    ctx, raw, records = _parse(canvas, engine)
    assert len(records) == 12
    names = {r.series for r in records}
    assert names == {"A", "B"}  # 图例建立的系列名（第十九节）
    y_range = gt.axes["y"]["ylim"][1] - gt.axes["y"]["ylim"][0]
    for series in gt.series:
        points = {(round(p["x"]), p["y"]) for p in series["points"]}
        got = [r for r in records if r.series == series["name"]]
        assert len(got) == 6
        for record in got:
            matched = [y for x, y in points if abs(x - record.x_value) < 0.2]
            assert matched and abs(record.y_value - matched[0]) <= 0.02 * y_range + 0.06


def test_errorbar_line_chart(engine):
    factory = ChartFactory()
    ys = [3.0, 4.2, 3.8, 5.0]
    errors = [0.4, 0.3, 0.5, 0.35]
    canvas, gt = factory.line_chart(
        [0, 2, 4, 6],
        [("Mean", ys, {"color": "tab:green", "marker": "o"})],
        errorbars=[errors],
    )
    ctx, raw, records = _parse(canvas, engine)
    assert len(records) == 4
    y_range = gt.axes["y"]["ylim"][1] - gt.axes["y"]["ylim"][0]
    n_error = 0
    for record, gt_err, gt_y in zip(records, errors, ys):
        assert abs(record.y_value - gt_y) <= 0.02 * y_range + 0.06
        if record.error is not None:
            n_error += 1
            assert abs(record.error - gt_err) <= 0.05 * gt_err + 0.08, \
                f"error {record.error} vs {gt_err}"
    assert n_error >= 3  # 至少 3/4 检出误差棒


def test_marker_variety(engine):
    factory = ChartFactory()
    canvas, gt = factory.line_chart(
        [0, 2, 4, 6],
        [("T", [1.0, 2.5, 2.0, 3.5], {"color": "tab:orange", "marker": "^"}),
         ("S", [2.0, 1.5, 3.0, 2.5], {"color": "tab:purple", "marker": "D"})],
    )
    ctx, raw, records = _parse(canvas, engine)
    assert len(records) == 8  # 三角 + 菱形也能检出
    shapes = {p.marker.shape for p in raw.points}
    assert shapes  # 形状标签存在（具体类名允许三角形/菱形差异）


def test_records_traceable(engine):
    """可追溯性（第八节）：每个值能回到 bbox / 系列得分 / 理论像素。"""
    factory = ChartFactory()
    canvas, gt = factory.line_chart([0, 2, 4, 6], [("X", [1, 2, 3, 4], {"color": "tab:blue", "marker": "o"})])
    ctx, raw, records = _parse(canvas, engine)
    for record in records:
        assert record.source_file == "synthetic.png"
        assert record.page == 1 and record.figure_id == "fig1"
        assert record.source_bbox is not None
        assert len(record.source_bbox) == 4
        assert record.raw_value and "px" in record.raw_value and "py" in record.raw_value
        assert record.extra["x_theoretical_pixel"] > 0
        assert 0.0 <= record.confidence <= 1.0
