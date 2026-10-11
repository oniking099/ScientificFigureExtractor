"""开发期探索脚本：折线图整链手动验证（不进 CI）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from fixtures.generator import ChartFactory  # noqa: E402

from app.core.compute_manager import ComputeManager  # noqa: E402
from app.core.config_manager import ConfigManager  # noqa: E402
from app.ocr.ocr_engine import get_ocr_engine  # noqa: E402
from app.axes.axis_detector import AxisDetector  # noqa: E402
from app.axes.axis_calibrator import AxisCalibrator  # noqa: E402
from app.axes.tick_detector import items_to_ticks  # noqa: E402
from app.reconstruction.coordinate_mapper import CoordinateMapper  # noqa: E402
from app.charts.line_chart_parser import LineChartParser  # noqa: E402
from app.charts.base_parser import ParseContext  # noqa: E402
from app.models.schemas import BBox  # noqa: E402


def main():
    factory = ChartFactory()
    canvas, gt = factory.line_chart(
        [0, 2, 4, 6, 8, 10],
        [("A", [1.0, 3.5, 2.2, 5.1, 4.3, 6.0], {"color": "tab:blue", "marker": "o", "linestyle": "-"}),
         ("B", [0.5, 1.2, 1.8, 2.4, 3.0, 3.6], {"color": "tab:red", "marker": "s", "linestyle": "--"})],
    )
    engine = get_ocr_engine(ComputeManager("cpu"), ConfigManager())
    ocr = engine.process_page(canvas, 1)
    det = AxisDetector().detect(canvas, ocr.items)
    cal = AxisCalibrator()
    xm = cal.fit("x", items_to_ticks(det.x_tick_items, axis="x"))
    ym = cal.fit("y", items_to_ticks(det.y_tick_items, axis="y"))
    print("axis:", xm.axis_type, round(xm.confidence, 2), "|", ym.axis_type, round(ym.confidence, 2))

    ctx = ParseContext(
        image=canvas, region_bbox=BBox(0, 0, canvas.shape[1], canvas.shape[0]),
        page=1, source_file="t.png", figure_id="fig1",
        items=ocr.items, axis_detection=det, x_model=xm, y_model=ym,
        mapper=CoordinateMapper(xm, ym),
    )
    raw = LineChartParser().parse(ctx)
    print("points:", len(raw.points), "legend:", [(s.name, s.source) for s in raw.series_styles])
    for p in raw.points:
        m = ctx.mapper.map(p.marker.center)
        err = "err" if p.errorbar else "-"
        print("  %-12s px=(%4.0f,%4.0f) -> x=%.2f y=%.2f  %s score=%.2f %s" % (
            p.series, p.marker.center.x, p.marker.center.y, m.x, m.y,
            p.marker.shape, p.marker.score, err))


if __name__ == "__main__":
    main()
