"""误差棒数值解析（第二十节）：像素端点经 Y AxisModel 转换。

对称 → mean/error；非对称 → error_upper/error_lower。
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
        mean = y_axis.pixel_to_value(pixels.center.y)
        upper_value = y_axis.pixel_to_value(pixels.upper_y)   # 上端 → 数值大
        lower_value = y_axis.pixel_to_value(pixels.lower_y)   # 下端 → 数值小
        # 像素 y 向下增长：上端像素小 → 数值大（Y 轴 a<0）
        if upper_value < lower_value:
            upper_value, lower_value = lower_value, upper_value

        if pixels.symmetric:
            upper_err = upper_value - mean
            lower_err = mean - lower_value
            return ErrorbarValues(
                mean=float(mean), error=float((upper_err + lower_err) / 2),
                symmetric=True, confidence=pixels.confidence,
            )
        return ErrorbarValues(
            mean=float(mean),
            error_upper=float(upper_value - mean),
            error_lower=float(mean - lower_value),
            symmetric=False, confidence=pixels.confidence,
        )
