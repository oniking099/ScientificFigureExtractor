"""组合图解析（第二十六节）：bar + line 等分层 → 各自解析器 → 统一合并。

图层分离证据：柱 = 大面积饱和实心块；折线 marker = 小色斑（ROI 理论 X 检测）。
折线层在"柱色抑制"后的图像上运行——落在柱体上的 marker 不会被柱色块吞并。
"""

from __future__ import annotations


from dataclasses import dataclass, field

import numpy as np

from .bar_chart_parser import BarChartParser, BarParseResult, bar_values
from .base_parser import ParseContext, RawChartResult
from .line_chart_parser import LineChartParser


@dataclass
class CompositeResult(RawChartResult):
    chart_type: str = "composite"
    layers: dict = field(default_factory=dict)  # {"bar": [...], "line": RawChartResult}


def suppress_colors(image: np.ndarray, colors: list[tuple[int, int, int]], tolerance: float = 45) -> np.ndarray:
    """把接近给定颜色的像素置白（柱色抑制），其余保持。"""
    if not colors:
        return image
    result = image.copy()
    mask = np.zeros(image.shape[:2], dtype=bool)
    for color in colors:
        distance = np.linalg.norm(image.astype(np.int32) - np.array(color, dtype=np.int32), axis=-1)
        mask |= distance <= tolerance
    result[mask] = 255
    return result


class CompositeChartParser:
    def __init__(self) -> None:
        self._bar = BarChartParser()
        self._line = LineChartParser()

    def parse(self, ctx: ParseContext) -> RawChartResult:
        result = CompositeResult(figure_id=ctx.figure_id, panel_id=ctx.panel_id, chart_type="composite")

        bar_result = self._bar.parse(ctx)
        bars = bar_result.bars if isinstance(bar_result, BarParseResult) else []

        # 折线层：柱色抑制后运行（marker 落在柱上也能独立成块）
        line_ctx = ctx
        if bars:
            bar_colors = list({b.color_bgr for b in bars})
            line_ctx = _replace_ctx(ctx, suppress_colors(ctx.image, bar_colors))
        line_result = self._line.parse(line_ctx)

        if not bars or not line_result.points:
            if bars and not line_result.points:
                bar_result.chart_type = "bar"
                return bar_result
            line_result.chart_type = "line"
            return line_result

        result.layers = {
            "bar": bar_values(ctx, bars),
            "line": {"points": [p.to_dict() for p in line_result.points]},
        }
        result.notes.append(
            f"组合图：bar 层 {len(bars)} 根柱 + line 层 {len(line_result.points)} 个点"
        )
        return result


def _replace_ctx(ctx: ParseContext, image: np.ndarray) -> ParseContext:
    new_ctx = ParseContext(
        image=image, region_bbox=ctx.region_bbox, page=ctx.page,
        source_file=ctx.source_file, figure_id=ctx.figure_id, panel_id=ctx.panel_id,
        items=ctx.items, axis_detection=ctx.axis_detection,
        x_model=ctx.x_model, y_model=ctx.y_model, mapper=ctx.mapper,
        legend_styles=ctx.legend_styles,
    )
    return new_ctx
