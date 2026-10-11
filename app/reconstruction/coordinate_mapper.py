"""像素 → 数据值映射（第十六节）：Y 轴方向翻转在 AxisModel 参数中天然处理。

图像坐标 y 向下增长；数据 y 向上增长。AxisModel 由刻度拟合而来，
pixel_to_value 的斜率符号自动携带方向信息，调用方无需手工翻转。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ..axes.axis_model import AxisModel
from ..models.schemas import Point


@dataclass(frozen=True)
class MappedPoint:
    x: float
    y: float
    x_label: Optional[str] = None
    y_label: Optional[str] = None


class CoordinateMapper:
    def __init__(self, x_axis: AxisModel, y_axis: AxisModel) -> None:
        self.x = x_axis
        self.y = y_axis

    def map(self, pixel: Point) -> MappedPoint:
        x_value = self.x.pixel_to_value(pixel.x)
        y_value = self.y.pixel_to_value(pixel.y)
        return MappedPoint(
            x=x_value, y=y_value,
            x_label=self.x.category_label(x_value) if self.x.axis_type == "category" else None,
            y_label=self.y.category_label(y_value) if self.y.axis_type == "category" else None,
        )

    def map_x(self, pixel_x: float) -> float:
        return self.x.pixel_to_value(pixel_x)

    def map_y(self, pixel_y: float) -> float:
        return self.y.pixel_to_value(pixel_y)

    def to_dict(self) -> dict:
        return {"x": self.x.to_dict(), "y": self.y.to_dict()}
