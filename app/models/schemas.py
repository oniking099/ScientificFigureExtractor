"""跨模块共享的基础数据结构。

Phase 1 提供 BBox / Point 等几何原语与置信度阈值；
Phase 2+ 在此追加 OCRResult、AxisModel、DataRecord 等结构化 schema。
所有结构均为不可变（frozen）或显式拷贝，模块间不得共享可变内部状态。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


@dataclass(frozen=True)
class Point:
    x: float
    y: float


@dataclass(frozen=True)
class BBox:
    """像素坐标包围盒（第八节：bbox 必须包含 x1/y1/x2/y2）。"""

    x1: float
    y1: float
    x2: float
    y2: float

    def __post_init__(self) -> None:
        x1, x2 = min(self.x1, self.x2), max(self.x1, self.x2)
        y1, y2 = min(self.y1, self.y2), max(self.y1, self.y2)
        object.__setattr__(self, "x1", x1)
        object.__setattr__(self, "x2", x2)
        object.__setattr__(self, "y1", y1)
        object.__setattr__(self, "y2", y2)

    @property
    def width(self) -> float:
        return self.x2 - self.x1

    @property
    def height(self) -> float:
        return self.y2 - self.y1

    @property
    def center(self) -> Point:
        return Point((self.x1 + self.x2) / 2, (self.y1 + self.y2) / 2)

    def contains(self, point: Point) -> bool:
        return self.x1 <= point.x <= self.x2 and self.y1 <= point.y <= self.y2

    def iou(self, other: "BBox") -> float:
        ix1, iy1 = max(self.x1, other.x1), max(self.y1, other.y1)
        ix2, iy2 = min(self.x2, other.x2), min(self.y2, other.y2)
        inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
        union = self.width * self.height + other.width * other.height - inter
        return inter / union if union > 0 else 0.0


class ConfidenceLevel(str, Enum):
    """置信度分级：低于 LOW 的结果必须进入人工审核（第三十五节）。"""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"

    @classmethod
    def of(cls, confidence: float, low_threshold: float = 0.6, high_threshold: float = 0.85) -> "ConfidenceLevel":
        if confidence >= high_threshold:
            return cls.HIGH
        if confidence >= low_threshold:
            return cls.MEDIUM
        return cls.LOW


# ---------------------------------------------------------------------- 区域检测

class RegionKind(str, Enum):
    FIGURE = "figure"
    TABLE = "table"
    CAPTION = "caption"
    BODY_TEXT = "body_text"
    HEADER = "header"
    FOOTER = "footer"
    LEGEND = "legend"


@dataclass(frozen=True)
class Region:
    """页面区域（第十节）：kind + bbox + 置信度 + 证据链。"""

    kind: RegionKind
    bbox: BBox
    page: int
    confidence: float
    evidence: tuple[str, ...] = ()
    region_id: str = ""          # fig1 / tab1 / cap1 …
    linked_to: str = ""          # caption ↔ figure/table 关联

    def to_dict(self) -> dict:
        return {
            "region_id": self.region_id, "kind": self.kind.value, "page": self.page,
            "bbox": [self.bbox.x1, self.bbox.y1, self.bbox.x2, self.bbox.y2],
            "confidence": round(self.confidence, 3),
            "evidence": list(self.evidence), "linked_to": self.linked_to,
        }


@dataclass(frozen=True)
class PageAnalysisResult:
    page: int
    regions: tuple[Region, ...] = ()

    def regions_of(self, *kinds: RegionKind) -> tuple[Region, ...]:
        return tuple(r for r in self.regions if r.kind in kinds)

    def to_dict(self) -> dict:
        return {"page": self.page, "regions": [r.to_dict() for r in self.regions]}


# ---------------------------------------------------------------------- 图表解析

class ChartType(str, Enum):
    LINE = "line"
    BAR = "bar"
    SCATTER = "scatter"
    BOXPLOT = "boxplot"
    COMPOSITE = "composite"
    MULTIPANEL = "multipanel"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class SeriesStyle:
    """系列样式（第十九节）：来自 Legend 或颜色聚类。"""

    name: str
    color_bgr: tuple[int, int, int] | None = None
    marker_shape: str = ""
    line_style: str = ""
    source: str = "legend"  # legend | cluster | unknown


@dataclass(frozen=True)
class DataRecord:
    """统一数据记录（第三十四节）：任何数值可回溯到像素与坐标轴。"""

    source_file: str
    page: int
    figure_id: str
    panel_id: str
    chart_type: str
    series: str
    table_id: str = ""
    category: str = ""
    x: object = None            # 像素 x 或类别文本
    x_value: float | None = None
    x_unit: str = ""
    y: object = None
    y_value: float | None = None
    y_unit: str = ""
    mean: float | None = None
    error: float | None = None
    error_upper: float | None = None
    error_lower: float | None = None
    error_type: str = "Unknown"
    q1: float | None = None
    median: float | None = None
    q3: float | None = None
    lower: float | None = None
    upper: float | None = None
    outliers: tuple[float, ...] = ()
    significance: str = ""
    confidence: float = 0.0
    source_bbox: tuple[float, float, float, float] | None = None
    raw_value: object = None
    normalized_value: object = None
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        import dataclasses

        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "DataRecord":
        return cls(**data)
