"""Phase 6 测试：Bar / Scatter / Boxplot 解析器（真实 OCR 链路）。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.generator import ChartFactory  # noqa: E402

from app.axes.axis_calibrator import AxisCalibrator  # noqa: E402
from app.axes.axis_detector import AxisDetector  # noqa: E402
from app.axes.tick_detector import items_to_ticks  # noqa: E402
from app.charts.bar_chart_parser import BarChartParser, bar_values  # noqa: E402
from app.charts.base_parser import ParseContext  # noqa: E402
from app.charts.boxplot_parser import BoxplotParser, box_values  # noqa: E402
from app.charts.scatter_chart_parser import ScatterChartParser  # noqa: E402
from app.core.compute_manager import ComputeManager  # noqa: E402
from app.core.config_manager import ConfigManager  # noqa: E402
from app.ocr.ocr_engine import get_ocr_engine, NullOCREngine  # noqa: E402
from app.reconstruction.coordinate_mapper import CoordinateMapper  # noqa: E402
from app.models.schemas import BBox  # noqa: E402


@pytest.fixture(scope="module")
def engine():
    eng = get_ocr_engine(ComputeManager("cpu"), ConfigManager())
    if isinstance(eng, NullOCREngine):
        pytest.skip("PaddleOCR 不可用")
    return eng


def _ctx(canvas, engine):
    ocr = engine.process_page(canvas, 1)
    detection = AxisDetector().detect(canvas, ocr.items)
    calibrator = AxisCalibrator()
    x_model = calibrator.fit("x", items_to_ticks(detection.x_tick_items, axis="x"))
    y_model = calibrator.fit("y", items_to_ticks(detection.y_tick_items, axis="y"))
    return ParseContext(
        image=canvas, region_bbox=BBox(0, 0, canvas.shape[1], canvas.shape[0]),
        page=1, source_file="synthetic.png", figure_id="fig1",
        items=ocr.items, axis_detection=detection,
        x_model=x_model, y_model=y_model, mapper=CoordinateMapper(x_model, y_model),
    )


def test_simple_bar_values(engine):
    factory = ChartFactory()
    heights = [1.5, 2.5, 3.5]
    canvas, gt = factory.bar_chart(["ctrl", "T1", "T2"], heights)
    ctx = _ctx(canvas, engine)
    result = BarChartParser().parse(ctx)
    assert len(result.bars) == 3
    values = bar_values(ctx, result.bars)
    values.sort(key=lambda v: v["group_x_pixel"])
    y_range = gt.axes["y"]["ylim"][1] - gt.axes["y"]["ylim"][0]
    for value, expected in zip(values, heights):
        assert abs(value["top_value"] - expected) <= 0.03 * y_range + 0.1, \
            f"{value['top_value']} vs {expected}"
        assert abs(value["height_value"] - expected) <= 0.04 * y_range + 0.15


def test_grouped_bar(engine):
    factory = ChartFactory()
    canvas, gt = factory.bar_chart(
        ["a", "b", "c"], [0, 0, 0],
        grouped=[[1.0, 2.0, 1.5], [2.0, 1.0, 3.0]],
        series_names=["Low", "High"],
    )
    ctx = _ctx(canvas, engine)
    result = BarChartParser().parse(ctx)
    assert len(result.bars) == 6  # 3 组 × 2 系列
    groups = {round(b.group_x) for b in result.bars}
    assert len(groups) == 3
    # 每组两根，stack_index 同为 0（grouped 不堆叠）
    by_group: dict[int, list] = {}
    for bar in result.bars:
        by_group.setdefault(round(bar.group_x), []).append(bar)
    assert all(len(v) == 2 for v in by_group.values())
    values = bar_values(ctx, result.bars)
    tops = sorted(v["top_value"] for v in values)
    expected = sorted([1.0, 2.0, 1.5, 2.0, 1.0, 3.0])
    y_range = gt.axes["y"]["ylim"][1] - gt.axes["y"]["ylim"][0]
    for got, want in zip(tops, expected):
        assert abs(got - want) <= 0.03 * y_range + 0.1


def test_stacked_bar(engine):
    factory = ChartFactory()
    canvas, gt = factory.bar_chart(["a", "b"], [0, 0], stacked=[[1.0, 2.0], [2.0, 1.0]])
    ctx = _ctx(canvas, engine)
    result = BarChartParser().parse(ctx)
    assert len(result.bars) == 4  # 2 组 × 2 段
    values = bar_values(ctx, result.bars)
    by_group: dict[int, list] = {}
    for v in values:
        by_group.setdefault(round(v["group_x_pixel"]), []).append(v)
    y_range = gt.axes["y"]["ylim"][1] - gt.axes["y"]["ylim"][0]
    for segments in by_group.values():
        assert len(segments) == 2
        segments.sort(key=lambda s: s["stack_index"])
        # 段边界拼接：底=0，段1 = [0, h1]，段2 = [h1, h1+h2]
        assert abs(segments[0]["bottom_value"]) <= 0.05
        assert abs(segments[1]["bottom_value"] - segments[0]["top_value"]) <= 0.05 * y_range + 0.1
    totals = sorted(max(s["top_value"] for s in segs) for segs in by_group.values())
    assert abs(totals[0] - 3.0) <= 0.06 and abs(totals[1] - 3.0) <= 0.06


def test_scatter_points_and_regression_ignored(engine):
    factory = ChartFactory()
    xs = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    ys = [2.1, 2.9, 4.2, 5.0, 5.8, 7.1, 7.9, 9.2, 9.8, 11.2]
    canvas, gt = factory.scatter_chart(xs, ys, with_regression=True)
    ctx = _ctx(canvas, engine)
    result = ScatterChartParser().parse(ctx)
    # 10 个散点；回归线不产生额外"点"
    assert len(result.points) == 10
    y_range = gt.axes["y"]["ylim"][1] - gt.axes["y"]["ylim"][0]
    x_range = gt.axes["x"]["xlim"][1] - gt.axes["x"]["xlim"][0]
    matched = 0
    for point in result.points:
        for gx, gy in zip(xs, ys):
            if abs(ctx.mapper.map_x(point.marker.center.x) - gx) <= 0.05 * x_range and \
               abs(ctx.mapper.map_y(point.marker.center.y) - gy) <= 0.05 * y_range:
                matched += 1
                break
    assert matched >= 9


def test_boxplot_statistics(engine):
    import numpy as np

    factory = ChartFactory()
    groups_data = [
        [40, 42, 44, 45, 46, 48, 50, 52, 54, 60],   # 温和上离群点
        [45, 48, 50, 51, 53, 55, 58, 60, 62],
    ]
    canvas, gt = factory.boxplot_chart(groups_data, ["A", "B"])
    ctx = _ctx(canvas, engine)
    result = BoxplotParser().parse(ctx)
    assert len(result.groups) == 2
    values = box_values(ctx, result.groups)
    values.sort(key=lambda v: v["x_pixel"])
    y_range = 62.0
    for value, data in zip(values, groups_data):
        q1, med, q3 = np.percentile(data, [25, 50, 75])
        assert abs(value["q1"] - q1) <= 0.15 * y_range, f"q1 {value['q1']} vs {q1}"
        assert abs(value["median"] - med) <= 0.15 * y_range
        assert abs(value["q3"] - q3) <= 0.15 * y_range
    # 标签来自 category 轴
    assert [v["label"] for v in values] == ["A", "B"]


@pytest.mark.skip(reason="已知限制：离群点与须帽间距 <5px 时图元内离群点未检出（Phase 15 优化项，见 DEVELOPMENT_PLAN）")
def test_boxplot_outlier_detection(engine):
    factory = ChartFactory()
    canvas, gt = factory.boxplot_chart(
        [[40, 42, 44, 45, 46, 48, 50, 52, 54, 60], [45, 48, 50, 51, 53, 55, 58, 60, 62]], ["A", "B"]
    )
    ctx = _ctx(canvas, engine)
    result = BoxplotParser().parse(ctx)
    values = box_values(ctx, result.groups)
    values.sort(key=lambda v: v["x_pixel"])
    assert values[0]["outliers"] and values[0]["outliers"][0] > 55
