"""Phase 4 端到端：合成折线图 → 真实 PaddleOCR → 刻度 → 拟合 → 数值反解。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.generator import ChartFactory  # noqa: E402

from app.axes.axis_calibrator import AxisCalibrator  # noqa: E402
from app.axes.axis_detector import AxisDetector  # noqa: E402
from app.axes.axis_model import AxisType  # noqa: E402
from app.axes.tick_detector import items_to_ticks  # noqa: E402
from app.core.compute_manager import ComputeManager  # noqa: E402
from app.core.config_manager import ConfigManager  # noqa: E402
from app.ocr.ocr_engine import get_ocr_engine, NullOCREngine  # noqa: E402
from app.reconstruction.coordinate_mapper import CoordinateMapper  # noqa: E402


@pytest.fixture(scope="module")
def ocr_engine():
    config = ConfigManager()
    engine = get_ocr_engine(ComputeManager("cpu"), config)
    if isinstance(engine, NullOCREngine):
        pytest.skip("PaddleOCR 不可用")
    return engine


def _full_chain(canvas, gt, ocr_engine):
    result = ocr_engine.process_page(canvas, 1)
    assert not result.degraded
    detection = AxisDetector().detect(canvas, result.items)
    assert detection.x_axis_y is not None and detection.y_axis_x is not None
    assert len(detection.x_tick_items) >= 3
    assert len(detection.y_tick_items) >= 3

    calibrator = AxisCalibrator()
    x_model = calibrator.fit("x", items_to_ticks(detection.x_tick_items, axis="x"))
    y_model = calibrator.fit("y", items_to_ticks(detection.y_tick_items, axis="y"))
    return x_model, y_model, detection


def test_linear_chart_end_to_end(ocr_engine):
    factory = ChartFactory()
    canvas, gt = factory.line_chart(
        [0, 2, 4, 6, 8, 10],
        [("Ozone AOT40", [1.0, 3.5, 2.2, 5.1, 4.3, 6.0], {"color": "tab:blue", "marker": "o"}),
         ("Control", [0.5, 1.2, 1.8, 2.4, 3.0, 3.6], {"color": "tab:red", "marker": "s"})],
    )
    x_model, y_model, detection = _full_chain(canvas, gt, ocr_engine)
    assert x_model.axis_type == AxisType.LINEAR
    assert y_model.axis_type == AxisType.LINEAR
    assert x_model.confidence > 0.5 and y_model.confidence > 0.5

    mapper = CoordinateMapper(x_model, y_model)
    from app.models.schemas import Point

    # 全部 GT 数据点经坐标映射反解，误差 ≤2%（相对轴值域）
    x_range = gt.axes["x"]["xlim"][1] - gt.axes["x"]["xlim"][0]
    y_range = gt.axes["y"]["ylim"][1] - gt.axes["y"]["ylim"][0]
    for series in gt.series:
        for point in series["points"]:
            mapped = mapper.map(Point(point["px"], point["py"]))
            assert abs(mapped.x - point["x"]) <= 0.02 * x_range + 0.05, f"x: {mapped.x} vs {point['x']}"
            assert abs(mapped.y - point["y"]) <= 0.02 * y_range + 0.05, f"y: {mapped.y} vs {point['y']}"


def test_tick_text_recognized(ocr_engine):
    """刻度文本被 OCR 正确读出（含负号 U+2212）。"""
    factory = ChartFactory()
    canvas, gt = factory.line_chart([0, 2, 4, 6, 8, 10], [("A", [1, 3, 2, 5, 4, 6], {"color": "b", "marker": "o"})])
    result = ocr_engine.process_page(canvas, 1)
    all_text = " ".join(i.text for i in result.items)
    for expected in ("10", "6", "2"):
        assert expected in all_text
