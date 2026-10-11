"""Phase 7 测试：Composite（bar+line）与 Multipanel。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.generator import ChartFactory  # noqa: E402

from app.axes.axis_calibrator import AxisCalibrator  # noqa: E402
from app.axes.axis_detector import AxisDetector  # noqa: E402
from app.axes.tick_detector import items_to_ticks  # noqa: E402
from app.charts.base_parser import ParseContext  # noqa: E402
from app.charts.composite_chart_parser import CompositeChartParser  # noqa: E402
from app.charts.multipanel_parser import MultipanelParser, detect_panel_labels, split_panels_by_whitespace  # noqa: E402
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


def test_composite_bar_plus_line(engine):
    factory = ChartFactory()
    bars = [1.2, 2.4, 3.1]
    line = [2.5, 2.0, 3.5]
    canvas, gt = factory.composite_chart(["Jan", "Feb", "Mar"], bars, line)
    ocr = engine.process_page(canvas, 1)
    det = AxisDetector().detect(canvas, ocr.items)
    cal = AxisCalibrator()
    xm = cal.fit("x", items_to_ticks(det.x_tick_items, axis="x"))
    ym = cal.fit("y", items_to_ticks(det.y_tick_items, axis="y"))
    ctx = ParseContext(
        image=canvas, region_bbox=BBox(0, 0, canvas.shape[1], canvas.shape[0]),
        page=1, source_file="s.png", figure_id="fig1", items=ocr.items,
        axis_detection=det, x_model=xm, y_model=ym, mapper=CoordinateMapper(xm, ym),
    )
    result = CompositeChartParser().parse(ctx)
    assert result.chart_type == "composite"
    assert len(result.layers["bar"]) == 3
    y_range = gt.axes["y"]["ylim"][1] - gt.axes["y"]["ylim"][0]
    for got, want in zip(sorted(result.layers["bar"], key=lambda v: v["group_x_pixel"]), bars):
        assert abs(got["top_value"] - want) <= 0.04 * y_range + 0.1
    line_points = result.layers["line"]["points"]
    assert len(line_points) >= 3  # 折线层点也检出
    # 折线点数值验证
    for point, want in zip(sorted(line_points, key=lambda p: p["marker"]["center"][0]), line):
        mapped_y = ym.pixel_to_value(point["marker"]["center"][1])
        assert abs(mapped_y - want) <= 0.04 * y_range + 0.1


def test_multipanel_split_and_labels(engine):
    factory = ChartFactory()
    panels = [
        ("a", [0, 1, 2, 3], [1, 3, 2, 4]),
        ("b", [0, 1, 2, 3], [4, 2, 3, 1]),
        ("c", [0, 1, 2, 3], [2, 2, 3, 3]),
        ("d", [0, 1, 2, 3], [1, 2, 1, 2]),
    ]
    canvas, gt = factory.multipanel_chart(panels)
    ocr = engine.process_page(canvas, 1)

    region = BBox(0, 0, canvas.shape[1], canvas.shape[0])
    sub_regions = split_panels_by_whitespace(canvas, region)
    assert len(sub_regions) == 4  # 2×2

    labels = detect_panel_labels(ocr.items)
    label_ids = sorted(p.panel_id for p in labels)
    assert label_ids == ["a", "b", "c", "d"]

    # 每个 panel 独立坐标轴（第二十五节）：各 panel 的 y 轴拟合独立
    cal = AxisCalibrator()
    parsed_panels = []
    for index, sub in enumerate(sub_regions):
        panel_items = [i for i in ocr.items if sub.contains(i.bbox.center)]
        sub_det = AxisDetector().detect(canvas, panel_items)
        if sub_det.x_axis_y is None:
            continue
        ym = cal.fit("y", items_to_ticks(sub_det.y_tick_items, axis="y"))
        parsed_panels.append((sub, ym))
    assert len(parsed_panels) == 4

    # 每 panel 各自取一个 GT 点验证数值（映射用本 panel 轴）
    matched = 0
    for index, (sub, ym) in enumerate(parsed_panels):
        panel_gt = gt.extras["panels"][index]
        if ym.axis_type != "linear" or ym.confidence <= 0:
            continue
        sample = panel_gt["points"][1]
        value = ym.pixel_to_value(sample["py"])
        if abs(value - sample["y"]) <= 0.6:
            matched += 1
    assert matched >= 2  # 至少两个 panel 独立映射正确
