"""工作台层次数据模型（重构 P4，第三十五/三十六/三十七/三十八节）。

坐标体系（六层，全部可互转，任何点击都能回到原始文档坐标）：
  document → page(pt) → source(dpi 渲染像素) → analysis(crop 高DPI 像素) → display(屏幕)
page 与 document 同义（单文档任务）。

所有对象可 JSON 序列化（P10 持久化的直接负载）。
"""

from __future__ import annotations

import time
import uuid
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Optional


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


# ====================================================================== 坐标变换

@dataclass(frozen=True)
class CropTransform:
    """page(pt) ↔ analysis(高DPI crop 像素) 的双向变换（第六/七节）。

    【V4 Phase 1】新增隔离子图层：sub_origin/sub_scale 描述"panel 隔离裁剪框"
    相对整幅 analysis 图的位置与缩放。跨层换算只准走 to_analysis/to_display
    （大图↔隔离子图），禁止各处手算 ±origin（V4 方案 §三 唯一换算入口铁律）。
    """

    page_no: int
    bbox_pt: tuple[float, float, float, float]   # page pt 的目标区域
    dpi: float
    clip_pt: tuple[float, float, float, float] = None  # 实际渲染 clip（与 bbox 可能有微小收缩）
    sub_origin: tuple[float, float] = (0.0, 0.0)  # 隔离框在 analysis 图的原点（px）
    sub_scale: float = 1.0                        # 隔离框缩放（默认 1:1 纯平移）

    @property
    def scale(self) -> float:
        return self.dpi / 72.0

    def page_to_analysis(self, x_pt: float, y_pt: float) -> tuple[float, float]:
        clip = self.clip_pt or self.bbox_pt
        return ((x_pt - clip[0]) * self.scale, (y_pt - clip[1]) * self.scale)

    def analysis_to_page(self, x_px: float, y_px: float) -> tuple[float, float]:
        clip = self.clip_pt or self.bbox_pt
        return (x_px / self.scale + clip[0], y_px / self.scale + clip[1])

    # ---- V4 隔离子图层：analysis 整幅 ↔ 隔离子图（to_analysis/to_display 唯一入口）
    def to_analysis(self, x_sub: float, y_sub: float) -> tuple[float, float]:
        """隔离子图坐标 → analysis 整幅坐标。"""
        return (x_sub / self.sub_scale + self.sub_origin[0],
                y_sub / self.sub_scale + self.sub_origin[1])

    def to_display(self, x_big: float, y_big: float) -> tuple[float, float]:
        """analysis 整幅坐标 → 隔离子图坐标。"""
        return ((x_big - self.sub_origin[0]) * self.sub_scale,
                (y_big - self.sub_origin[1]) * self.sub_scale)


@dataclass(frozen=True)
class ViewTransform:
    """analysis ↔ display（缩放显示）。"""

    zoom: float = 1.0

    def analysis_to_display(self, x: float, y: float) -> tuple[float, float]:
        return (x * self.zoom, y * self.zoom)

    def display_to_analysis(self, x: float, y: float) -> tuple[float, float]:
        return (x / self.zoom, y / self.zoom)


# ====================================================================== 提取目标

class SelectionMethod:
    MANUAL = "MANUAL"
    AUTO = "AUTO"


