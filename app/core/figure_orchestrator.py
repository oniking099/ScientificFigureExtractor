"""图表解析编排（第七节后半程）：figure 区域 → 分类 → 解析 → 记录。

供 Pipeline 调用；单图失败只降级不中断（第四十二节）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from ..axes.axis_calibrator import AxisCalibrator
from ..axes.axis_detector import AxisDetector
from ..axes.axis_model import AxisType
from ..axes.tick_detector import items_to_ticks, merge_multilevel_time_ticks
from ..charts.bar_chart_parser import BarChartParser, bar_values
from ..charts.base_parser import ParseContext
from ..charts.boxplot_parser import BoxplotParser, box_values
from ..charts.composite_chart_parser import CompositeChartParser
from ..charts.line_chart_parser import LineChartParser
from ..charts.multipanel_parser import MultipanelParser, detect_panel_labels, split_panels_by_whitespace
from ..charts.scatter_chart_parser import ScatterChartParser
from ..classification.chart_classifier import ChartClassifier
from ..detection.caption_detector import TextItem, match_caption, to_text_items
from ..io.pdf_loader import PageImage
from ..legends.legend_detector import LegendDetector, LegendParser
from ..markers.marker_tracker import MarkerTracker
from ..models.schemas import BBox, DataRecord, Region
from ..ocr.ocr_result import OCRPageResult
from ..reconstruction.coordinate_mapper import CoordinateMapper
from ..reconstruction.value_reconstructor import ValueReconstructor


@dataclass
class FigureParseOutcome:
    figure_id: str
    chart_type: str
    records: list[DataRecord] = field(default_factory=list)
    axis_info: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    debug: dict = field(default_factory=dict)   # overlay 数据：markers/bars/boxes


class FigureOrchestrator:
    def __init__(self, value_threshold: float = 0.6) -> None:
        self._detector = AxisDetector()
        self._calibrator = AxisCalibrator()
        self._classifier = ChartClassifier()
        self._line = LineChartParser()
        self._bar = BarChartParser()
        self._scatter = ScatterChartParser()
        self._boxplot = BoxplotParser()
        self._composite = CompositeChartParser()
        self._reconstructor = ValueReconstructor(value_threshold)
        self._tracker = MarkerTracker()

    def parse_figure(
        self,
        page: PageImage,
        region: Region,
        ocr_result: Optional[OCRPageResult],
        source_file: str,
        ocr_engine=None,
    ) -> FigureParseOutcome:
        outcome = FigureParseOutcome(figure_id=region.region_id, chart_type="unknown")
        items = to_text_items(page.text_blocks, ocr_result.items if ocr_result else [])
        region_items = [i for i in items if region.bbox.contains(i.bbox.center)]

        # 混合页兜底（第二十九节）：栅格图表内部文字不在文本层/整页 OCR 中——
        # 刻度证据不足时对区域裁剪补充 OCR
        region_items = self._ensure_region_ocr(page, region, region_items, ocr_engine)

        axis_detection = self._detector.detect(page.image, region_items, region.bbox)
        if axis_detection.x_axis_y is None or axis_detection.y_axis_x is None:
            outcome.notes.append("坐标轴检测失败")
            return outcome

        x_ticks = items_to_ticks(axis_detection.x_tick_items, axis="x")
        x_ticks = merge_multilevel_time_ticks(x_ticks)
        y_ticks = items_to_ticks(axis_detection.y_tick_items, axis="y")
        x_model = self._calibrator.fit("x", x_ticks)
        y_model = self._calibrator.fit("y", y_ticks)

        legend_styles = self._parse_legend(page.image, region, region_items, axis_detection)
        ctx = ParseContext(
            image=page.image, region_bbox=region.bbox, page=page.page_number,
            source_file=source_file, figure_id=region.region_id,
            items=region_items, axis_detection=axis_detection,
            x_model=x_model, y_model=y_model,
            mapper=CoordinateMapper(x_model, y_model), legend_styles=legend_styles,
        )
        outcome.axis_info = {"x": x_model.to_dict(), "y": y_model.to_dict()}

        # 多子图优先（第二十五节）
        panels = self._try_multipanel(page, region, region_items, source_file)
        if panels:
            outcome.chart_type = "multipanel"
            for panel_region, panel_ctx in panels:
                self._dispatch(panel_ctx, outcome, panel_id=panel_ctx.panel_id)
            return outcome

        self._dispatch(ctx, outcome)
        return outcome

    # ------------------------------------------------------------------ 区域 OCR

    @staticmethod
    def _ensure_region_ocr(page, region, region_items, ocr_engine) -> list:
        """区域内数字类短文本不足（刻度缺失）→ 区域裁剪 OCR 补充（偏移到页面坐标）。"""
        numeric_like = [
            i for i in region_items
            if len(i.text) <= 8 and any(ch.isdigit() for ch in i.text)
        ]
        if len(numeric_like) >= 4 or ocr_engine is None:
            return region_items
        try:
            x1, y1 = int(max(0, region.bbox.x1)), int(max(0, region.bbox.y1))
            x2 = int(min(page.image.shape[1], region.bbox.x2))
            y2 = int(min(page.image.shape[0], region.bbox.y2))
            crop = page.image[y1:y2, x1:x2]
            if crop.size == 0:
                return region_items
            ocr = ocr_engine.process_page(crop, page.page_number)
            if ocr.degraded:
                return region_items
            from ..ocr.ocr_result import OCRItem

            for item in ocr.items:
                offset_bbox = BBox(
                    item.bbox.x1 + x1, item.bbox.y1 + y1,
                    item.bbox.x2 + x1, item.bbox.y2 + y1,
                )
                region_items.append(TextItem(
                    text=item.text, bbox=offset_bbox,
                    confidence=item.confidence, source="region-ocr",
                ))
        except Exception:
            pass  # 区域 OCR 失败 → 维持现状（可能整图为矢量文本层场景）
        return region_items

    # ------------------------------------------------------------------ 分发

    def _dispatch(self, ctx: ParseContext, outcome: FigureParseOutcome, panel_id: str = "") -> None:
        try:
            classified = self._classifier.classify(ctx.image)
            chart_type = classified.chart_type
            raw = None
            if chart_type in ("bar", "composite"):
                raw = self._composite.parse(ctx)  # composite 内部退化单层
            elif chart_type == "scatter":
                raw = self._scatter.parse(ctx)
            elif chart_type == "boxplot":
                raw = self._boxplot.parse(ctx)
            else:
                raw = self._line.parse(ctx)
        except Exception as exc:
            outcome.notes.append(f"解析器异常（降级）: {exc}")
            return

        outcome.chart_type = raw.chart_type if panel_id == "" else outcome.chart_type
        records = self._records_from(ctx, raw, panel_id)
        outcome.records.extend(records)
        outcome.notes.extend(raw.notes)
        outcome.debug[self._debug_key(panel_id)] = raw

    def _records_from(self, ctx, raw, panel_id: str) -> list[DataRecord]:
        from ..charts.bar_chart_parser import BarParseResult
        from ..charts.boxplot_parser import BoxplotParseResult

        if raw.chart_type in ("line", "scatter"):
            return self._reconstructor.reconstruct(ctx, raw) if raw.points else []
        if raw.chart_type == "composite" or isinstance(raw, BarParseResult) or raw.chart_type == "bar":
            bars = getattr(raw, "bars", None)
            if bars:
                values = bar_values(ctx, bars)
                return [self._bar_record(ctx, v, panel_id) for v in values]
            if raw.chart_type == "composite" and "bar" in raw.layers:
                return [self._bar_record(ctx, v, panel_id) for v in raw.layers["bar"]]
            return []
        if isinstance(raw, BoxplotParseResult):
            return [self._box_record(ctx, g, panel_id) for g in box_values(ctx, raw.groups)]
        return []

    def _bar_record(self, ctx, value: dict, panel_id: str) -> DataRecord:
        category = ctx.x_model.category_label(value["group_x"]) \
            if ctx.x_model.axis_type == AxisType.CATEGORY else None
        return DataRecord(
            source_file=ctx.source_file, page=ctx.page, figure_id=ctx.figure_id,
            panel_id=panel_id, chart_type="bar", series="bar",
            category=category or "", x=value["group_x_pixel"],
            x_value=value["group_x"] if ctx.x_model.axis_type != AxisType.CATEGORY else None,
            y_value=value["top_value"], mean=value["top_value"],
            confidence=0.8, source_bbox=tuple(value["bbox"]),
            raw_value={"group_x_pixel": value["group_x_pixel"], "stack_index": value["stack_index"]},
            normalized_value=value["top_value"],
            extra={"layer": "bar", "height_value": value["height_value"],
                   "bottom_value": value["bottom_value"]},
        )

    def _box_record(self, ctx, group: dict, panel_id: str) -> DataRecord:
        return DataRecord(
            source_file=ctx.source_file, page=ctx.page, figure_id=ctx.figure_id,
            panel_id=panel_id, chart_type="boxplot", series="boxplot",
            category=group.get("label") or "", x=group["x_pixel"],
            q1=group["q1"], median=group["median"], q3=group["q3"],
            lower=group["lower"], upper=group["upper"],
            outliers=tuple(group["outliers"]),
            confidence=group["confidence"], source_bbox=None,
            raw_value={"x_pixel": group["x_pixel"]}, normalized_value=group["median"],
            extra={"layer": "boxplot"},
        )

    # ------------------------------------------------------------------ 多子图

    def _try_multipanel(self, page, region, region_items, source_file):
        labels = detect_panel_labels(region_items)
        if len(labels) < 2:
            return None
        sub_regions = split_panels_by_whitespace(page.image, region.bbox)
        if len(sub_regions) < 2:
            return None
        panels = []
        for index, sub in enumerate(sub_regions):
            panel_id = labels[index].panel_id if index < len(labels) else chr(ord("a") + index)
            panel_items = [i for i in region_items if sub.contains(i.bbox.center)]
            axis_detection = self._detector.detect(page.image, panel_items, sub)
            if axis_detection.x_axis_y is None:
                continue
            x_model = self._calibrator.fit("x", merge_multilevel_time_ticks(items_to_ticks(axis_detection.x_tick_items, axis="x")))
            y_model = self._calibrator.fit("y", items_to_ticks(axis_detection.y_tick_items, axis="y"))
            styles = self._parse_legend(page.image, region, panel_items, axis_detection)
            ctx = ParseContext(
                image=page.image, region_bbox=sub, page=page.page_number,
                source_file=source_file, figure_id=region.region_id, panel_id=panel_id,
                items=panel_items, axis_detection=axis_detection,
                x_model=x_model, y_model=y_model,
                mapper=CoordinateMapper(x_model, y_model), legend_styles=styles,
            )
            panels.append((sub, ctx))
        return panels or None

    def _parse_legend(self, image, region, items, axis_detection):
        bbox = LegendDetector().detect(items, region.bbox, axis_detection)
        if bbox is None:
            return []
        return LegendParser().parse(image, bbox, items)

    @staticmethod
    def _debug_key(panel_id: str) -> str:
        return panel_id or "main"
