"""误差棒数值解析（第二十节）：像素端点经 Y AxisModel 转换。

只采用一个有独立像素依据的端，幅度经 Y 轴公式求出。
误差类型（SD/SEM/CI…）不在此判断——那是语义模块（第二十一节）的职责。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ..axes.axis_model import AxisModel
from ..errorbars.errorbar_detector import ErrorbarPixels


@dataclass(frozen=True)
class ErrorbarValues:
    mean: float
    symmetric: bool
    error: Optional[float] = None
    error_upper: Optional[float] = None
    error_lower: Optional[float] = None
    confidence: float = 0.0


class ErrorbarParser:
    def parse(self, pixels: ErrorbarPixels, y_axis: AxisModel) -> ErrorbarValues:
        from ..workbench.vertical_error import choose_endpoint
        mean = y_axis.pixel_to_value(pixels.center.y)
        endpoint = choose_endpoint(c for c in pixels.endpoint_candidates() if c.y != pixels.center.y)
        if endpoint is None:
            return ErrorbarValues(mean=float(mean), symmetric=False)
        amplitude = abs(float(y_axis.pixel_to_value(endpoint.y)) - mean)
        return ErrorbarValues(mean=float(mean), symmetric=False, error=amplitude,
                              confidence=endpoint.confidence)