@dataclass
class ExtractionTarget:
    """一个提取目标（图/表/子图/组合——用户框选或机器发现）。"""

    target_id: str = field(default_factory=lambda: _uid("tgt"))
    page_no: int = 1
    bbox_pt: tuple[float, float, float, float] = (0, 0, 0, 0)
    kind: str = "chart"                     # chart | table
    selection_method: str = SelectionMethod.AUTO
    extraction_mode: str = "auto"          # processing mode; independent of selection provenance
    auto_confidence: float = 0.0            # AUTO 时的机器置信度
    auto_evidence: list[str] = field(default_factory=list)
    source_dpi: float = 120.0               # 发现时的查看分辨率（仅参考）
    analysis_dpi: float = 300.0             # 分析重渲染分辨率
    transform: Optional[CropTransform] = None
    panels: list["Panel"] = field(default_factory=list)
    selected_panel_ids: list[str] = field(default_factory=list)
    caption: str = ""
    figure_no: str = ""                    # 【E4】登记表身份（"Fig. 2"/"Table 1"）；空=未确认
    figure_schema: Optional["FigureSchema"] = None      # 【E3↑】图表语义结构（批次 3）
    table_cells: list[dict] = field(default_factory=list)   # 【T1】表格单元格矩阵（批次 7）
    table_header_rows: int = 1             # 【T2】表头行数
    chart_type: str = "unknown"
    no_split: bool = False                 # 【M4】两级框选禁止条款：用户声明"这是子图"——跳过再切分
    semantic_report: Optional[dict] = None  # 【M7】LLM 语义介入差异报告留痕
    semantic_attachments: list[dict] = field(default_factory=list)
    # LLM 的疑似非目标系列名仅供人工核对，不能据此丢弃测量值。
    non_metric_series: list = field(default_factory=list)
    # 仅用户在导出审阅中明确排除的系列；按 ID 保存，避免同名系列串扰。
    confirmed_excluded_series_ids: list[str] = field(default_factory=list)
    # 【批2·项5】跨页表格续接：本目标是上一表格（target_id）的续段——
    # 分析后按列结构对齐合并（不依赖表头重复）
    continue_table_from: str = ""
    # 【批2·项5】本表已合并进 continue_table_from 指向的主表——导出跳过
    merged_into: str = ""
    created_at: float = field(default_factory=time.time)
    empty_table_rows: int = 0              # 删除最后一列后保留原表行数
    classified_multi_panel: bool = False
    # The editable observation table is independent of the printed-cell evidence.
    table_output: dict = field(default_factory=dict)

    def remove_panel(self, panel):
        self.panels.remove(panel)
        self.selected_panel_ids = [pid for pid in self.selected_panel_ids if pid != panel.panel_id]
        if self.figure_schema:
            schema = self.figure_schema
            schema.scoped_metadata.pop(panel.panel_id, None)
            schema.metrics = [m for m in schema.metrics if m.get("panel_id") != panel.panel_id]
            for factor in schema.experiment_factors:
                for key in ("panel_id_map", "series_id_map"):
                    factor.get(key, {}).pop(panel.panel_id, None)

    def to_dict(self) -> dict:
        return {
            "target_id": self.target_id, "page_no": self.page_no,
            "bbox_pt": list(self.bbox_pt), "kind": self.kind,
            "selection_method": self.selection_method,
            **({"extraction_mode": self.extraction_mode}
               if self.extraction_mode != "auto" else {}),
            "auto_confidence": self.auto_confidence, "auto_evidence": self.auto_evidence,
            "source_dpi": self.source_dpi, "analysis_dpi": self.analysis_dpi,
            "transform": None if self.transform is None else {
                "page_no": self.transform.page_no, "bbox_pt": list(self.transform.bbox_pt),
                "dpi": self.transform.dpi, "clip_pt": list(self.transform.clip_pt or self.transform.bbox_pt),
                "sub_origin": list(self.transform.sub_origin),
                "sub_scale": float(self.transform.sub_scale),
            },
            "panels": [p.to_dict() for p in self.panels],
            "selected_panel_ids": self.selected_panel_ids,
            "caption": self.caption, "chart_type": self.chart_type,
            "figure_no": self.figure_no,
            "figure_schema": self.figure_schema.to_dict() if self.figure_schema else None,
            "table_cells": self.table_cells,
            "table_header_rows": self.table_header_rows,
            **({"table_output": deepcopy(self.table_output)} if self.table_output else {}),
            **({"empty_table_rows": self.empty_table_rows} if self.empty_table_rows else {}),
            "no_split": self.no_split,
            **({"classified_multi_panel": True} if self.classified_multi_panel else {}),
            "semantic_report": self.semantic_report,
            **({"semantic_attachments": deepcopy(self.semantic_attachments)}
               if self.semantic_attachments else {}),
            "non_metric_series": list(self.non_metric_series),
            "confirmed_excluded_series_ids": list(self.confirmed_excluded_series_ids),
            "continue_table_from": self.continue_table_from,
            "merged_into": self.merged_into,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ExtractionTarget":
        transform = None
        if data.get("transform"):
            t = data["transform"]
            transform = CropTransform(
                page_no=t["page_no"], bbox_pt=tuple(t["bbox_pt"]),
                dpi=t["dpi"], clip_pt=tuple(t.get("clip_pt") or t["bbox_pt"]),
                sub_origin=tuple(t.get("sub_origin") or (0.0, 0.0)),
                sub_scale=float(t.get("sub_scale") or 1.0),
            )
        target = cls(
            target_id=data["target_id"], page_no=data["page_no"],
            bbox_pt=tuple(data["bbox_pt"]), kind=data.get("kind", "chart"),
            selection_method=data.get("selection_method", SelectionMethod.AUTO),
            extraction_mode=data.get("extraction_mode", "auto"),
            auto_confidence=data.get("auto_confidence", 0),
            auto_evidence=data.get("auto_evidence", []),
            source_dpi=data.get("source_dpi", 120.0),
            analysis_dpi=data.get("analysis_dpi", 300.0),
            transform=transform,
            selected_panel_ids=data.get("selected_panel_ids", []),
            caption=data.get("caption", ""), chart_type=data.get("chart_type", "unknown"),
            figure_no=data.get("figure_no", ""),
            table_cells=data.get("table_cells", []),
            table_output=deepcopy(data.get("table_output") or {}),
            empty_table_rows=data.get("empty_table_rows", 0),
            table_header_rows=data.get("table_header_rows", 1),
            no_split=bool(data.get("no_split", False)),
            classified_multi_panel=data.get("classified_multi_panel") is True,
            semantic_report=data.get("semantic_report"),
            semantic_attachments=deepcopy(data.get("semantic_attachments") or []),
            non_metric_series=list(data.get("non_metric_series") or []),
            confirmed_excluded_series_ids=list(data.get("confirmed_excluded_series_ids") or []),
            continue_table_from=str(data.get("continue_table_from", "") or ""),
            merged_into=str(data.get("merged_into", "") or ""),
            created_at=data.get("created_at", time.time()),
        )
        target.panels = [Panel.from_dict(p) for p in data.get("panels", [])]
        # 旧工程将自动疑似误写成“导出将跳过”；新规则默认保留，恢复时同步纠正文案。
        for panel in target.panels:
            for warning in panel.warnings:
                if (warning.get("code") == "NON_METRIC_SERIES"
                        and "导出长表将跳过" in warning.get("message", "")):
                    warning["message"] = warning["message"].replace(
                        "已标注，导出长表将跳过", "仅供核对，默认仍导出长表")
        if data.get("figure_schema"):
            from .figure_schema import FigureSchema
            target.figure_schema = FigureSchema.from_dict(data["figure_schema"])
        return target


@dataclass
class Panel:
    """子图（第二十五节）：独立坐标系。"""

    panel_id: str = field(default_factory=lambda: _uid("pan"))
    label: str = ""                          # a/b/c…
    title: str = ""                          # 【E3↑】子图标题（"subsp. ilex"等 panel 顶部文本——treatment 第 1 列来源）
    bbox_analysis: tuple[float, float, float, float] = (0, 0, 0, 0)  # target crop 坐标
    isolation_bbox: Optional[tuple[float, float, float, float]] = None  # 【V4】隔离裁剪框（target crop 坐标；None=未计算）
    axis_groups: list["AxisGroup"] = field(default_factory=list)
    series: list["Series"] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)
    significance_marks: list[dict] = field(default_factory=list)  # 【E1】星号/ns 位置标注（分析期收集，schema 建立时汇总）
    plot_bbox_analysis: Optional[tuple[float, float, float, float]] = None

    point_table: dict = field(default_factory=dict)  # human column labels/order, scoped to this panel
    calibration_mode: Optional[str] = None  # None keeps legacy target mode compatibility
    point_mode: Optional[str] = None
    points_need_reextract: bool = False
    collection: dict = field(default_factory=dict)  # independent acquisition session

    def group(self, role: str = "y", side: str = "") -> Optional["AxisGroup"]:
        for g in self.axis_groups:
            if g.role == role and (not side or g.side == side):
                return g
        return None

    def to_dict(self) -> dict:
        return {
            "panel_id": self.panel_id, "label": self.label,
            "title": self.title,
            "bbox_analysis": list(self.bbox_analysis),
            "plot_bbox_analysis": (list(self.plot_bbox_analysis)
                                   if self.plot_bbox_analysis is not None else None),
            "isolation_bbox": None if self.isolation_bbox is None
            else list(self.isolation_bbox),
            "axis_groups": [g.to_dict() for g in self.axis_groups],
            "series": [s.to_dict() for s in self.series],
            "warnings": self.warnings,
            "significance_marks": self.significance_marks,
            **({"point_table": self.point_table} if self.point_table else {}),
            **({"calibration_mode": self.calibration_mode} if self.calibration_mode else {}),
            **({"point_mode": self.point_mode} if self.point_mode else {}),
            **({"points_need_reextract": True} if self.points_need_reextract else {}),
            **({"collection": deepcopy(self.collection)} if self.collection else {}),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Panel":
        panel = cls(
            panel_id=data["panel_id"], label=data.get("label", ""),
            title=data.get("title", ""),
            bbox_analysis=tuple(data.get("bbox_analysis", (0, 0, 0, 0))),
            plot_bbox_analysis=(tuple(data["plot_bbox_analysis"])
                                if data.get("plot_bbox_analysis") is not None else None),
            isolation_bbox=(tuple(data["isolation_bbox"])
                            if data.get("isolation_bbox") else None),
            warnings=data.get("warnings", []),
        )
        panel.axis_groups = [AxisGroup.from_dict(g) for g in data.get("axis_groups", [])]
        panel.series = [Series.from_dict(s) for s in data.get("series", [])]
        panel.significance_marks = list(data.get("significance_marks", []))
        panel.point_table = data.get("point_table", {})
        panel.calibration_mode = data.get("calibration_mode")
        panel.point_mode = data.get("point_mode")
        panel.points_need_reextract = bool(data.get("points_need_reextract", False))
        panel.collection = deepcopy(data.get("collection") or {})
        return panel


# ====================================================================== 轴

class ReviewState:
    AUTO_PASSED = "AUTO_PASSED"          # 高置信度自动通过
    PENDING = "PENDING_REVIEW"           # 建议确认
    FORCED_REVIEW = "FORCED_REVIEW"      # 低置信度强制审核
    CONFIRMED = "CONFIRMED"              # 用户已确认
    MANUAL_CORRECTED = "MANUAL_CORRECTED"


@dataclass
class AxisTick:
    """一个刻度：像素位置（panel analysis 坐标）+ 语义值。"""

    tick_id: str = field(default_factory=lambda: _uid("tick"))
    pixel: Optional[float] = 0.0
    value: Optional[float] = 0.0
    text: str = ""
    kind: str = "numeric"                 # numeric/full-date/...
    source: str = "auto"                  # auto | manual
    confidence: float = 1.0
    image_position: Optional[tuple[float, float]] = None
    click_order: Optional[int] = None

    # Older projects recorded manual provenance for a whole tick.
    manual_fields: Optional[list[str]] = None
    inputs: dict[str, str] = field(default_factory=dict)

    def field_is_manual(self, name: str) -> bool:
        if name in self.inputs:
            return True
        return self.source == "manual" if self.manual_fields is None else name in self.manual_fields

    def mark_manual(self, name: str) -> None:
        if self.manual_fields is None:
            self.manual_fields = ["pixel", "value"] if self.source == "manual" else []
        if name not in self.manual_fields:
            self.manual_fields.append(name)
        self.source = "manual"

    def to_dict(self) -> dict:
        return {"tick_id": self.tick_id, "pixel": self.pixel, "value": self.value,
                "text": self.text, "kind": self.kind, "source": self.source,
                "confidence": self.confidence,
                **({"inputs": dict(self.inputs)} if self.inputs else {}),
                **({"image_position": list(self.image_position)} if self.image_position is not None else {}),
                **({"click_order": self.click_order} if self.click_order is not None else {})}

    @classmethod
    def from_dict(cls, data: dict) -> "AxisTick":
        values = dict(data)
        if values.get("image_position") is not None:
            values["image_position"] = tuple(values["image_position"])
        return cls(**values)


@dataclass
class AxisGroup:
    """轴组（第十五/十六节）：X1/Y1/Y2…各自独立 model，不写死左右。"""

    group_id: str = field(default_factory=lambda: _uid("axg"))
    role: str = "y"                       # x | y
    side: str = "left"                    # left | right | bottom | top
    label: str = ""
    unit: str = ""
    ticks: list[AxisTick] = field(default_factory=list)
    tick_color: Optional[tuple[int, int, int]] = None   # 刻度文字颜色（RGB；双 Y 样式匹配用）
    # AxisModel 参数（linear/log10/ln/datetime/category + a/b/broken）
    model_type: str = "linear"
    manual_model_type: str = ""             # explicit human choice; empty preserves automatic fitting
    calibration_cleared: bool = False       # explicit human blank, not an unfinished fitting draft
    model_params: dict = field(default_factory=dict)   # {a,b} 或 {segments}
    fit_error: dict = field(default_factory=dict)      # {r2, rmse, normalized_rmse}
    confidence: float = 0.0
    review_state: str = ReviewState.PENDING
    pixel_to_value_cache: dict = field(default_factory=dict)  # 最近一次校验映射
    reference_page_ticks: dict[str, tuple[float, float]] = field(default_factory=dict)
    calibration_evidence: dict = field(default_factory=dict)
    draft_ticks: list[AxisTick] = field(default_factory=list)
    table_row_order: list[str] = field(default_factory=list)
    table_columns: list[dict] = field(default_factory=list)
    deleted_table_fields: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        references = {t.tick_id: list(self.reference_page_ticks[t.tick_id])
                      for t in self.ticks if t.tick_id in self.reference_page_ticks}
        manual_fields = {t.tick_id: list(t.manual_fields) for t in self.ticks if t.manual_fields is not None}
        return {
            "group_id": self.group_id, "role": self.role, "side": self.side,
            "label": self.label, "unit": self.unit,
            "ticks": [t.to_dict() for t in self.ticks],
            "tick_color": list(self.tick_color) if self.tick_color else None,
            "model_type": self.model_type, "model_params": self.model_params,
            **({"manual_model_type": self.manual_model_type}
               if self.manual_model_type else {}),
            **({"calibration_cleared": True} if self.calibration_cleared else {}),
            "fit_error": self.fit_error, "confidence": self.confidence,
            "review_state": self.review_state,
            "pixel_to_value_cache": self.pixel_to_value_cache,
            **({"reference_page_ticks": references} if references else {}),
            **({"calibration_evidence": deepcopy(self.calibration_evidence)} if self.calibration_evidence else {}),
            **({"manual_tick_fields": manual_fields} if manual_fields else {}),
            **({"draft_ticks": [t.to_dict() for t in self.draft_ticks]} if self.draft_ticks else {}),
            **({"table_row_order": list(self.table_row_order)} if self.table_row_order else {}),
            **({"table_columns": deepcopy(self.table_columns)} if self.table_columns else {}),
            **({"deleted_table_fields": list(self.deleted_table_fields)} if self.deleted_table_fields else {}),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "AxisGroup":
        group = cls(
            group_id=data["group_id"], role=data.get("role", "y"),
            side=data.get("side", "left"), label=data.get("label", ""),
            unit=data.get("unit", ""),
            tick_color=tuple(data["tick_color"]) if data.get("tick_color") else None,
            model_type=data.get("model_type", "linear"),
            manual_model_type=data.get("manual_model_type", ""),
            calibration_cleared=data.get("calibration_cleared", False),
            model_params=data.get("model_params", {}),
            fit_error=data.get("fit_error", {}),
            confidence=data.get("confidence", 0),
            review_state=data.get("review_state", ReviewState.PENDING),
            pixel_to_value_cache=data.get("pixel_to_value_cache", {}),
            reference_page_ticks={k: tuple(v) for k,v in data.get("reference_page_ticks", {}).items()},
            calibration_evidence=deepcopy(data.get("calibration_evidence", {})),
            draft_ticks=[AxisTick.from_dict(t) for t in data.get("draft_ticks", [])],
            table_row_order=list(data.get("table_row_order", [])),
            table_columns=deepcopy(data.get("table_columns", [])),
            deleted_table_fields=list(data.get("deleted_table_fields", [])),
        )
        group.ticks = [AxisTick.from_dict(t) for t in data.get("ticks", [])]
        for t in group.ticks:
            t.manual_fields = data.get("manual_tick_fields", {}).get(t.tick_id)
        return group


# ====================================================================== 数据点

@dataclass
class DataPoint:
    """一个数据点：像素（panel analysis 坐标）为真值源，数值经 AxisGroup 计算。"""

    point_id: str = field(default_factory=lambda: _uid("pt"))
    pixel_x: float = 0.0
    pixel_y: float = 0.0
    x_value: Optional[float] = None
    y_value: Optional[float] = None
    error: Optional[float] = None
    error_upper: Optional[float] = None
    error_lower: Optional[float] = None
    error_pixel_upper: Optional[float] = None   # 误差棒上端像素（重算用）
    error_pixel_lower: Optional[float] = None
    confidence: float = 0.0
    review_state: str = ReviewState.PENDING
    source: str = "auto"                  # auto | manual
    original_y_value: Optional[float] = None    # 机器原始值（人工修正不覆盖，第三十九节）
    correction_reason: str = ""
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "point_id": self.point_id, "pixel_x": self.pixel_x, "pixel_y": self.pixel_y,
            "x_value": self.x_value, "y_value": self.y_value,
            "error": self.error, "error_upper": self.error_upper, "error_lower": self.error_lower,
            "error_pixel_upper": self.error_pixel_upper, "error_pixel_lower": self.error_pixel_lower,
            "confidence": self.confidence, "review_state": self.review_state,
            "source": self.source, "original_y_value": self.original_y_value,
            "correction_reason": self.correction_reason, "extra": self.extra,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "DataPoint":
        return cls(**data)


@dataclass
class Series:
    """数据系列（显式关联 Y 轴组，第十五节）。"""

    series_id: str = field(default_factory=lambda: _uid("ser"))
    name: str = "Unknown Series"
    axis_group_id: str = ""               # 关联的 Y 轴组
    color_bgr: Optional[tuple[int, int, int]] = None
    marker_shape: str = ""
    points: list[DataPoint] = field(default_factory=list)
    review_state: str = ReviewState.PENDING

    def to_dict(self) -> dict:
        return {
            "series_id": self.series_id, "name": self.name,
            "axis_group_id": self.axis_group_id,
            "color_bgr": list(self.color_bgr) if self.color_bgr else None,
            "marker_shape": self.marker_shape,
            "points": [p.to_dict() for p in self.points],
            "review_state": self.review_state,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Series":
        series = cls(
            series_id=data["series_id"], name=data.get("name", ""),
            axis_group_id=data.get("axis_group_id", ""),
            color_bgr=tuple(data["color_bgr"]) if data.get("color_bgr") else None,
            marker_shape=data.get("marker_shape", ""),
            review_state=data.get("review_state", ReviewState.PENDING),
        )
        series.points = [DataPoint.from_dict(p) for p in data.get("points", [])]
        return series


# ====================================================================== 工程

@dataclass
class WorkbenchProject:
    """工程 = 文档 + 目标集合 + 全部校核状态（P10 持久化单位）。"""

    document_path: str = ""
    document_hash: str = ""
    source_document_name: str = ""
    source_document_bytes: Optional[bytes] = field(default=None, repr=False, compare=False)
    mode: str = "SEMI_AUTO"               # AUTO | SEMI_AUTO | MANUAL_ASSISTED
    targets: list[ExtractionTarget] = field(default_factory=list)
    corrections_log: list[dict] = field(default_factory=list)
    operation_history: dict = field(default_factory=dict)
    llm_usage: list[dict] = field(default_factory=list)
    vlm_cache: dict = field(default_factory=dict)   # 【V4】工程级 VLM 响应缓存（key→响应）
    view_state: dict = field(default_factory=dict)
    export_overrides: dict = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    # Archive resources and format metadata are stored outside the JSON history.
    rendered_pdf_bytes: Optional[bytes] = field(default=None, repr=False, compare=False)
    snapshot_version: int = field(default=0, repr=False, compare=False)

    def to_dict(self) -> dict:
        return {
            "document_path": self.document_path, "document_hash": self.document_hash,
            "source_document_name": self.source_document_name,
            "mode": self.mode,
            "targets": [t.to_dict() for t in self.targets],
            "corrections_log": self.corrections_log,
            "operation_history": self.operation_history,
            "llm_usage": self.llm_usage,
            "vlm_cache": self.vlm_cache,
            "view_state": self.view_state,
            "export_overrides": self.export_overrides,
            "created_at": self.created_at, "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "WorkbenchProject":
        project = cls(
            document_path=data.get("document_path", ""),
            document_hash=data.get("document_hash", ""),
            source_document_name=data.get("source_document_name", ""),
            mode=data.get("mode", "SEMI_AUTO"),
            corrections_log=data.get("corrections_log", []),
            operation_history=data.get("operation_history", {}),
            llm_usage=data.get("llm_usage", []),
            vlm_cache=data.get("vlm_cache", {}) or {},
            view_state=data.get("view_state", {}) or {},
            export_overrides=data.get("export_overrides", {}) or {},
            created_at=data.get("created_at", time.time()),
            updated_at=data.get("updated_at", time.time()),
        )
        project.targets = [ExtractionTarget.from_dict(t) for t in data.get("targets", [])]
        return project
