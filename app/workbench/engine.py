"""Workflow Engine（P5-P7 编排）：GUI 与算法层的唯一通道（第四十五节）。

职责（全部无 LLM 依赖——LLM 仅在语义增强入口显式调用，见 llm_audit）：
- 文档加载 / 自动发现目标（AUTO 入口）
- 人工框选建目标（MANUAL 入口）+ 高 DPI 重渲染 crop
- 目标分析：OCR → Panel → 轴组（含双 Y）→ Series → Points
- 定标重拟合 / 点重算 / 校验
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Optional

from pathlib import Path as _Path
import numpy as np

from ..axes.axis_detector import AxisDetector
from ..axes.axis_model import AxisType
from ..axes.tick_detector import (exclude_boundary_reset_ticks, items_to_ticks,
                                  merge_multilevel_time_ticks, select_y_tick_items)
from ..charts.line_chart_parser import LineChartParser
from ..core.logger import get_logger
from ..core.task_feedback import TaskCancelled, begin_commit, data_step, progress_checkpoint
from ..detection.page_analyzer import PageAnalyzer
from ..detection.caption_detector import TextItem, to_text_items
from ..io.document import DEFAULT_ANALYSIS_DPI, Document
from ..legends.legend_detector import LegendDetector, LegendParser
from ..markers.marker_tracker import MarkerTracker
from ..models.schemas import BBox, Region, RegionKind
from ..ocr.ocr_result import OCRPageResult
from ..reconstruction.coordinate_mapper import CoordinateMapper
from .models import (AxisGroup, AxisTick, CropTransform, DataPoint,
                     ExtractionTarget, Panel, ReviewState, SelectionMethod, Series)
from .recalc import RecalcEngine, axis_model_of

logger = get_logger("workbench.engine")


class PointExtractionUnavailable(ValueError):
    """The requested detector could not start with the current crop or axes."""


class NoPointCandidates(ValueError):
    """The detector ran successfully and returned no usable candidates."""


class WorkbenchEngine:
    def __init__(self, ocr_provider=None) -> None:
        self._ocr_provider = ocr_provider
        self._ocr_engine = None
        self._paper_labels = {}
        self.document: Optional[Document] = None
        self.recalc = RecalcEngine()
        self._axis_detector = AxisDetector()
        self._line_parser = LineChartParser()
        self._tracker = MarkerTracker()
        self._semantic_filter = None   # 【M7 #2】词行语义过滤（默认关闭）
        self._layout_hint = None        # 【M7 #4】布局方向语义（默认关闭）

    # ------------------------------------------------------------------ 文档

    def load_document(self, path) -> Document:
        self._paper_labels.clear()
        self.document = Document(path)
        # 【E4】文档级 caption 普查（字号门控+序号校验 → 身份登记表）；
        # 【E3↑】高亮注释提取（schema 输入优先级首位）——失败不影响打开
        try:
            from .caption_registry import CaptionRegistry
            self.caption_registry = CaptionRegistry.scan(self.document)
        except Exception:
            logger.exception("caption 登记表扫描失败（图号身份降级为未确认）")
            self.caption_registry = None
        try:
            from .figure_schema import extract_highlights
            self.highlight_texts = extract_highlights(self.document)
        except Exception:
            self.highlight_texts = []
        return self.document

    # ------------------------------------------------------------------ 目标入口 A：人工框选

    def create_manual_target(self, page_no: int, bbox_pt, kind: str = "chart") -> ExtractionTarget:
        """用户框选 → MANUAL 目标（只处理该区域，第四/五节）+【E4】身份匹配。"""
        target = ExtractionTarget(
            page_no=page_no, bbox_pt=tuple(float(v) for v in bbox_pt),
            kind=kind, selection_method=SelectionMethod.MANUAL,
        )
        self._match_figure_identity(target)
        self._build_analysis_image(target)
        return target

    def _match_figure_identity(self, target: ExtractionTarget) -> None:
        """【E4】框选目标 ↔ caption 登记表空间匹配：图找下方最近 caption、
        表找上方最近；匹配不上保持空身份（GUI 下拉让用户选——绝不猜）。"""
        registry = getattr(self, "caption_registry", None)
        if registry is None or not registry.entries:
            return
        entry = registry.match(target.page_no, target.bbox_pt, target.kind)
        if entry is not None:
            target.figure_no = entry.figure_no
            target.caption = entry.text

    def initialize_manual_target(self, target: ExtractionTarget) -> ExtractionTarget:
        """Create empty editable structure without OCR, inference or numeric data."""
        if target.extraction_mode != "manual" or target.kind != "chart":
            raise ValueError("请选择新的人工取点目标；已有自动目标不能在此转换")
        if target.panels or target.table_cells:
            raise ValueError("目标已有内容，请继续编辑或重新框选，不能覆盖初始化")
        image = self.get_analysis_image(target)
        if image is None:
            raise ValueError("目标无图像，请返回原文重新框选")
        height, width = image.shape[:2]
        self.add_manual_panel(target, (0, 0, width, height), "a")
        return target

    def _manual_panel_bounds(self, target: ExtractionTarget, bounds) -> tuple:
        from .manual_stages import is_manual
        if target.kind != 'chart':
            raise ValueError("表格不使用子图定标，请在原文框选图表")
        image = self.get_analysis_image(target)
        if image is None:
            raise ValueError("目标无图像，无法确定子图范围，请重新框选")
        try:
            box = tuple(float(value) for value in bounds)
        except (TypeError, ValueError) as exc:
            raise ValueError("子图范围必须是四个有效坐标") from exc
        height, width = image.shape[:2]
        if (len(box) != 4 or not all(np.isfinite(value) for value in box)
                or not 0 <= box[0] < box[2] <= width
                or not 0 <= box[1] < box[3] <= height):
            raise ValueError("子图范围无效或超出框选图像，请重新框选子图")
        return box

    def add_manual_panel(self, target: ExtractionTarget, bbox_analysis,
                         label: str, *, rescue=False) -> Panel:
        """Add geometry in the target's existing image frame; never infer axes."""
        box = self._manual_panel_bounds(target, bbox_analysis)
        x_group = AxisGroup(role="x", side="bottom", manual_model_type="linear")
        y_group = AxisGroup(role="y", side="left", manual_model_type="linear")
        panel = Panel(label=label.strip() or str(len(target.panels) + 1),
                      bbox_analysis=box, isolation_bbox=box, plot_bbox_analysis=box,
                      calibration_mode='auto', point_mode='auto', points_need_reextract=True,
                      axis_groups=[x_group, y_group],
                      series=[Series(name="系列 1", axis_group_id=y_group.group_id)])
        if rescue:
            for group in panel.axis_groups:
                group.manual_model_type = None
            panel.collection['single_panel_rescue'] = True
            panel.collection['range_reextract_pending'] = True
            panel.plot_bbox_analysis = None
        target.panels.append(panel)
        return panel

    def calibrate_added_panel(self, target, panel):
        """Analyze only the explicitly selected new region, retaining all other panels."""
        from copy import deepcopy
        if panel.collection.get('unresolved_multi_panel'):
            raise ValueError('当前范围包含多个坐标系，请先框选单个子图。')
        if any(s.points for s in panel.series) or any(g.ticks for g in panel.axis_groups):
            raise ValueError('自动识别刻度仅用于空组；已有刻度请使用模型重新定标或人工修改。')
        original_axes = deepcopy(panel.axis_groups)
        original_series = deepcopy(panel.series)
        from .manual_stages import axis_slot, ensure_axes
        image = self.get_analysis_image(target)
        if image is None:
            raise ValueError('无法读取图像，请重新打开工程')
        items = self._pdf_text_items(target, 0, 0, image.shape[1], image.shape[0])
        if not items or len(items) < 3:
            items = _items_to_text(self._ocr_page(image, target.page_no))
        panel.axis_groups = []
        panel.series = []
        self._analyze_panel(image, items, BBox(*panel.bbox_analysis), panel, None,
                            target=target, extract_points=False)
        # The selected region includes tick labels for calibration; object
        # extraction must use the measured plot interior, not those labels.
        if not panel.collection.get('panel_reframe'):
            panel.isolation_bbox = panel.plot_bbox_analysis
        removed = panel.collection.get('removed_axis_slots', {})
        if removed:
            panel.axis_groups[:] = [g for g in panel.axis_groups if axis_slot(g.role, g.side) not in removed]
        ensure_axes(panel)
        for old in original_axes:
            group = next((g for g in panel.axis_groups if (g.role, g.side) == (old.role, old.side)), None)
            if group is None:
                raise ValueError('自动识别未保留已有轴，请使用模型重新定标或人工补刻度。')
            if old.manual_model_type and group.ticks and group.model_type != old.manual_model_type:
                raise ValueError('自动识别与已指定的轴类型冲突，原设置已保留。')
            group.group_id = old.group_id
            group.manual_model_type = old.manual_model_type
            group.label = old.label or group.label
            group.unit = old.unit or group.unit
        y_axis = panel.group('y')
        panel.series = original_series or [Series(name='系列 1', axis_group_id=y_axis.group_id if y_axis else '')]
        panel.points_need_reextract = True
        panel.calibration_mode = 'auto'

    def update_manual_panel_bounds(self, target: ExtractionTarget, panel: Panel,
                                   bbox_analysis) -> None:
        """Change geometry in place; retain every calibration and point record."""
        if not any(item is panel for item in target.panels):
            raise ValueError("子图不属于当前目标，无法修改范围")
        box = self._manual_panel_bounds(target, bbox_analysis)
        if panel.collection.get('unresolved_multi_panel') and box == tuple(panel.bbox_analysis):
            raise ValueError('请在整图内框选一个独立子图，再确认范围。')
        outside = [point.point_id for series in panel.series for point in series.points
                   if not (box[0] <= point.pixel_x <= box[2]
                           and box[1] <= point.pixel_y <= box[3])]
        panel.bbox_analysis = panel.isolation_bbox = panel.plot_bbox_analysis = box
        panel.collection.pop("raster_bar_chart", None)
        panel.collection.pop('needs_region', None)
        panel.collection.pop('unresolved_multi_panel', None)
        panel.collection['point_region_evidence'] = dict(source='manual', bbox=list(box))
        panel.points_need_reextract = True
        panel.warnings = [warning for warning in panel.warnings
                          if warning.get("code") not in ("MANUAL_POINTS_OUTSIDE_PANEL", "MULTI_PANEL_LAYOUT_PENDING")]
        if outside:
            panel.warnings.append({
                "code": "MANUAL_POINTS_OUTSIDE_PANEL", "level": "WARNING",
                "message": f"新子图范围外有 {len(outside)} 个点，数据已保留，请核对范围或点归属",
                "point_ids": outside,
            })

    def reframe_panel(self, target: ExtractionTarget, panel: Panel, bounds) -> bool:
        """Move the current panel and its extraction ROI within the full target image."""
        from .panel_reframe import prepare_reframe
        if not any(item is panel for item in target.panels):
            raise ValueError('子图不属于当前目标，无法修改范围。')
        transform = target.transform
        if transform and (transform.page_no != target.page_no or transform.dpi != target.analysis_dpi
                          or tuple(transform.bbox_pt) != tuple(target.bbox_pt)):
            raise ValueError('原图坐标已改变，请重新打开当前目标后框选。')
        box = self._manual_panel_bounds(target, bounds)
        # QRectF stores width/height; its right/bottom edges can round by one ULP.
        rounding = np.spacing(max(box))
        if all(saved is not None and np.allclose(saved, box, rtol=0, atol=rounding)
               for saved in (panel.bbox_analysis, panel.isolation_bbox)):
            return False
        frame, collection, warnings = prepare_reframe(target, panel, box)
        panel.bbox_analysis = panel.isolation_bbox = box
        panel.plot_bbox_analysis = frame
        panel.collection, panel.warnings = collection, warnings
        panel.points_need_reextract = True
        return True

    def confirm_panel_region(self, target, panel, bounds, *, isolation_only=False):
        """Commit geometry only. Calibration and extraction are separate gestures."""
        box = self._manual_panel_bounds(target, bounds)
        if not any(p is panel for p in target.panels):
            raise ValueError('子图不属于当前目标。')
        from .calibration_adoption import needs_point_region
        if not isolation_only and needs_point_region(panel, target):
            self.update_manual_panel_bounds(target, panel, box)
        else:
            outer = panel.bbox_analysis
            if not (outer[0] <= box[0] < box[2] <= outer[2] and outer[1] <= box[1] < box[3] <= outer[3]):
                raise ValueError('取点范围超出当前子图；需要独立坐标系时请使用“框选单个子图”。')
            if (panel.isolation_bbox is not None and tuple(panel.isolation_bbox) == box
                    and panel.collection.get('point_region_evidence',{}).get('source') == 'manual'):
                return
            panel.isolation_bbox = box
        panel.collection.pop("raster_bar_chart", None)
        panel.collection['point_region_evidence'] = dict(source='manual', bbox=list(box))
        outside = [p.point_id for s in panel.series for p in s.points
                   if not (box[0] <= p.pixel_x <= box[2] and box[1] <= p.pixel_y <= box[3])]
        panel.warnings = [w for w in panel.warnings if w.get('code') != 'RANGE_POINTS_RETAINED']
        if outside:
            panel.warnings.append(dict(code='RANGE_POINTS_RETAINED', level='WARNING', point_ids=outside,
                message=f'范围外的 {len(outside)} 个已有点已保留；请核对范围与归属。'))
        panel.collection['range_reextract_pending'] = True

    def begin_collection_in_region(self, target, origin, bounds):
        """Build the next group on a detached owner before publishing its geometry."""
        from copy import copy, deepcopy
        from .collection import begin_collection

        if not any(panel is origin for panel in target.panels):
            raise ValueError('原采集组已改变，请重新开始新一组定标。')
        staged = copy(target)
        staged.panels = list(target.panels)
        staged.selected_panel_ids = list(target.selected_panel_ids)
        staged.figure_schema = deepcopy(target.figure_schema)
        new = begin_collection(staged, origin, ('x', 'y'), explicit=True)
        new.warnings.clear()
        new.significance_marks.clear()
        for axis in new.axis_groups:
            axis.reference_page_ticks.clear()
            axis.calibration_evidence.clear()
        self.confirm_panel_region(staged, new, bounds)
        target.panels.append(new)
        target.selected_panel_ids = staged.selected_panel_ids
        target.figure_schema = staged.figure_schema
        return new

    def extract_panel_range(self, target, panel):
        """Explicit extraction in a confirmed ROI, staged before any live writes."""
        from copy import copy, deepcopy
        from .manual_stages import is_manual
        from .recalc import point_calibration_error
        if is_manual(target, panel, 'points'):
            raise PointExtractionUnavailable('当前为人工取点，请先明确切换为自动取点。')
        reason = point_calibration_error(panel)
        if reason:
            raise PointExtractionUnavailable(reason)
        image = self.get_analysis_image(target)
        if image is None:
            raise PointExtractionUnavailable('无法读取当前子图原图。')
        candidate = deepcopy(panel)
        working = copy(target)
        working.figure_schema = deepcopy(target.figure_schema)
        explicit = {'allow_emptied': True} if panel.collection.get('points_user_emptied') else {}
        result = self._reextract_panel(working, candidate, image, **explicit)
        if result is None:
            raise PointExtractionUnavailable('取点未启动，请核对 X/Y 定标和已确认的裁剪范围。')
        if not result:
            raise NoPointCandidates('新范围内未提取到可靠候选，已保留确认范围和原有数据。')
        stats = self._postprocess_extracted(panel, candidate)
        panel.series, panel.warnings = candidate.series, candidate.warnings
        self._copy_point_extraction_evidence(panel, candidate)
        panel.plot_bbox_analysis = candidate.plot_bbox_analysis
        panel.points_need_reextract = False
        panel.collection.pop('range_reextract_pending', None)
        target.chart_type, target.figure_schema = working.chart_type, working.figure_schema
        return stats

    def _postprocess_extracted(self, panel, candidate):
        from copy import deepcopy
        from .calibration_adoption import protected_series
        from .v4_pipeline import post_process_panel
        report = candidate.collection.get('last_point_extraction')
        if report and report.get('conflicts') and report.get('adopted') == 0:
            locked = panel.series
        else:
            locked = [s for s in panel.series if protected_series(s)]
        ids = {s.series_id for s in locked}
        candidate.series = [s for s in candidate.series if s.series_id not in ids]
        stats = post_process_panel(candidate, engine=self)
        if report is not None:
            report['adopted'] = sum(len(s.points) for s in candidate.series)
        candidate.series.extend(deepcopy(locked))
        return stats

    # ------------------------------------------------------------------ 目标入口 B：自动发现

    def auto_discover(self, page_no: int) -> list[ExtractionTarget]:
        """机器自动 Figure/Table 发现（未框选时才调用，第四节）。"""
        if self.document is None:
            return []
        from ..io.pdf_loader import PDFLoader

        loader = PDFLoader(target_dpi=120)
        pages = loader.load(self.document._pdf_path)
        page = next((p for p in pages if p.page_number == page_no), None)
        if page is None:
            return []
        ocr = self._ocr_page(page.image, page_no)
        analysis = data_step(PageAnalyzer().analyze, page, ocr)
        scale = 120 / 72.0  # 发现用渲染 dpi → page pt

        targets = []
        for region in analysis.regions:
            if region.kind not in (RegionKind.FIGURE, RegionKind.TABLE):
                continue
            bbox_pt = (region.bbox.x1 / scale, region.bbox.y1 / scale,
                       region.bbox.x2 / scale, region.bbox.y2 / scale)
            target = ExtractionTarget(
                page_no=page_no, bbox_pt=bbox_pt,
                kind="table" if region.kind == RegionKind.TABLE else "chart",
                selection_method=SelectionMethod.AUTO,
                auto_confidence=region.confidence,
                auto_evidence=list(region.evidence),
                source_dpi=120,
                caption=_caption_text(ocr, region),
            )
            targets.append(target)
        logger.info("自动发现: 第 %d 页 %d 个目标", page_no, len(targets))
        return targets

    # ------------------------------------------------------------------ 分析（框选/选定后）

    def analyze_target(self, target: ExtractionTarget,
                       semantic_filter=None,
                       layout_hint=None) -> ExtractionTarget:
        """目标 → 高 DPI crop → OCR → Panel/轴组/系列/点。
        【T1】表格目标（kind="table"）：文本层词几何聚类还原单元格矩阵，
        数值直读文字层（不经 LLM、不经像素换算），不走图表分析链路。

        semantic_filter（【M7 #2】）：可选 callable(list[TextItem]) → list，
        词行语义过滤（LLM 判刻度/图注/图例角色，非刻度行剔除）。引擎零 LLM
        依赖——不注入=行为与现状逐字节一致（Bhatia 几何判据两次回滚的教训：
        语义层只经显式注入生效，失败时过滤器原样返回）。
        layout_hint（【M7 #4】）：可选 callable(payload) → {share_x, share_y,
        layout}——布局方向语义（用户钦点方案），供切分/共享轴继承方向决策；
        同样只注入生效。
        """
        if target.extraction_mode == "manual":
            return target
        self._semantic_filter = semantic_filter
        self._layout_hint = layout_hint
        if target.kind == "table":
            # Loading or inspecting an existing grid must preserve saved edits.
            # A deliberate re-read uses _extract_table_cells on a candidate.
            if not target.table_cells and not target.empty_table_rows:
                self._extract_table_cells(target)
            target.chart_type = "table"
            return target
        image = self._build_analysis_image(target)
        ocr_result = self._ocr_page(image, target.page_no)

        items = _items_to_text(ocr_result)
        self._pattern_legends(target, image, items)
        # 显式语义预处理也必须覆盖全局词源：panel 标题和共享标签均消费它。
        if semantic_filter is not None and items:
            try:
                items = semantic_filter(items)
            except Exception:
                logger.exception("全局词语义预处理失败——保持原词")
        from .native_panel_grid import independent_native_panels
        observed_panels = independent_native_panels(self, target, items, image)
        if observed_panels:
            from .point_rows import initial_sort
            for panel in observed_panels:
                initial_sort(panel, target=target)
            target.panels = observed_panels
            target.selected_panel_ids = [p.panel_id for p in observed_panels]
            return target
        axis_detection = self._axis_detector.detect(image, items, BBox(0, 0, image.shape[1], image.shape[0]))
        # 【M4-7】标签网格证据（提前计算，双消费：①轴检失败时不早退；
        # ②柱布局直通豁免——柱图防误切直通会挡住多子图柱图的标签切分，
        # connected+bar 组合实测全灭根因）
        _pitems_probe = None
        try:
            from ..v3.panel_seg import _panel_label_grid
            _pitems_probe = self._pdf_text_items(
                target, 0, 0, image.shape[1], image.shape[0])
            has_label_grid = bool(
                _panel_label_grid(_pitems_probe or [], image.shape[1], image.shape[0]))
        except Exception:
            has_label_grid = False
        # 【位图多子图证据】框内 ≥2 张大嵌入位图（提前算：早退判断+柱保护
        # 让位共用——Bhatia p5 型位图条带布局的切分铁证）
        _bitmap_multi = bool(self._large_bitmap_rects(target))
        from .shared_bitmap_grid import pending_layout, shared_bitmap_grid
        raster_grid = None
        if not target.no_split and not _pitems_probe:
            raster_grid = shared_bitmap_grid(image, items)
        multi_hint = target.classified_multi_panel and not target.no_split
        owned_grid = raster_grid is not None and (raster_grid.verified or bool(raster_grid.independently_marked_frames()))
        from ..v3.panel_seg import independent_xy_frames
        independent_frames = (independent_xy_frames(image, items)
                              if not getattr(target, "no_split", False) else [])
        measured_grid = []
        native_grid = None
        if not target.no_split and not _bitmap_multi:
            native_grid = self._split_pdf_grid_by_spines(target, image)
            if native_grid:
                measured_grid = self._verified_grid_regions(target, image, native_grid)
            elif not independent_frames:
                measured_grid = self._separate_native_bar_regions(target,image)
        single_raster = (raster_grid is not None and not owned_grid and not has_label_grid
                         and not _bitmap_multi and not independent_frames and not native_grid and not measured_grid)
        from .panel_identity import hinted_layout
        lettered = (hinted_layout(image,items,target.caption,multi_hint,independent_frames) if not
                    (target.no_split or owned_grid or measured_grid or native_grid or _bitmap_multi) else [])
        if multi_hint and single_raster and not lettered:
            return pending_layout(target, image.shape[1], image.shape[0])

        if axis_detection.x_axis_y is None:
            # 【M4-2】多子图整图框选时轴检测常失败（共享轴只在底行/左列，
            # 整图无通长 X 轴线）——此前直接单 panel 早退，r3x3 档全灭的
            # 真根因。panel 标签网格证据（(a)(b)(c)…）存在时继续走切分
            # 流程（切出的子图各自局部建轴），无标签才维持早退。
            if not has_label_grid and not _bitmap_multi and not independent_frames and not measured_grid and not owned_grid and not lettered:
                if multi_hint:
                    return pending_layout(target, image.shape[1], image.shape[0])
                target.panels = [Panel(label="main", bbox_analysis=(0, 0, image.shape[1], image.shape[0]))]
                target.panels[0].warnings.append({"code": "AXIS_NOT_FOUND", "level": "WARNING",
                                                  "message": "未检测到坐标轴（可人工框选更精确区域重试）"})
                return target

        # Panel：先尝试子图切割；单图则整幅为一个 panel
        region_full = BBox(0, 0, image.shape[1], image.shape[0])
        graphic_regions = self._pdf_graphic_regions(target)
        sub_regions = [region_full]
        _bitmap_regions: list = []   # 位图矩形切分区（这些 panel 是真子图）
        # 【位图矩形切分】出版商常把多子图各自嵌成一张位图（Bhatia p5 型：
        # 3 条位图带夹文本层图注——空白谷被图注挡死、标签只有 (a)(b)(c) 3 个
        # 不够 4 个门槛）。位图 rect 本身是最强切分证据：框内 ≥2 张大位图
        # （各 ≥15% 框面积、互不重叠）→ 沿位图边界切
        try:
            if len(sub_regions) <= 1 and not getattr(target, "no_split", False):
                kept = self._large_bitmap_rects(target)
                if kept:
                    scale = target.transform.scale if target.transform else 4.0
                    clip = (target.transform.clip_pt or target.transform.bbox_pt)                         if target.transform else (target.bbox_pt[0], target.bbox_pt[1])
                    regions = []
                    for ix1, iy1, ix2, iy2 in sorted(kept, key=lambda r: (r[1], r[0])):
                        regions.append(BBox(
                            x1=max(0.0, (ix1 - clip[0]) * scale),
                            y1=max(0.0, (iy1 - clip[1]) * scale),
                            x2=min(image.shape[1], (ix2 - clip[0]) * scale),
                            y2=min(image.shape[0], (iy2 - clip[1]) * scale)))
                    if all(r.width > 40 and r.height > 30 for r in regions):
                        sub_regions = regions
                        grid_used = True
                        _bitmap_regions = list(regions)
                        logger.info("位图矩形切分：%d 张嵌入图", len(regions))
        except Exception:
            logger.exception("位图矩形切分失败，回退空白切分")

        from ..charts.multipanel_parser import detect_panel_labels, split_panels_by_whitespace

        labels = detect_panel_labels(items)
        # 【方案 1 备注】marker 分布带切分（_split_plot_bands，未接线）曾试作
        # 前置层：Alonso 2×2 稳，但合成图两系列 y 分离被腰斩、Chaudhary 密集
        # 散点过切（9/16 panel）——按"不破坏已验证场景"回退。装饰带（图例/
        # 图名）不产 panel 的目标由碎片过滤 + 共享轴继承已达成同等效果。
        # 1+1 空白切分总是尝试（无 (a)(b) 标签的 2x2 布局也要分象限）；
        # 【P4 修复】矢量柱状图禁用空白谷与脊线切分——柱群间隙会被空白谷
        # 误切、柱边/单图全框线会干扰脊线判据（实测均切碎），柱图以整框
        # 单 panel 直通（单子图框选即得 X 类别+柱顶值；多子图逐个框选）
        # 【M4 两级框选禁止条款】用户声明"这是子图"（no_split）——跳过
        # 空白/网格/标签/脊线全部切分，整框单 panel 直通（禁止对已声明
        # 子图的框选再做 Panel Detection）
        # 【批2·项1】柱结构证据（≥3 根宽度同质+底对齐+下半部——与数量无关，
        # 替换 V2 的 ≥8 魔法数字：<8 柱无标签图曾掉进空白谷误切）
        _bar_struct = False
        try:
            from ..charts.bar_structure import bar_structure_evidence
            _bar_struct = bar_structure_evidence(image)
        except Exception:
            _bar_struct = False
        _is_bar_like = self._count_vector_bars(target) >= 3 or _bar_struct
        # Native row junctions retain the complete data rows and their labels.
        # Whitespace can split those labels into a separate band at higher DPI.
        # Explicit single-panel selections, bitmap rectangles and label grids
        # keep their existing priority over this geometric evidence.
        bar_layout = (_is_bar_like and not has_label_grid and not _bitmap_multi
                      and native_grid is None and not independent_frames) or getattr(target, "no_split", False)
        independent_regions_used = False
        if lettered:
            sub_regions = [BBox(*row.region) for row in lettered]
            grid_used = True
        elif owned_grid:
            grid_used = True
        elif measured_grid:
            sub_regions = [region for region,frame in measured_grid]
            grid_used = True
        elif independent_frames and len(sub_regions) <= 1 and not native_grid and not has_label_grid:
            stacked = independent_frames[1].y1 > independent_frames[0].y2
            cuts = [0.0]
            for a, b in zip(independent_frames, independent_frames[1:]):
                if stacked:
                    # Each complete X-label row belongs to the preceding plot.
                    labels_bottom = [i.bbox.y2 for i in items if a.y2 <= i.bbox.y1
                                     and i.bbox.y2 < b.y1 and a.x1 <= i.bbox.center.x <= a.x2
                                     and i.bbox.y1 <= a.y2+.12*a.height]
                    bottom = max(labels_bottom, default=a.y2)
                    cuts.append(float(int((bottom+b.y1)/2)))
                    continue
                # Leave the next plot's title and Y labels with that coordinate system.
                labels_left = [i.bbox.x1 for i in items if a.x2 < i.bbox.x1 < b.x1]
                next_left = min(labels_left, default=b.x1-.04*image.shape[1])
                cuts.append(float(int((a.x2+max(a.x2,next_left))/2)))
            cuts.append(float(image.shape[0] if stacked else image.shape[1]))
            sub_regions = ([BBox(0,top,image.shape[1],bottom) for top,bottom in zip(cuts,cuts[1:])]
                           if stacked else [BBox(left,0,right,image.shape[0]) for left,right in zip(cuts,cuts[1:])])
            grid_used = True
            independent_regions_used = True
        elif bar_layout or single_raster:
            sub_regions = [region_full]
            grid_used = True   # 跳过下方 grid 与列切分
        elif _is_bar_like and has_label_grid:
            # 【M4-7】多子图柱图（标签证据豁免直通）：标签直通切分——空白
            # 切分会碎切柱间隙（connected+bar 实测 1→14 过切），标签切线是
            # 唯一可靠边界（每子图一个标签）
            try:
                from ..v3.panel_seg import segment_panels
                seg = segment_panels(image, region_full, _pitems_probe)
                sub_regions = list(seg.regions) if seg and len(seg.regions) > 1 else [region_full]
                grid_used = True
                logger.info("多子图柱图标签直通切分：%d 区", len(sub_regions))
            except Exception:
                sub_regions = [region_full]
                grid_used = True
        elif native_grid:
            sub_regions = native_grid
            grid_used = True
        elif len(sub_regions) <= 1:
            # 【位图矩形切分】已在上方出区时不重切（else 无条件覆盖曾把
            # 位图 2 区打回单区——Bhatia 实测三连覆盖坑）
            sub_regions = split_panels_by_whitespace(
                image, region_full, graphic_regions=graphic_regions)
            grid_used = False
        # 【V3-M4 复接（带轴重复校验）】兜底位：旧链 whitespace/grid 切分
        # 失败（单区）且非柱布局时启用结构化分割（轴线+密度+**刻度标签
        # 二次校验**——每行底部/每列左侧须有数值标签带，共享轴时标签可在
        # 行界稍下/列界稍左；无刻度证据的切点=子图内部密度谷，合并回退）。
        # 初版无校验曾致 single 85→54% 回归，校验版已验证 single/r2c2 安全
        # 【V3-M4 强证据位复接】仅在 panel 标签网格证据成立（图内 (a)(b)(c)…
        # 连续字母按网格分布——出版多子图标配）时启用结构化分割；密度谷/
        # 线证据单独不触发（曾致 1×2 误切回归——见 M4 二次回滚记录）。
        if not owned_grid and not single_raster and not bar_layout and len(sub_regions) <= 1:
            try:
                from ..v3.panel_seg import _panel_label_grid, segment_panels
                pitems = self._pdf_text_items(target, 0, 0, image.shape[1], image.shape[0])
                if _panel_label_grid(pitems or [], image.shape[1], image.shape[0]):
                    seg = segment_panels(image, region_full, pitems)
                    if seg is not None and len(seg.regions) > 1:
                        sub_regions = seg.regions
                        grid_used = True
                        logger.info("V3 结构化分割（标签网格强证据）：%s",
                                    "; ".join(seg.evidence_log))
            except Exception:
                logger.exception("V3 结构化分割失败，回退空白切分")
        # 【历史】初版无校验的回滚记录见 v3/panel_seg.py 头注与记忆
        if not owned_grid and raster_grid is None and len(sub_regions) == 1 and not getattr(target, "no_split", False):
            # 【P3】连续共享轴网格：行间无空白谷、空白切分切不动时，按行/列
            # 脊线切网格（Chaudhary 3×3、Lyu 共享轴型）
            grid = _split_grid_by_spines(image, region_full)
            if grid:
                sub_regions = grid
                grid_used = True
        if not grid_used:
            # 列切分：行 band 内按竖轴脊配对拆列（图例列会破坏空白谷，脊更稳）
            refined: list[BBox] = []
            for band in sub_regions:
                refined.extend(_split_columns_by_spines(image, band))
            sub_regions = refined or sub_regions
        frame_args = {"plot_frames": independent_frames} if independent_regions_used else {}
        if measured_grid:
            frame_args = {"plot_frames": [frame for region,frame in measured_grid], "native_frames": True}
        if lettered:
            frame_args = {"plot_frames":[BBox(*row.frame) for row in lettered], "printed_panels":lettered}
        if multi_hint and not owned_grid and len(sub_regions) <= 1:
            return pending_layout(target, image.shape[1], image.shape[0])
        panels = (raster_grid.analyze(self, target, image, items) if owned_grid else
                  self._analyze_regions(image, items, sub_regions, axis_detection, labels, target, **frame_args))
        # 【切分纪律】有几个子图就几个 panel：先剔除图例行/空白带碎片
        # （无点且所有轴组 0 刻度），再跑共享轴继承——顺序不能反（先继承
        # 会给碎片灌入刻度，碎片就滤不掉了）
        if not owned_grid:
            panels = self._drop_fragment_panels(target, panels,
                                                keep_bboxes=sub_regions if lettered else _bitmap_regions)
        # 【P3/P6】共享轴网格继承：同列 X（标签在底行/中缝）+ 同行 Y（标签
        # 在首列）；继承成功且尚无点的 panel 立即重跑取点
        if not owned_grid:
            panels = self._inherit_and_refill(target, panels, image)
            if multi_hint and len(panels) <= 1:
                return pending_layout(target, image.shape[1], image.shape[0])
        if independent_regions_used or any(w.get('code') == 'AXIS_TITLE_UNCERTAIN'
                                          for panel in panels for w in panel.warnings):
            from .bitmap_semantics import reconcile_frame_titles
            reconcile_frame_titles(target, panels, self.document)
        if independent_regions_used and target.chart_type == "bar":
            from .bitmap_semantics import shared_external_bar_legend
            styles = shared_external_bar_legend(image, items, independent_frames)
            for panel in panels:
                for series in panel.series:
                    if series.color_bgr is None:
                        continue
                    matches = [s for s in styles if np.linalg.norm(np.array(s['color'])-series.color_bgr) < 45]
                    if len(matches) == 1:
                        series.name = matches[0]['name']
                if styles:
                    panel.warnings.append({"code":"SHARED_BAR_LEGEND", "level":"INFO",
                                           "message":"系列名由全图外侧图例色块匹配", "evidence":styles})
        if not lettered and not owned_grid and not single_raster and not bar_layout and not any(s.points for p in panels for s in p.series):
            # 升级重试：单面板/标签切割无点 → 全谷切割（3+ 纵向堆叠子图等）
            from ..charts.multipanel_parser import split_panels_by_all_valleys

            alt_regions = split_panels_by_all_valleys(
                image, region_full, graphic_regions=graphic_regions)
            if len(alt_regions) > len(sub_regions):
                alt_panels = self._analyze_regions(image, items, alt_regions, axis_detection, [], target)
                if any(s.points for p in alt_panels for s in p.series):
                    # 【修复】fallback 切出的 panel 同样：先滤碎片再继承——
                    # 含图例/图名的框选第一轮失败走 fallback 时，下排 X 的
                    # 继承此前被整体跳过（用户实测"只能定标 Y"即此）
                    alt_panels = self._drop_fragment_panels(
                        target, alt_panels, keep_bboxes=_bitmap_regions)
                    panels = self._inherit_and_refill(target, alt_panels, image)
        if measured_grid:
            for panel in panels:
                self._review_native_grid_axes(panel)
            from ..markers.vector_bar_geometry import apply_stacked_bar_labels
            apply_stacked_bar_labels(self.document._doc[target.page_no-1],target.transform,panels)
        if owned_grid or (len(panels) == 1 and not _pitems_probe
                          and not panels[0].collection.get('unresolved_multi_panel')):
            from .frame_titles import apply_printed_headers
            apply_printed_headers(self, target, image, items, panels)
        from .point_rows import initial_sort
        for panel in panels:
            printed = panel.collection.get('printed_panel_identity', {})
            if printed.get('species'):
                panel.title = printed['species']
            initial_sort(panel, target=target)
        target.panels = panels
        target.selected_panel_ids = [p.panel_id for p in target.panels]
        return target

    def _review_native_grid_axes(self, panel):
        """A measured frame proves ownership of ink, not ambiguous tick bindings."""
        x_axis = panel.group('x')
        if x_axis is None:
            x_axis = AxisGroup(role='x', side='bottom', model_type='unknown')
            panel.axis_groups.insert(0,x_axis)
        reasons = {}
        labels = [tick.text.strip() for tick in x_axis.ticks]
        if len(labels)<2 or (x_axis.model_type == 'category' and len(set(labels)) < len(labels)):
            reasons[x_axis.group_id] = '横轴缺少唯一的位置标签，请核对重复时次及类别。'
        elif x_axis.model_type == 'category' and not x_axis.manual_model_type:
            # OCR may turn a numeric axis into a categorical one because a
            # single printed digit resembles a letter. Keep its text for review.
            from ..axes.tick_ocr import parse_tick
            ambiguous = [label for label in labels if label in {'O', 'o', 'I', 'l'}]
            numeric = [label for label in labels if (parsed := parse_tick(label))
                       and parsed[0] == 'numeric' and label not in ambiguous]
            if ambiguous and len(numeric) >= 2 and len(numeric) + len(ambiguous) == len(labels):
                reasons[x_axis.group_id] = '数值刻度中夹有可能误读的字母，请核对原图并确认横轴类型。'
        ys = [g for g in panel.axis_groups if g.role == 'y']
        left,top,right,bottom = panel.isolation_bbox
        for group in panel.axis_groups:
            if group.model_type == 'linear' and group.model_params:
                model = axis_model_of(group)
                ticks = [t for t in group.ticks if t.pixel is not None and t.value is not None]
                values = [t.value for t in ticks]
                if len(values)>=2 and any(abs(model.pixel_to_value(t.pixel)-t.value) >
                        .035*(max(values)-min(values)) for t in ticks):
                    reasons[group.group_id] = '轴公式与原刻度读数不一致，请核对刻度值及位置。'
            if group.role=='y' and any(t.pixel is not None and not
                    top-.004*(bottom-top)<=t.pixel<=bottom+.004*(bottom-top) for t in group.ticks):
                reasons[group.group_id] = '纵轴刻度位置超出实测边框，请核对本子图的刻度。'
        if len(ys) == 2 and ys[0].ticks and len(ys[0].ticks) == len(ys[1].ticks):
            first,second = [sorted(g.ticks,key=lambda t:t.pixel) for g in ys]
            span = panel.isolation_bbox[3]-panel.isolation_bbox[1]
            if all(a.text.strip()==b.text.strip() and abs(a.pixel-b.pixel)<.02*span for a,b in zip(first,second)):
                reasons.update({g.group_id:'左右轴候选读取了同一组刻度，系列绑定待人工核对。' for g in ys})
        if not reasons:
            return
        for group in panel.axis_groups:
            if group.group_id in reasons:
                group.calibration_evidence['unverified_grid_ticks'] = [t.to_dict() for t in group.ticks]
                group.model_type, group.model_params = 'unknown', {}
                group.fit_error, group.pixel_to_value_cache = {}, {}
                group.confidence, group.review_state = 0, ReviewState.FORCED_REVIEW
        for series in panel.series:
            y_axis = next((g for g in ys if g.group_id==series.axis_group_id),None)
            for point in series.points:
                self.recalc.recompute_point(point,x_axis,y_axis)
        panel.warnings.append(dict(code='GRID_AXIS_UNCERTAIN',level='WARNING',
            message=' '.join(dict.fromkeys(reasons.values()))))

    def _drop_fragment_panels(self, target, panels: list,
                              keep_bboxes: list | None = None) -> list:
        """剔除切分碎片（图例行/空白带被当独立行）：无数据点、所有轴组
        0 刻度、且是窄条（h/w 或 w/h < 0.35——全宽横带/全高竖条是切分
        碎片的形状特征；真子图近似方形）。首取双失败的方形 panel 是真子图，
        留给共享轴继承救。"""
        if not panels:
            return panels

        def is_fragment(p) -> bool:
            # 【位图矩形豁免】位图切分区内的 panel 是定义上的真子图
            # （嵌入图片边界=铁证），不进窄条碎片判据（Bhatia 位图横条
            # 宽高比 0.31 曾被误删）
            for kb in keep_bboxes or []:
                kx1, ky1, kx2, ky2 = kb.x1, kb.y1, kb.x2, kb.y2
                px1, py1, px2, py2 = p.bbox_analysis
                ix = max(0.0, min(px2, kx2) - max(px1, kx1))
                iy = max(0.0, min(py2, ky2) - max(py1, ky1))
                pa = max((px2 - px1) * (py2 - py1), 1e-6)
                if ix * iy > 0.5 * pa:
                    return False
            if any(s.points for s in p.series):
                return False
            if any(len(g.ticks) > 0 for g in p.axis_groups):
                return False
            width = max(p.bbox_analysis[2] - p.bbox_analysis[0], 1e-6)
            height = max(p.bbox_analysis[3] - p.bbox_analysis[1], 1e-6)
            ratio = min(height / width, width / height)
            return ratio < 0.35

        return [p for p in panels if not is_fragment(p)]

    def _resolve_boundary_ticks(self, panels: list[Panel]) -> None:
        """Resolve a duplicated row-boundary tick only with a valid owning axis."""
        from .recalc import validate_axis_group
        from .crop_isolation import manual_locked

        for panel in sorted(panels, key=lambda p: p.bbox_analysis[1]):
            box = panel.plot_bbox_analysis
            if box is None:
                continue
            for group in panel.axis_groups:
                if (group.role != 'y' or group.model_type != 'linear'
                        or group.manual_model_type or len(group.ticks) < 4
                        or group.review_state in (ReviewState.CONFIRMED, ReviewState.MANUAL_CORRECTED)
                        or any(t.source not in ('auto', 'v3-labels') for t in group.ticks)
                        or validate_axis_group(group)[0]):
                    continue
                ticks = sorted(group.ticks, key=lambda t: t.pixel)
                first = ticks[0]
                tolerance = max(1., .015 * (box[3] - box[1]))
                if abs(first.pixel - box[1]) > tolerance:
                    continue
                owners = []
                for other in panels:
                    ob = other.plot_bbox_analysis
                    og = other.group('y', group.side)
                    if other is panel or ob is None or og is None or not validate_axis_group(og)[0]:
                        continue
                    overlap = max(0., min(box[2], ob[2]) - max(box[0], ob[0]))
                    if (overlap < .8 * min(box[2]-box[0], ob[2]-ob[0])
                            or abs(ob[3] - box[1]) > tolerance):
                        continue
                    if any(abs(t.pixel-first.pixel) <= tolerance and t.value == first.value
                           and abs(t.pixel-ob[3]) <= tolerance for t in og.ticks):
                        owners.append(other)
                if len(owners) != 1:
                    continue
                candidate = AxisGroup.from_dict(group.to_dict())
                candidate.ticks = ticks[1:]
                self.recalc.refit_axis_group(candidate, force_type='linear', robust_geometry=False)
                if not validate_axis_group(candidate)[0]:
                    continue
                group.ticks = candidate.ticks
                group.model_params = candidate.model_params
                group.fit_error = candidate.fit_error
                group.confidence = candidate.confidence
                group.review_state = ReviewState.PENDING
                panel.warnings.append({
                    'code': 'BOUNDARY_TICK_OWNERSHIP', 'level': 'INFO',
                    'message': '已排除属于上一子图的重复边界刻度，原始观测已保留',
                    'axis_group_id': group.group_id, 'excluded_tick': first.to_dict(),
                    'owner_panel_id': owners[0].panel_id})
                for series in panel.series:
                    if series.axis_group_id != group.group_id:
                        continue
                    for point in series.points:
                        if not manual_locked(point):
                            self.recalc.recompute_point(point, panel.group('x'), group)

    def _inherit_and_refill(self, target, panels, image) -> list:
        """共享轴继承（X 同列优先下方 / Y 同行优先左方）+ 继承后无点 panel
        立即重跑取点。继承并重取后仍无任何数据点的 panel（框进来的正文/
        数值文字块——无坐标轴无数据图元）剔除并留痕：有几个子图就几个
        panel；真子图继承轴后重取即得数据，不会被误删。"""
        self._resolve_boundary_ticks(panels)
        groups_before = {p.panel_id: {g.group_id for g in p.axis_groups} for p in panels}
        inherited = self._inherit_shared_axis(target, panels, "x")
        inherited += self._inherit_shared_axis(target, panels, "y")
        if inherited and image is not None:
            for panel in panels:
                if not any(s.points for s in panel.series):
                    self._reextract_panel(target, panel, image)
                elif any(g.group_id not in groups_before[panel.panel_id] for g in panel.axis_groups):
                    # Native PDF objects can be found before a shared axis is
                    # available. New calibration must populate their values.
                    from .crop_isolation import manual_locked
                    x_group = panel.group("x")
                    y_group = panel.group("y", "left") or panel.group("y")
                    group_ids = {g.group_id for g in panel.axis_groups}
                    for series in panel.series:
                        if series.review_state in (ReviewState.MANUAL_CORRECTED, ReviewState.CONFIRMED):
                            continue
                        if series.axis_group_id not in group_ids and y_group:
                            series.axis_group_id = y_group.group_id
                        y_for_series = next((g for g in panel.axis_groups
                                             if g.group_id == series.axis_group_id), y_group)
                        for point in series.points:
                            if not manual_locked(point):
                                self.recalc.recompute_point(point, x_group, y_for_series)
                                point.original_y_value = point.y_value
        # 【位图矩形豁免】位图切分区 panel 是真子图（嵌入图边界铁证），
        # 无点保留待人工（Bhatia 第二条带曾在此被删）
        keep_rects = []
        try:
            tr = target.transform
            for ix1, iy1, ix2, iy2 in self._large_bitmap_rects(target):
                clip = (tr.clip_pt or tr.bbox_pt) if tr else target.bbox_pt[:2]
                sc = tr.scale if tr else 4.0
                keep_rects.append((max(0, (ix1-clip[0])*sc), max(0, (iy1-clip[1])*sc),
                                   (ix2-clip[0])*sc, (iy2-clip[1])*sc))
        except Exception:
            keep_rects = []

        def _in_keep(p):
            px1, py1, px2, py2 = p.bbox_analysis
            pa = max((px2-px1)*(py2-py1), 1e-6)
            for kx1, ky1, kx2, ky2 in keep_rects:
                ix = max(0.0, min(px2, kx2)-max(px1, kx1))
                iy = max(0.0, min(py2, ky2)-max(py1, ky1))
                if ix*iy > 0.5*pa:
                    return True
            return False

        if not any(s.points for p in panels for s in p.series):
            return panels
        empty = [p for p in panels if not _in_keep(p) and not p.collection.get('printed_panel_identity')
                 and not any(s.points for s in p.series)
                 # 【A04 本批】本地建成 ≥3 刻度轴组 = 已成功定标的真子图
                 # （对象解析失败归位图柱路径/人工补点），不当文字块剔除；
                 # 继承来的轴组不算（文字块继承共享轴后仍可被剔除）。
                 and not any(len(g.ticks) >= 3
                             and g.group_id in groups_before.get(p.panel_id, set())
                             and all(getattr(t, "source", "auto") == "auto" for t in g.ticks)
                             for g in p.axis_groups)
                 and p.axis_groups]      # 有轴组（含继承）仍无点=文字/空白块
        if empty and len(empty) < len(panels):
            labels = ", ".join(p.label or "?" for p in empty)
            logger.info("剔除 %d 个无数据区域（%s）——框选内含正文文字块或空白带，非子图",
                        len(empty), labels)
            panels = [p for p in panels if p not in empty]
        return panels

    def _extract_table_cells(self, target) -> int:
        """Re-read the selected source rectangle, preserving the old grid on failure."""
        from .isolated_analysis import isolated_crop
        processed, result = isolated_crop(self, target, 'table')
        if processed:
            return result
        from ..tables.scientific_ocr import get_table_ocr
        from ..tables.source_extraction import extract_source_table

        doc = getattr(self.document, "_doc", None)
        page = doc[target.page_no - 1] if doc is not None else None
        image = self.get_analysis_image(target)
        if image is None and self.document is not None:
            image = self._build_analysis_image(target)
        if image is None:
            return 0
        try:
            ocr = get_table_ocr()
        except (ImportError, OSError, RuntimeError):
            logger.exception("本地表格 OCR 无法初始化")
            ocr = None
        bounds = target.bbox_pt
        if page is not None:
            import pymupdf
            bounds = tuple(pymupdf.Rect(bounds) & page.rect)
        cells, header_rows = extract_source_table(
            image, page, bounds, ocr=ocr,
            reviewer=getattr(self, "table_structure_reviewer", None),
            caption=target.caption, figure_no=target.figure_no,
        )
        if cells:
            target.table_cells = cells
            target.table_header_rows = header_rows
            target.chart_type = "table"
            target.panels = []
        return len(cells)

    def _pdf_text_items(self, target, sx1: int, sy1: int, sx2: int, sy2: int):
        """PDF 文本层 → 面板局部 TextItem（精确位置 + 颜色）；非 PDF/无文本返回 None。

        词切分走 get_text("words")（连写月字母等词边界语义与 V1 一致）；
        颜色（P6：双 Y 轴惯例右轴刻度与系列同色，用于样式匹配挂轴）从
        dict spans 中心点最近匹配附加——黑/未染色记 None。
        """
        if target is None or getattr(target, "transform", None) is None:
            return None
        doc = getattr(self.document, "_doc", None)
        if doc is None:
            return None
        try:
            page = doc[target.page_no - 1]
            words = page.get_text("words")
            data = page.get_text("dict")
        except Exception:
            return None
        colored_spans = []   # ((cx_pt, cy_pt), (r, g, b))
        for block in data.get("blocks", []):
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    if not str(span.get("text", "")).strip():
                        continue
                    c = int(span.get("color", 0) or 0)
                    if c in (0, 0xFFFFFF):   # 黑/白不参与样式匹配
                        continue
                    x0, y0, x1, y1 = span["bbox"]
                    colored_spans.append((
                        ((x0 + x1) / 2, (y0 + y1) / 2),
                        ((c >> 16) & 255, (c >> 8) & 255, c & 255)))
        xf = target.transform
        clip = xf.clip_pt or xf.bbox_pt
        scale = xf.scale
        # 【P0-1】标签采集带定向外扩：panel 贴 target 框边的那一侧，词采集窗
        # 向外扩 20pt（px）——框选贴图形区时轴标签带不再被框界切掉（Alonso
        # Fig2 左列 Y 词 '0'..'16' 距框界仅 4pt，此前切掉→Y 检测失败→错继承
        # 右列 gs 轴）。panel 之间的接缝边不扩（防采到相邻子图的词）。
        full_w = (clip[2] - clip[0]) * scale
        full_h = (clip[3] - clip[1]) * scale
        _edge = 60.0                      # panel 贴全框边的判定容差（px）——
                                          # 列切分 margin 会让"贴边列"左缘偏
                                          # 移 ~15px，容差须大于该偏移且小于
                                          # 列间隙之半（140px）
        _ext = 20.0 * scale              # 外扩量：20pt
        lo_x = sx1 - _ext if sx1 <= _edge else sx1 - 2.0
        hi_x = sx2 + 2.0                 # 【P0-1c】不右扩/不上扩：右邻图/右
        lo_y = sy1 - 2.0                 # 栏刻度词会污染（Lyu 右邻图 Y 数字）
        hi_y = sy2 + _ext if sy2 >= full_h - _edge else sy2 + 2.0
        # A short word or number from a full caption/sentence is still prose.
        # Inspect the intact native line before clipping it into apparent ticks.
        native_lines = {}
        for word in words:
            if len(word) >= 7:
                native_lines.setdefault((word[5], word[6]), []).append(word[4])
        prose_lines = {key for key, line in native_lines.items()
                       if len(line) >= 5 and sum(t.isalpha() and len(t) >= 3 for t in line) >= 3}
        out = []
        for w in words:
            x0, y0, x1, y1, txt = w[0], w[1], w[2], w[3], w[4]
            px0, py0 = (x0 - clip[0]) * scale, (y0 - clip[1]) * scale
            px1, py1 = (x1 - clip[0]) * scale, (y1 - clip[1]) * scale
            cx, cy = (px0 + px1) / 2, (py0 + py1) / 2
            if not (lo_x <= cx <= hi_x and lo_y <= cy <= hi_y):
                continue
            if not txt.strip():
                continue
            # 【P0-1b】外扩带词防护：落在原窗口之外的外扩区，只保留"纯数值
            # 词"与"1-2 字母词"（刻度主体——数字/月字母/单字母轴变量）；其余
            # （正文词 'CO2'/'mean'、带符号数值 '0.05,'、单位词 '(μmol'）丢弃
            # ——Lyu 框外左栏正文/右邻图刻度曾污染 P5 推断致 0 点
            in_ext = (cx < sx1 - 2 or cy > sy2 + 2)
            if in_ext:
                if cy > sy2 + 2 and len(w) >= 7 and (w[5], w[6]) in prose_lines:
                    continue
                t = txt.strip()
                if not (_is_numeric(t) or (t.isalpha() and len(t) <= 2)):
                    continue
            color = None
            if colored_spans:
                wx, wy = (x0 + x1) / 2, (y0 + y1) / 2
                near = min(colored_spans,
                           key=lambda s: (s[0][0] - wx) ** 2 + (s[0][1] - wy) ** 2)
                if (near[0][0] - wx) ** 2 + (near[0][1] - wy) ** 2 < 30 ** 2:
                    color = near[1]
            out.append(TextItem(
                text=txt,
                bbox=BBox(px0 - sx1, py0 - sy1, px1 - sx1, py1 - sy1),
                confidence=0.99, source="pdf-text", color=color))
        w_box, h_box = sx2 - sx1, sy2 - sy1
        if out and not any(-2.0 <= i.bbox.center.x <= w_box + 2.0
                           and -2.0 <= i.bbox.center.y <= h_box + 2.0 for i in out):
            if sum(1 for i in out if _is_numeric(i.text)) < 2:
                return []
        return out

    def _try_vector_markers(self, target, panel, legend_styles=None,
                            legend_words=None, *, excluded_paths=(), minimum=2) -> bool:
        """矢量 marker 优先路径：成功填充 panel.series 返回 True。

        marker 像素 = PDF 页面坐标 × target.transform，天然是 target 全局
        analysis 坐标——与全局化后的轴组同系，无需再偏移。
        【E3a】传入框内图例样式（LegendParser 纯规则提取系列名+颜色）→
        系列按图例命名（"CFA"）而非 Series 1/2/3。
        【批次 5】黑白图例配色失败时：图例词序 ↔ 系列聚类序对齐命名
        （warning 明示"按词序命名可手动修改"——可见可撤销，绝不静默猜）。
        """
        if target is None or getattr(target, "transform", None) is None:
            return False
        if self.document is None or getattr(self.document, "_doc", None) is None:
            return False
        try:
            page = self.document._doc[target.page_no - 1]
        except Exception:
            return False
        from ..markers.vector_markers import extract_pdf_markers
        from .crop_isolation import compute_isolation_bbox

        try:
            object_roi = panel.isolation_bbox or (
                compute_isolation_bbox(panel) if panel.plot_bbox_analysis is not None else panel.bbox_analysis)
            markers = extract_pdf_markers(
                page, target.transform, object_roi,
                excluded_paths=excluded_paths)
        except Exception:
            logger.exception("矢量 marker 提取失败，回退 CV 路径")
            return False
        # 【P1-4】图例带符号剔除：图例上画的小 ▲●■ 是样式样本不是数据点——
        # 框内图例词位置 ±20px 内的 marker 剔除
        legend_boxes = self._frame_legend_word_boxes(target, panel)
        if legend_boxes:
            def _in_legend(m) -> bool:
                mx, my = m.center.x, m.center.y
                return any(lx - 20 <= mx <= lx2 + 20 and ly - 20 <= my <= ly2 + 20
                           for (lx, ly, lx2, ly2) in legend_boxes)
            markers = [m for m in markers if not _in_legend(m)]
        # 【V3 C 类裁定·删】原"marker 贴 X 刻度 ≤8px 位置先验"已删除——
        # 它只适用于数据点恰落刻度线的折线图，散点图/连续 X 轴图全灭
        # （case_0124 实测 25/29 个散点被误剔，scatter 维度 point 长期 20%）。
        # 假点防线回归：矢量判据已是 V1 严格版（碎片聚类已删），线间假点
        # 源头不复存在；此先验属 V2 遗产，V3 审计列为 C 类立即删。
        markers = markers
        if len(markers) < minimum:
            return False
  # 【E1】矢量误差棒（断线横杠式在矢量层无断线）：茎签名提取 + 按 x
        # 配对 → error_pixel_upper/lower → recalc 自动换算 ±sd（-sd 列数据）
        from ..markers.vector_errorbars import (attach_errorbars, extract_pdf_errorbars,
                                               native_endpoint_candidates)
        from .vertical_error import adopt_candidates
        try:
            drawings = page.get_drawings()
            errorbars = extract_pdf_errorbars(page, target.transform, panel.bbox_analysis)
        except Exception:
            drawings, errorbars = [], []
        # 【事故修复】误差判型已移后台 apply_error_form_guard——同步路径
        # _error_form 悬空引用曾致全部 PANEL_ANALYSIS_FAILED（pytest 绿但
        # 真实 OCR 路径崩；教训：删块必须 grep 引用）
        bar_map = attach_errorbars(markers, errorbars) if errorbars else {}
        # 【M6】横误差（X 方向）：水平茎提取+marker 锚定——像素留痕在
        # extra（字段/导出联动归 M7 表头语义阶段统一定）
        try:
            from ..markers.vector_errorbars import (attach_horizontal_errorbars,
                                                    extract_horizontal_stems)
            hstems = extract_horizontal_stems(
                page.get_drawings() if page is not None else [],
                target.transform, panel.bbox_analysis)
            hbar_map = attach_horizontal_errorbars(markers, hstems) if hstems else {}
        except Exception:
            hbar_map = {}
        # 【M6】带状误差兜底：marker 未配到茎时，查该 x 处是否落在阴影带内
        # （带上下边=误差上下界，颜色近带色的点才挂——防跨系列误挂）
        try:
            from ..markers.vector_errorbars import extract_pdf_bands
            bands = extract_pdf_bands(page, target.transform, panel.bbox_analysis)
        except Exception:
            bands = []
        assignment = self._tracker.assign_series(markers, legend_styles or [])
        y_left_group = panel.group("y", "left") or panel.group("y")
        y_left_id = y_left_group.group_id if y_left_group else ""
        by_name: dict[str, Series] = {}
        for index, marker in enumerate(markers):
            name = assignment.get(index, "Unknown Series")
            series = by_name.get(name)
            if series is None:
                # 系列→Y 轴归属由 _postprocess_points 按数据越界比例统一判定
                # （P6：替代"第 2+ 系列挂 Y2"的顺序启发式）
                series = Series(name=name, axis_group_id=y_left_id)
                by_name[name] = series
            data_point = DataPoint(
                pixel_x=marker.center.x, pixel_y=marker.center.y,
                confidence=marker.score, source="auto",
                extra={"marker_shape": marker.shape, "marker_filled": marker.filled,
                       "marker_color": list(marker.color_bgr), "vector": True},
            )
            bar = bar_map.get(index)
            endpoints = native_endpoint_candidates(drawings, target.transform, data_point.pixel_x,
                data_point.pixel_y, marker.bbox.width, object_roi, marker_height=marker.bbox.height)
            if endpoints:
                adopt_candidates(data_point, endpoints)
            elif bar is not None:
                data_point.extra["error_review_reason"] = "矢量茎缺少可归属的端帽，请在原图选端。"
            elif bands:
                band_hit = _band_error_at(bands, marker.center.x, marker.color_bgr)
                if band_hit is not None:
                    data_point.extra["error_review_reason"] = "阴影带上下边界证据相同，请在原图选端。"
            if index in hbar_map:
                left_x, right_x = hbar_map[index]
                data_point.extra["error_x_pixels"] = [left_x, right_x]
                data_point.extra["errorbar_x_source"] = "vector-horizontal"
                # 【M7 #6】横误差值换算（X 轴模型在则值留痕，导出层消费）
                try:
                    _xg = panel.group("x")
                    if _xg is not None:
                        _xm = axis_model_of(_xg)
                        if _xm is not None:
                            data_point.extra["error_x_left"] = float(
                                _xm.pixel_to_value(left_x))
                            data_point.extra["error_x_right"] = float(
                                _xm.pixel_to_value(right_x))
                except Exception:
                    pass
            series.points.append(data_point)
        if not any(s.points for s in by_name.values()):
            return False
        # 【批次 5】黑白图例词序命名（配色失败兜底）：图例词数 == 系列数时
        # 按词序（阅读序）↔ 系列聚类首现序对齐重命名
        if legend_words and len(legend_words) == len(by_name):
            ordered = []
            for series in by_name.values():
                if series not in ordered:
                    ordered.append(series)
            for series, word in zip(ordered, legend_words):
                series.name = word
            panel.warnings.append({
                "code": "SERIES_NAMED_BY_LEGEND_ORDER", "level": "INFO",
                "message": f"系列按图例词序命名（{', '.join(legend_words)}）——"
                           f"黑白图例无法按颜色对应，如不符请在取点页手动改名"})
        panel.series = list(by_name.values())
        return True

    def _v3_rescue_axis_from_labels(self, panel: Panel, panel_items, sub,
                                    roles=("x", "y"), *, frame=None) -> bool:
        """【V3-M3】数值标签 → 控制点 → 多模型竞争 → 轴组（默认 X/Y 双轴，
        roles 可只救单轴）。

        条件：每轴 ≥3 个成行/列数值标签且序列规律（score≥0.5）；
        轴组进 FORCED_REVIEW（confidence 低门槛），用户在定标页确认后取点。
        返回 True=至少建了一个组（panel 可用）。
        """
        try:
            from ..v3.axis_providers import (build_axis_candidate,
                                             numeric_sequence_support,
                                             ocr_axis_labels)
            from ..v3.candidates import ControlPoint, SourceTier
            from ..v3.calibration import fit_axis
            from ..v3.evidence import fuse

            built = False
            for role in roles:
                from .calibration_recovery import exterior_labels
                items = exterior_labels(panel_items, frame, role) if frame is not None else panel_items
                ticks = ocr_axis_labels(items, role)
                if not ticks or len(ticks) < 2:
                    continue
                if role == "y" and len(ticks) >= 3:
                    values = np.diff([t[1] for t in ticks])
                    if not (np.all(values > 0) or np.all(values < 0)):
                        # A separate column of unit exponents can touch a numeric
                        # column under OCR clustering. Require a coherent aligned
                        # column before using such text as a continuous scale.
                        numeric = [i for i in items if _is_numeric(i.text)]
                        columns = [[j for j in numeric if abs(j.bbox.x2-i.bbox.x2)
                                    <= .22*min(i.bbox.height,j.bbox.height)] for i in numeric]
                        recovered = ocr_axis_labels(max(columns,key=len,default=[]), role)
                        if not recovered or len(recovered)<3:
                            continue
                        diffs = np.diff([t[1] for t in recovered])
                        if not (np.all(diffs>0) or np.all(diffs<0)):
                            continue
                        ticks = recovered
                cand = build_axis_candidate(role, ticks,
                                            numeric_sequence_support(ticks))
                fr = fuse(cand)
                if fr.score < 0.5:
                    continue
                points = [ControlPoint(pixel=float(pix), value=float(v),
                                       label=str(lbl),
                                       model_hint="datetime" if kind == "month_index"
                                       else "log10" if kind == "pow10" else "",
                                       source=SourceTier.HIGH_AUTO)
                          for pix, v, lbl, kind in ticks]
                model, cands = fit_axis(points, role=role)
                if model is None:
                    continue
                group = AxisGroup(role=role,
                                  side="bottom" if role == "x" else "left")
                group.ticks = [
                    AxisTick(pixel=t.pixel, value=t.value, text=t.text,
                             kind=t.kind, source="v3-labels",
                             confidence=t.confidence)
                    for t in model.ticks
                ]
                best = cands[0]
                group.model_type = best.model_name
                group.model_params = {"a": best.a, "b": best.b,
                                      "broken": False, "segments": []}
                group.fit_error = {"r2": best.r2, "rmse": best.rmse,
                                   "normalized_rmse": best.rmse,
                                   "monotonic": best.monotonic}
                group.confidence = max(0.3, model.confidence * 0.8)
                group.review_state = __import__(
                    "app.workbench.models", fromlist=["ReviewState"]
                ).ReviewState.FORCED_REVIEW
                panel.axis_groups = [g for g in panel.axis_groups
                                     if g.role != role] + [group]
                built = True
                panel.warnings.append({
                    "code": "V3_LABEL_AXIS", "level": "WARNING",
                    "message": f"{role.upper()} 轴由数值标签直接建立（{len(ticks)} 个标签、"
                               f"模型 {best.model_name}、R²={best.r2:.2f}）——"
                               f"{'低置信（多模型接近）' if model.confidence <= 0.56 else ''}"
                               f"请到定标页确认刻度后取数"})
            return built
        except Exception as exc:
            logger.exception("V3 标签轴救援失败")
            panel.warnings.append({"code": "V3_RESCUE_FAILED", "level": "WARNING",
                                   "message": f"标签轴救援异常：{type(exc).__name__}: {exc}"})
            return False

    def _analyze_regions(self, image, items, sub_regions, axis_detection, labels, target,
                         plot_frames=None, native_frames=False, printed_panels=None):
        panels = []
        local_labels = [[mark.panel_id for mark in labels if sub.contains(mark.label_bbox.center)]
                        for sub in sub_regions]
        unique_labels = (len(labels)==len(sub_regions) and all(len(mark)==1 for mark in local_labels)
                         and len({mark[0] for mark in local_labels})==len(sub_regions))
        for index, sub in enumerate(sub_regions):
            if printed_panels:
                label = printed_panels[index].label
            elif unique_labels:
                label = local_labels[index][0]
            else:
                label = labels[index].panel_id if index < len(labels) else ("main" if len(sub_regions)==1 else chr(ord("a")+index))
            panel = Panel(label=label, bbox_analysis=(sub.x1, sub.y1, sub.x2, sub.y2))
            panel.title = _panel_title(items, sub)   # 【E3↑】子图标题（顶部文本行）
            if printed_panels:
                row = printed_panels[index]
                panel.collection['printed_panel_identity'] = dict(label=row.label,frame=list(row.frame),species=row.species)
                panel.isolation_bbox = row.frame
            try:
                frame = next((f for f in (plot_frames or [])
                              if sub.contains(f.center) and sub.x1 <= f.x1 and f.x2 <= sub.x2), None)
                if native_frames and frame is not None:
                    panel.isolation_bbox = (frame.x1,frame.y1,frame.x2,frame.y2)
                    panel.collection['point_region_evidence'] = dict(source='pdf_frame',bbox=list(panel.isolation_bbox))
                kwargs = {"plot_frame": frame} if frame is not None else {}
                self._analyze_panel(image, items, sub, panel, axis_detection, target=target, **kwargs)
                from .calibration_recovery import recover_local_y
                recover_local_y(self, panel, items, image)
                if printed_panels:
                    panel.plot_bbox_analysis = panel.isolation_bbox = printed_panels[index].frame
            except Exception as exc:
                logger.exception("Panel %s 分析失败", label)
                panel.warnings.append({"code": "PANEL_ANALYSIS_FAILED", "level": "ERROR", "message": str(exc)})
            panels.append(panel)
        return panels

    def _analyze_panel(self, image, items, sub: BBox, panel: Panel, page_axis_detection,
                       target=None, plot_frame=None, extract_points=True) -> None:
        # 子图局部坐标：crop 后独立检测轴/取点（整图轴线会错配到别的子图），
        # 结果像素最后偏移回 target 全局坐标
        sx1, sy1 = int(sub.x1), int(sub.y1)
        sx2, sy2 = int(sub.x2), int(sub.y2)
        crop = image[sy1:sy2, sx1:sx2]
        if crop.size == 0:
            panel.warnings.append({"code": "EMPTY_PANEL_CROP", "level": "ERROR", "message": "子图区域为空"})
            return
        from ..models.schemas import BBox as _BBox

        panel_items = []
        for i in items:
            if not sub.contains(i.bbox.center):
                continue
            panel_items.append(TextItem(
                text=i.text,
                bbox=_BBox(i.bbox.x1 - sx1, i.bbox.y1 - sy1, i.bbox.x2 - sx1, i.bbox.y2 - sy1),
                confidence=i.confidence, source=i.source))
        # PDF 文本层优先：出版 PDF 的文字位置/内容零误差（OCR 近似且连写
        # 月字母拆分有漂移）。文本层有词 → 替换 OCR items；扫描件无文本层
        # 自动回退 OCR
        # 【Bhatia 修复回滚记录】caption 句行排除（_drop_caption_rows）曾试
        # 接线两次：句子判据误伤 Alonso/Chaudhary 锚点探针（图注行混图例/
        # 星号词），按探针红线回滚。图注混入建组归"位图轴位检测专项"处理。
        # 【M7 #2】词行语义过滤 + 文本层替换的正确顺序：
        # OCR 词与文本层词**分别**过滤（剔句子行），文本层过滤后仍 ≥3 词
        # 才替换（位图子图的"文本层"常只有图注——过滤后为空，必须保留
        # OCR 读到的真刻度，不能被空集替换；Bhatia 实战教训）。
        # 语义过滤仅显式注入时生效；内部失败原样返回（零回归）。
        _sf = getattr(self, "_semantic_filter", None)

        def _apply_sf(items_list):
            if _sf is None or not items_list:
                return items_list
            try:
                return _sf(items_list)
            except Exception:
                logger.exception("词行语义过滤失败——按未注入继续")
                return items_list

        panel_items = _apply_sf(panel_items)
        pdf_items = self._pdf_text_items(target, sx1, sy1, sx2, sy2)
        pdf_items = _apply_sf(pdf_items)
        if pdf_items is not None and len(pdf_items) >= 3:
            panel_items = pdf_items
        gitems, gsub = items, sub  # 共享 X 标签采集用（顶行子图标签常在底行子图下方）
        image, sub = crop, _BBox(0, 0, crop.shape[1], crop.shape[0])
        self._panel_offset = (sx1, sy1)
        detection = self._axis_detector.detect(image, panel_items, sub)
        bitmap_ticks = None
        if plot_frame is None and not pdf_items and panel_items:
            from ..v3.panel_seg import independent_xy_frames
            from ..axes.raster_ticks import measured_tick_rows
            frames = independent_xy_frames(image, panel_items, include_single=True)
            if len(frames) == 1:
                candidate = frames[0]
                previous = detection.plot_bbox
                # Retain a complete, agreeing frame. This path repairs a missing
                # tick band, a decorative outer box, or a truncated baseline.
                if (previous is None or len(detection.x_tick_items) < 2 or len(detection.y_tick_items) < 2
                        or max(abs(candidate.x1 - previous.x1), abs(candidate.x2 - previous.x2),
                               abs(candidate.y2 - previous.y2)) > .02 * min(sub.width, sub.height)):
                    bitmap_ticks = measured_tick_rows(image, candidate, panel_items)
                if bitmap_ticks or (detection.x_axis_y is None and detection.y_axis_x is None):
                    # Gray or faint axis strokes can hide both lines from the
                    # primary detector, and rotated labels never pass the tick
                    # check above. A single frame already proven by its own
                    # numeric Y labels and X label row still locates both axes.
                    plot_frame = _BBox(candidate.x1 + sx1, candidate.y1 + sy1,
                                       candidate.x2 + sx1, candidate.y2 + sy1)
        bitmap_anchors = {}
        if plot_frame is not None:
            from ..axes.tick_detector import select_x_tick_items
            top_margin = 0 if bitmap_ticks or panel.collection.get('printed_panel_identity') else .02 * plot_frame.height
            frame = BBox(plot_frame.x1-sx1, max(0, plot_frame.y1-sy1-top_margin),
                         plot_frame.x2-sx1, plot_frame.y2-sy1)
            from .bitmap_semantics import split_spaced_axis_labels
            panel_items = split_spaced_axis_labels(image, panel_items, frame)
            detection.plot_bbox = frame
            detection.x_axis_y, detection.y_axis_x = frame.y2, frame.x1
            detection.x_tick_items = select_x_tick_items(panel_items, frame.y2, frame.x1, frame.x2)
            detection.y_tick_items = select_y_tick_items(panel_items, frame.x1, frame.y1, frame.y2)
            detection.confidence = max(.8, detection.confidence)
            panel.warnings.append({"code": "INDEPENDENT_XY_FRAME", "level": "INFO",
                                   "message": "由相交横竖轴及本地刻度带确定绘图区"})
            if bitmap_ticks:
                from ..axes.raster_ticks import category_spellings, read_missing_y_labels
                xs, ys, marks, font = bitmap_ticks
                page_text = self.document.page_text(target.page_no) if target and self.document else ""
                xs, changes = category_spellings(xs, page_text)
                if changes:
                    panel.warnings.append({"code":"BITMAP_TICK_SPELLING","level":"INFO",
                                           "message":"已按同页印刷文字复核类别刻度的易混字符",
                                           "evidence":changes})
                if self._ocr_engine is not None or self._ocr_provider is not None:
                    ys = read_missing_y_labels(image, frame, ys, marks, font,
                            lambda patch: self._ocr_page(patch, target.page_no if target else 1))
                detection.x_tick_items = [item for item, mark in xs]
                detection.y_tick_items = [item for item, mark in ys]
                bitmap_anchors = {(i.bbox.x1, i.bbox.y1, i.bbox.x2, i.bbox.y2): mark
                                  for i, mark in xs + ys}
        frame_evidence = self._refine_pdf_y_frame(target, detection, sx1, sy1, panel.bbox_analysis)
        if frame_evidence:
            panel.warnings = [w for w in panel.warnings if w.get("code") != "PDF_PLOT_FRAME"]
            panel.warnings.append(frame_evidence)
        # Missing local labels may return before extraction and later inherit
        # a shared Y axis. Retain that panel's measured frame for the transform.
        if detection.plot_bbox is not None and detection.confidence >= 0.6:
            plot = detection.plot_bbox
            panel.plot_bbox_analysis = (plot.x1 + sx1, plot.y1 + sy1,
                                        plot.x2 + sx1, plot.y2 + sy1)
        if detection.x_axis_y is None and detection.y_axis_x is None:
            # 【P5】无框线图（Lyu p5 型：无轴线无刻度短线，只有标签文字+marker）：
            # 数值标签列/行检测 → 标签边+间隙推断轴位、词中心为刻度像素，
            # 产出进 FORCED_REVIEW（换算数学已数值实验证明成立）
            inferred = _infer_axes_from_label_edges(panel_items, sub)
            if inferred is not None:
                detection.x_tick_items, detection.y_tick_items = inferred
                detection.y_axis_x = min(i.bbox.x2 for i in inferred[1]) \
                    + 0.8 * max(i.bbox.height for i in inferred[1])
                detection.x_axis_y = min(i.bbox.y1 for i in inferred[0]) \
                    - 0.8 * max(i.bbox.height for i in inferred[0])
                detection.plot_bbox = BBox(
                    detection.y_axis_x, sub.y1 + 0.02 * sub.height,
                    sub.x2, detection.x_axis_y)
                detection.confidence = 0.35
                panel.warnings.append({
                    "code": "LABEL_EDGE_INFERRED", "level": "WARNING",
                    "message": "无框线图：轴位由数值标签边推断（FORCED_REVIEW）——"
                               "请在定标页确认刻度后取数"})
            else:
                # 【V3-M3】无轴线无刻度线救援链（纲领 4 条场景 C/F——用户实测
                # 失败案例 A）：数值标签行/列 → 控制点 → 六模型竞争 → 轴组。
                # 要求 ≥3 标签且序列规律（融合分门槛），成立则 FORCED_REVIEW
                # 进定标页人工确认；不成立才 AXIS_NOT_FOUND。
                # X/Y 标签常在 panel 边界之外（图贴框选边）——救援链始终用
                # 外扩窗口重采（下带+左带，与 P0-1 同口径），不用 panel 内词
                sc_ = target.transform.scale if target else 4.0
                ext_ = int(20 * sc_)
                rescue_items = self._pdf_text_items(target,sx1,sy1,sx2,sy2+ext_) or panel_items
                if self._v3_rescue_axis_from_labels(panel, rescue_items, sub):
                    self._shift_axis_groups_to_global(panel,sx1,sy1)
                    return
                panel.warnings.append({"code": "AXIS_NOT_FOUND", "level": "WARNING", "message": "panel 内未检出坐标轴"})
                return
        if detection.x_axis_y is None and detection.y_axis_x is not None:
            # 顶行子图常无本地 X 标签但有 Y 轴：以底边为估计轴继续（共享标签采集可救 X）
            detection.x_axis_y = sub.y2 - 2
            detection.plot_bbox = BBox(detection.y_axis_x, sub.y1 + 0.05 * sub.height,
                                       sub.x2, sub.y2)
            panel.warnings.append({"code": "X_AXIS_ESTIMATED", "level": "WARNING",
                                   "message": "X 轴线未检出（顶行共享标签布局），按底边估计"})

        # X 刻度行聚类：刻度应位于"紧邻轴线的同一行"（y1 高度一致）；
        # 图例/显著性字母虽落在 band 内但在另一行——按最近轴线的一行取（通用规则）
        # 【Bhatia 修复回滚记录 2】纯年份 X 行抢占（_year_tick_row）曾接线：
        # Alonso 图内注记年份词（1999/2000）抢占月字母 X 轴致探针 FAIL，
        # 一并回滚。位图 X 行选择归"位图轴位检测专项"。
        x_row_items = _nearest_tick_row(detection.x_tick_items, detection.x_axis_y)
        # 【A04 本批】宽类别词补采：'September' 等类别词宽度超 _is_short
        # 横宽门（实测 23% plot 宽被拒、X 组只剩 1 类目）——同行已有真刻度
        # 时把同一文字行内、plot 范围中的中等宽词补进（与日期跨度/竖排补采
        # 同族；句子级长词仍被宽度门挡住）。
        x_row_items = _extend_x_row_with_same_line_words(
            x_row_items, panel_items, detection.plot_bbox)
        if len(x_row_items) < 2:
            # 【M5】日期跨度宽词补采（'2020-2021' 被 _is_short 横宽门拒收）
            x_row_items = _date_span_tick_row(
                panel_items, detection.x_axis_y,
                detection.plot_bbox.x1 if detection.plot_bbox else sub.x1,
                detection.plot_bbox.x2 if detection.plot_bbox else sub.x2) or x_row_items
        if len(x_row_items) < 2:
            # 【P3】竖排（旋转 90°）标签行补采：Chaudhary 型品种/类别词
            # 竖排窄高（h > 1.8w），通用 _is_short 旋转分支宽度上限会误杀
            # ——在 workbench 层按"窄高 + 顶对齐成行 + 轴线下方带内"补采
            x_row_items = _vertical_tick_row(
                panel_items, detection.x_axis_y,
                detection.plot_bbox.x1 if detection.plot_bbox else sub.x1,
                detection.plot_bbox.x2 if detection.plot_bbox else sub.x2)
        if len(x_row_items) < 2:
            # 共享 X 标签：顶行子图的刻度标签通常标在底行子图下方——
            # 在子图下方条带内采集同列短文本（只用其 x 像素）。
            # 显著性符号（* ** *** ns ·）不成刻度——排除（Chaudhary 实测
            # 星号曾被误当刻度建成垃圾 X 组）
            h_est = max(gsub.height, 40)
            strip = [
                i for i in gitems
                if gsub.x1 - 10 <= i.bbox.center.x <= gsub.x2 + 10
                and gsub.y2 - 6 <= i.bbox.y1 <= gsub.y2 + 1.3 * h_est
                and len(i.text.strip()) <= 4
                and not set(i.text.strip()) <= set("*.ns· ")
            ]
            # 顶行子图的 X 标签实际在底行子图下方：取条带内"最底部的成排短文本"
            if len(strip) >= 2:
                strip.sort(key=lambda i: i.bbox.y1)
                rows, current = [], [strip[0]]
                for i in strip[1:]:
                    if i.bbox.y1 - current[-1].bbox.y1 <= max(12.0, 0.3 * i.bbox.height):
                        current.append(i)
                    else:
                        rows.append(current)
                        current = [i]
                rows.append(current)
                label_row = max(rows, key=lambda r: (r[0].bbox.y1, len(r)))
                panel.warnings.append({"code":"EXTERNAL_X_LABEL_ROW","level":"INFO",
                                       "message":"本图的 X 刻度文字取自下方刻度行，独立保存。"})
                x_row_items = [TextItem(
                    text=i.text,
                    bbox=_BBox(i.bbox.x1 - sx1, 0, i.bbox.x2 - sx1, 20),
                    confidence=i.confidence, source=i.source) for i in label_row]
        # A right-edge X label is still an X label. Only remove words with
        # independent support from a vertically distributed right Y column.
        x_row_items = _exclude_right_axis_ticks_from_x(
            x_row_items, panel_items, detection.plot_bbox)
        x_row_items = _numeric_x_row_fallback(x_row_items, panel_items, detection)
        x_group = self._build_axis_group("x", "bottom", x_row_items, panel, pixel_anchors=bitmap_anchors)
        # 注意：ticks 局部→全局的偏移统一由下方 _shift_axis_groups_to_global
        # 处理（P1 重构后）——此处不得再单独 +sx1（曾因残留导致双重偏移：
        # 右列/下排 panel 的 X 值整体外推错，且自洽检验全部同向掩盖）
        if x_group is None:
            # 【V3-M3】X 救援（正确挂点=主路径采不到刻度行时，轴位有无均可）：
            # 数值/日期标签行 → 控制点 → 六模型竞争 → X 组（FORCED_REVIEW）
            sc_ = target.transform.scale if target else 4.0
            ext_ = int(20 * sc_)
            rescue_items = self._pdf_text_items(target,sx1,sy1,sx2,sy2+ext_) or panel_items
            if self._v3_rescue_axis_from_labels(panel, rescue_items, sub, roles=("x",),
                                                frame=detection.plot_bbox):
                x_group = panel.group("x")
        if x_group is None:
            # 占位 X 轴组（问题2）：X 必须始终可定标——用户可在定标页
            # 「图上添加刻度」补 ≥2 个刻度后自动形成模型
            from .models import ReviewState as _RS
            # 类别兜底（第二十六节精神）：语义定标失败时降级为类别索引定标，
            # 保证可取点；提示用户可人工加刻度升级为数值定标
            x_group = _category_fallback_x(detection, x_row_items, panel)
            if x_group is not None:
                panel.warnings.append({
                    "code": "X_CATEGORY_FALLBACK", "level": "WARNING",
                    "message": "X 轴按类别（索引）定标——如需数值定标，请在定标页点「图上添加刻度」"})
            else:
                x_group = AxisGroup(role="x", side="bottom", model_type="unknown",
                                    confidence=0.0, review_state=_RS.FORCED_REVIEW)
                panel.warnings.append({
                    "code": "X_NEED_TICKS", "level": "WARNING",
                    "message": "绘图区下方缺少可定位的 X 刻度。请在定标页按原文补充类别或刻度。"})
        rejected_y_ticks = []
        if detection.plot_bbox is not None:
            detection.y_tick_items, rejected_y_ticks = exclude_boundary_reset_ticks(
                detection.y_tick_items, detection.plot_bbox.y1, detection.plot_bbox.y2)
            for item in rejected_y_ticks:
                panel.warnings.append({
                    "code": "AXIS_BOUNDARY_TICK_CONFLICT", "level": "WARNING",
                    "message": f"Y轴边界标签 {item.text!r} 与其余刻度冲突，未用于定标；"
                               "可能属于邻图，请在原图核对，未推测或改写该值",
                    "excluded_tick": {
                        "text": item.text, "source": getattr(item, "source", "auto"),
                        "pixel": item.bbox.center.y + sy1,
                        "bbox_analysis": [item.bbox.x1 + sx1, item.bbox.y1 + sy1,
                                          item.bbox.x2 + sx1, item.bbox.y2 + sy1]}})
        y_left = self._build_axis_group(
            "y", "left", detection.y_tick_items, panel,
            pixel_anchors=bitmap_anchors or self._pdf_y_tick_anchors(
                target, detection.y_tick_items, detection.y_axis_x, sx1, sy1))
        if y_left is None:
            # 【V3-M3】Y 救援：左带数值标签列 → 控制点 → 轴组（挂点同 X）。
            # 【A04 本批】刻度标签带可能被切分划出 panel（位图子图实测：Y
            # 数字带成独立碎片带被丢，panel 内无词可救）——按文档"外扩窗口
            # 重采"约定扩到左带，且位图图无文本层，合并 OCR 词源；坐标与
            # panel_items 同为 panel 本地系。
            sc_ = target.transform.scale if target else 4.0
            ext_ = int(20 * sc_)
            wx1 = max(0, sx1 - ext_)
            rescue_ocr = [TextItem(
                text=i.text,
                bbox=_BBox(i.bbox.x1 - sx1, i.bbox.y1 - sy1,
                           i.bbox.x2 - sx1, i.bbox.y2 - sy1),
                confidence=i.confidence, source=i.source)
                for i in gitems
                if wx1 <= i.bbox.center.x <= sx1 + 8
                and sy1 - 4 <= i.bbox.center.y <= sy1 + sub.height + 4]
            if self._v3_rescue_axis_from_labels(
                    panel, panel_items + rescue_ocr, sub, roles=("y",), frame=detection.plot_bbox):
                y_left = panel.group("y")
        if y_left is None:
            # 【P6】Y 占位组（与 X 占位同机制）：Y 定标失败也能在定标页
            # 「图上添加刻度」人工补——补 ≥2 刻度后重取即出数值
            y_left = AxisGroup(role="y", side="left", model_type="unknown",
                               confidence=0.0, review_state=ReviewState.FORCED_REVIEW)
        panel.axis_groups = [g for g in (x_group, y_left) if g]

        # 双 Y 轴（第十五节）：plot 右侧存在 ≥2 数字刻度 → Y2
        right_items = select_y_tick_items(
            panel_items, detection.plot_bbox.x2, detection.plot_bbox.y1, detection.plot_bbox.y2,
            left=False,
        )
        right_numeric = [i for i in right_items if _is_numeric(i.text)]
        if len(right_numeric) < 3:
            # 【P6】右侧数字词直采：300dpi 下 10pt 刻度词高 ~71px，超过通用
            # _is_short 横排高度上限会被滤掉（右轴检测全空）——数值 + 位于
            # plot 右带 + 竖向分布 即可，不走 _is_short（共享组件不动）
            band = max(48.0, 0.12 * (detection.plot_bbox.y2 - detection.plot_bbox.y1))
            right_numeric = [
                i for i in panel_items
                if _is_numeric(i.text)
                and detection.plot_bbox.x2 - 20 <= i.bbox.x1 <= detection.plot_bbox.x2 + band
                and detection.plot_bbox.y1 - 8 <= i.bbox.center.y <= detection.plot_bbox.y2 + 8
            ]
        if len(right_numeric) >= 3:
            y_right = self._build_axis_group(
                "y", "right", right_numeric, panel,
                pixel_anchors=self._pdf_y_tick_anchors(
                    target, right_numeric, detection.plot_bbox.x2, sx1, sy1))
            if y_right:
                if not y_left.ticks and len(right_numeric) >= 3:
                    # An independently labelled right-only plot owns one Y axis.
                    panel.axis_groups.remove(y_left)
                    y_left = y_right
                # 【P6】右轴刻度词颜色（文献惯例：右轴与其系列同色）——
                # 供系列→Y 轴样式匹配；多数词无色（黑）则记 None
                colored = [i.color for i in right_numeric if i.color]
                if colored:
                    y_right.tick_color = tuple(
                        int(np.median([c[k] for c in colored])) for k in range(3))
                panel.axis_groups.append(y_right)

        # 【P1 坐标自洽】建组时 ticks/model_params 均为 panel 局部坐标；存入
        # panel 前把 ticks 偏移到 target 全局坐标并重拟合——轴组自此在单一
        # （全局）坐标系自洽，recalc 重算 / 持久化 / 重新取点统一消费全局组
        self._shift_axis_groups_to_global(panel, sx1, sy1)
        if rejected_y_ticks and y_left is not None:
            y_left.confidence = min(y_left.confidence, 0.59)
            y_left.review_state = ReviewState.FORCED_REVIEW
        # 【修复】轴标题自动读取（X 列头/导出表头的真实来源）：读图上实际
        # 写的轴名（"Month"/"周"/"O3 concentration"），读不到留空——绝不按
        # 刻度类型硬编码（用户定稿：换一篇文献是"周"，类型枚举必然错）
        for group, tick_items in ((panel.group("x"), x_row_items),
                                  (panel.group("y"), detection.y_tick_items)):
            if group is not None and not group.label:
                group.label = _axis_title_text(panel_items, detection, group.role, tick_items)
        if y_left is not None and not (pdf_items and len(pdf_items) >= 3):
            from .bitmap_semantics import rotated_y_title
            title = rotated_y_title(self, crop, panel_items, detection, target.page_no if target else 1)
            if title:
                if title['name']:
                    # Repeated OCR can consistently omit a scientific prefix
                    # (e.g. micro). Keep its candidate in evidence, not as an
                    # established source unit used by Excel conversion.
                    y_left.label, y_left.unit = title['name'], ""
                panel.warnings.append({
                    "code":"AXIS_TITLE_UNCERTAIN", "level":"WARNING",
                    "message":"轴标题已补读；位图OCR单位尚未确认，请对照原图补充单位",
                    "evidence":title})

        if not extract_points:
            return
        if x_group is None or len(x_group.ticks) < 2 or y_left is None or len(y_left.ticks) < 2:
            # 【P4】矢量柱不依赖 X 锚定（柱自带 x 位置）、Y 模型缺失时柱顶
            # 像素仍可先留下（值待人工补刻度后重取）——先试柱提取再判死
            if self._try_vector_bars(target, panel):
                self._mark_significance(panel, target, panel_items)
                self._postprocess_points(panel)
                panel.warnings.append({"code": "VECTOR_BAR_SOURCE", "level": "INFO",
                                       "message": "柱顶值来自 PDF 矢量填充矩形（精确提取）"})
                return
            missing = []
            if x_group is None or len(x_group.ticks) < 2:
                missing.append("X")
                panel.warnings.append({"code": "X_NEED_TICKS", "level": "WARNING",
                                       "message": "X 轴刻度不足——请到定标页「图上添加刻度」补 2+ 个刻度后点重新取点"})
            if y_left is None or len(y_left.ticks) < 2:
                missing.append("Y")
            panel.warnings.append({"code": "AXIS_MODEL_FAILED", "level": "WARNING",
                                   "message": "轴模型未建立（缺 " + "+".join(missing) + " 刻度），可用图上添加刻度/重新取点"})
            return

        # 【P1 统一管线】首取与重新取点走同一条解析链路（矢量优先 → CV 局部
        # 克隆刻度），点像素全局存储、数值由全局轴组重算
        if self._parse_panel_points(crop, panel, target, panel_items, detection):
            return
        panel.warnings.append({"code": "NO_POINTS_EXTRACTED", "level": "WARNING",
                               "message": "自动取点未获得数据点——可到定标页补刻度后重新取点，或在取点页手动添加"})

    def _shift_axis_groups_to_global(self, panel: Panel, sx1: int, sy1: int) -> None:
        """panel 轴组局部 → 全局（P1）：ticks 平移 panel 原点后重拟合，
        使 model_params 与 ticks 同坐标系（此前仅平移 ticks 不重拟合，
        多 panel 图的数值重算带系统性偏移）。"""
        for group in panel.axis_groups:
            off = sx1 if group.role == "x" else sy1
            for t in group.ticks:
                t.pixel += off
            if len(group.ticks) >= 2:
                self.recalc.refit_axis_group(
                    group, force_type=group.model_type,
                    robust_geometry=all(t.source == "auto" for t in group.ticks))

    def _local_clone_group(self, group: Optional[AxisGroup], sx1: int, sy1: int) -> Optional[AxisGroup]:
        """全局轴组 → panel 局部克隆（P1）：刻度像素平移回局部并重拟合，
        供 CV 解析器在 crop 坐标系里锚定理论 X（bar 路径还用其 a/b 换算柱值）。"""
        if (group is None or len(group.ticks) < 2
                or any(t.pixel is None or t.value is None for t in group.ticks)):
            return None
        off = sx1 if group.role == "x" else sy1
        clone = AxisGroup(role=group.role, side=group.side, model_type=group.model_type)
        clone.ticks = [AxisTick(pixel=t.pixel - off, value=t.value, text=t.text,
                                kind=t.kind, source=t.source, confidence=t.confidence)
                       for t in group.ticks]
        self.recalc.refit_axis_group(
            clone, force_type=group.model_type,
            robust_geometry=all(t.source == "auto" for t in clone.ticks))
        if len([t for t in clone.ticks if not np.isnan(t.value)]) < 2:
            return None
        return clone

    def _parse_panel_points(self, crop, panel: Panel, target, panel_items, detection) -> bool:
        previous_type = target.chart_type if target is not None else None
        result = self._parse_panel_point_candidates(crop, panel, target, panel_items, detection)
        if not any(p.extra.get("vector") for s in panel.series for p in s.points):
            from ..markers.raster_mean_dashes import add_mean_dashes
            if add_mean_dashes(crop, panel, panel_items):
                have_bars = any(p.extra.get("layer") == "bar" for s in panel.series for p in s.points)
                if target is not None and target.chart_type == "bar" and not have_bars:
                    target.chart_type = previous_type
                self._postprocess_points(panel)
                return True
        measured_grid = panel.collection.get("point_region_evidence", {}).get("source") == "shared_raster_frame"
        if result and measured_grid and any("marker_shape" in p.extra for s in panel.series for p in s.points):
            from .shared_bitmap_grid import review_scatter_candidates
            return review_scatter_candidates(crop, panel, panel_items)
        return result

    def _parse_panel_point_candidates(self, crop, panel: Panel, target, panel_items, detection) -> bool:
        """统一取点管线（P1）：_analyze_panel（首取）与 re_extract（重取）共用。

        坐标约定：crop/panel_items/detection 为 panel 局部坐标，panel.axis_groups
        为全局坐标。矢量路径 marker 天然全局直接入表；CV 路径用局部克隆刻度
        建模在 crop 上解析，点像素统一偏移回全局，数值由全局轴组重算——
        首取与重取同一条链路，数值必然一致。
        返回是否取到数据点（False 时调用方负责提示/保留旧数据）。
        """
        panel.collection.pop("raster_bar_chart", None)
        sx1, sy1 = int(panel.bbox_analysis[0]), int(panel.bbox_analysis[1])
        self._panel_offset = (sx1, sy1)
        from ..models.schemas import BBox as _BBox
        from ..charts.base_parser import ParseContext
        from ..reconstruction.coordinate_mapper import CoordinateMapper

        if panel.plot_bbox_analysis and any(w.get("code") == "INDEPENDENT_XY_FRAME" for w in panel.warnings):
            # Re-extraction keeps the measured independent frame; a partial
            # Hough span must not clip the last bar after manual calibration.
            f = panel.plot_bbox_analysis
            detection.plot_bbox = _BBox(f[0]-sx1, f[1]-sy1, f[2]-sx1, f[3]-sy1)
            detection.y_axis_x, detection.x_axis_y = f[0]-sx1, f[3]-sy1
            detection.confidence = max(.8, detection.confidence)
            if "independent_xy_frame" not in detection.evidence:
                detection.evidence.append("independent_xy_frame")

        frame_evidence = self._refine_pdf_y_frame(target, detection, sx1, sy1, panel.bbox_analysis)
        if frame_evidence:
            panel.warnings = [w for w in panel.warnings if w.get("code") != "PDF_PLOT_FRAME"]
            panel.warnings.append(frame_evidence)
        # A boxed legend can provide a false short frame wholly above the
        # calibrated Y ticks. Recover only an independently printed zero rule.
        frame = detection.plot_bbox
        yg = panel.group("y")
        if (target is not None and target.chart_type == "bar" and frame is not None
                and not frame_evidence and yg and yg.model_type == "linear"
                and len(yg.ticks) >= 2 and all(t.pixel is not None for t in yg.ticks)):
            ys = sorted({float(t.pixel)-sy1 for t in yg.ticks})
            if len(ys) >= 2 and frame.y2 < ys[0] and yg.model_params.get("a", 0) < 0:
                from ..charts.raster_bar_bodies import printed_zero_baseline
                zero = axis_model_of(yg).value_to_pixel(0)-sy1
                baseline = printed_zero_baseline(crop, frame.x1, frame.x2, zero, np.median(np.diff(ys)))
                if baseline is not None and baseline > ys[-1]:
                    detection.x_axis_y = baseline
                    detection.plot_bbox = _BBox(frame.x1, frame.y1, frame.x2, baseline)
        # 无轴线时以 plot 中心构造伪轴（图例检测/解析器需要 plot_bbox）
        if detection.x_axis_y is None or detection.plot_bbox is None:
            detection.plot_bbox = _BBox(0.05 * crop.shape[1], 0.05 * crop.shape[0],
                                        0.95 * crop.shape[1], 0.95 * crop.shape[0])
            detection.x_axis_y = detection.plot_bbox.y2
            detection.y_axis_x = detection.plot_bbox.x1

        # Preserve the plot frame separately from the observed tick coverage.
        # Values can extend beyond the largest printed label, and grouped bars
        # extend to either side of a category center. Low-confidence inferred
        # geometry must not replace a measured frame with a crop placeholder.
        if detection.plot_bbox is not None and detection.confidence >= 0.6:
            plot = detection.plot_bbox
            panel.plot_bbox_analysis = (plot.x1 + sx1, plot.y1 + sy1,
                                        plot.x2 + sx1, plot.y2 + sy1)

        # 【E3a】框内图例样式（纯规则：LegendDetector+LegendParser 提取系列
        # 名+颜色，无 LLM 也工作）——矢量/CV 路径共用，系列按图例命名；
        # 图例不在 panel 内时（Alonso 图例带在图区上方）用全框词序命名
        legend_styles = self._panel_legend_styles(
            crop, panel_items, detection,
            _BBox(0, 0, crop.shape[1], crop.shape[0]))

        # Labels and legends above use the complete context. Object parsers
        # below receive only this panel's ROI, with one explicit origin shift.
        bar_context_image = crop
        bar_context_items = panel_items
        measured_plot = detection.plot_bbox if detection.confidence >= .6 else None
        bar_baseline = detection.x_axis_y
        dx = dy = 0
        roi = panel.isolation_bbox or panel.plot_bbox_analysis
        if roi is not None:
            left, top = max(sx1, int(np.floor(roi[0]))), max(sy1, int(np.floor(roi[1])))
            right = min(sx1 + crop.shape[1], int(np.ceil(roi[2])))
            bottom = min(sy1 + crop.shape[0], int(np.ceil(roi[3])))
            if right <= left or bottom <= top:
                return False
            dx, dy = left - sx1, top - sy1
            crop = crop[dy:bottom - sy1, dx:right - sx1]
            panel_items = [replace(i, bbox=_BBox(i.bbox.x1 - dx, i.bbox.y1 - dy,
                                                i.bbox.x2 - dx, i.bbox.y2 - dy))
                           for i in panel_items]
            detection = replace(
                detection, plot_bbox=_BBox(0, 0, crop.shape[1], crop.shape[0]),
                x_axis_y=detection.x_axis_y - dy if detection.x_axis_y is not None else None,
                y_axis_x=detection.y_axis_x - dx if detection.y_axis_x is not None else None)
            sx1, sy1 = left, top
            self._panel_offset = (sx1, sy1)

        # 同宽、同底且有多根长柱支持的矩形集合比纹理小碎片更可靠。
        # 只凭单个矩形形状仍走原 marker 优先路径，避免抢占方形散点。
        have_bars = self._try_vector_bars(target, panel, structured_only=True)
        truncated_paths = {path_id for warning in panel.warnings
                           if warning.get("code") == "VECTOR_BAR_TRUNCATED"
                           for path_id in warning["pdf_paths"]}
        if have_bars:
            # Keep separately evidenced marker objects in a mixed chart.
            # Only paths attributable to the accepted bodies/texture are excluded.
            bar_series = panel.series
            paths = {path_id for series in bar_series for point in series.points
                     for path_id in point.extra.get("bar_pdf_paths", [])}
            paths.update(i for w in panel.warnings if w.get('code') == 'VECTOR_BAR_LEGEND'
                         for i in w.get('pdf_paths', []))
            paths.update(truncated_paths)
            if self._try_vector_markers(target, panel, legend_styles, excluded_paths=paths, minimum=1):
                panel.series = bar_series + panel.series
            else:
                panel.series = bar_series
            self._mark_significance(panel, target, panel_items)
            self._postprocess_points(panel)
            panel.warnings.append({"code": "VECTOR_BAR_SOURCE", "level": "INFO",
                                   "message": "柱数值端来自 PDF 柱轮廓；纹理与独立符号分层提取"})
            return True

        # 1) 矢量优先：出版 PDF 的 marker 是矢量小形状（填充+描边），误差棒帽
        # 是纯填充——drawing 层面天然可分，精确且确定；<2 个回退 CV 路径
        # 【P1-5】frame 级词序命名禁用：全框重复词对"同排子图标题"型布局
        # 无可靠判据（'ilex'/'ballota' 反复污染系列名）；系列语义命名交给
        # LLM（caption "圆点为 CFA" 映射）与 panel 内真图例区样式两条路径
        if (not (target is not None and target.chart_type == "bar")
                and self._try_vector_markers(target, panel, legend_styles, legend_words=None,
                                    excluded_paths=truncated_paths,
                                    minimum=1 if truncated_paths else 2)):
            self._mark_significance(panel, target, panel_items)
            self._postprocess_points(panel)
            panel.warnings.append({"code": "VECTOR_SOURCE", "level": "INFO",
                                   "message": "数据点来自 PDF 矢量图元（精确提取）"})
            return True

        # A recognized partial body is unresolved, not a new set of raster
        # markers. Keep its evidence for review rather than rediscover its ink.
        if truncated_paths:
            return False

        # 2) CV 路径前：【P4】矢量柱直读（柱状图的柱 = 填充矩形 3-15pt 宽、
        # 高 ≥5pt、高瘦——Alonso p7 实测 371 根，像素解析对紧排柱检 0）
        if self._try_vector_bars(target, panel):
            self._mark_significance(panel, target, panel_items)
            self._postprocess_points(panel)
            panel.warnings.append({"code": "VECTOR_BAR_SOURCE", "level": "INFO",
                                   "message": "柱顶值来自 PDF 矢量填充矩形（精确提取）"})
            return True

        # 3) CV 路径
        x_local = self._local_clone_group(panel.group("x"), sx1, sy1)
        y_local = self._local_clone_group(
            panel.group("y", "left") or panel.group("y"), sx1, sy1)
        if x_local is None or y_local is None:
            return False
        x_model = axis_model_of(x_local)
        y_model = axis_model_of(y_local)
        ctx = ParseContext(
            image=crop, region_bbox=_BBox(0, 0, crop.shape[1], crop.shape[0]),
            page=target.page_no if target is not None else 1,
            source_file="target", figure_id="target",
            items=panel_items, axis_detection=detection,
            x_model=x_model, y_model=y_model,
            mapper=CoordinateMapper(x_model, y_model),
            legend_styles=legend_styles,
        )
        # Classification evidence must govern execution. A failed bar parse
        # stays unresolved; line fragments are not replacement bar objects.
        frame = panel.isolation_bbox or panel.plot_bbox_analysis
        from .bitmap_semantics import frame_pattern_legend
        patterns = (frame_pattern_legend(self._pattern_legends(target), frame)
                    if target is not None and frame else {})
        if target is not None and (target.chart_type in ("unknown", "bar") or patterns):
            verified_only = target.chart_type != "bar"
            measured_bodies = []
            other_lines = False
            if (target.chart_type in ("unknown", "bar") and sum(g.role == "y" for g in panel.axis_groups) == 1
                    and measured_plot is not None and bar_baseline is not None):
                from ..charts.raster_bar_bodies import detect_raster_bars
                from ..charts.bar_structure import solid_bar_step_top
                plot = (max(dx, measured_plot.x1), max(dy, measured_plot.y1),
                        min(dx + crop.shape[1], measured_plot.x2),
                        min(dy + crop.shape[0], measured_plot.y2))
                centers = [t.pixel + dx for t in x_model.ticks if t.kind == "category"]
                if (len(centers) >= 2 and plot[0] < plot[2]
                        and plot[1] < bar_baseline <= plot[3]
                        and abs(bar_baseline - plot[3]) <= .03*(plot[3]-plot[1])):
                    for box, color in detect_raster_bars(bar_context_image, plot, bar_baseline, centers):
                        measured_top = solid_bar_step_top(bar_context_image, box)
                        measured_bodies.append(((box[0]-dx, measured_top-dy, box[2]-dx, box[3]-dy), color))
                    # A label or isolated cap cannot establish a bar chart.
                    # Require comparable measured bodies in separate categories.
                    if measured_bodies:
                        widths = [box[2] - box[0] for box, _ in measured_bodies]
                        median_width = np.median(widths)
                        categories = {min(centers, key=lambda c: abs(c-(box[0]+box[2])/2-dx))
                                      for box, _ in measured_bodies
                                      if .75*median_width <= box[2]-box[0] <= 1.33*median_width}
                        if len(measured_bodies) < 3 or len(categories) < 2:
                            measured_bodies = []
                if measured_bodies and verified_only:
                    # Test for independent data lines only outside the observed
                    # bodies. A dense diagonal hatch inside a bar is not a line.
                    x0, y0 = int(plot[0]-dx), int(plot[1]-dy)
                    exterior = crop[y0:int(np.ceil(plot[3]-dy)), x0:int(np.ceil(plot[2]-dx))].copy()
                    for (l,t,r,b), _ in measured_bodies:
                        exterior[max(0,int(t)-y0):int(np.ceil(b))-y0+1,
                                 max(0,int(l)-x0):int(np.ceil(r))-x0+1] = 255
                    other_lines = self._has_data_lines(exterior)
                if measured_bodies and not other_lines:
                    from .bitmap_semantics import horizontal_bar_styles
                    styles = horizontal_bar_styles(bar_context_image, plot, self._ocr_engine, bar_context_items)
                    if styles:
                        ctx.legend_styles = styles
            result = None if other_lines else self._bar_to_series(
                ctx, panel, patterns, require_hatches=verified_only and not measured_bodies,
                measured_bodies=measured_bodies)
            if result is not None and any(s.points for s in panel.series):
                if measured_bodies:
                    panel.collection["raster_bar_chart"] = True
                self._mark_significance(panel, target, panel_items)
                self._postprocess_points(panel)
                return True
            if target.chart_type == "bar":
                return False
        # 解析策略：line 主链路最可靠（理论 X 锚定 ROI），先跑；无点时按
        # 分类器提示用 bar/scatter 兜底（分类器对彩色折线图可能误判散点）
        raw = self._line_parser.parse(ctx)
        # 【M5】位图柱图会被 line 解析器抢点（柱顶色块被 CV marker 检测
        # 检出 1-N 点，点数门槛骗过分发）——分类器强置信 BAR 且无折线证据
        # （斜线段是数据折线独有；柱边/误差棒是竖线）时优先柱解析，柱失败
        # 再回落 line 原有点（不丢数据）。点数多（≥30）时必非柱图，跳过省时。
        if 0 < len(raw.points) < 30:
            from ..classification.chart_classifier import ChartClassifier

            verdict = ChartClassifier().classify(crop)
            if verdict.chart_type == "bar" and verdict.confidence >= 0.7 \
                    and not self._has_data_lines(crop):
                bar_result = self._bar_to_series(ctx, panel)
                if bar_result is not None and any(s.points for s in panel.series):
                    if target is not None:
                        target.chart_type = "bar"
                    self._mark_significance(panel, target, panel_items)
                    self._postprocess_points(panel)
                    return True
        if len(raw.points) < 2:
            from ..classification.chart_classifier import ChartClassifier

            chart_type = ChartClassifier().classify(crop).chart_type
            if target is not None:
                target.chart_type = chart_type
            fallback_result = None
            if chart_type == "bar":
                fallback_result = self._bar_to_series(ctx, panel)
            elif chart_type == "scatter":
                fallback_result = self._scatter_to_series(ctx, panel)
            if fallback_result is not None and any(s.points for s in panel.series):
                self._mark_significance(panel, target, panel_items)
                self._postprocess_points(panel)
                return True
            if chart_type != "bar":
                # 【P4】柱图兜底触达：分类器把柱状图误判 LINE（Alonso p7
                # 实测）——line 无点时无条件再试 bar（bar_values 空则无损失）
                bar_result = self._bar_to_series(ctx, panel)
                if bar_result is not None and any(s.points for s in panel.series):
                    if target is not None:
                        target.chart_type = "bar"
                    self._mark_significance(panel, target, panel_items)
                    self._postprocess_points(panel)
                    return True
            if target is not None:
                target.chart_type = "line"
        if raw.points:
            circles = [d.marker for d in raw.points if "linked-raster-circle" in d.marker.reasons]
            circle_legend = []
            if target is not None and self.document is not None and {m.filled for m in circles} == {True,False}:
                from ..markers.linked_circles import paired_legend
                complete = self.get_analysis_image(target)
                if complete is not None:
                    words = self._pdf_text_items(target,0,0,complete.shape[1],complete.shape[0]) or []
                    circle_legend = paired_legend(complete, words, circles)
                    if not circle_legend and (self._ocr_engine is not None or self._ocr_provider is not None):
                        words = _items_to_text(self._ocr_page(complete,target.page_no))
                        circle_legend = paired_legend(complete, words, circles)
            self._points_from_line(raw, panel, ctx, sx1, sy1, circle_legend=circle_legend)
            self._mark_significance(panel, target, panel_items)
            self._postprocess_points(panel)
            return True
        return False

    def apply_error_form_guard(self, target) -> None:
        """【事故修复重定位】误差判型（后台线程调用）：unconventional 画法
        → 清空误差字段+WARNING（绝不硬凑数值）。"""
        try:
            _cfgp = getattr(self, "_llm_config_provider", None)
            _lcfg = _cfgp() if _cfgp else None
            if not _lcfg or not target or not target.panels:
                return
            from ..semantics.semantic_layer import run_semantic_task
            for panel in target.panels:
                if not panel.series:
                    continue
                _stars = sum(1 for s_ in panel.series for p_ in s_.points
                             if str(p_.extra.get("marker_shape", "")).startswith("star"))
                _res = run_semantic_task("error_form_classify", {
                    "visual": {"star_markers": _stars},
                    "caption": (getattr(target, "caption", "") or "")[:300],
                }, _lcfg)
                if _res.ok and _res.data["form"] == "unconventional":
                    # A panel-level form classification supplies no point-specific endpoint evidence.
                    panel.warnings.append({
                        "code": "ERROR_FORM_UNSUPPORTED", "level": "WARNING",
                        "message": f"本图误差画法非常规（{_res.data['note']}），请按原图核对已选端点。"})
        except Exception:
            return

    def _metric_domain_filter(self, panel, target) -> None:
        """【批2·项4】参数域过滤：LLM 判定系列是否为目标科研参数（对照
        78 xlsx 指标词表）——非参数系列记入 target.non_metric_series，
        仅在问题中心提示；是否从长表排除由用户在导出时确认。"""
        try:
            _cfgp = getattr(self, "_llm_config_provider", None)
            _lcfg = _cfgp() if _cfgp else None
            if not _lcfg:
                return
            vocab_path = _Path(__file__).resolve().parents[1] / "config" / "metrics_vocab.txt"
            vocab = ""
            try:
                vocab = vocab_path.read_text(encoding="utf-8")[:600]
            except OSError:
                pass
            from ..semantics.semantic_layer import run_semantic_task
            yg = panel.group("y")
            axis_label = (yg.label if yg else "") or ""
            for series in panel.series:
                if not series.points or series.name in (target.non_metric_series or []):
                    continue
                res = run_semantic_task("series_is_metric", {
                    "vocab": vocab, "series_name": series.name or "",
                    "axis_label": axis_label,
                    "legend_words": ",".join((getattr(target, "legend_words", None) or [])[:10]),
                }, _lcfg)
                if res.ok and not res.data["is_metric"]:
                    target.non_metric_series.append(series.name)
                    panel.warnings.append({
                        "code": "NON_METRIC_SERIES", "level": "WARNING",
                        "message": f"系列 {series.name!r} 判定为非目标参数"
                                   f"（{res.data['reason']}）——仅供核对，默认仍导出长表"})
        except Exception:
            return

    @staticmethod
    def _has_data_lines(crop) -> bool:
        """折线证据：区内存在足够长的斜线段（数据折线独有；柱边/误差棒/
        图例框是横竖线）。防分类器把彩色折线图误判 BAR 后抢占分发。"""
        import cv2 as _cv2
        import numpy as _np

        gray = _cv2.cvtColor(crop, _cv2.COLOR_BGR2GRAY)
        edges = _cv2.Canny(gray, 50, 150)
        h = gray.shape[0]
        segs = _cv2.HoughLinesP(edges, 1, _np.pi / 180, threshold=30,
                                minLineLength=max(20, int(0.12 * h)), maxLineGap=3)
        if segs is None:
            return False
        diagonal = 0
        for x1, y1, x2, y2 in segs[:, 0]:
            dx, dy = abs(int(x2) - int(x1)), abs(int(y2) - int(y1))
            if min(dx, dy) >= 3:  # 横竖线（dx 或 dy≈0）不算
                diagonal += 1
        return diagonal >= 2

    def _mark_significance(self, panel: Panel, target, panel_items) -> None:
        """【E1】显著性三层识别（矢量字形签名在 extract_pdf_markers 已天然
        排除：f 型竖线族无曲线/矩形不进 marker；茎签名 h/w≥2.5 也排除星号
        方形）——此处补文本层星号词 + 位置启发，产出 significance 标注。

        防三重混淆（用户拍板语义）：误差棒→提取为 ±sd 数值（进 -sd 列）；
        星号→统计标注（不是数据点也不是误差值）；两者都不丢。
        """
        import re as _re

        marks = [i for i in panel_items
                 if _re.fullmatch(r"\*{1,4}|ns|NS", (i.text or "").strip())]
        if not marks:
            return
        words = ", ".join(sorted({m.text.strip() for m in marks}))
        panel.warnings.append({
            "code": "SIGNIFICANCE_MARKS", "level": "INFO",
            "message": f"检出显著性符号 {len(marks)} 处（{words}）——已按统计标注"
                       f"记录，不作为数据点或误差值（P 档位见导出）"})
        # 先落 panel 层（分析期 schema 尚未建立），build_rule_schema 时汇总
        panel.significance_marks.extend(
            {"panel": panel.label, "text": m.text.strip()} for m in marks)
        schema = getattr(target, "figure_schema", None)
        if schema is not None:
            entries = schema.error_notation.get("significance_marks", []) \
                if isinstance(schema.error_notation, dict) else []
            entries.extend({"panel": panel.label, "text": m.text.strip()}
                           for m in marks)
            schema.error_notation["significance_marks"] = entries

    def _large_bitmap_rects(self, target) -> list[tuple]:
        """框内 ≥2 张大嵌入位图的 PDF 坐标 rect（多子图铁证——Bhatia p5 型
        位图条带布局）。返回 [] = 无此证据。"""
        try:
            _doc = getattr(self.document, "_doc", None)
            if _doc is None or target is None:
                return []
            bx1, by1, bx2, by2 = target.bbox_pt
            frame_area = max((bx2 - bx1) * (by2 - by1), 1.0)
            imgs = []
            for info in _doc[target.page_no - 1].get_image_info():
                b = info.get("bbox")
                if not b:
                    continue
                ix1, iy1, ix2, iy2 = b
                ox = max(0.0, min(ix2, bx2) - max(ix1, bx1))
                oy = max(0.0, min(iy2, by2) - max(iy1, by1))
                inter = ox * oy
                if inter < 0.6 * max((ix2 - ix1) * (iy2 - iy1), 1e-6):
                    continue
                if inter < 0.15 * frame_area:
                    continue
                imgs.append((ix1, iy1, ix2, iy2))
            imgs.sort(key=lambda r: (r[2] - r[0]) * (r[3] - r[1]), reverse=True)
            kept = []
            for r in imgs:
                if all(not (r[0] < k[2] and k[0] < r[2] and r[1] < k[3] and k[1] < r[3])
                       for k in kept):
                    kept.append(r)
            return kept if len(kept) in (2, 3, 4) else []
        except Exception:
            return []

    def _pdf_graphic_regions(self, target) -> Optional[list[BBox]]:
        """Visible native drawings/images, excluding PDF text, in crop pixels.

        Only whitespace proposals consume this negative evidence. Explicit
        labels, native shared-axis grids and manual panel intent keep priority.
        """
        doc = getattr(self.document, "_doc", None)
        if doc is None or target.transform is None:
            return None
        try:
            page = doc[target.page_no - 1]
            rectangles = [d["rect"] for d in page.get_drawings()
                          if (d.get("color") is not None and d.get("stroke_opacity", 1) > 0)
                          or (d.get("fill") is not None and d.get("fill_opacity", 1) > 0)]
            rectangles += [entry["bbox"] for entry in page.get_image_info()]
            regions = []
            for rect in rectangles:
                x1, y1 = target.transform.page_to_analysis(rect[0], rect[1])
                x2, y2 = target.transform.page_to_analysis(rect[2], rect[3])
                regions.append(BBox(x1, y1, x2, y2))
            return regions
        except Exception:
            logger.exception("PDF 图形证据不可用，保留原空白切分")
            return None

    def _split_pdf_grid_by_spines(self, target, image) -> Optional[list[BBox]]:
        """Use native shared-axis junctions before raster spine clustering.

        A column must contain separate vertical axes ending and starting at an
        internal horizontal border. Continuous grid lines and tall bar sides
        cannot supply that junction evidence. All tolerances use target size.
        """
        doc = getattr(self.document, "_doc", None)
        if doc is None or target.transform is None:
            return None
        try:
            drawings = doc[target.page_no - 1].get_drawings()
        except Exception:
            return None
        height, width = image.shape[:2]
        xtol, ytol = .003 * width, .003 * height
        horizontal, vertical = [], []
        for drawing in drawings:
            items = drawing.get("items", [])
            if (len(items) != 1 or items[0][0] != "l"
                    or drawing.get("color") is None
                    or drawing.get("stroke_opacity", 1) <= 0):
                continue
            _, start, end = items[0]
            ax, ay = target.transform.page_to_analysis(start.x, start.y)
            bx, by = target.transform.page_to_analysis(end.x, end.y)
            left, right = max(0., min(ax, bx)), min(float(width), max(ax, bx))
            top, bottom = max(0., min(ay, by)), min(float(height), max(ay, by))
            if abs(ay - by) <= ytol and right - left >= .22 * width and 0 <= ay <= height:
                horizontal.append(((ay + by) / 2, left, right))
            if abs(ax - bx) <= xtol and bottom - top >= .2 * height and 0 <= ax <= width:
                vertical.append(((ax + bx) / 2, top, bottom))

        def clusters(segments, tolerance):
            groups = []
            for segment in sorted(segments):
                if not groups or segment[0] - groups[-1][0][0] > tolerance:
                    groups.append([])
                groups[-1].append(segment)
            return groups

        rows = []
        for group in clusters(horizontal, ytol):
            intervals = sorted((s[1], s[2]) for s in group)
            right = intervals[0][1]
            connected = True
            for left, end in intervals[1:]:
                if left > right + xtol:
                    connected = False
                right = max(right, end)
            if connected and right - intervals[0][0] >= .6 * width:
                rows.append((float(np.median([s[0] for s in group])), intervals[0][0], right))
        if len(rows) < 2:
            return None
        columns = []
        for group in clusters(vertical, xtol):
            intervals = sorted((s[1], s[2]) for s in group)
            end = intervals[0][1]
            connected = True
            for start, bottom in intervals[1:]:
                if start > end + ytol:
                    connected = False
                end = max(end, bottom)
            if connected and end - intervals[0][0] >= .6 * height:
                columns.append((float(np.median([s[0] for s in group])), intervals))
        def has_junction(intervals, y):
            margin = .02 * height
            if any(top < y - margin and bottom > y + margin for top, bottom in intervals):
                return False  # overdraw cannot turn one continuous grid line into two axes
            above = [bottom for top, bottom in intervals
                     if top < y - margin and y - ytol <= bottom <= y + margin]
            below = [top for top, bottom in intervals
                     if bottom > y + margin and y - margin <= top <= y + ytol]
            return any(top - bottom <= ytol for bottom in above for top in below)

        internal_rows = []
        for y, left, right in rows:
            junctions = [x for x, intervals in columns
                         if left - xtol <= x <= right + xtol
                         and has_junction(intervals, y)]
            if junctions and max(junctions) - min(junctions) >= .15 * width:
                internal_rows.append(y)
        if not internal_rows:
            return None
        separators = [x for x, intervals in columns if .2 * width < x < .8 * width
                      and all(has_junction(intervals, y) for y in internal_rows)]
        if not separators:
            return None
        xs = [0.] + separators + [float(width)]
        ys = [0.] + internal_rows + [float(height)]
        if (min(b - a for a, b in zip(xs, xs[1:])) < .15 * width
                or min(b - a for a, b in zip(ys, ys[1:])) < .12 * height):
            return None
        overlap = .003 * height
        return [BBox(left, top - (overlap if row else 0), right,
                     bottom + (overlap if row < len(ys) - 2 else 0))
                for row, (top, bottom) in enumerate(zip(ys, ys[1:]))
                for left, right in zip(xs, xs[1:])]

    def _count_vector_bars(self, target) -> int:
        """框内矢量柱计数，与取点共用候选和 XY 裁剪边界。"""
        return len(self._vector_bar_candidates(target))

    def _vector_bar_candidates(self, target, panel_bbox=None, *, structured_only=False,
                               evidence_bbox=None, include_truncated=False):
        """共同底边/宽度集合可保留矮柱；无集合证据时保留旧长柱兜底。"""
        if target is None or getattr(target, "transform", None) is None:
            return []
        doc = getattr(self.document, "_doc", None)
        if doc is None:
            return []
        try:
            page = doc[target.page_no - 1]
            drawings = page.get_drawings()
            clip = target.transform.clip_pt or target.transform.bbox_pt
            scale = target.transform.scale
        except Exception:
            return []
        from ..markers.vector_markers import _to_bgr

        bounds = panel_bbox or (0.0, 0.0, (clip[2] - clip[0]) * scale,
                                (clip[3] - clip[1]) * scale)
        panel_width_pt = (bounds[2] - bounds[0]) / scale
        candidates = []
        from ..markers.vector_bar_geometry import filled_bar_bodies
        for path_id, d, rect, ring in filled_bar_bodies(drawings):
            if rect is None or rect.width <= 0 or rect.height <= 0:
                continue
            w_pt, h_pt = rect.width, rect.height
            legacy = 3.0 <= w_pt <= 15.0 and h_pt >= 5.0 and w_pt / h_pt < 0.5
            structural = 0.01 * panel_width_pt <= w_pt <= 0.12 * panel_width_pt and h_pt >= 0.25 * w_pt
            if not (legacy or structural):
                continue
            cx_pt = (rect.x0 + rect.x1) / 2
            px = (cx_pt - clip[0]) * scale
            top_py = (rect.y0 - clip[1]) * scale
            bottom_py = (rect.y1 - clip[1]) * scale
            edge_tol = 0.05 * w_pt * scale
            if not (bounds[0] - edge_tol <= px <= bounds[2] + edge_tol
                    and bounds[1] - edge_tol <= top_py <= bounds[3] + edge_tol):
                continue
            # 截掉柱底时仍可按旧规则保留长柱顶；强集合必须看到完整底边。
            structural = structural and bottom_py <= bounds[3] + edge_tol
            candidates.append({
                "x": px, "top": top_py, "bottom": bottom_py,
                "color_bgr": (255,255,255) if ring else _to_bgr(d.get("fill") or d.get("color")),
                "w_pt": w_pt, "h_pt": h_pt, "legacy": legacy, "structural": structural,
                "path_id": path_id, "body_bbox_pt": tuple(rect), "ring": ring,
            })

        # A thin rectangular ring over a solid fill is one physical body.
        for ring in [c for c in candidates if c["ring"]]:
            fills = [c for c in candidates if not c["ring"] and
                     max(abs(a-b) for a,b in zip(c["body_bbox_pt"],ring["body_bbox_pt"]))
                     <= .05*min(c["w_pt"],c["h_pt"])]
            if len(fills) == 1:
                fills[0].setdefault("outline_paths", []).append(ring["path_id"])
                candidates.remove(ring)
            else:
                ring["legacy"] = False  # outlined swatches require a shared physical baseline

        if sum(bar["structural"] and bar["h_pt"] >= 2 * bar["w_pt"] for bar in candidates) >= 2:
            from ..markers.vector_markers import extract_pdf_markers

            markers = extract_pdf_markers(page, target.transform, bounds)
            # 真实 marker 横跨细茎且位于茎内部：茎端是误差界，不能当柱顶。
            # 柱内斜纹碎片比柱更窄，不满足该几何关系，不会屏蔽纹理柱。
            candidates = [bar for bar in candidates if not any(
                marker.bbox.x1 < bar["x"] - 0.5 * bar["w_pt"] * scale
                and marker.bbox.x2 > bar["x"] + 0.5 * bar["w_pt"] * scale
                and bar["top"] + 0.5 * marker.bbox.height < marker.center.y
                < bar["bottom"] - 0.5 * marker.bbox.height
                for marker in markers
            )]

        # 上方图例不参与基线；至少两根高瘦柱才能为同宽矮柱提供集合证据。
        # 方形 marker 即使成排、同底，也不能单独触发柱优先。
        lower_limit = bounds[1] + 0.45 * (bounds[3] - bounds[1])
        pool = [bar for bar in candidates if bar["structural"] and bar["bottom"] >= lower_limit]
        coherent = []
        for seed in pool:
            cohort = [bar for bar in pool
                      if abs(bar["w_pt"] - seed["w_pt"]) <= 0.2 * seed["w_pt"]
                      and abs(bar["bottom"] - seed["bottom"]) <= 0.1 * seed["w_pt"] * scale]
            if len(cohort) < 3 or sum(bar["h_pt"] >= 2 * bar["w_pt"] for bar in cohort) < 2:
                continue
            centers = sorted(bar["x"] for bar in cohort)
            if any(b - a < 0.7 * seed["w_pt"] * scale for a, b in zip(centers, centers[1:])):
                continue
            if len(cohort) > len(coherent):
                coherent = cohort
        if coherent:
            # 强组只负责补足矮柱，不能截掉其他底边/方向的旧合格长柱。
            # 上方悬空图例仍不进入该集合；堆叠上段由接边关系补入。
            coherent.extend(bar for bar in candidates if bar["legacy"]
                            and bar["bottom"] >= lower_limit and bar not in coherent)
            # 保留与已锚定底段同宽、上下边相接的堆叠段。
            changed = True
            while changed:
                changed = False
                for bar in candidates:
                    if bar in coherent:
                        continue
                    if any(abs(bar["w_pt"] - kept["w_pt"]) <= 0.2 * kept["w_pt"]
                           and abs(bar["x"] - kept["x"]) <= 0.1 * kept["w_pt"] * scale
                           and abs(bar["bottom"] - kept["top"]) <= 0.1 * kept["w_pt"] * scale
                           for kept in coherent):
                        coherent.append(bar)
                        changed = True
            result = coherent
        else:
            result = [] if structured_only else [bar for bar in candidates if bar["legacy"]]
        # Open-outline evidence is panel scoped: it must not force the target
        # layout classifier to collapse a grid of independently framed charts.
        from ..markers.vector_bars import annotate_hatch_paths, merge_bar_paths, open_outline_bars
        if panel_bbox is not None:
            outlines = open_outline_bars(drawings, target.transform, bounds,
                                         evidence_bounds=evidence_bbox)
            result = merge_bar_paths(result, [bar for bar in outlines if include_truncated or not bar["missing_edges"]])
        annotate_hatch_paths(result, drawings)
        return result

    def _try_vector_bars(self, target, panel, *, structured_only=False) -> bool:
        """矢量柱顶直读；有集合证据时包含同宽矮柱与白底纹理柱。"""
        from .crop_isolation import compute_isolation_bbox

        # Native frame endpoints calibrate the full physical axis. Only their
        # visible intersection owns objects; an explicit manual ROI stays first.
        object_roi = panel.isolation_bbox or (
            compute_isolation_bbox(panel) if panel.plot_bbox_analysis is not None else panel.bbox_analysis)
        candidates = self._vector_bar_candidates(
            target, object_roi,
            structured_only=structured_only, evidence_bbox=panel.bbox_analysis,
            include_truncated=True)
        panel.warnings = [w for w in panel.warnings if w.get("code") != "VECTOR_BAR_TRUNCATED"]
        for bar in candidates:
            if bar.get("missing_edges"):
                panel.warnings.append({
                    "code": "VECTOR_BAR_TRUNCATED", "level": "WARNING",
                    "message": "裁剪边界截断柱体，已保留轮廓和纹理证据；请扩大范围后重新取点",
                    "body_bbox_pt": list(bar["body_bbox_pt"]),
                    "missing_edges": bar["missing_edges"],
                    "pdf_paths": [bar["path_id"], *bar.get("outline_paths", []), *bar.get("hatch_paths", [])]})
        candidates = [bar for bar in candidates if not bar.get("missing_edges")]
        if not candidates or (len(candidates) < 2 and not candidates[0].get("outline")):
            return False
        # 系列归属：颜色+宽度聚类（同组三柱 CFA/NFA/NFA+40 颜色不同）
        by_key: dict[tuple, list] = {}
        for bar in candidates:
            color = bar["color_bgr"]
            key = None
            pattern = bar.get("pattern", "plain")
            for (k_color, k_w, k_pattern), bars in by_key.items():
                if (abs(k_w - bar["w_pt"]) <= .2*k_w
                        and k_pattern == pattern
                        and max(abs(a-b) for a,b in zip(k_color,color)) <= 4):
                    key = (k_color, k_w, k_pattern)
                    break
            if key is None:
                key = (color, bar["w_pt"], pattern)
                by_key.setdefault(key, [])
            by_key[key].append(bar)
        y_left = panel.group("y", "left") or panel.group("y")
        y_left_id = y_left.group_id if y_left else ""
        from ..markers.vector_errorbars import native_endpoint_candidates
        from .vertical_error import adopt_candidates
        doc = getattr(self.document, "_doc", None)
        drawings = doc[target.page_no - 1].get_drawings() if doc is not None else []
        from ..markers.vector_bars import native_bar_legend
        body_paths = {i for bar in candidates for i in
                      [bar['path_id'], *bar.get('outline_paths', []), *bar.get('hatch_paths', [])]}
        legend = (native_bar_legend(doc[target.page_no-1], drawings, target.transform,
                                    panel.bbox_analysis, body_paths) if doc is not None else [])
        if not legend and any(bar.get("joined_outline") for bar in candidates) and hasattr(self.document, "render_crop"):
            from ..markers.vector_bars import outlined_text_legend
            legend = outlined_text_legend(drawings, target, panel.bbox_analysis, body_paths,
                                          self.get_analysis_image(target))
        panel.warnings = [w for w in panel.warnings if w.get('code') != 'VECTOR_BAR_LEGEND']
        if legend:
            panel.warnings.append(dict(code='VECTOR_BAR_LEGEND', level='INFO',
                message='已按相邻标签识别图例色块。', pdf_paths=[i for row in legend for i in row['paths']]))
        series_list: list[Series] = []
        for index, ((color, _w, pattern), bars) in enumerate(
                sorted(by_key.items(), key=lambda kv: -len(kv[1]))):
            bars.sort(key=lambda b: b["x"])
            series = Series(name=f"Bar {index + 1}", axis_group_id=y_left_id,
                            color_bgr=color, marker_shape="bar")
            names = {row['text'] for row in legend if max(abs(a-b) for a,b in zip(row['color'],color)) <= 4}
            if len(names) == 1 and sum(k[0] == color for k in by_key) == 1:
                series.name = names.pop()
            for bar in bars:
                point = DataPoint(
                    pixel_x=bar["x"], pixel_y=bar.get("value_y", bar["top"]),
                    confidence=0.9, source="auto",
                    extra={"layer": "bar", "vector": True,
                           "marker_color": list(color), "bar_height_pt": bar["h_pt"],
                           "bar_pattern": pattern, "bar_body_bbox_pt": bar["body_bbox_pt"],
                           "bar_pdf_paths": [bar["path_id"], *bar.get("outline_paths", []), *bar.get("hatch_paths", [])]})
                if bar.get("joined_outline"):
                    point.extra["bar_joined_outline"] = True
                endpoints = native_endpoint_candidates(drawings, target.transform, point.pixel_x,
                    point.pixel_y, bar["w_pt"] * target.transform.scale, object_roi)
                if len(endpoints) == 2 and hasattr(self.document, "render_crop"):
                    from ..markers.vector_bars import visible_cap_or_tie
                    endpoints = visible_cap_or_tie(endpoints, self.get_analysis_image(target), point.pixel_y,
                                                   bar["w_pt"] * target.transform.scale)
                adopt_candidates(point, endpoints)
                series.points.append(point)
            series_list.append(series)
        if not any(s.points for s in series_list):
            return False
        panel.series = series_list
        return True

    def _panel_legend_styles(self, crop, panel_items, detection, sub):
        """【E3a】框内图例样式（纯规则，无 LLM 也工作）：异常静默降级为空。
        【P1-5】排除子图标题带词（panel 顶部 15% 内——'subsp. ilex' 等曾
        被 LegendDetector 误检成图例样式名污染系列名）。"""
        try:
            from ..legends.legend_detector import LegendDetector, LegendParser

            bbox = LegendDetector().detect(panel_items, sub, detection)
            if bbox is None:
                return []
            title_band_bottom = sub.y1 + 0.15 * sub.height
            inner = [i for i in panel_items
                     if i.bbox.center.y > title_band_bottom]
            return LegendParser().parse(crop, bbox, inner) or []
        except Exception:
            return []

    def _frame_legend_words(self, target) -> list[str]:
        """【GUI 修复】目标全框图例词（图例在数据 panel 之外的常见排版——
        Alonso 图例行在图区上方、切分后图例带又被当碎片滤掉）。

        判据：框内**重复出现 ≥2 次**的非数字词（图例按行重复排布是其独有
        特征——轴标签/显著性表头/ANOVA 行只出现一次；LegendDetector 选区
        在全框词海里不可控）。排除单位符号词（μmol/m–2/s–1/括号）与星号。
        【P1-5】加聚集判据：子图标题词（subsp. ilex/ballota 在各子图顶部
        重复出现）y 跨度大（分散），真图例带词 y 跨度小（同一带内）——
        仅 y 跨度 <80px 的聚集词才算图例词。"""
        if target is None:
            return []
        image = self.get_analysis_image(target)
        if image is None:
            return []
        items = self._pdf_text_items(target, 0, 0, image.shape[1], image.shape[0])
        if not items:
            return []
        from collections import defaultdict

        pos: dict[str, list[tuple[float, float]]] = defaultdict(list)
        first_order: list[str] = []
        for item in items:
            word = (item.text or "").strip()
            if not (2 <= len(word) <= 12):
                continue
            if _is_numeric(word):
                continue
            if set(word) <= set("*.nsNS–—- "):
                continue                     # 显著性符号/破折号
            if any(ch in word for ch in "()μµ°/") or word.lower() in (
                    "significant", "effects", "significance", "values", "treatment",
                    "subsp", "subsp.", "ssp"):
                continue                     # 轴标签单位/显著性表头/子图标题
            pos[word].append((item.bbox.y1, item.bbox.x1))
            if word not in first_order:
                first_order.append(word)
        repeated = []
        for word in first_order:
            ys = [p[0] for p in pos[word]]
            xs = [p[1] for p in pos[word]]
            # 【P1-5】双聚集判据：y 跨度 <80px（同一带内）且 x 跨度 <60% 框宽
            # （图例词横向挤在一起；同排两个子图的标题词同 y 行但 x 相距全框
            # ——'ilex'/'ballota' 由此排除）
            if len(ys) >= 2 and (max(ys) - min(ys)) < 80.0 \
                    and (max(xs) - min(xs)) < 0.6 * image.shape[1]:
                repeated.append(word)
        return repeated

    def _frame_legend_word_boxes(self, target, panel) -> list[tuple]:
        """【P1-4】图例带的词 bbox 列表（analysis 坐标，仅与 panel 相交的）：
        真图例带 = 词重复出现且 y 聚集（<80px）。子图标题词 y 分散不成带。
        供 marker 提取剔除图例样式样本（图例上的小▲●■不是数据点）。"""
        if target is None:
            return []
        image = self.get_analysis_image(target)
        if image is None:
            return []
        items = self._pdf_text_items(target, 0, 0, image.shape[1], image.shape[0])
        if not items:
            return []
        from collections import defaultdict

        pos: dict[str, list] = defaultdict(list)
        for item in items:
            word = (item.text or "").strip()
            if not (2 <= len(word) <= 12) or _is_numeric(word):
                continue
            if set(word) <= set("*.nsNS–—- ") or any(ch in word for ch in "()μµ°/"):
                continue
            pos[word].append(item)
        px1, py1, px2, py2 = panel.bbox_analysis
        boxes = []
        for word, its in pos.items():
            ys = [i.bbox.y1 for i in its]
            if len(ys) < 2 or (max(ys) - min(ys)) >= 80.0:
                continue
            for i in its:
                bx1, by1, bx2, by2 = i.bbox.x1, i.bbox.y1, i.bbox.x2, i.bbox.y2
                if bx2 >= px1 - 40 and bx1 <= px2 + 40 and by2 >= py1 - 40 and by1 <= py2 + 40:
                    boxes.append((bx1, by1, bx2, by2))
        return boxes

    def _legend_words(self, panel_items, detection, sub) -> list[str]:
        """【批次 5】图例区文本词（按阅读序）：黑白图例配色失败时的词序命名
        依据（词序 ↔ 系列聚类序对齐，warning 明示可改——可撤销）。"""
        try:
            from ..legends.legend_detector import LegendDetector, _is_numeric_text

            bbox = LegendDetector().detect(panel_items, sub, detection)
            if bbox is None:
                return []
            words = [i for i in panel_items
                     if bbox.contains(i.bbox.center)
                     and not _is_numeric_text(i.text)
                     and 2 <= len(i.text.strip()) <= 20
                     and not set(i.text.strip()) <= set("*.nsNS–—- ")]
            words.sort(key=lambda i: (round(i.bbox.y1 / 30.0), i.bbox.x1))
            return [w.text.strip() for w in words]
        except Exception:
            return []

    def frame_semantic_words(self, target) -> list[str]:
        """【E3 环节 2】框内语义候选词（给 LLM 系列命名做原料）：caption
        候选词（【P1-5】图例语义常写在图名里——"圆点为 CFA"，逗号/分号分隔
        的处理名词组优先）+ panel 级图例词 + 全框非数字短词（宽松收集——
        配对筛选交给 LLM，绝不在规则层猜）。"""
        words: list[str] = []
        caption = (getattr(target, "caption", "") or "")
        if caption:
            import re as _re

            # caption 中 "circles, CFA" / "symbols: ● CFA" 类词组：抓 2-12 字符
            # 的候选词（排除介词/冠词/数字），保序去重
            stop = {"and", "the", "of", "in", "with", "for", "to", "from", "at",
                    "on", "by", "values", "are", "is", "as", "open", "closed",
                    "circles", "triangles", "squares", "symbols", "filled"}
            for chunk in _re.split(r"[,;:()]", caption):
                w = chunk.strip()
                if 1 <= len(w) <= 12 and w.isalnum() and w.lower() not in stop \
                        and not w.isdigit() and w not in words:
                    words.append(w)
        for panel in target.panels:
            for series in panel.series:
                if (series.name and not series.name.startswith(
                        ("Series", "Unknown", "bar", "scatter", "Manual"))
                        and series.name not in words):
                    words.append(series.name)
        frame = self._frame_legend_words(target)
        for word in frame:
            if word not in words:
                words.append(word)
        return words[:40]

    def apply_legend_selection(self, target, page_no: int, bbox_pt, *, panel=None) -> str:
        """Apply legend text and colours only to the explicitly selected panel."""
        if panel is None and len(target.panels) == 1:
            panel = target.panels[0]
        if not any(p is panel for p in target.panels):
            return "请先选择需要补充图例的子图"
        if self.document is None:
            return "未打开文档"
        # 按框选区域高分辨率渲染 + PDF 文本层词（与目标分析同链路）
        dummy = ExtractionTarget(
            page_no=page_no, bbox_pt=tuple(float(v) for v in bbox_pt),
            kind="chart", selection_method=SelectionMethod.MANUAL)
        image = self._build_analysis_image(dummy)
        items = self._pdf_text_items(dummy, 0, 0, image.shape[1], image.shape[0])
        progress_checkpoint()
        if items is None or len(items) < 2:
            items = [TextItem(text=i.text, bbox=i.bbox, confidence=i.confidence)
                     for i in _items_to_text(_ocr_of(self, image))]
        from ..models.schemas import BBox as _BBox
        from ..legends.legend_detector import LegendDetector, LegendParser
        from ..axes.axis_detector import AxisDetectionResult

        detection = AxisDetectionResult()
        detection.plot_bbox = _BBox(0, 0, image.shape[1], image.shape[0])
        legend_bbox = LegendDetector().detect(items, detection.plot_bbox, detection)
        if legend_bbox is None:
            return "框选区域内未识别出图例（需成排短文本）——请更贴近图例文字框选"
        styles = LegendParser().parse(image, legend_bbox, items) or []
        if not styles:
            return "图例文字已识别但未配到色块（黑白图例暂不支持自动配色）"
        # 【批2·项2】LLM 优先：图例词条语义判定（哪些是真系列名+正名）——
        # OCR 无理解能力（连读词/噪声词分不出），LLM 有；失败回退纯规则
        try:
            from ..semantics.semantic_layer import run_semantic_task
            llm_cfg = getattr(self, "_llm_config_provider", None) and self._llm_config_provider()
            if llm_cfg:
                entries = [{"text": st.name} for st in styles]
                res = data_step(run_semantic_task, "legend_semantics", {"entries": entries}, llm_cfg)
                if res.ok:
                    kept = []
                    for st, item in zip(styles, res.data["entries"]):
                        if not item["is_series"]:
                            continue          # LLM 判非系列名（噪声/单位词）→ 剔除
                        if item["clean"] and item["clean"] != st.name:
                            st.name = item["clean"]
                        kept.append(st)
                    if kept:
                        styles = kept
        except TaskCancelled:
            raise
        except Exception:
            pass  # LLM 失败=纯规则现状
        # 【E3b 黑白防线】图例样式全部近同色（黑白/灰度图例——色距两两
        # <30）时颜色重归属无意义（所有点都归到第一个样式，用户实测系列
        # 全变同一个名）：只按样式词序给未命名系列（Series/Unknown 前缀）
        # 重命名，不重归属点
        mono = all(
            float(np.linalg.norm(np.array(a.color_bgr, dtype=float)
                                 - np.array(b.color_bgr, dtype=float))) < 30
            for a in styles for b in styles)
        renamed = 0
        if mono:
            progress_checkpoint()
            begin_commit()
            return self._rename_by_legend_words(panel, styles)
        # 点按颜色重归属（彩色图例）：按**原系列**整体映射（系列主色 →
        # 最近图例样式，色距 ≤60 生效；>60 保留原名——单点不做归属，
        # 防顺序混乱/单点误归属——用户实测"取点全是混乱"的来源）
        order: list[str] = []
        new_series: dict[str, Series] = {}
        for series in panel.series:
            progress_checkpoint()
            namer = series.name
            colors = [pt.extra.get("marker_color") for pt in series.points
                      if pt.extra.get("marker_color") is not None]
            if colors and series.points[0].source != "manual":
                rgb = np.array([colors[0][2], colors[0][1], colors[0][0]], dtype=float)
                best = min(styles, key=lambda st: float(np.linalg.norm(
                    rgb - np.array(st.color_bgr, dtype=float))))
                dist = float(np.linalg.norm(rgb - np.array(best.color_bgr, dtype=float)))
                if dist <= 60:
                    namer = best.name
            if namer not in new_series:
                new_series[namer] = Series(name=namer,
                                           axis_group_id=series.axis_group_id)
                order.append(namer)
            new_series[namer].points.extend(series.points)
        if new_series:
            progress_checkpoint()
            begin_commit()
            panel.series = [new_series[n] for n in order]
            renamed += sum(1 for s in panel.series
                           if not s.name.startswith(("Series", "Unknown", "bar", "scatter")))
            self.recalc.recompute_panel(panel)
        return (f"图例已应用：{len(styles)} 个系列名"
                f"（{', '.join(s.name for s in styles[:6])}），重命名后 {renamed} 个系列")

    def _rename_by_legend_words(self, panel, styles) -> str:
        """黑白图例（样式近同色）：颜色重归属无意义——按样式词序给未命名
        系列（Series/Unknown 前缀）重命名，不重归属点。"""
        renamed = 0
        unnamed = [s for s in panel.series
                   if s.name.startswith(("Series", "Unknown"))]
        for series, style in zip(unnamed, styles * max(1, len(unnamed))):
            series.name = style.name
            renamed += 1
        if renamed:
            return (f"图例已应用（黑白按词序）：{renamed} 个系列重命名为 "
                    f"{', '.join(s.name for s in styles[:6])}——如与实际不符可手动改")
        return "图例样式与系列对不上（黑白图例按词序命名仅对未命名系列生效）"

    def _points_from_line(self, raw, panel: Panel, ctx, sx1: int, sy1: int, *, circle_legend=()) -> None:
        """line 解析点 → 系列归属 + 全局像素存储（误差棒端一并偏移）。"""
        markers = [p.marker for p in raw.points]
        assignment = self._tracker.assign_series(markers, ctx.legend_styles or raw.series_styles)

        y_left = panel.group("y", "left") or panel.group("y")
        y_left_id = y_left.group_id if y_left else ""
        by_name: dict[str, Series] = {}
        for index, point_detection in enumerate(raw.points):
            name = assignment.get(index, "Unknown Series")
            marker = point_detection.marker
            if any(np.hypot(marker.center.x+sx1-center.x, marker.center.y+sy1-center.y) <= 1.3*radius
                   for _,center,_,_,radius in circle_legend):
                continue
            if "linked-raster-circle" in marker.reasons and circle_legend:
                names = {label for label,_,filled,color,_ in circle_legend if filled == marker.filled
                         and max(abs(a-b) for a,b in zip(color,marker.color_bgr)) <= 45}
                if len(names) == 1:
                    name = names.pop()
            series = by_name.get(name)
            if series is None:
                # 系列→Y 轴归属由 _postprocess_points 按数据越界比例统一判定
                # （P6：替代"第 2+ 系列挂 Y2"的顺序启发式）
                series = Series(name=name, axis_group_id=y_left_id)
                by_name[name] = series
            data_point = DataPoint(
                pixel_x=marker.center.x + sx1, pixel_y=marker.center.y + sy1,
                confidence=marker.score, source="auto",
                extra={"marker_shape": marker.shape, "marker_color": list(marker.color_bgr)},
            )
            if "linked-raster-circle" in marker.reasons:
                data_point.extra.update(marker_filled=marker.filled, marker_evidence="linked-raster-circle")
                series.marker_shape = marker.shape
                if point_detection.errorbar is None and any(d.errorbar for d in raw.points):
                    data_point.extra["error_review_reason"] = "圆外未见可独立归属的误差端帽，请核对原图。"
            if point_detection.errorbar is not None:
                from .vertical_error import adopt_candidates
                adopt_candidates(data_point, point_detection.errorbar.endpoint_candidates(sx1, sy1))
            series.points.append(data_point)
        panel.series = list(by_name.values())

    def _postprocess_points(self, panel: Panel) -> None:
        """取点后处理（P1 统一，首取/重取一致）：全局轴组重算数值 →
        人工修正前的机器原始值快照（第三十九节）→ 置信度驱动审核状态。"""
        self._assign_series_to_y_axes(panel)
        self.recalc.recompute_panel(panel)
        for series in panel.series:
            for point in series.points:
                point.original_y_value = point.y_value
                point.review_state = ReviewState.FORCED_REVIEW if (point.extra.get("calibration_pending")
                    or point.extra.get("error_review_reason")) else (
                    ReviewState.AUTO_PASSED if point.confidence >= 0.85
                    else ReviewState.FORCED_REVIEW if point.confidence < 0.6
                    else ReviewState.PENDING
                )
        from .calibration_recovery import refresh_endpoint_warnings
        refresh_endpoint_warnings(panel)

    def _assign_series_to_y_axes(self, panel: Panel) -> None:
        """【P6】系列→Y 轴归属（替代"第 2+ 系列挂 Y2"的纯顺序启发式）。

        双 Y 两轴共享同一绘图区像素，数据越界判别失效——改按样式匹配：
        1) 右轴刻度词带色（文献惯例：右轴与其系列同色，如绿轴=gs 系列）→
           系列 marker 主色与右轴色最近邻匹配（≤60 距离挂右轴）；
        2) 右轴未染色 → 顺序启发式兜底（第 2+ 系列挂 Y2），与 V1 行为一致。"""
        y_left = panel.group("y", "left") or panel.group("y")
        y_right = next((g for g in panel.axis_groups
                        if g.role == "y" and g.side == "right"), None)
        if y_left is None or y_right is None or len(panel.series) < 2:
            return

        def series_color(series: Series):
            colors = [p.extra.get("marker_color") for p in series.points
                      if p.extra.get("marker_color")]
            if not colors:
                return None
            return tuple(float(np.median([c[k] for c in colors])) for k in range(3))

        if y_right.tick_color is not None:
            right_rgb = np.array(y_right.tick_color, dtype=float)
            # marker 颜色是 BGR，轴词颜色是 RGB——统一成 RGB 比较
            for series in panel.series:
                avg = series_color(series)
                if avg is None:
                    continue
                avg_rgb = np.array([avg[2], avg[1], avg[0]], dtype=float)
                if float(np.linalg.norm(avg_rgb - right_rgb)) <= 60:
                    series.axis_group_id = y_right.group_id
                else:
                    series.axis_group_id = y_left.group_id
            return

        # 兜底：顺序启发式（首个系列挂左轴，其余挂右轴）
        for index, series in enumerate(panel.series):
            if index >= 1:
                series.axis_group_id = y_right.group_id

    def _panel_axis_var_word(self, target, panel, role: str) -> str:
        """【P0-2】panel 自身轴变量词：Y=左/右外侧紧邻带（±21.6pt）内 1-4 字母
        纯字母词（轴标题变量名，如 'A'/'gs'——数字刻度词与含符号单位词不算）；
        X=底/顶带。取词频最高者（外扩采集带里的轴标题词在带内竖排/横排出现）。
        空返回=本 panel 无轴变量词可校验。"""
        try:
            px1, py1, px2, py2 = panel.bbox_analysis
            if role == "y":
                # Preserve the original 300-DPI band in physical units. A
                # fixed 90 px includes in-plot annotations at lower DPI.
                band = 21.6 * target.transform.scale if target and target.transform else 90
                sx1, sy1, sx2, sy2 = int(px1 - band), int(py1), int(px1 + band), int(py2)
            else:
                sx1, sy1, sx2, sy2 = int(px1), int(py2) - 50, int(px2), int(py2) + 50
            items = self._pdf_text_items(target, sx1, sy1, sx2, sy2) or []
            from collections import Counter

            counts = Counter()
            for i in items:
                w = (i.text or "").strip()
                if not (1 <= len(w) <= 4) or not w.isalpha():
                    continue
                if w.lower() in ("subsp", "ssp"):
                    continue
                counts[w] += 1
            if not counts:
                return ""
            # 出现 ≥2 次优先（竖排标题被词切分后变量词本身通常完整出现）
            for w, c in counts.most_common():
                if c >= 2:
                    return w
            return counts.most_common(1)[0][0]
        except Exception:
            return ""

    def _inherit_shared_axis(self, target, panels: list[Panel], role: str) -> int:
        """【P3/P6】共享轴网格的轴刻度继承：轴失败的 panel 克隆共享方向上
        成功兄弟的轴组；共享 Y 按各自实测绘图区投影刻度位置。

        X = 同列继承（bbox x 重叠 ≥60%，优先下方——共享网格的 X 标签
            标在最底行）；
        Y = 同行继承（bbox y 重叠 ≥60%，优先左方——Y 标签标在每行首列，
            Chaudhary/Lyu 双向共享网格：行内共享 Y、列内共享 X）。
        【P0-2】target 用于 panel 轴变量词校验。
        返回继承成功的 panel 数。"""
        def group_of(p: Panel) -> Optional[AxisGroup]:
            return p.group(role)

        def ready(p: Panel) -> bool:
            g = group_of(p)
            return g is not None and len(g.ticks) >= 2

        def donor_ok(p: Panel) -> bool:
            g = group_of(p)
            # 继承组不做二次 donor（避免链式传递）；原生组才可信
            return ready(p) and not str(g.ticks[0].source or "").startswith("inherited")

        cross = 0 if role == "x" else 1   # x: 同列看 x 重叠；y: 同行看 y 重叠

        def overlap(a: Panel, b: Panel) -> float:
            a1, a2 = a.bbox_analysis[cross], a.bbox_analysis[cross + 2]
            b1, b2 = b.bbox_analysis[cross], b.bbox_analysis[cross + 2]
            ov = min(a2, b2) - max(a1, b1)
            return max(ov, 0.0) / max(min(a2 - a1, b2 - b1), 1e-6)

        inherited = 0
        for panel in panels:
            if ready(panel):
                continue
            local = group_of(panel)
            if (panel.calibration_mode == 'manual' or local and (
                    local.calibration_cleared or local.manual_model_type or
                    any(t.source == 'manual' for t in local.ticks) or
                    local.review_state in (ReviewState.CONFIRMED, ReviewState.MANUAL_CORRECTED))):
                continue
            if role == 'y' and any(w.get('code')=='LOCAL_Y_REQUIRES_REVIEW' for w in panel.warnings):
                continue
            donors = [q for q in panels if q is not panel and donor_ok(q)
                      and overlap(panel, q) >= 0.6]
            if not donors:
                continue
            # donor = 共享方向上**距离最近**的成功子图（上/下、左/右皆可——
            # X 标签可在底行也可在中缝上方、Y 可在左也可在右，统一按最近取）
            if role == "x":
                donor = min(donors, key=lambda q: abs(q.bbox_analysis[1] - panel.bbox_analysis[1]))
            else:
                donor = min(donors, key=lambda q: abs(q.bbox_analysis[0] - panel.bbox_analysis[0]))
            src = group_of(donor)
            # 【P0-2】单位词校验（三档）：本 panel 自身轴变量词与 donor 轴标题
            # 变量不同 → 拒绝继承（Alonso Fig2：左列 A 图误继承右列 gs 轴，
            # 左右子图值域撞车——用户实测"右边取到左边数据"的根因）；
            # 本 panel 无变量词 → 允许继承但标 FORCED_REVIEW（保 Chaudhary
            # 真共享网格，人工确认兜底）；相同 → 正常继承。
            if role == "y":
                panel_var = self._panel_axis_var_word(target, panel, "y")
                donor_var = (src.label or "").split("(")[0].strip()
                if panel_var and donor_var and panel_var.lower() != donor_var.lower() \
                        and panel_var.lower() not in donor_var.lower() \
                        and donor_var.lower() not in panel_var.lower():
                    panel.warnings.append({
                        "code": "AXIS_INHERIT_REJECTED", "level": "WARNING",
                        "message": f"{role.upper()} 轴拒绝继承 Panel {donor.label}（"
                                   f"本子图轴变量 {panel_var!r} 与其 {donor_var!r} 不同——"
                                   f"非共享轴）——请到定标页人工补刻度"})
                    continue
                if not panel_var:
                    panel.warnings.append({
                        "code": "AXIS_INHERIT_UNVERIFIED", "level": "WARNING",
                        "message": f"{role.upper()} 轴继承自 Panel {donor.label}（本子图"
                                   f"无轴变量词可校验）——请到定标页确认"})
            clone = AxisGroup(role=role, side=src.side, model_type=src.model_type,
                              label=src.label, unit=src.unit)
            def inherited_pixel(pixel):
                source_frame = donor.plot_bbox_analysis
                destination_frame = panel.plot_bbox_analysis
                if (role == "y" and source_frame and destination_frame
                        and source_frame[3] > source_frame[1]
                        and destination_frame[3] > destination_frame[1]):
                    relative = (pixel - source_frame[1]) / (source_frame[3] - source_frame[1])
                    return destination_frame[1] + relative * (destination_frame[3] - destination_frame[1])
                return pixel
            clone.ticks = [
                AxisTick(pixel=inherited_pixel(t.pixel), value=t.value, text=t.text, kind=t.kind,
                         source=f"inherited:{donor.label}", confidence=t.confidence)
                for t in src.ticks
            ]
            self.recalc.refit_axis_group(clone, force_type=src.model_type)
            if src.review_state == ReviewState.FORCED_REVIEW:
                clone.confidence = min(clone.confidence, src.confidence)
                clone.review_state = ReviewState.FORCED_REVIEW
            panel.axis_groups = [g for g in panel.axis_groups if g.role != role]
            if role == "x":
                panel.axis_groups.insert(0, clone)
            else:
                panel.axis_groups.append(clone)
            panel.warnings.append({
                "code": f"{role.upper()}_INHERITED", "level": "INFO",
                "message": f"{role.upper()} 轴刻度继承自{'同列' if role == 'x' else '同行'} "
                           f"Panel {donor.label}（共享轴网格）"})
            # 继承成功后清掉分析期的"缺刻度/模型失败"警告（已不成立，留着误导）
            panel.warnings = [
                w for w in panel.warnings
                if w.get("code") not in ("X_NEED_TICKS", "AXIS_MODEL_FAILED", "Y_NEED_TICKS")]
            inherited += 1
        return inherited

    def _pattern_legends(self, target, image=None, items=None):
        from .bitmap_semantics import horizontal_pattern_swatches, read_pattern_legend
        source = (target.page_no, tuple(target.bbox_pt), target.analysis_dpi)
        cached = getattr(target, '_pattern_legend_cache', None)
        if items is None and cached is not None and cached[0] == source:
            return cached[1]
        if image is None:
            if self.document is None:
                return []
            image = self.get_analysis_image(target)
        rows = horizontal_pattern_swatches(image) if image is not None else []
        if rows and items is None:
            items = _items_to_text(self._ocr_page(image,target.page_no))
        legends = read_pattern_legend(rows, items or [])
        target._pattern_legend_cache = (source, legends)
        return legends

    def bind_clicked_bar_treatment(self, target, panel, point):
        """Only fill an unedited treatment for a click on a measured bar top."""
        from .bitmap_semantics import frame_pattern_legend, clicked_bar_pattern
        if (target is None or 'series' in point.extra.get('manual_fields', []) or
                'series' in point.extra.get('table_values', {})):
            return
        frame = panel.isolation_bbox or panel.plot_bbox_analysis
        if not frame or self.document is None:
            return
        legends = frame_pattern_legend(self._pattern_legends(target), frame)
        if not legends:
            return
        image = self.get_analysis_image(target)
        pattern = clicked_bar_pattern(image,frame,point.pixel_x,point.pixel_y)
        if pattern in legends:
            entry = legends[pattern]
            point.extra.setdefault('table_values', {})['series'] = entry['name']
            point.extra['legend_semantics'] = dict(value=entry['name'],source='bitmap_hatch',
                                                    pattern=pattern,bbox=entry['bbox'])

    def _bar_to_series(self, ctx, panel: Panel, patterns=None, *, require_hatches=False, measured_bodies=()):
        """柱状图：每根柱 → 一点（x=组中心像素, y=柱顶像素经 Y 轴换算）。"""
        from ..charts.bar_chart_parser import BarChartParser, bar_values

        result = BarChartParser().parse(ctx, measured_bodies=measured_bodies)
        values = bar_values(ctx, result.bars)
        from ..charts.bar_structure import outlined_bar_roof
        for value in values:
            if value.get("pattern") == "plain":
                left, old_top, right, base = value["bbox"]
                top = outlined_bar_roof(ctx.image, value["bbox"])
                if top != old_top:
                    value["bbox"] = (left, top, right, base)
                    value["top_value"] = float(ctx.y_model.pixel_to_value(top))
                    value["height_value"] = value["top_value"] - value["bottom_value"]
        if require_hatches and (len(values) < 3 or
                len({v['pattern'] for v in values if v['pattern'] != 'plain'}) < 2):
            return None
        if not values:
            panel.warnings.append({"code": "NO_BARS", "level": "WARNING", "message": "未检出柱体"})
            return result
        series_groups = []
        y_left = panel.group("y")
        from ..workbench.recalc import axis_model_of

        y_model = axis_model_of(y_left) if y_left else None
        patterned = any(v.get('pattern','plain') != 'plain' for v in values)
        for value in values:
            color = tuple(value["color_bgr"])
            pattern = value.get('pattern', 'plain')
            series = next((s for s in series_groups if s.points[0].extra.get('bar_pattern','plain') == pattern
                           and np.linalg.norm(np.array(s.color_bgr)-color) < 30), None)
            if series is None:
                styles = [s for s in (ctx.legend_styles or []) if s.color_bgr is not None]
                swatches = [s for s in styles if getattr(s, "source", "") == "printed_bar_swatch"]
                if swatches:
                    styles = [s for s in swatches if s.line_style == pattern]
                style = min(styles, key=lambda s: np.linalg.norm(np.array(s.color_bgr)-color)) if styles else None
                name = f"系列 {len(series_groups)+1}"
                if patterns and pattern in patterns:
                    name = patterns[pattern]['name']
                elif (swatches or not patterned) and style and np.linalg.norm(np.array(style.color_bgr)-color) < 45:
                    name = style.name
                series = Series(name=name, color_bgr=color, marker_shape="bar",
                                axis_group_id=y_left.group_id if y_left else "")
                series_groups.append(series)
            ox, oy = getattr(self, "_panel_offset", (0, 0))
            point = DataPoint(pixel_x=value["center_x_pixel"] + ox,
                              pixel_y=value["bbox"][1] + getattr(self, "_panel_offset", (0, 0))[1],
                              confidence=min(0.9, value.get("score", 0.7)), source="auto",
                              extra={"layer": "bar", "height_value": value["height_value"], "bar_pattern": pattern,
                                     "bar_group_x_pixel": value["group_x_pixel"]+ox,
                                     "bar_bbox": [value["bbox"][0]+ox,value["bbox"][1]+oy,
                                                  value["bbox"][2]+ox,value["bbox"][3]+oy]})
            if value["reason"] == "raster_baseline_body":
                point.extra["bar_evidence"] = value["reason"]
            from ..errorbars.errorbar_detector import ErrorbarDetector
            detector = ErrorbarDetector()
            error = detector.detect_bar(ctx.image, value["bbox"], ctx.axis_detection.plot_bbox)
            if pattern != 'plain':
                upper = detector.hatched_bar_upper_cap(ctx.image,value["bbox"],ctx.axis_detection.plot_bbox)
                if upper is not None:
                    from ..errorbars.errorbar_detector import ErrorbarPixels
                    from ..models.schemas import Point
                    error = ErrorbarPixels(Point(value["center_x_pixel"],value["bbox"][1]),upper,
                                           error.lower_y if error else None,False,True,.95,.95,
                                           error.lower_support if error else 0.)
            if error:
                from .vertical_error import adopt_candidates
                adopt_candidates(point, error.endpoint_candidates(ox, oy))
            if y_model is not None:
                point.y_value = float(y_model.pixel_to_value(point.pixel_y))
            series.points.append(point)
        x_group = panel.group("x")
        if x_group is not None:
            from ..workbench.recalc import axis_model_of as _am

            x_model = _am(x_group)
            for series in series_groups:
                for point in series.points:
                    point.x_value = float(x_model.pixel_to_value(point.extra["bar_group_x_pixel"]))
        panel.series = series_groups
        return result

    def _scatter_to_series(self, ctx, panel: Panel):
        """散点图：marker 中心 → 点。"""
        from ..charts.scatter_chart_parser import ScatterChartParser

        result = ScatterChartParser().parse(ctx)
        series = Series(name="scatter", axis_group_id=panel.group("y").group_id if panel.group("y") else "")
        for detection in result.points:
            ox, oy = getattr(self, "_panel_offset", (0, 0))
            point = DataPoint(pixel_x=detection.marker.center.x + ox, pixel_y=detection.marker.center.y + oy,
                              confidence=detection.marker.score, source="auto",
                              extra={"marker_shape": detection.marker.shape})
            series.points.append(point)
        panel.series = [series] if series.points else []
        return result

    def _refine_pdf_y_frame(self, target, detection, sx1, sy1, panel_bbox=None):
        """Refine an already detected spine using its native PDF endpoints.

        Raster edge positions include stroke width and pixel rounding; their
        endpoints must not introduce a different shared-axis scale per panel.
        Ambiguous or absent native spines retain the detected frame.
        """
        doc = getattr(self.document, "_doc", None)
        plot = detection.plot_bbox
        if (doc is None or target is None or target.transform is None
                or plot is None or detection.confidence < .6):
            return
        try:
            drawings = doc[target.page_no - 1].get_drawings()
        except Exception:
            return
        candidates = []
        clipped_top_borders = []

        def clipped_border_pairs(x, top, bottom):
            """A cropped native top needs both attached horizontal borders.

            The physical frame may extend just beyond the context; the point
            ROI is still its visible intersection. A long vertical line alone
            cannot justify replacing a raster top found inside the data.
            """
            if not panel_bbox:
                return []
            context_top = panel_bbox[1] - sy1
            context_height = panel_bbox[3] - panel_bbox[1]
            if not (top < context_top and context_top - top <= .03 * context_height):
                return []
            borders = {"top": [], "bottom": []}
            for path_id, drawing in enumerate(drawings):
                segments = drawing.get("items", [])
                if (len(segments) != 1 or segments[0][0] != "l"
                        or drawing.get("color") is None
                        or drawing.get("stroke_opacity", 1) <= 0):
                    continue
                _, start, end = segments[0]
                ax, ay = target.transform.page_to_analysis(start.x, start.y)
                bx, by = target.transform.page_to_analysis(end.x, end.y)
                stroke = (drawing.get("width") or 0) * target.transform.scale
                left, right = min(ax, bx) - sx1, max(ax, bx) - sx1
                if (abs(ay - by) > max(stroke, .002 * plot.height)
                        or right - left < .5 * plot.width
                        or abs(left - x) > max(stroke, .002 * plot.width)
                        or max(left, panel_bbox[0] - sx1) >= min(right, panel_bbox[2] - sx1)):
                    continue
                line_y = (ay + by) / 2 - sy1
                for side, endpoint in (("top", top), ("bottom", bottom)):
                    offset = line_y - endpoint
                    if abs(offset) <= .03 * plot.height:
                        borders[side].append((path_id, left, right, offset,
                                              abs(offset) <= max(stroke, .002 * plot.height)))
            return [[a[0], b[0]] for a in borders["top"] for b in borders["bottom"]
                    if abs(a[1] - b[1]) <= .002 * plot.width
                    and abs(a[2] - b[2]) <= .002 * plot.width
                    and ((a[4] and b[4]) or abs(a[3] - b[3]) <= .002 * plot.height)]

        for drawing in drawings:
            segments = drawing.get("items", [])
            if (len(segments) != 1 or segments[0][0] != "l"
                    or drawing.get("color") is None
                    or drawing.get("stroke_opacity", 1) <= 0):
                continue
            _, start, end = segments[0]
            ax, ay = target.transform.page_to_analysis(start.x, start.y)
            bx, by = target.transform.page_to_analysis(end.x, end.y)
            width = (drawing.get("width") or 0) * target.transform.scale
            x, top, bottom = (ax + bx) / 2 - sx1, min(ay, by) - sy1, max(ay, by) - sy1
            if (abs(ax - bx) <= max(width, 1e-6)
                    and abs(x - plot.x1) <= .02 * plot.width
                    and abs(bottom - plot.y2) <= .03 * plot.height):
                if abs(top - plot.y1) <= .03 * plot.height:
                    candidates.append((x, top, bottom))
                else:
                    pairs = clipped_border_pairs(x, top, bottom)
                    if pairs:
                        candidates.append((x, top, bottom))
                        clipped_top_borders.extend(pairs)
        if not candidates:
            return
        frames = np.asarray(candidates)
        if np.any(np.ptp(frames, axis=0) > .002 * min(plot.width, plot.height)):
            return
        x, top, bottom = np.median(frames, axis=0)
        right = plot.x2
        report = {"code": "PDF_PLOT_FRAME", "level": "INFO",
                  "message": "已按原始轴线定位绘图区，右边界沿用图像检测结果",
                  "right_status": "unavailable", "right_clipped": False,
                  "native_right_pt": None, "spine_candidates": [],
                  "native_top_pt": target.transform.analysis_to_page(0, top + sy1)[1],
                  "top_clipped": bool(panel_bbox and top + sy1 < panel_bbox[1]),
                  "clipped_top_border_paths": clipped_top_borders}
        if panel_bbox:
            # Context is a visibility/ownership bound, not a physical axis end.
            # Keep the visible intersection of an owned native spine. Decide
            # ambiguity on ORIGINAL endpoints before clipping: two different
            # spines must not become apparently identical at the crop edge.
            right_ends = []
            horizontal = []
            for path_id, drawing in enumerate(drawings):
                segments = drawing.get("items", [])
                if (len(segments) != 1 or segments[0][0] != "l"
                        or drawing.get("color") is None
                        or drawing.get("stroke_opacity", 1) <= 0):
                    continue
                _, start, end = segments[0]
                ax, ay = target.transform.page_to_analysis(start.x, start.y)
                bx, by = target.transform.page_to_analysis(end.x, end.y)
                left, end_x = min(ax, bx) - sx1, max(ax, bx) - sx1
                stroke = (drawing.get("width") or 0) * target.transform.scale
                if (abs(ay - by) > max(stroke, .002 * plot.height)
                        or end_x - left < .5 * plot.width):
                    continue
                checks = {
                    "touches_bottom": bool(abs((ay + by) / 2 - sy1 - bottom)
                                           <= max(stroke, .002 * plot.height)),
                    "touches_left": bool(abs(left - x) <= max(stroke, .002 * plot.width)),
                    "visible_span": bool(max(left, panel_bbox[0] - sx1)
                                         < min(end_x, panel_bbox[2] - sx1)),
                }
                entry = {
                    "path_id": path_id, "start_pt": [start.x, start.y],
                    "end_pt": [end.x, end.y], "checks": checks}
                report["spine_candidates"].append(entry)
                horizontal.append((entry, left, end_x, (ay + by) / 2 - sy1))
            for entry, left, end_x, line_y in horizontal:
                checks = entry["checks"]
                # A small disconnected corner needs a SECOND matching border,
                # not a larger single-line contact tolerance. Both horizontal
                # edges must have the same span and the same signed offset
                # from the measured vertical spine's endpoints.
                paired = []
                offset = line_y - bottom
                if checks["touches_left"] and checks["visible_span"] and abs(offset) <= .03 * plot.height:
                    for other, other_left, other_right, other_y in horizontal:
                        if (other is not entry
                                and other["checks"]["touches_left"]
                                and other["checks"]["visible_span"]
                                and abs(other_y - top) <= .03 * plot.height
                                and abs((other_y - top) - offset) <= .002 * plot.height
                                and abs(other_left - left) <= .002 * plot.width
                                and abs(other_right - end_x) <= .002 * plot.width):
                            paired.append(other["path_id"])
                checks["paired_border"] = bool(paired)
                entry["paired_path_ids"] = paired
                if (checks["touches_left"] and checks["visible_span"]
                        and (checks["touches_bottom"] or checks["paired_border"])):
                    right_ends.append(end_x)
            if right_ends and max(right_ends) - min(right_ends) <= .002 * plot.width:
                native_right = float(np.median(right_ends))
                right = min(native_right, panel_bbox[2] - sx1)
                report.update(right_status="accepted", right_clipped=right < native_right,
                              native_right_pt=target.transform.analysis_to_page(native_right + sx1, 0)[0],
                              message="已按原始轴线定位绘图区")
                if report["right_clipped"]:
                    report.update(level="WARNING",
                                  message="横轴延伸到子图范围外，当前使用框内可见轴段；请核对右端量程")
            elif right_ends:
                report.update(right_status="ambiguous", level="WARNING",
                              message="绘图区右边界存在多个轴线候选，请核对裁剪范围")
        if clipped_top_borders:
            report.update(level="WARNING", message=report["message"]
                          + "；上边框被框选边缘裁去，已由原生上下边框校正定标，仅提取框内可见对象")
        detection.plot_bbox = BBox(float(x), float(top), right, float(bottom))
        detection.y_axis_x, detection.x_axis_y = float(x), float(bottom)
        detection.evidence.append("PDF 原生轴脊端点")
        report["visible_bbox_analysis"] = [float(x + sx1), float(top + sy1),
                                           float(right + sx1), float(bottom + sy1)]
        return report

    def _pdf_y_tick_anchors(self, target, items, axis_x, sx1, sy1) -> dict:
        """Match labels to unambiguous short PDF strokes meeting this axis.

        Text centers remain the fallback. Never shift a manual observation or
        infer a missing stroke from a regular numeric sequence.
        """
        doc = getattr(self.document, "_doc", None)
        if doc is None or target is None or target.transform is None or axis_x is None:
            return {}
        try:
            drawings = doc[target.page_no - 1].get_drawings()
        except Exception:
            return {}
        lines = []
        for drawing in drawings:
            segments = drawing.get("items", [])
            if (drawing.get('fill') is not None and drawing.get('fill_opacity',1)>0
                    and segments and all(it[0]=='re' for it in segments)):
                for _,box,*_ in segments:
                    if box.width < 3*box.height:
                        continue
                    ax,ay = target.transform.page_to_analysis(box.x0,box.y0)
                    bx,by = target.transform.page_to_analysis(box.x1,box.y1)
                    lines.append((ax-sx1,bx-sx1,(ay+by)/2-sy1,by-ay))
                continue
            if (len(segments) != 1 or segments[0][0] != "l"
                    or drawing.get("color") is None
                    or drawing.get("stroke_opacity", 1) <= 0):
                continue
            _, start, end = segments[0]
            ax, ay = target.transform.page_to_analysis(start.x, start.y)
            bx, by = target.transform.page_to_analysis(end.x, end.y)
            width = (drawing.get("width") or 0) * target.transform.scale
            if abs(ay - by) <= max(width, 1e-6):
                lines.append((min(ax, bx) - sx1, max(ax, bx) - sx1,
                              (ay + by) / 2 - sy1, width))
        anchors = {}
        for item in items:
            if getattr(item, "source", "") in ("manual", "confirmed"):
                continue
            h = item.bbox.height
            candidates = [(y, width) for left, right, y, width in lines
                          if .02 * h <= right - left <= .8 * h
                          and min(abs(left - axis_x), abs(right - axis_x)) <= .2 * h
                          and left - .2 * h <= axis_x <= right + .2 * h
                          and abs(y - item.bbox.center.y) <= .6 * h]
            if not candidates:
                continue
            positions = [y for y, _ in candidates]
            if max(positions) - min(positions) > max(.03 * h, max(w for _, w in candidates)):
                continue
            box = item.bbox
            anchors[(box.x1, box.y1, box.x2, box.y2)] = float(np.median(positions))
        return anchors

    def _build_axis_group(self, role: str, side: str, tick_items, panel,
                          *, pixel_anchors=None) -> Optional[AxisGroup]:
        if len(tick_items) < 2:
            return None
        existing = panel.group(role, side) if panel is not None else None
        ticks = items_to_ticks(tick_items, axis=role, model_type=existing.manual_model_type if existing else None)
        if pixel_anchors:
            ticks = [replace(t, pixel=pixel_anchors.get(
                (t.bbox.x1, t.bbox.y1, t.bbox.x2, t.bbox.y2), t.pixel)) for t in ticks]
        ticks = merge_multilevel_time_ticks(ticks) if role == "x" else ticks
        if role == "x":
            ticks = _infer_month_letters(ticks)
            ticks = _ordinalize_month_sequence(ticks)
        group = AxisGroup(role=role, side=side)
        # 【#8 引擎侧】类别词赋索引值：'C0'/'Amb' 等非数值词 parse 为 NaN
        # 曾被下方过滤清空（category 档 X 组全灭的引擎真因）——按像素序
        # 赋 0..n-1（类别轴数学语义），refit 按索引值拟合
        # 【V4 修复 2026-10-19】Tick 是 frozen 数据类——直接赋值抛
        # FrozenInstanceError → 整 panel 分析失败 → Chaudhary 全图 0 panel
        # 的 20 遍重复根因。改为 id 映射，不修改原对象。
        cat_ticks = [t for t in ticks if t.kind == "category"]
        cat_idx = {id(t): float(i) for i, t in
                   enumerate(sorted(cat_ticks, key=lambda t: t.pixel))}
        group.ticks = [
            AxisTick(pixel=t.pixel,
                     value=cat_idx.get(id(t), t.value),
                     text=t.text, kind=t.kind,
                     source="auto", confidence=t.confidence)
            for t in ticks
            if not (t.kind == "category" and np.isnan(cat_idx.get(id(t), t.value)))
        ]
        if role == "x":
            group.ticks.sort(key=lambda tick: tick.pixel)
        if len(group.ticks) < 2:
            return None
        # 【log 轴】10^n 连读归一序列（kind=pow10）→ 强制 log10 拟合：
        # 两控制点下 log 与 linear 数学打平，linear 误判会让对数轴上的
        # GT 数据换算全错（refit 的 force_type 机制现成）
        has_pow10 = sum(1 for t in group.ticks if t.kind == "pow10") >= 2
        self.recalc.refit_axis_group(group, force_type="log10" if has_pow10 else None,
                                     robust_geometry=True)
        return group

    def re_extract(self, target) -> str:
        """重新取点（问题5 重取=更新）：按当前轴组重跑与首取相同的解析管线。

        适用：用户补/改了 X 刻度（占位组生效）或想重新自动取点。
        【P1】与首取共用 _parse_panel_points（矢量优先 / CV 局部克隆刻度），
        点像素全局存储、数值由全局轴组重算——首取/重取数值必然一致；
        未取到点的 panel 明确提示并保留原有数据（不再静默覆盖失败）。
        """
        from .manual_stages import is_manual
        if all(is_manual(target, p, 'points') for p in target.panels):
            return "人工取点目标不执行自动重取，请在取点页添加或修改数据"
        image = self.get_analysis_image(target)
        if image is None:
            return "目标无分析图像，请重新框选"
        updated = kept = skipped = 0
        for panel in target.panels:
            result = self._reextract_panel(target, panel, image)
            if result is None:
                skipped += 1
            elif result:
                updated += 1
            else:
                kept += 1
                panel.warnings.append({
                    "code": "REEXTRACT_NO_POINTS", "level": "WARNING",
                    "message": "重新取点未获得数据点——已保留原有数据；"
                               "请在定标页补/改刻度后重试，或到取点页手动添加"})
        message = f"已重新取点（{updated}/{len(target.panels)} 个 Panel 更新）"
        if kept:
            message += f"；{kept} 个未取到点，已保留原数据（见问题中心）"
        if skipped:
            message += f"；{skipped} 个轴刻度不足已跳过"
        return message

    def _split_plot_bands(self, target, image):
        """【方案 1】marker 分布切绘图带（装饰带显式分类的前置层）。

        以**数据 marker/柱的物理 y 分布**定义子图行（1D 聚类 gap>60px 断带）
        ——图例行/图名带/标题带天然无数据 marker，自动落在绘图带之外；
        行内列切分交给现有 `_split_columns_by_spines`。每个绘图带上下各留
        一条标签带（子图自己的 X 刻度/图内 Y 标签在边缘）。
        返回 panel 级 bbox 列表；marker 不足/切不出多带时返回 None（回退
        现有 whitespace/grid 链）。装饰带内容不产 panel（图例词由
        _frame_legend_words / caption 由 E4 登记表单独供语义）。
        """
        if target is None or getattr(target, "transform", None) is None:
            return None
        doc = getattr(self.document, "_doc", None)
        if doc is None:
            return None
        try:
            page = doc[target.page_no - 1]
        except Exception:
            return None
        from ..markers.vector_markers import extract_pdf_markers

        try:
            markers = extract_pdf_markers(page, target.transform, None)
        except Exception:
            return None
        ys = [m.center.y for m in markers]
        # 矢量柱也计入（柱状图的"数据 marker"是柱）
        try:
            from ..markers.vector_markers import _to_bgr  # noqa: F401
            for d in page.get_drawings():
                if "f" not in d.get("type", ""):
                    continue
                rect = d.get("rect")
                if rect is None or rect.width <= 0:
                    continue
                if 3.0 <= rect.width <= 15.0 and rect.height >= 5.0 \
                        and rect.width / max(rect.height, 1e-6) < 0.5:
                    clip = target.transform.clip_pt or target.transform.bbox_pt
                    scale = target.transform.scale
                    cx = (rect.x0 + rect.x1) / 2
                    cy = (rect.y0 + rect.y1) / 2
                    if target.transform.bbox_pt[0] - 4 <= cx <= target.transform.bbox_pt[2] + 4:
                        ys.append((cy - clip[1]) * scale)
        except Exception:
            pass
        if len(ys) < 8:
            return None
        ys.sort()
        bands: list[list[float]] = [[ys[0]]]
        for y in ys[1:]:
            if y - bands[-1][-1] <= 60.0:
                bands[-1].append(y)
            else:
                bands.append([y])
        if len(bands) < 2:
            return None    # 单行网格（或单图）交回现有链处理
        height, width = image.shape[:2]
        # 带边界 = 相邻 marker 带间隙中点（纯间隙分割不扩张——扩张会吞邻带
        # marker 导致点混采/模型外推）；首尾带吃满上下边缘（图例/底行标签带
        # 不是 panel，天然被排除在 marker 带之外）
        bounds = [0.0]
        for i in range(len(bands) - 1):
            bounds.append((bands[i][-1] + bands[i + 1][0]) / 2)
        bounds.append(float(height))
        regions = []
        for i, band in enumerate(bands):
            regions.append(BBox(0.0, bounds[i], float(width), bounds[i + 1]))
        # 行内列切分（现有逻辑）
        refined: list[BBox] = []
        for band in regions:
            refined.extend(_split_columns_by_spines(image, band))
        return refined or regions

    def resolve_point_region(self, target, panel, image):
        """Resolve a copied rectangle from measured plot borders and this group's calibration."""
        from .calibration_adoption import needs_point_region
        if panel.collection.get('unresolved_multi_panel'):
            return False
        if not needs_point_region(panel, target):
            return True
        from ..v3.panel_seg import independent_xy_frames
        from .recalc import calibrated_y_axes, validate_axis_group

        if image is None or image.size == 0:
            return False
        groups = [panel.group('x'), *calibrated_y_axes(panel)[:1]]
        if len(groups) != 2 or groups[0] is None or not validate_axis_group(groups[0])[0]:
            return False
        height, width = image.shape[:2]
        items = self._pdf_text_items(target, 0, 0, width, height)
        if not items or len(items) < 3:
            items = _items_to_text(self._ocr_page(image, target.page_no))
        frames = independent_xy_frames(image, items)
        native = self._native_bordered_plots(target, width, height)
        for box in native:
            frames = [f for f in frames if not all(abs(a-b) <= .01*min(box.width, box.height)
                      for a,b in zip((f.x1,f.y1,f.x2,f.y2), (box.x1,box.y1,box.x2,box.y2)))]
            frames.append(box)
        candidates = []
        for frame in frames:
            # An inner pair of labelled ticks need not span the whole frame.
            # Their coordinates select a measured frame; they never define its edges.
            if all(lo - .015 * span <= tick.pixel <= hi + .015 * span
                   for group, lo, hi, span in ((groups[0], frame.x1, frame.x2, frame.width),
                                               (groups[1], frame.y1, frame.y2, frame.height))
                   for tick in group.ticks if tick.pixel is not None):
                candidates.append(frame)
        if len(candidates) != 1:
            return False
        frame = candidates[0]
        from .calibration_adoption import protected_series
        margin = .015*min(frame.width,frame.height)
        if any(not (frame.x1-margin <= p.pixel_x <= frame.x2+margin and
                    frame.y1-margin <= p.pixel_y <= frame.y2+margin)
               for s in panel.series if protected_series(s) for p in s.points):
            return False
        box = (frame.x1, frame.y1, frame.x2, frame.y2)
        panel.bbox_analysis = panel.isolation_bbox = panel.plot_bbox_analysis = box
        panel.collection.pop('needs_region', None)
        panel.collection['point_region_evidence'] = dict(
            source='pdf_frame' if frame in native else 'image_frame',
            bbox=list(box), axes=[group.group_id for group in groups])
        panel.warnings.append({'code': 'INDEPENDENT_XY_FRAME', 'level': 'INFO',
                               'message': '已按本组 XY 刻度定位独立绘图区。'})
        return True

    def _native_bordered_plots(self, target, width, height):
        """Require a closed native rectangle and independent strokes along both axes."""
        doc = getattr(self.document, '_doc', None)
        if doc is None or target.transform is None:
            return []
        rectangles, lines = [], []
        try:
            drawings = doc[target.page_no - 1].get_drawings()
        except (ValueError, RuntimeError):
            return []
        segments = []
        for drawing in drawings:
            parts = drawing.get('items') or []
            if drawing.get('type') == 'f' and drawing.get('fill_opacity',1)>0:
                from ..markers.vector_bar_geometry import filled_bar_rectangle
                body, ring = filled_bar_rectangle(drawing)
                if body is not None:
                    xa,ya = target.transform.page_to_analysis(body.x0,body.y0)
                    xb,yb = target.transform.page_to_analysis(body.x1,body.y1)
                    if (ring and 0 <= xa < xb <= width and 0 <= ya < yb <= height
                            and xb-xa > .08*width and yb-ya > .08*height):
                        rectangles.append(BBox(xa,ya,xb,yb))
                    elif len(parts)==1 and parts[0][0]=='re':
                        if xb-xa > .12*width and yb-ya < .006*(xb-xa):
                            lines.append((xa,(ya+yb)/2,xb,(ya+yb)/2))
                        elif yb-ya > .12*height and xb-xa < .006*(yb-ya):
                            lines.append(((xa+xb)/2,ya,(xa+xb)/2,yb))
            if drawing.get('color') is not None and drawing.get('stroke_opacity',1)>0:
                for item in parts:
                    if item[0]=='l':
                        a,b = [target.transform.page_to_analysis(p.x,p.y) for p in item[1:]]
                        segments.append((min(a[0],b[0]), min(a[1],b[1]),max(a[0],b[0]),max(a[1],b[1])))
            if len(parts) != 1 or parts[0][0] not in ('re', 'l'):
                continue
            rect = drawing['rect']
            x1,y1 = target.transform.page_to_analysis(rect.x0, rect.y0)
            x2,y2 = target.transform.page_to_analysis(rect.x1, rect.y1)
            if parts[0][0] == 're':
                if (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height
                        and x2-x1 > .08*width and y2-y1 > .08*height):
                    rectangles.append(BBox(x1,y1,x2,y2))
            elif drawing.get('color') is not None and drawing.get('stroke_opacity', 1) > 0:
                lines.append((x1,y1,x2,y2))
        frames = []
        for box in rectangles:
            tol = .005 * min(box.width, box.height)
            if any(max(abs(a-b) for a,b in zip((f.x1,f.y1,f.x2,f.y2),
                        (box.x1,box.y1,box.x2,box.y2))) <= tol for f in frames):
                continue
            horizontal = any(abs(x1-box.x1) <= tol and abs(x2-box.x2) <= tol
                             and abs(y1-y2) <= tol and min(abs(y1-box.y1),abs(y1-box.y2)) <= tol
                             for x1,y1,x2,y2 in lines)
            vertical = any(abs(y1-box.y1) <= tol and abs(y2-box.y2) <= tol
                           and abs(x1-x2) <= tol and min(abs(x1-box.x1),abs(x1-box.x2)) <= tol
                           for x1,y1,x2,y2 in lines)
            if horizontal and vertical:
                frames.append(box)
        vertical = [s for s in segments if s[2]-s[0]<.001*width and s[3]-s[1]>.12*height]
        horizontal = [s for s in segments if s[3]-s[1]<.001*height and s[2]-s[0]>.12*width]
        for x,top,_,base in vertical:
            for left,y,right,_ in horizontal:
                if (abs(x-left)>.004*width or abs(base-y)>.004*height
                        or not (0<=x<right<=width and 0<=top<base<=height)):
                    continue
                w,h = right-x,base-top
                if any(max(abs(a-b) for a,b in zip((x,top,right,base),(f.x1,f.y1,f.x2,f.y2)))
                       <.01*min(w,h) for f in frames):
                    continue
                # Individual tick strokes distinguish actual axes from a bar's
                # vertical edge, grid cells, or a box around a label.
                ys = {round((b-top)/h,2) for a,b,c,d in segments if
                      abs(b-d)<.001*h and top<=b<=base and .005*w<c-a<.08*w and
                      min(abs(a-x),abs(c-x))<.006*w}
                xs = {round((a-x)/w,2) for a,b,c,d in segments if
                      abs(a-c)<.001*w and x<=a<=right and .005*h<d-b<.08*h and
                      min(abs(b-base),abs(d-base))<.006*h}
                if len(xs)>=2 and len(ys)>=2 and max(xs)-min(xs)>.3 and max(ys)-min(ys)>.3:
                    frames.append(BBox(x,top,right,base))
        return frames

    def _separate_native_bar_regions(self,target,image):
        h,w = image.shape[:2]
        frames = self._native_bordered_plots(target,w,h)
        if len(frames)<2:
            return []
        cells = []
        for f in sorted(frames,key=lambda f:(round(f.center.y/(.12*f.height)),f.x1)):
            if any(other is not f and min(other.x2,f.x2)>max(other.x1,f.x1)
                   and min(other.y2,f.y2)>max(other.y1,f.y1) for other in frames):
                return []
            box = (f.x1,f.y1,f.x2,f.y2)
            if len(self._vector_bar_candidates(target,box,structured_only=True))<3:
                return []
            context = BBox(max(0.,f.x1-.16*f.width),max(0.,f.y1-.055*f.height),
                           min(float(w),f.x2+.06*f.width),min(float(h),f.y2+.13*f.height))
            cells.append((context,f))
        return cells

    def _verified_grid_regions(self, target, image, grid):
        """Prefer measured borders over letter layouts only for corroborated chart cells."""
        from ..markers.vector_bars import native_bar_legend
        frames = self._native_bordered_plots(target, image.shape[1], image.shape[0])
        if len(frames) < 2:
            return []
        page = self.document._doc[target.page_no-1]
        drawings = page.get_drawings()
        cells = []
        for region in grid:
            owners = [frame for frame in frames if region.contains(frame.center)]
            if len(owners) == 1:
                frame = owners[0]
                if not self._vector_bar_candidates(target, (frame.x1,frame.y1,frame.x2,frame.y2),
                                                   structured_only=True):
                    return []
                cells.append((region,frame))
            elif owners or not native_bar_legend(page,drawings,target.transform,
                            (region.x1,region.y1,region.x2,region.y2),set()):
                return []
        return cells

    def _reextract_panel(self, target, panel: Panel, image, *, allow_emptied=False) -> Optional[bool]:
        """单 panel 重取（re_extract 与同列 X 继承共用）。

        坐标契约与首取一致（_parse_panel_points）：解析在 panel 局部 crop、
        数值由全局轴组重算。返回 None=刻度不足跳过；True=已更新；False=0 点
        （调用方负责提示/保留旧数据）。
        """
        from .manual_stages import is_manual
        if is_manual(target, panel, 'points'):
            return None
        if panel.collection.get('points_user_emptied') and not allow_emptied:
            return None
        from copy import deepcopy
        candidate = deepcopy(panel)
        from .recalc import calibrated_y_axes, validate_axis_group
        x_group = candidate.group("x")
        valid_y = calibrated_y_axes(candidate)
        if x_group is None or not validate_axis_group(x_group)[0] or not valid_y:
            return None
        # Ignore empty spare slots on the parsing copy. A partially calibrated
        # axis or one with existing data must not donate its series to another Y.
        valid_ids = {g.group_id for g in valid_y}
        used_ids = {s.axis_group_id for s in candidate.series if s.points}
        if used_ids.difference(valid_ids, {''}):
            return None
        for group in list(candidate.axis_groups):
            if group.role == "y" and group.group_id not in valid_ids:
                if group.ticks or group.draft_ticks or group.label or group.unit:
                    return None
                candidate.axis_groups.remove(group)
        if not self.resolve_point_region(target, candidate, image):
            return None
        from ..models.schemas import BBox as _BBox

        y_group = valid_y[0]
        # An explicit ROI owns the OCR/detection input as well as the parser input.
        # The detached candidate carries the crop origin for the global pixel mapping.
        if candidate.collection.get('point_region_evidence', {}).get('source') == 'manual' and candidate.isolation_bbox:
            from math import floor, ceil
            x1, y1, x2, y2 = candidate.isolation_bbox
            candidate.bbox_analysis = (max(0, floor(x1)), max(0, floor(y1)),
                                       min(image.shape[1], ceil(x2)), min(image.shape[0], ceil(y2)))
        sx1, sy1 = int(candidate.bbox_analysis[0]), int(candidate.bbox_analysis[1])
        sx2, sy2 = int(candidate.bbox_analysis[2]), int(candidate.bbox_analysis[3])
        crop = image[sy1:sy2, sx1:sx2]
        if crop.size == 0:
            return None
        # 局部 items：PDF 文本层优先（出版 PDF 文字零误差，与首取一致）；
        # 扫描件无文本层自动回退 OCR
        panel_items = self._pdf_text_items(target, sx1, sy1, sx2, sy2)
        if panel_items is None or len(panel_items) < 3:
            panel_items = [TextItem(text=i.text, bbox=i.bbox, confidence=i.confidence)
                           for i in _items_to_text(_ocr_of(self, crop))]
        detection = self._axis_detector.detect(
            crop, panel_items, _BBox(0, 0, crop.shape[1], crop.shape[0]),
            y_model_type=y_group.manual_model_type or y_group.model_type)
        # Work on a detached candidate: an empty/failed parse cannot overwrite
        # the saved results. Calibrated axes and their manual labels stay put.
        candidate.series = []
        candidate.warnings = [w for w in candidate.warnings
                              if w.get("code") not in {"VECTOR_SOURCE", "VECTOR_BAR_SOURCE",
                              "VECTOR_BAR_LEGEND", "VECTOR_BAR_TRUNCATED", "NO_POINTS_EXTRACTED",
                              "SIGNIFICANCE_MARKS", "POINT_SLOT_MULTIPLE", "POINT_MISSING_SUSPECT",
                              "POINT_MISSING_ALTERNATING", "POINT_MISSING_EDGE"}]
        candidate.significance_marks = []
        if not self._parse_panel_points(crop, candidate, target, panel_items, detection):
            return False
        if candidate.plot_bbox_analysis and any(w.get("code") == "INDEPENDENT_XY_FRAME"
                                                for w in candidate.warnings):
            from .crop_isolation import only_frame_line
            for series in candidate.series:
                series.points = [p for p in series.points
                                 if not only_frame_line(image, p, candidate.plot_bbox_analysis)]
            candidate.series = [s for s in candidate.series if s.points]
            if not candidate.series:
                return False
        from .calibration_adoption import preserve_extraction
        preserve_extraction(panel, candidate)
        from .calibration_adoption import needs_point_region
        if needs_point_region(panel, target):
            panel.bbox_analysis, panel.isolation_bbox = candidate.bbox_analysis, candidate.isolation_bbox
            panel.collection.pop('needs_region', None)
            panel.collection['point_region_evidence'] = candidate.collection['point_region_evidence']
        self._copy_point_extraction_evidence(panel, candidate)
        first_acquisition = not any(s.points for s in panel.series)
        panel.series = candidate.series
        panel.plot_bbox_analysis = candidate.plot_bbox_analysis
        panel.warnings = candidate.warnings
        if first_acquisition:
            from .point_rows import initial_sort
            initial_sort(panel, target=target)
        return True

    def apply_panel_crop(self, target, panel: Panel, bounds) -> dict:
        """Re-run detection/extraction for an explicitly confirmed object ROI."""
        from .manual_stages import is_manual
        if panel.collection.get('needs_region') or is_manual(target, panel, 'calibration') or is_manual(target, panel, 'points'):
            self.update_manual_panel_bounds(target, panel, bounds)
            outside = next((warning["point_ids"] for warning in panel.warnings
                            if warning.get("code") == "MANUAL_POINTS_OUTSIDE_PANEL"), [])
            return {"removed": 0, "outside_points": len(outside), "manual_geometry": True}
        from copy import copy, deepcopy

        image = self.get_analysis_image(target)
        if image is None:
            raise ValueError("目标无分析图像，请重新框选")
        box = tuple(float(v) for v in bounds)
        if (len(box) != 4 or not all(np.isfinite(v) for v in box)
                or box[0] >= box[2] or box[1] >= box[3]):
            raise ValueError("裁剪范围无效，请调整矩形后重试")
        outer = panel.bbox_analysis
        if not (outer[0] <= box[0] < box[2] <= outer[2]
                and outer[1] <= box[1] < box[3] <= outer[3]):
            raise ValueError("裁剪范围超出当前子图，请在本子图范围内调整")
        if panel.collection.get("points_user_emptied"):
            # The automatic panel's measurement frame still owns its calibration.
            # Save only the object ROI until the user explicitly asks to extract.
            panel.isolation_bbox = box
            return {"removed": 0, "outside_points": 0, "manual_geometry": True}
        candidate = deepcopy(panel)
        candidate.isolation_bbox = box
        working_target = copy(target)
        working_target.figure_schema = deepcopy(target.figure_schema)
        result = self._reextract_panel(working_target, candidate, image)
        if result is None:
            raise ValueError("轴刻度不足，请先补充或确认定标")
        if not result:
            raise ValueError("新范围内未提取到可靠候选，已保留原范围和数据")
        # Postprocessing may recompute values. Restore protected records after
        # all automatic operations, including their explicit manual values.
        stats = self._postprocess_extracted(panel, candidate)
        panel.isolation_bbox = box
        panel.plot_bbox_analysis = candidate.plot_bbox_analysis
        panel.series, panel.warnings = candidate.series, candidate.warnings
        self._copy_point_extraction_evidence(panel, candidate)
        target.chart_type, target.figure_schema = working_target.chart_type, working_target.figure_schema
        return stats

    @staticmethod
    def _copy_point_extraction_evidence(panel, candidate):
        panel.significance_marks = candidate.significance_marks
        for key in ("last_point_extraction", "raster_bar_chart"):
            if key in candidate.collection:
                panel.collection[key] = candidate.collection[key]
            else:
                panel.collection.pop(key, None)

    # ------------------------------------------------------------------ 内部

    def _build_analysis_image(self, target: ExtractionTarget) -> np.ndarray:
        """按原始文档坐标高分辨率重渲染（第六节：禁止屏幕截图）。"""
        image = self.document.render_crop(target.page_no, target.bbox_pt, target.analysis_dpi)
        scale = target.analysis_dpi / 72.0
        clip = getattr(self.document, "last_crop_transform", None)
        clip_pt = clip[2] if clip else target.bbox_pt
        target.transform = CropTransform(
            page_no=target.page_no, bbox_pt=target.bbox_pt,
            dpi=target.analysis_dpi, clip_pt=clip_pt,
        )
        target._analysis_image = image  # 缓存（展示/分析共用，Display 层由 GUI 缩放）
        return image

    def reconcile_panel_ownership(self, project, target, *, compute=None, current=None, actor="human"):
        """Repair a verified frame/identity mismatch without running point extraction."""
        from copy import deepcopy
        from .history import transaction
        from .panel_identity import printed_layout, saved_changes

        if (target.no_split or len(target.panels)<2 or target.transform is None
                or self.document is None or self.document.file_hash != project.document_hash
                or not any(t is target for t in project.targets)):
            return {}
        transform = target.transform
        if (transform.dpi!=target.analysis_dpi or transform.page_no!=target.page_no or
                tuple(transform.bbox_pt)!=tuple(target.bbox_pt) or
                tuple(transform.sub_origin)!=(0,0) or transform.sub_scale!=1):
            return {}
        before = deepcopy(target.to_dict())
        revision = getattr(target,'_scope_revision',0)
        image = self.get_analysis_image(ExtractionTarget.from_dict(before))
        if image is None:
            return {}
        read = compute or (lambda fn,*args:fn(*args))
        layout = read(printed_layout,image,(),target.caption or '')
        if (not layout or target.to_dict()!=before or not any(t is target for t in project.targets)
                or revision!=getattr(target,'_scope_revision',0) or (current and not current())):
            return {}
        changes, factor_update = saved_changes(project,target,layout)
        if changes or factor_update:
            details = dict(target_id=target.target_id, changes=deepcopy(changes))
            if factor_update:
                details['panel_id_map'] = dict(factor_update[1]['panel_id_map'])
            with transaction(project,'panel.ownership.repair',actor,
                             details):
                for panel in target.panels:
                    for field,value in changes.get(panel.panel_id,{}).items():
                        setattr(panel,field,value)
                if factor_update:
                    previous, replacement = factor_update
                    previous.clear()
                    previous.update(replacement)
                    changes['panel_id_map'] = dict(replacement['panel_id_map'])
        return changes

    def get_analysis_image(self, target: ExtractionTarget) -> Optional[np.ndarray]:
        transform = target.transform
        if transform is not None and (
            transform.dpi != target.analysis_dpi
            or transform.page_no != target.page_no
            or tuple(transform.bbox_pt) != tuple(target.bbox_pt)
        ):
            # 显式更改分析范围/DPI 时重建；普通工程恢复保留已保存的局部变换。
            return self._build_analysis_image(target)
        image = getattr(target, "_analysis_image", None)
        if image is None and target.transform is not None:
            transform = target.transform
            image = self.document.render_crop(
                transform.page_no, transform.clip_pt or transform.bbox_pt, transform.dpi)
            target._analysis_image = image
        return image

    def paper_chart_evidence(self, export_project) -> None:
        from .paper_evidence import enrich_chart_export
        enrich_chart_export(self, export_project)

    def _ocr_page(self, image, page_no: int) -> OCRPageResult:
        if self._ocr_engine is None and self._ocr_provider is not None:
            self._ocr_engine = data_step(self._ocr_provider)
        if self._ocr_engine is None:
            return OCRPageResult(page=page_no, degraded=True, notes=["OCR 引擎未注入"])
        return data_step(self._ocr_engine.process_page, image, page_no)


