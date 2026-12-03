import cv2
import numpy as np
import pytest

from app.axes.axis_detector import AxisDetectionResult
from app.axes.axis_model import AxisModel, Tick
from app.charts.base_parser import ParseContext
from app.charts.line_chart_parser import LineChartParser
from app.models.schemas import BBox


def printed_plot():
    image = np.full((190, 285, 3), 255, np.uint8)
    ink = (20, 20, 20)
    xs = (45, 135, 225)
    filled_y, open_y = (61, 78, 49), (130, 119, 137)
    for ys, filled in ((filled_y, True), (open_y, False)):
        for x1, x2, y1, y2 in zip(xs, xs[1:], ys, ys[1:]):
            for start in range(x1, x2, 8):
                stop = min(start + (8 if filled else 3), x2)
                at = lambda x: round(y1 + (y2 - y1) * (x - x1) / (x2 - x1))
                cv2.line(image, (start, at(start)), (stop, at(stop)), ink, 1, cv2.LINE_AA)
        for x, y in zip(xs, ys):
            if x != xs[-1]:
                cv2.line(image, (x, y - 21), (x, y + 21), ink, 1, cv2.LINE_AA)
                for cap in (y - 21, y + 21):
                    cv2.line(image, (x - 6, cap), (x + 6, cap), ink, 1, cv2.LINE_AA)
            cv2.circle(image, (x, y), 9, ink if filled else (255, 255, 255), -1, cv2.LINE_AA)
            cv2.circle(image, (x, y), 9, ink, 1, cv2.LINE_AA)
    plot = BBox(10, 15, 265, 176)
    model = AxisModel('x', ticks=[Tick(str(i), str(i), x + 2, i, 'numeric')
                                  for i, x in enumerate(xs)])
    ctx = ParseContext(image, plot, 1, 'printed', [], AxisDetectionResult(plot_bbox=plot), model)
    return ctx, [(x, y, fill) for ys, fill in ((filled_y, True), (open_y, False))
                 for x, y in zip(xs, ys)]


def test_dark_connected_line_symbols_use_one_center_per_printed_disk_or_ring():
    ctx, truth = printed_plot()
    detected = LineChartParser().parse(ctx).points
    assert len(detected) == len(truth)
    groups = {}
    for x, y, filled in truth:
        hit = [p for p in detected if (p.marker.center.x-x)**2 + (p.marker.center.y-y)**2 <= 2**2]
        assert len(hit) == 1, (x, y)
        assert (hit[0].marker.shape, hit[0].marker.filled) == ('circle', filled)
        groups.setdefault(filled, set()).add(hit[0].series)
    assert len(groups[True]) == len(groups[False]) == 1
    assert groups[True].isdisjoint(groups[False])


def test_ring_edges_and_connecting_lines_are_distinct_from_printed_error_caps():
    ctx, truth = printed_plot()
    detected = LineChartParser().parse(ctx).points
    for x, y, filled in truth:
        hit = [p for p in detected if (p.marker.center.x-x)**2 + (p.marker.center.y-y)**2 <= 2**2]
        assert len(hit) == 1
        bar = hit[0].errorbar
        if x == 225:
            assert bar is None
        else:
            assert bar is not None
            # At the middle X, the lower cap of the disk (99) and upper cap
            # of the ring (98) print as one horizontal stroke.
            if x == 135 and not filled:
                assert bar.upper_y is None
            else:
                assert bar.upper_y == pytest.approx(y-21, abs=1)
            if x == 135 and filled:
                assert bar.lower_y is None
            else:
                assert bar.lower_y == pytest.approx(y+21, abs=1)
