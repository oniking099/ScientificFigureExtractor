"""数值重建（第三十四节）：检测证据 → 统一 DataRecord（含完整可追溯链）。"""

from __future__ import annotations

from typing import Optional

from ..charts.base_parser import ParseContext, RawChartResult
from ..errorbars.errorbar_parser import ErrorbarParser
from ..models.schemas import DataRecord
from .confidence import ConfidenceCombiner


class ValueReconstructor:
    def __init__(self, low_confidence_threshold: float = 0.6) -> None:
        self._errorbar_parser = ErrorbarParser()
        self._combiner = ConfidenceCombiner()

    def reconstruct(self, ctx: ParseContext, raw: RawChartResult) -> list[DataRecord]:
        records: list[DataRecord] = []
        for point in raw.points:
            marker = point.marker
            mapped = ctx.mapper.map(marker.center)
            error_values = None
            if point.errorbar is not None:
                error_values = self._errorbar_parser.parse(point.errorbar, ctx.y_model)

            # X 语义：类别轴 → 文本；数值轴 → float；时间轴 → ISO 文本 + timestamp
            x_text: Optional[str] = None
            x_value: Optional[float] = None
            if ctx.x_model.axis_type == "category":
                x_text = ctx.x_model.category_label(mapped.x)
            elif ctx.x_model.axis_type == "datetime":
                from ..utils.dates import date_from_seconds

                x_value = float(mapped.x)
                x_text = date_from_seconds(x_value).strftime("%Y-%m-%d")
            else:
                x_value = float(mapped.x)

            y_value = float(mapped.y)
            mean = error_values.mean if error_values else y_value

            confidence = self._combiner.combine(
                marker_conf=marker.score,
                axis_conf=min(ctx.x_model.confidence, ctx.y_model.confidence),
                errorbar_conf=error_values.confidence if error_values else None,
                mapping_conf=min(ctx.x_model.fit_error.r2, ctx.y_model.fit_error.r2),
            )

            records.append(
                DataRecord(
                    source_file=ctx.source_file,
                    page=ctx.page,
                    figure_id=ctx.figure_id,
                    panel_id=ctx.panel_id,
                    chart_type=raw.chart_type,
                    series=point.series,
                    category=x_text if ctx.x_model.axis_type == "category" else "",
                    x=x_text if x_text is not None else (x_value if x_value is not None else point.x_theoretical_pixel),
                    x_value=x_value,
                    y=marker.center.y,
                    y_value=y_value,
                    mean=mean,
                    error=error_values.error if error_values else None,
                    error_upper=error_values.error_upper if error_values and not error_values.symmetric else None,
                    error_lower=error_values.error_lower if error_values and not error_values.symmetric else None,
                    error_type="Unknown",  # 语义模块（第二十一节）判定
                    confidence=confidence,
                    source_bbox=(marker.bbox.x1, marker.bbox.y1, marker.bbox.x2, marker.bbox.y2),
                    raw_value={"px": marker.center.x, "py": marker.center.y},
                    normalized_value=y_value,
                    extra={
                        "marker_shape": marker.shape,
                        "marker_color_bgr": list(marker.color_bgr),
                        "marker_score": round(marker.score, 3),
                        "x_theoretical_pixel": round(point.x_theoretical_pixel, 2),
                    },
                )
            )
        return records