# ------------------------------------------------------------------ 辅助

def _numeric_x_row_fallback(selected, items, detection):
    """Ignore OCR tick strokes read as repeated '1'; use a supported label row."""
    from ..axes.tick_ocr import parse_tick
    def numeric(row):
        return [(item, parsed[1]) for item in row
                if (parsed := parse_tick(item.text)) and parsed[0] == 'numeric'
                and np.isfinite(parsed[1])]
    current = numeric(selected)
    if not current or len(current) != len(selected) or len({v for _, v in current}) > 1:
        return selected  # do not reinterpret categorical/date labels
    plot, axis_y = detection.plot_bbox, detection.x_axis_y
    if plot is None or axis_y is None:
        return selected
    height = float(np.median([i.bbox.height for i, _ in current]))
    candidates = [(i, v) for i, v in numeric(items)
                  if plot.x1 <= i.bbox.center.x <= plot.x2
                  and axis_y + .2 * height <= i.bbox.center.y <= axis_y + 4 * height]
    rows = []
    for item, value in sorted(candidates, key=lambda pair: pair[0].bbox.center.y):
        if not rows or item.bbox.center.y - rows[-1][0][0].bbox.center.y > .6 * height:
            rows.append([])
        rows[-1].append((item, value))
    for row in rows:
        row.sort(key=lambda pair: pair[0].bbox.center.x)
        values = [v for _, v in row]
        if len(values) >= 2 and (all(a < b for a, b in zip(values, values[1:])) or
                                 all(a > b for a, b in zip(values, values[1:]))):
            return [i for i, _ in row]
    return selected

