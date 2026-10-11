"""图表解析公共基础：ParseContext 与 RawChartResult。

ParseContext 聚合一次图表解析所需的全部输入（图像、区域、OCR、坐标轴、
映射器、图例样式），解析器只读不写，禁止跨模块修改内部状态（第四十七节）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from ..axes.axis_detector import AxisDetectionResult
from ..axes.axis_model import AxisModel
from ..errorbars.errorbar_detector import ErrorbarPixels
from ..markers.marker_detector import MarkerCandidate
from ..models.schemas import BBox, DataRecord, SeriesStyle
from ..ocr.ocr_result import OCRItem
from ..reconstruction.coordinate_mapper import CoordinateMapper


@dataclass
class PointDetection:
    """一个数据点的完整检测证据（marker + 误差棒）。"""

    marker: MarkerCandidate
    errorbar: Optional[ErrorbarPixels] = None
    series: str = "Unknown Series"
    x_theoretical_pixel: float = 0.0

    def to_dict(self) -> dict:
        return {
            "marker": self.marker.to_dict(),
            "errorbar": None if self.errorbar is None else {
                "upper_y": self.errorbar.upper_y, "lower_y": self.errorbar.lower_y,
                "symmetric": self.errorbar.symmetric, "confidence": self.errorbar.confidence,
            },
            "series": self.series,
            "x_theoretical_pixel": round(self.x_theoretical_pixel, 2),
        }


@dataclass
class RawChartResult:
    """解析器原始输出：候选证据 + 初步记录（未做最终置信度合成）。"""

    figure_id: str
    panel_id: str = ""
    chart_type: str = "line"
    points: list[PointDetection] = field(default_factory=list)
    series_styles: list[SeriesStyle] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    candidates_rejected: list[dict] = field(default_factory=list)  # 第四十六节

    def to_dict(self) -> dict:
        return {
            "figure_id": self.figure_id, "panel_id": self.panel_id,
            "chart_type": self.chart_type,
            "points": [p.to_dict() for p in self.points],
            "series": [
                {"name": s.name, "color": list(s.color_bgr or ()), "source": s.source}
                for s in self.series_styles
            ],
            "notes": self.notes,
            "candidates_rejected": self.candidates_rejected,
        }


@dataclass
class ParseContext:
    image: np.ndarray                    # figure 区域裁剪图（坐标=页面坐标）
    region_bbox: BBox
    page: int
    source_file: str
    items: list[OCRItem]                 # 区域内 OCR 文本
    axis_detection: AxisDetectionResult = None
    x_model: AxisModel = None
    y_model: AxisModel = None
    mapper: CoordinateMapper = None
    figure_id: str = "fig_unknown"
    panel_id: str = ""
    legend_styles: list[SeriesStyle] = field(default_factory=list)

    def offset_items(self) -> list[OCRItem]:
        """OCR item 坐标是页面坐标系——与裁剪图（页面坐标）一致，无需偏移。"""
        return self.items
