"""AxisModel：坐标轴数学模型（第十五节）。

value = f(pixel) 由 transform + 参数 (a, b) 定义：
- linear      value = a·pixel + b
- log10       log10(value) = a·pixel + b
- ln          ln(value) = a·pixel + b
- exponential ln(value) = a·pixel + b（a>0 且与 log10 语义二选一，按拟合择优）
- datetime    timestamp = a·pixel + b（timestamp 秒）
- category    类别索引 = a·pixel + b（索引可为小数，round 后查表）

broken axis：segments = [(pixel_start, pixel_end, a, b)]，按像素分段使用。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

from ..models.schemas import BBox
from ..utils.dates import SemanticTime


class AxisType:
    LINEAR = "linear"
    LOG10 = "log10"
    LN = "ln"
    EXPONENTIAL = "exponential"
    DATETIME = "datetime"
    CATEGORY = "category"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Tick:
    raw_text: str
    text: str             # 标准化文本
    pixel: float          # 刻度中心像素（x 轴取中心 x，y 轴取中心 y）
    value: float          # 语义数值（log 轴存原值；datetime 存 timestamp；category 存索引）
    kind: str             # numeric | full-date | year | month | quarter | ordinal | category
    confidence: float = 1.0
    bbox: Optional[BBox] = None

    def to_dict(self) -> dict:
        return {
            "raw_text": self.raw_text, "text": self.text, "pixel": round(self.pixel, 2),
            "value": self.value, "kind": self.kind, "confidence": round(self.confidence, 3),
            "bbox": None if self.bbox is None else [self.bbox.x1, self.bbox.y1, self.bbox.x2, self.bbox.y2],
        }


@dataclass(frozen=True)
class FitError:
    r2: float = 1.0
    rmse: float = 0.0
    normalized_rmse: float = 0.0
    monotonic: bool = True

    def to_dict(self) -> dict:
        return {"r2": round(self.r2, 5), "rmse": round(self.rmse, 5),
                "normalized_rmse": round(self.normalized_rmse, 5), "monotonic": self.monotonic}


@dataclass
class AxisModel:
    axis: str                       # "x" | "y"
    axis_type: str = AxisType.UNKNOWN
    transform: str = "linear"       # 值变换：linear | log10 | ln | timestamp | index
    a: float = 0.0
    b: float = 0.0
    ticks: list[Tick] = field(default_factory=list)
    fit_error: FitError = field(default_factory=FitError)
    confidence: float = 0.0
    unit: str = ""
    label: str = ""
    broken: bool = False
    segments: list[tuple[float, float, float, float]] = field(default_factory=list)

    # ------------------------------------------------------------------ 转换

    def pixel_to_value(self, pixel: float) -> float:
        if self.broken and self.segments:
            for start, end, a, b in self.segments:
                if start <= pixel <= end:
                    return self._apply(a, b, pixel)
            start, end, a, b = self.segments[-1]
            return self._apply(a, b, min(max(pixel, start), end))
        return self._apply(self.a, self.b, pixel)

    def value_to_pixel(self, value: float) -> float:
        if self.broken and self.segments:
            for start, end, a, b in self.segments:
                lo, hi = self._apply(a, b, start), self._apply(a, b, end)
                if min(lo, hi) - 1e-9 <= value <= max(lo, hi) + 1e-9:
                    return self._invert(a, b, value)
            return self._invert(*self.segments[-1][2:], value)
        return self._invert(self.a, self.b, value)

    def _apply(self, a: float, b: float, pixel: float) -> float:
        if self.transform == "log10":
            return 10 ** (a * pixel + b)
        if self.transform == "ln" or self.transform == "exponential":
            return math.e ** (a * pixel + b)
        return a * pixel + b  # linear / timestamp / index

    def _invert(self, a: float, b: float, value: float) -> float:
        if self.transform == "log10":
            return (math.log10(value) - b) / a if value > 0 else float("nan")
        if self.transform in ("ln", "exponential"):
            return (math.log(value) - b) / a if value > 0 else float("nan")
        return (value - b) / a

    # ------------------------------------------------------------------ 类别支持

    def category_label(self, index: float) -> Optional[str]:
        rounded = int(round(index))
        if 0 <= rounded < len(self.ticks):
            return self.ticks[rounded].text
        return None

    # ------------------------------------------------------------------ 序列化

    def to_dict(self) -> dict:
        return {
            "axis": self.axis, "axis_type": self.axis_type, "transform": self.transform,
            "a": round(self.a, 8), "b": round(self.b, 8),
            "ticks": [t.to_dict() for t in self.ticks],
            "fit_error": self.fit_error.to_dict(),
            "confidence": round(self.confidence, 3), "unit": self.unit, "label": self.label,
            "broken": self.broken,
            "segments": [[round(v, 3) for v in seg] for seg in self.segments],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "AxisModel":
        model = cls(
            axis=data["axis"], axis_type=data.get("axis_type", AxisType.UNKNOWN),
            transform=data.get("transform", "linear"), a=data.get("a", 0), b=data.get("b", 0),
            fit_error=FitError(**data.get("fit_error", {})),
            confidence=data.get("confidence", 0), unit=data.get("unit", ""), label=data.get("label", ""),
            broken=data.get("broken", False),
            segments=[tuple(s) for s in data.get("segments", [])],
        )
        model.ticks = [Tick(**_tick_payload(t)) for t in data.get("ticks", [])]
        return model


def _tick_payload(t: dict) -> dict:
    payload = dict(t)
    if payload.get("bbox"):
        payload["bbox"] = BBox(*payload["bbox"])
    return payload


def datetime_value(tick: Tick) -> Optional[SemanticTime]:
    """把 datetime 刻度的 timestamp 还原为 SemanticTime（导出用）。"""
    from ..utils.dates import date_from_seconds

    if tick.kind != "full-date":
        return None
    return SemanticTime("full-date", date_from_seconds(tick.value), tick.text)