def _items_to_text(ocr: OCRPageResult) -> list[TextItem]:
    """OCR items → TextItem；连写月份 token（'JFMAM'）按字符拆分为多个刻度。

    紧排的月字母刻度常被 OCR 读成一个词；字符 x 位置按 bbox 等分估计
    （字符宽近似），拆开后走单字母月份序列推断。
    """
    from ..utils.dates import MONTH_LETTER_TEMPLATE

    items: list[TextItem] = []
    for i in ocr.items:
        text = i.text.strip()
        # 字母属于月份集合并不代表月份顺序（MDS 等处理类别必须保持整词）。
        cycle = MONTH_LETTER_TEMPLATE * (len(text) // len(MONTH_LETTER_TEMPLATE) + 2)
        if len(text) >= 3 and text.isalpha() and text.upper() in cycle:
            n = len(text)
            width = i.bbox.width / n
            for k, ch in enumerate(text.upper()):
                x1 = i.bbox.x1 + k * width
                items.append(TextItem(text=ch, bbox=BBox(x1, i.bbox.y1, x1 + width, i.bbox.y2),
                                      confidence=i.confidence * 0.9, source="ocr-split"))
        else:
            items.append(TextItem(text=i.text, bbox=i.bbox, confidence=i.confidence, source="ocr"))
    return items


def _is_numeric(text: str) -> bool:
    from ..axes.tick_ocr import normalize_minus

    try:
        float(normalize_minus(text.strip().rstrip(" -")))
        return True
    except (ValueError, AttributeError):
        return False


def _caption_text(ocr: OCRPageResult, region) -> str:
    for item in ocr.items:
        low = item.text.strip().lower()
        if low.startswith(("figure", "fig.", "fig ", "table")):
            return item.text
    return ""




def _ordinalize_month_sequence(ticks):
    """跨年月字母序列序数化：同月出现 ≥2 次说明轴跨年（J..D..J..S），
    月份数值循环会让线性拟合塌缩——按像素顺序赋索引 1..N
    （第 2 年的 J=13），保证 px→value 单调可线性。"""
    from collections import Counter

    months = [t for t in ticks if t.kind == "month"]
    if len(months) < 13:
        return ticks
    cnt = Counter(int(t.value) for t in months)
    if max(cnt.values()) < 2:
        return ticks
    # 【V4 修复】Tick 是 frozen 数据类——用 id 映射代替直接赋值
    # （与 engine:2007 同类 bug，深度审计补扫到此处）
    ordered = sorted(months, key=lambda t: t.pixel)
    month_idx = {id(t): float(index + 1)
                 for index, t in enumerate(ordered)}
    import dataclasses as _dc
    return [
        _dc.replace(t, value=month_idx[id(t)]) if id(t) in month_idx else t
        for t in ticks
    ]


def _infer_month_letters(ticks):
    """X 轴未解析的单字母刻度（J F M …）按月份序列推断为月号（月语义为
    数值：1-12，可直接线性定标；比 LLM 猜测可靠且可审计）。

    【P4 门禁】≥5 个字母且月序合法（相邻月差单调循环）才启用——Alonso p7
    类别轴的 3 个孤立字母（M/D/S = WW/DS/MDS 的残字）曾把类别行误判成
    May/Dec/Sep（'x/linear/3t [M,D,S]'），类别行为主时绝不动月推断。
    """
    import numpy as np

    from ..utils.dates import infer_single_letter_months

    unresolved = [t for t in ticks
                  if t.kind == "category" and np.isnan(t.value)
                  and len(t.text.strip()) == 1 and t.text.strip().isalpha()]
    if len(unresolved) < 5:
        return ticks
    ordered = sorted(unresolved, key=lambda t: t.pixel)
    months = infer_single_letter_months([t.text.strip() for t in ordered])
    if not any(months):
        return ticks
    # 月序合法性：按像素序相邻月差应连续（1-3）或跨年回绕（Dec→Jan：-11
    # ⇒ 回绕后 1），乱序（负跳非回绕/大跳）即弃
    known = [m for m in months if m]
    for i in range(len(known) - 1):
        d = known[i + 1] - known[i]
        if d < 1:
            d += 12      # 跨年回绕
        if d > 3:
            return ticks
    lookup = {id(t): m for t, m in zip(ordered, months) if m}
    rebuilt = []
    for t in ticks:
        if id(t) in lookup:
            month = lookup[id(t)]
            rebuilt.append(AxisTick(pixel=t.pixel, value=float(month),
                                    text=t.text, kind="month",
                                    source=getattr(t, "source", "auto"), confidence=t.confidence))
        else:
            rebuilt.append(t)
    return rebuilt


def _band_error_at(bands, x: float, marker_color_bgr) -> tuple[float, float] | None:
    """【M6】x 处的带状误差边界；marker 色与带色相近才挂（防跨系列误挂）。

    带色为 RGB（0-1）、marker 色为 BGR（0-255）——统一到 0-1 比较。
    """
    mr, mg, mb = marker_color_bgr[2] / 255.0, marker_color_bgr[1] / 255.0, marker_color_bgr[0] / 255.0
    for band in bands:
        r, g, b = band.color_rgb
        dist = abs(mr - r) + abs(mg - g) + abs(mb - b)
        if dist > 0.9:  # 不同色系（黑 marker 距彩色带也远）不挂
            continue
        got = band.y_at(x)
        if got is not None:
            return got
    return None


def _drop_caption_rows(panel_items):
    """【Bhatia 型修复】剔除图注/正文句子行：同一横行（y1 聚类）≥6 词且
    数值词占比 <30% → 整行剔除。刻度行数值占比必然高、类别行词少（<6），
    句子行两判据都不满足——不会误伤。"""
    if not panel_items:
        return panel_items
    import re as _re

    num_pat = _re.compile(r"^[\d.,:%\-−]+$")

    rows: list[list] = []
    for it in sorted(panel_items, key=lambda i: i.bbox.y1):
        if rows and abs(it.bbox.y1 - rows[-1][0].bbox.y1) <= \
                max(10.0, 0.35 * it.bbox.height):
            rows[-1].append(it)
        else:
            rows.append([it])
    drop: set[int] = set()
    if panel_items:
        frame_w = max(i.bbox.x2 for i in panel_items) - min(i.bbox.x1 for i in panel_items)
    else:
        frame_w = 0.0
    for row in rows:
        if len(row) < 6:
            continue
        n_num = sum(1 for it in row if num_pat.match((it.text or "").strip()))
        if n_num / len(row) >= 0.3:
            continue  # 数值行（刻度）
        # 句子判据（类别刻度行全是短词，不满足任一条）：
        # ①长词 ≥3 个（significantly/different/Elevated 这类 ≥8 字符）
        # ②行从框左缘起且横贯 >85% 框宽（caption 铺满框，刻度行只在 plot 内）
        n_long = sum(1 for it in row if len((it.text or "").strip()) >= 8)
        row_x1 = min(it.bbox.x1 for it in row)
        row_w = max(it.bbox.x2 for it in row) - row_x1
        frame_x1 = min(i.bbox.x1 for i in panel_items)
        starts_left = (row_x1 - frame_x1) < 0.08 * max(frame_w, 1.0)
        spans = row_w > 0.85 * max(frame_w, 1.0)
        if n_long >= 3 or (starts_left and spans):
            drop.update(id(it) for it in row)
    return [it for it in panel_items if id(it) not in drop]


def _exclude_right_axis_ticks_from_x(x_items, panel_items, plot_bbox):
    """Keep edge X labels unless the same word belongs to a supported Y column."""
    if plot_bbox is None or not x_items:
        return x_items
    numeric = [i for i in panel_items if _is_numeric(i.text) and i.bbox.height > 0]
    if len(numeric) < 3:
        return x_items
    text_height = float(np.median([i.bbox.height for i in numeric]))
    candidates = select_y_tick_items(
        numeric, plot_bbox.x2, plot_bbox.y1, plot_bbox.y2, left=False,
        band_width=max(3 * text_height, 0.12 * plot_bbox.height))
    candidates = [i for i in candidates
                  if plot_bbox.y1 - 0.25 * text_height <= i.bbox.center.y
                  <= plot_bbox.y2 + 0.25 * text_height]
    if len(candidates) < 3:
        return x_items
    # select_y_tick_items can return an unclustered fallback. Require an
    # actual aligned column and three distinct rows before removing anything.
    if max(i.bbox.x1 for i in candidates) - min(i.bbox.x1 for i in candidates) > 0.6 * text_height:
        return x_items
    rows = []
    for item in sorted(candidates, key=lambda i: i.bbox.center.y):
        if not rows or item.bbox.center.y - rows[-1] > 0.5 * text_height:
            rows.append(item.bbox.center.y)
    if len(rows) < 3 or rows[-1] - rows[0] <= 2 * text_height:
        return x_items
    right_ids = {id(i) for i in candidates}
    return [i for i in x_items if id(i) not in right_ids]


def _extend_x_row_with_same_line_words(x_row_items, panel_items, plot_bbox):
    """【A04 本批】X 刻度行同行补采：宽类别词（'September' 实测 23% plot
    宽）会被 _is_short 横宽门拒收，X 组只剩 1 类目。同行已有 ≥1 个真刻度
    时，把同一文字行内、plot 范围中、宽度 ≤35% plot 宽的词补进刻度行；
    句子级长词仍被宽度门挡住（与日期跨度/竖排补采同族的 workbench 层兜底）。
    """
    if not x_row_items or plot_bbox is None or len(x_row_items) >= 2 \
            or any(_is_numeric(i.text) for i in x_row_items):
        return x_row_items
    row_y1 = float(np.median([i.bbox.y1 for i in x_row_items]))
    row_h = float(np.median([i.bbox.height for i in x_row_items]))
    tol = max(6.0, 0.35 * row_h)
    width = plot_bbox.x2 - plot_bbox.x1
    if width <= 0:
        return x_row_items
    have = {id(i) for i in x_row_items}
    out = list(x_row_items)
    for i in panel_items:
        if id(i) in have:
            continue
        if _is_numeric(i.text) or (i.bbox.x2 - i.bbox.x1) > 0.35 * width:
            continue
        cx = (i.bbox.x1 + i.bbox.x2) / 2
        if not (plot_bbox.x1 - 8 <= cx <= plot_bbox.x2 + 8):
            continue
        if abs(i.bbox.y1 - row_y1) > tol:
            continue
        out.append(i)
    return out


def _nearest_tick_row(tick_items, axis_y: float):
    """按 y1 聚类成行，取"距轴线最近且元素最多"的行（图例混入消除）。"""
    if not tick_items:
        return tick_items
    rows: list[list] = []
    for item in sorted(tick_items, key=lambda i: i.bbox.y1):
        if rows and abs(item.bbox.y1 - rows[-1][0].bbox.y1) <= max(10.0, 0.3 * item.bbox.height):
            rows[-1].append(item)
        else:
            rows.append([item])
    # 一条轴至少需要两个锚点。近轴的单个 Y 零刻度不应压过完整 X 行，
    # 更不能让回退把月份、年份和图注横线混进同一个模型。
    supported_rows = [row for row in rows if len(row) >= 2]
    return max(supported_rows or rows,
               key=lambda row: (-min(abs(i.bbox.y1 - axis_y) for i in row), len(row)))


def _year_tick_row(items, axis_y: float, x_min: float, x_max: float):
    """【Bhatia 型】纯年份 X 刻度行补采：轴线下带内 ≥2 个 2017/2018 式
    年份词成行（实验年份类别轴）。返回该行词或空表。"""
    import re as _re

    pat = _re.compile(r"^(19|20)\d{2}$")
    cands = []
    for i in items:
        t = (i.text or "").strip()
        if not pat.fullmatch(t):
            continue
        cx = (i.bbox.x1 + i.bbox.x2) / 2
        if not (x_min - 30 <= cx <= x_max + 30):
            continue
        if axis_y - 8 <= i.bbox.y1 <= axis_y + 100:
            cands.append(i)
    if len(cands) < 2:
        return []
    ys = sorted(i.bbox.y1 for i in cands)
    med = ys[len(ys) // 2]
    row = [i for i in cands if abs(i.bbox.y1 - med) < 20]
    return row if len(row) >= 2 else []


def _date_span_tick_row(items, axis_y: float, x_min: float, x_max: float):
    """【M5】日期跨度刻度词补采：'2020-2021'/'2021/2022' 这类年份区间刻度
    是**宽词**（宽可达子图 plot 宽 40%+），共享 _is_short 横宽上限会把它们
    当标题词拒收（位图窄子图实测 X 全丢）。按日期跨度正则+同排对齐+轴线下
    带内补采（模式匹配比词宽更本质——日期跨度词永远是刻度不是标题）。"""
    import re as _re

    pat = _re.compile(r"^\d{4}\s*[-/–]\s*\d{2,4}$")
    cands = []
    for i in items:
        t = (i.text or "").strip()
        if not pat.fullmatch(t):
            continue
        cx = (i.bbox.x1 + i.bbox.x2) / 2
        if not (x_min - 30 <= cx <= x_max + 30):
            continue
        if axis_y - 8 <= i.bbox.y1 <= axis_y + 80:
            cands.append(i)
    if len(cands) < 2:
        return []
    ys = sorted(i.bbox.y1 for i in cands)
    med = ys[len(ys) // 2]
    row = [i for i in cands if abs(i.bbox.y1 - med) < 20]
    # 年份跨度 → 数值（跨年区间取中点年：'2020-2021'→2020.5——数值定标
    # 可用，否则 items_to_ticks 落 category 索引）
    out = []
    for i in row:
        m2 = _re.match(r"^(\d{4})\s*[-/–]\s*(\d{2,4})$", (i.text or "").strip())
        if m2:
            y1_ = int(m2.group(1))
            y2s = m2.group(2)
            y2_ = int(y2s) if len(y2s) == 4 else int(y2s[:2]) + 100 * (y1_ // 100)
            mid = (y1_ + y2_) / 2.0
            out.append(TextItem(text=f"{mid:g}", bbox=i.bbox,
                                confidence=i.confidence, source=i.source))
        else:
            out.append(i)
    return out


def _vertical_tick_row(items, axis_y: float, x_min: float, x_max: float):
    """Collect aligned rotated labels using plot width and their font thickness."""
    from statistics import median

    plot_width = x_max - x_min
    candidates = [
        i for i in items
        if 0 < i.bbox.width < 0.15 * plot_width
        and i.bbox.height > 1.8 * i.bbox.width
        and x_min - 0.02 * plot_width <= i.bbox.center.x <= x_max + 0.02 * plot_width
        and axis_y - 0.2 * i.bbox.width <= i.bbox.y1 <= axis_y + 1.5 * i.bbox.width
    ]
    if len(candidates) < 2:
        return []
    tolerance = 0.35 * median(i.bbox.width for i in candidates)
    rows: list[list] = []
    for item in sorted(candidates, key=lambda i: i.bbox.y1):
        if rows and abs(item.bbox.y1 - rows[-1][0].bbox.y1) <= tolerance:
            rows[-1].append(item)
        else:
            rows.append([item])
    rows = [r for r in rows if len(r) >= 2]
    if not rows:
        return []
    return min(rows, key=lambda r: abs(r[0].bbox.y1 - axis_y))


def _category_fallback_x(detection, tick_items, panel):
    """X 语义定标失败的类别兜底：把候选（含 category 文本）按 x 排序建索引轴。"""
    candidates = [i for i in tick_items if len(i.text.strip()) <= 12]
    if len(candidates) < 2:
        return None
    candidates = sorted(candidates, key=lambda i: i.bbox.center.x)
    group = AxisGroup(role="x", side="bottom")
    group.ticks = [
        AxisTick(pixel=i.bbox.center.x, value=float(index), text=i.text.strip(),
                 kind="category", source="auto", confidence=i.confidence * 0.6)
        for index, i in enumerate(candidates)
    ]
    group.model_type = "category"
    group.confidence = 0.4
    group.review_state = ReviewState.FORCED_REVIEW
    return group


def _ocr_of(engine, image):
    class _P:
        page_number = 1
    r = engine._ocr_page(image, 1)
    return r


def _empty_ocr():
    from ..ocr.ocr_result import OCRPageResult

    return OCRPageResult(page=1)


def _infer_axes_from_label_edges(items, sub):
    """【P5】无框线图轴推断（Lyu p5 实证：区域内 0 条刻度短线）：
    Y = 右对齐数值词列（x2 聚类，最左簇 ≥3 词）；X = 底部数值词行
    （y1 聚类，最底簇 ≥3 词）。词中心为刻度像素；双轴都成立才返回
    （否则交人工），跨度校验防把零散注记当标签带。"""
    numeric = [i for i in items if _is_numeric(i.text)]
    if len(numeric) < 5:
        return None

    def clusters(pool, key, tol):
        out: list[list] = []
        for i in sorted(pool, key=key):
            if out and key(i) - key(out[-1][-1]) <= tol:
                out[-1].append(i)
            else:
                out.append([i])
        return out

    y_candidates = [c for c in clusters(numeric, lambda i: i.bbox.x2, 10.0) if len(c) >= 3]
    if not y_candidates:
        return None
    y_items = min(y_candidates, key=lambda c: c[0].bbox.x2)
    y_span = (max(i.bbox.center.y for i in y_items)
              - min(i.bbox.center.y for i in y_items))
    if y_span < 0.3 * sub.height:
        return None
    y_ids = {id(i) for i in y_items}
    x_pool = [i for i in numeric if id(i) not in y_ids]
    x_candidates = [c for c in clusters(x_pool, lambda i: i.bbox.y1, 12.0) if len(c) >= 3]
    if not x_candidates:
        return None
    x_items = max(x_candidates, key=lambda c: c[0].bbox.y1)
    x_span = (max(i.bbox.center.x for i in x_items)
              - min(i.bbox.center.x for i in x_items))
    if x_span < 0.3 * sub.width:
        return None
    # X 行须在 Y 标签列右侧（数据区在 Y 轴右方）
    if min(i.bbox.x1 for i in x_items) <= max(i.bbox.x2 for i in y_items) - 4:
        return None
    return x_items, y_items


def _panel_title(items, sub) -> str:
    """【E3↑】子图标题：panel 顶部 12% 区域内的非数值词按 x 序拼接
    （'subsp. ilex'/'genotype R123'——treatment 第 1 列来源）；无返回空。"""
    band_bottom = sub.y1 + 0.12 * max(sub.y2 - sub.y1, 1.0)
    words = [i for i in items
             if sub.x1 - 10 <= i.bbox.center.x <= sub.x2 + 10
             and sub.y1 - 6 <= i.bbox.y1 <= band_bottom
             and i.text.strip() and not _is_numeric(i.text)]
    if not words:
        return ""
    words.sort(key=lambda i: i.bbox.x1)
    # 只取居中簇（标题居中于子图）：与全簇中位 x 距离 <40% 子图宽
    cx = sum(i.bbox.center.x for i in words) / len(words)
    core = [i for i in words if abs(i.bbox.center.x - cx) < 0.4 * (sub.x2 - sub.x1)]
    if not core:
        return ""
    # 【修复】排除图例行：真子图标题居中且窄（词数 ≤4、总宽 <60% 子图宽）；
    # 图例行（Amb/ECO2/EO/EO+CO2 横排）词多且横跨全宽——被当标题时整个
    # 图例串会进取点页 group 列（用户实测所有系列同名串）
    span = max(i.bbox.x2 for i in core) - min(i.bbox.x1 for i in core)
    if len(core) > 4 or span > 0.6 * (sub.x2 - sub.x1):
        return ""
    return " ".join(i.text.strip() for i in core[:6]).strip()


def _axis_title_text(items, detection, role: str, tick_items) -> str:
    """【修复】轴标题：图上实际写的轴名。X = 轴线下方 6-70px、水平居中于
    plot 的非数值长词（排除破折号字符画线）；Y = 轴线左侧的竖排词簇拼接
    （旋转标题被 PDF 拆成竖叠词，从下往上按 matplotlib rotation=90 读序）。
    读不到返回空——绝不按刻度类型硬编码。"""
    tick_ids = {id(i) for i in (tick_items or [])}
    if role == "x":
        axis_y = detection.x_axis_y if detection.x_axis_y is not None else -1e9
        plot = detection.plot_bbox
        text_height = float(np.median([i.bbox.height for i in tick_items])) if tick_items else 0.
        gap = max(1., .12*text_height)
        reach = max(3.5*text_height, .22*plot.height if plot else 0.)
        cands = [i for i in items
                 if id(i) not in tick_ids
                 and axis_y + gap < i.bbox.y1 < axis_y + reach
                 and len(i.text.strip()) >= 4
                 and not _is_numeric(i.text)
                 and not set(i.text.strip()) <= set("-–—/|=+.~ ")]   # 字符画轴线
        if plot is not None:
            cands = [i for i in cands if plot.x1 - 10 <= i.bbox.center.x <= plot.x2 + 10]
        if not cands:
            return ""
        cands.sort(key=lambda i: (-len(i.text.strip()), -i.bbox.width))
        return cands[0].text.strip()[:40]
    axis_x = detection.y_axis_x if detection.y_axis_x is not None else 1e9
    left = [i for i in items
            if id(i) not in tick_ids and i.bbox.x2 <= axis_x + 4]
    if not left:
        return ""
    # 按 x2 聚列（竖排标题词右缘对齐），列内按 y 聚串（相邻 <60px）
    columns: list[list] = []
    for word in sorted(left, key=lambda i: i.bbox.x2):
        if columns and word.bbox.x2 - columns[-1][-1].bbox.x2 <= 10.0:
            columns[-1].append(word)
        else:
            columns.append([word])
    best_chain: list = []
    for column in columns:
        column.sort(key=lambda i: -i.bbox.y1)     # 下 → 上（rotation=90 读序）
        chains: list[list] = []
        for word in column:
            if chains and word.bbox.y1 - chains[-1][-1].bbox.y1 > -72.0:
                chains[-1].append(word)
            else:
                chains.append([word])
        for chain in chains:
            if len(chain) > len(best_chain):
                best_chain = chain
    if not best_chain:
        return ""
    title = " ".join(w.text.strip() for w in best_chain)
    return title[:60]


def _split_grid_by_spines(image, region: BBox) -> Optional[list[BBox]]:
    """【P3】连续共享轴网格切分（Chaudhary 3×3 / Lyu 共享轴型）。

    布局特征：行间无空白谷（连续网格）；行边界是"同一 y 上的多条跨列
    横线段"（每列自己的边框线在同一高度）；列边界竖线跨全部行。

    判别（与数据小形状/柱边/误差棒茎天然区分——它们只在自己的行带内）：
    - 行边界：水平线段（长 ≥22% 框宽）按 y 聚类（tol 10px），簇内 ≥2 条
      x 位置分散的线段（双线装饰边框 x 相同 → 不算）
    - 列边界：竖直线段按 x 聚类（tol 12px），簇的 y 覆盖 ≥60% 框高
    - 贴近框边（<20% 宽/高）的边界线是首列 Y 轴线/末列右框线，不作分隔：
      首列吃到框左（含 Y 标签带）、底行吃到框底（含 X 标签带），上行 band
      到行边界为止（不把下一行子图当标签带）
    非此布局返回 None（交回空白/全谷切分链路）。
    """
    import cv2

    x1r, y1r = int(max(0, region.x1)), int(max(0, region.y1))
    x2r, y2r = int(min(image.shape[1], region.x2)), int(min(image.shape[0], region.y2))
    crop = image[y1r:y2r, x1r:x2r]
    h_px, w_px = crop.shape[:2]
    if w_px < 120 or h_px < 120:
        return None
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    edges = cv2.Canny(gray, 60, 160)
    min_seg = int(0.22 * w_px)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 720, threshold=60,
                            minLineLength=min_seg, maxLineGap=6)
    if lines is None:
        return None
    h_segs: list[tuple[float, float, float]] = []   # (y, xa, xb)
    v_segs: list[tuple[float, float, float]] = []   # (x, ya, yb)
    for xa, ya, xb, yb in lines[:, 0]:
        if abs(yb - ya) <= 3 and abs(xb - xa) >= min_seg:
            h_segs.append(((ya + yb) / 2, float(min(xa, xb)), float(max(xa, xb))))
        elif abs(xb - xa) <= 3 and abs(yb - ya) >= min_seg:
            v_segs.append(((xa + xb) / 2, float(min(ya, yb)), float(max(ya, yb))))

    # ---- 行边界：y 聚类（tol 10px）；矢量层"每列一条"的边界横线在像素层
    # 端点相连成一条全宽线 → 判据取"簇 x 覆盖 ≥60% 框宽的长横线"；框内
    # ≥2 条才是多行网格（单图的底轴线/图例框线凑不满，且需列脊证据联合）
    row_bounds: list[float] = []
    cluster: list[tuple[float, float, float]] = []

    def _flush_rows() -> None:
        if cluster:
            x_lo = min(s[1] for s in cluster)
            x_hi = max(s[2] for s in cluster)
            if x_hi - x_lo >= 0.6 * w_px:
                row_bounds.append(float(np.mean([s[0] for s in cluster])))

    for seg in sorted(h_segs):
        if cluster and seg[0] - cluster[-1][0] <= 10.0:
            cluster.append(seg)
        else:
            _flush_rows()
            cluster = [seg]
    _flush_rows()
    if len(row_bounds) < 2:
        return None

    # ---- 列边界（跨行真脊）：x 聚类，簇 y 覆盖 ≥60% 框高、严格跨越某条
    # 行边界（两侧各 ≥20px 余量）、且段端点连续（最大段间隙 <60px——
    # 真脊切段后端点相接；三行对齐的柱/茎列在行边界带留空隙，柱底=轴线
    # 也无下侧余量——单图全框线+柱组合因此不会误判为网格）
    col_bounds: list[float] = []
    col_spans: list[tuple[float, float, float]] = []
    vcluster: list[tuple[float, float, float]] = []

    def _flush_cols() -> None:
        if vcluster:
            y_lo = min(s[1] for s in vcluster)
            y_hi = max(s[2] for s in vcluster)
            spans = sorted((s[1], s[2]) for s in vcluster)
            gaps = [spans[i + 1][0] - spans[i][1] for i in range(len(spans) - 1)]
            if (y_hi - y_lo >= 0.6 * h_px
                    and any(y_lo < b - 20.0 and y_hi > b + 20.0 for b in row_bounds)
                    and max(gaps, default=0.0) < 60.0):
                center = float(np.mean([s[0] for s in vcluster]))
                col_bounds.append(center)
                col_spans.append((center, y_lo, y_hi))

    for seg in sorted(v_segs):
        if vcluster and seg[0] - vcluster[-1][0] <= 12.0:
            vcluster.append(seg)
        else:
            _flush_cols()
            vcluster = [seg]
    _flush_cols()
    if not col_bounds:
        return None
    # 横线只有在多列竖脊都延续到它的上下两侧时才是内部行分界。
    # 外框底轴没有下方竖脊，不能把旋转类别文字/图注另切成数据行。
    # 先保留原始至少两条横线门，再验证内部边界，避免单条网格线造出多图。
    crossing_margin = .02 * h_px
    internal_rows = []
    for boundary in row_bounds:
        crossing = [x for x, top, bottom in col_spans
                    if top < boundary - crossing_margin and bottom > boundary + crossing_margin]
        if crossing and max(crossing) - min(crossing) >= .15 * w_px:
            internal_rows.append(boundary)
    if not internal_rows:
        return None
    cuts = [float(y1r)] + sorted(internal_rows) + [float(y2r)]
    bands: list[list[float]] = [[cuts[i], cuts[i + 1]] for i in range(len(cuts) - 1)]
    # 矮带并入相邻行（框边残余/装饰线假边界）；不足 2 行不是网格
    min_h = max(36.0, 0.12 * h_px)
    rows: list[list[float]] = []
    pending: Optional[list[float]] = None
    for band in bands:
        if band[1] - band[0] < min_h:
            if rows:
                rows[-1][1] = band[1]
            else:
                pending = band
            continue
        if pending is not None:
            band[0] = pending[0]
            pending = None
        rows.append(band)
    if pending is not None:
        if rows:
            rows[-1][1] = pending[1]
        else:
            return None
    if len(rows) < 2:
        return None
    # 共享边界两行各保留既有 4px 重叠，使上一行保留完整底轴线。
    for i in range(len(rows) - 1):
        rows[i][1] += 4.0
        rows[i + 1][0] -= 4.0
    # 贴近框边的边界（首列 Y 轴线/末列右框线）不作分隔；贴距 <15% 宽的
    # 相邻边界并簇（防双线边框多切）
    seps: list[float] = []
    for b in sorted(col_bounds):
        if seps and b - seps[-1] < 0.15 * w_px:
            seps[-1] = (seps[-1] + b) / 2
        else:
            seps.append(b)
    seps = [b for b in seps if 0.2 * w_px < b < w_px - 0.2 * w_px]
    if not seps:
        return None
    # 列 span 门限：分隔线相邻对或边框组合 ≥15% 宽
    col_edges = [float(x1r)] + seps + [float(x2r)]
    panels: list[BBox] = []
    for top, bottom in rows:
        for i in range(len(col_edges) - 1):
            cx1, cx2 = col_edges[i], col_edges[i + 1]
            if cx2 - cx1 >= 0.15 * w_px:
                panels.append(BBox(cx1, top, cx2, bottom))
    if len(panels) < 2:
        return None    # 行×列没切出 ≥2 个 panel → 交回原链路
    return panels


def _split_columns_by_spines(image, region: BBox) -> list[BBox]:
    """band 内按竖轴脊聚类拆列：连续脊对（间距 12%-70% 宽）为一个子图列。

    【P3】线段高度门限提高到 60% 行高（原 35%）：柱边/长茎等小形状高线
    不再误判为 spine。"""
    import cv2  # noqa: F401
    import numpy as np

    crop = image[int(region.y1):int(region.y2), int(region.x1):int(region.x2)]
    if crop.size == 0:
        return [region]
    from ..axes.axis_detector import AxisDetector

    # 【P2-9】band 尾部纯文字带（图名/caption）剥离：含图名的框选里下排
    # band 尾部挂着文字带，竖脊的 y 覆盖率按整个 band 高归一被稀释 → 列
    # 切分失败（Alonso Fig2 含图名框：下排左右子图没分开）。先找 band 内
    # 最下的全宽长横线（下排子图底轴线），脊线检测只在其上进行；产出的
    # 列 region 保留原 band 全高（panel 边界不含文字带由碎片过滤兜底）。
    # 最下的长横线（下排子图底轴线——左右子图各一条约 47% 宽，40% 门放行）
    h_full, _ = AxisDetector._long_lines(crop, h_ratio=0.4, v_ratio=0.95)
    if h_full:
        bottom_axis = max(h_full)
        zone_h = max(int(bottom_axis) + 40, int(0.5 * crop.shape[0]))
        spine_zone = crop[:min(zone_h, crop.shape[0]), :]
    else:
        spine_zone = crop
    _h, v = AxisDetector._long_lines(spine_zone, h_ratio=0.9, v_ratio=0.6)
    if not v:
        return [region]
    v = sorted(v)
    clusters: list[list[float]] = [[v[0]]]
    for x in v[1:]:
        if x - clusters[-1][-1] <= 12:
            clusters[-1].append(x)
        else:
            clusters.append([x])
    centers = [float(np.mean(c)) for c in clusters]
    width = region.width
    columns: list[tuple[float, float]] = []
    i = 0
    while i < len(centers):
        for j in range(i + 1, len(centers)):
            span = centers[j] - centers[i]
            if 0.12 * width <= span <= 0.7 * width:
                columns.append((centers[i], centers[j]))
                if (j + 1 < len(centers)
                        and centers[j + 1] - centers[j] < 0.15 * width
                        and any(0.12 * width <= centers[k] - centers[j + 1] <= 0.7 * width
                                for k in range(j + 2, len(centers)))):
                    i = j + 1
                else:
                    i = j
                break
        else:
            i += 1
    if len(columns) < 2:
        return [region]
    # margin 取 6% 宽、列宽 25%、相邻列中心距 40% 三者最小——列间隙常只有
    # ~140px，margin 超过间隙一半就会把相邻两列叠到一起（F2 下排：右块左
    # 缘侵入左子图 → 轴检测被干扰取点归零）
    def _margin_for(idx: int, a: float, b: float) -> float:
        m = min(0.06 * width, 0.25 * (b - a))
        if idx + 1 < len(columns):
            m = min(m, 0.4 * (columns[idx + 1][0] - b))
        if idx > 0:
            m = min(m, 0.4 * (a - columns[idx - 1][1]))
        return max(m, 2.0)
    columns_margin = [_margin_for(i, a, b) for i, (a, b) in enumerate(columns)]
    # 【P2-9b】尾部文字带裁除：含图名的框选里 band 底部挂着 caption 文字
    # 带（F2：下排 band 高 607px 中 200px 是文字），列 region 的 y2 收到
    # 底轴线下 60px（X 标签带以下的内容不是子图）——否则下游轴检测/取点
    # 被文字带干扰（F2 右下块取点归零的根因）
    if h_full:
        y2_cut = region.y1 + min(int(bottom_axis) + 60, int(region.height))
    else:
        y2_cut = region.y2
    out: list[BBox] = []
    for idx, (a, b) in enumerate(columns):
        base_m = min(0.06 * width, 0.25 * (b - a))
        if idx == 0:
            left_m = a if a <= 0.15 * width else max(base_m, 2.0)
        else:
            gap_left = a - columns[idx - 1][1]
            left_m = (max(min(0.08 * width, 0.25 * (b - a), 0.75 * gap_left), 2.0)
                      if gap_left > 0 else max(min(base_m, 0.4 * gap_left), 2.0))
        if idx + 1 < len(columns):
            gap_right = columns[idx + 1][0] - b
            right_m = (max(min(base_m, 0.25 * gap_right), 2.0)
                       if gap_right > 0 else max(min(base_m, 0.4 * gap_right), 2.0))
        else:
            right_m = max(base_m, 2.0)
        out.append(BBox(region.x1 + max(0.0, a - left_m), region.y1,
                        region.x1 + min(width, b + right_m), y2_cut))
    if False:
        out.append(BBox(region.x1 + max(0, a - margin), region.y1,
                        region.x1 + min(width, b + margin), y2_cut))
    return out
