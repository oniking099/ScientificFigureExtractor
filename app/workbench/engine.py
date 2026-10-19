"""Workflow Engine（P5-P7 编排）：GUI 与算法层的唯一通道（第四十五节）。

职责（全部无 LLM 依赖——LLM 仅在语义增强入口显式调用，见 llm_audit）：
- 文档加载 / 自动发现目标（AUTO 入口）
- 人工框选建目标（MANUAL 入口）+ 高 DPI 重渲染 crop
- 目标分析：OCR → Panel → 轴组（含双 Y）→ Series → Points
- 定标重拟合 / 点重算 / 校验
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from pathlib import Path as _Path
import numpy as np

from ..axes.axis_detector import AxisDetector
from ..axes.axis_model import AxisType
from ..axes.tick_detector import items_to_ticks, merge_multilevel_time_ticks, select_y_tick_items
from ..charts.line_chart_parser import LineChartParser
from ..core.logger import get_logger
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


class WorkbenchEngine:
    def __init__(self, ocr_provider=None) -> None:
        self._ocr_provider = ocr_provider
        self._ocr_engine = None
        self.document: Optional[Document] = None
        self.recalc = RecalcEngine()
        self._axis_detector = AxisDetector()
        self._line_parser = LineChartParser()
        self._tracker = MarkerTracker()
        self._semantic_filter = None   # 【M7 #2】词行语义过滤（默认关闭）
        self._layout_hint = None        # 【M7 #4】布局方向语义（默认关闭）

    # ------------------------------------------------------------------ 文档

    def load_document(self, path) -> Document:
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
        analysis = PageAnalyzer().analyze(page, ocr)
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
        self._semantic_filter = semantic_filter
        self._layout_hint = layout_hint
        image = self._build_analysis_image(target)
        if target.kind == "table":
            n_cells = self._extract_table_cells(target)
            if n_cells:
                target.chart_type = "table"
                target.panels = []   # 表格无坐标系 panel
                return target
        ocr_result = self._ocr_page(image, target.page_no)

        items = _items_to_text(ocr_result)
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

        if axis_detection.x_axis_y is None:
            # 【M4-2】多子图整图框选时轴检测常失败（共享轴只在底行/左列，
            # 整图无通长 X 轴线）——此前直接单 panel 早退，r3x3 档全灭的
            # 真根因。panel 标签网格证据（(a)(b)(c)…）存在时继续走切分
            # 流程（切出的子图各自局部建轴），无标签才维持早退。
            if not has_label_grid and not _bitmap_multi:
                target.panels = [Panel(label="main", bbox_analysis=(0, 0, image.shape[1], image.shape[0]))]
                target.panels[0].warnings.append({"code": "AXIS_NOT_FOUND", "level": "WARNING",
                                                  "message": "未检测到坐标轴（可人工框选更精确区域重试）"})
                return target

        # Panel：先尝试子图切割；单图则整幅为一个 panel
        region_full = BBox(0, 0, image.shape[1], image.shape[0])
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
        bar_layout = (_is_bar_like and not has_label_grid and not _bitmap_multi)             or getattr(target, "no_split", False)
        if bar_layout:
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
        elif len(sub_regions) <= 1:
            # 【位图矩形切分】已在上方出区时不重切（else 无条件覆盖曾把
            # 位图 2 区打回单区——Bhatia 实测三连覆盖坑）
            sub_regions = split_panels_by_whitespace(image, region_full)
            grid_used = False
        # 【V3-M4 复接（带轴重复校验）】兜底位：旧链 whitespace/grid 切分
        # 失败（单区）且非柱布局时启用结构化分割（轴线+密度+**刻度标签
        # 二次校验**——每行底部/每列左侧须有数值标签带，共享轴时标签可在
        # 行界稍下/列界稍左；无刻度证据的切点=子图内部密度谷，合并回退）。
        # 初版无校验曾致 single 85→54% 回归，校验版已验证 single/r2c2 安全
        # 【V3-M4 强证据位复接】仅在 panel 标签网格证据成立（图内 (a)(b)(c)…
        # 连续字母按网格分布——出版多子图标配）时启用结构化分割；密度谷/
        # 线证据单独不触发（曾致 1×2 误切回归——见 M4 二次回滚记录）。
        if not bar_layout and len(sub_regions) <= 1:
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
        if len(sub_regions) == 1:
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
        panels = self._analyze_regions(image, items, sub_regions, axis_detection, labels, target)
        # 【切分纪律】有几个子图就几个 panel：先剔除图例行/空白带碎片
        # （无点且所有轴组 0 刻度），再跑共享轴继承——顺序不能反（先继承
        # 会给碎片灌入刻度，碎片就滤不掉了）
        panels = self._drop_fragment_panels(target, panels,
                                            keep_bboxes=_bitmap_regions)
        # 【P3/P6】共享轴网格继承：同列 X（标签在底行/中缝）+ 同行 Y（标签
        # 在首列）；继承成功且尚无点的 panel 立即重跑取点
        panels = self._inherit_and_refill(target, panels, image)
        if not bar_layout and not any(s.points for p in panels for s in p.series):
            # 升级重试：单面板/标签切割无点 → 全谷切割（3+ 纵向堆叠子图等）
            from ..charts.multipanel_parser import split_panels_by_all_valleys

            alt_regions = split_panels_by_all_valleys(image, region_full)
            if len(alt_regions) > len(sub_regions):
                alt_panels = self._analyze_regions(image, items, alt_regions, axis_detection, [], target)
                if any(s.points for p in alt_panels for s in p.series):
                    # 【修复】fallback 切出的 panel 同样：先滤碎片再继承——
                    # 含图例/图名的框选第一轮失败走 fallback 时，下排 X 的
                    # 继承此前被整体跳过（用户实测"只能定标 Y"即此）
                    alt_panels = self._drop_fragment_panels(
                        target, alt_panels, keep_bboxes=_bitmap_regions)
                    panels = self._inherit_and_refill(target, alt_panels, image)
        target.panels = panels
        target.selected_panel_ids = [p.panel_id for p in target.panels]
        return target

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

    def _inherit_and_refill(self, target, panels, image) -> list:
        """共享轴继承（X 同列优先下方 / Y 同行优先左方）+ 继承后无点 panel
        立即重跑取点。继承并重取后仍无任何数据点的 panel（框进来的正文/
        数值文字块——无坐标轴无数据图元）剔除并留痕：有几个子图就几个
        panel；真子图继承轴后重取即得数据，不会被误删。"""
        inherited = self._inherit_shared_axis(target, panels, "x")
        inherited += self._inherit_shared_axis(target, panels, "y")
        if inherited and image is not None:
            for panel in panels:
                if not any(s.points for s in panel.series):
                    self._reextract_panel(target, panel, image)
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

        empty = [p for p in panels if not _in_keep(p)
                 and not any(s.points for s in p.series)
                 and p.axis_groups]      # 有轴组（含继承）仍无点=文字/空白块
        if empty and len(empty) < len(panels):
            labels = ", ".join(p.label or "?" for p in empty)
            logger.info("剔除 %d 个无数据区域（%s）——框选内含正文文字块或空白带，非子图",
                        len(empty), labels)
            panels = [p for p in panels if p not in empty]
        return panels

    def _extract_table_cells(self, target) -> int:
        """【T1】PDF 文本层表格还原：行 = 词 y 中心聚类；列 = 词中心 x 聚类
        （tol 15pt）；单元格 = 同 (row,col) 词按 x 序拼接。返回单元格数。"""
        doc = getattr(self.document, "_doc", None)
        if doc is None:
            return 0
        try:
            words = doc[target.page_no - 1].get_text("words")
        except Exception:
            return 0
        bx1, by1, bx2, by2 = target.bbox_pt
        inside = [w for w in words
                  if bx1 - 2 <= (w[0] + w[2]) / 2 <= bx2 + 2
                  and by1 - 2 <= (w[1] + w[3]) / 2 <= by2 + 2]
        if len(inside) < 4:
            # 【M7 #5】扫描件路径：无文本层 → 渲染图+OCR 词+线框网格还原
            return self._extract_table_cells_scanned(target)
        # 行聚类（y 中心 tol 3.5pt）
        rows: list[list] = []
        for w in sorted(inside, key=lambda w: (w[1] + w[3]) / 2):
            cy = (w[1] + w[3]) / 2
            if rows and abs(cy - (rows[-1][-1][1] + rows[-1][-1][3]) / 2) <= 3.5:
                rows[-1].append(w)
            else:
                rows.append([w])
        # 列簇（词中心 x 聚类 tol 10pt——出版表数据列间 10-20pt，
        # 15pt 会并列、6pt 会把右对齐数字错位各成一列）
        col_centers: list[float] = []
        for w in sorted(inside, key=lambda w: (w[0] + w[2]) / 2):
            cx = (w[0] + w[2]) / 2
            if col_centers and cx - col_centers[-1] <= 10.0:
                col_centers[-1] = (col_centers[-1] + cx) / 2
            else:
                col_centers.append(cx)
        cells: dict[tuple[int, int], list] = {}
        for row_index, row in enumerate(rows):
            for w in row:
                cx = (w[0] + w[2]) / 2
                col_index = min(range(len(col_centers)),
                                key=lambda i: abs(col_centers[i] - cx))
                cells.setdefault((row_index, col_index), []).append(w)
        target.table_cells = [
            {"row": r, "col": c,
             "text": " ".join(w[4] for w in sorted(ws, key=lambda w: w[0])).strip(),
             "x": float(col_centers[c]), "y": float((ws[0][1] + ws[0][3]) / 2)}
            for (r, c), ws in sorted(cells.items())
        ]
        # 【T2】表头行：连续非数值行（复用 cell_detector 判别语义）
        from ..tables.cell_detector import _is_numeric

        header_rows = 1
        max_row = max(cell["row"] for cell in target.table_cells)
        for r in range(1, min(max_row, 4) + 1):
            row_texts = [c["text"] for c in target.table_cells if c["row"] == r and c["text"]]
            if row_texts and sum(1 for t in row_texts if _is_numeric(t)) / len(row_texts) <= 0.5:
                header_rows = r + 1
            else:
                break
        target.table_header_rows = header_rows
        return len(target.table_cells)

    def _extract_table_cells_scanned(self, target) -> int:
        """【M7 #5】扫描表格：渲染 300dpi → OCR 词 + 线框网格（Hough）落格。"""
        try:
            from ..tables.scanned_table import restore_scanned_table
            image = self.get_analysis_image(target)
            if image is None:
                return 0
            ocr_result = self._ocr_page(image, target.page_no)
            items = _items_to_text(ocr_result)
            if not items:
                return 0
            words = [(i.text or "",
                      (i.bbox.x1 + i.bbox.x2) / 2,
                      (i.bbox.y1 + i.bbox.y2) / 2) for i in items]
            cells = restore_scanned_table(image, words)
            if len(cells) < 4:
                return 0
            target.table_cells = cells
            from ..tables.cell_detector import _is_numeric
            header_rows = 1
            max_row = max(c["row"] for c in cells)
            for r in range(1, min(max_row, 4) + 1):
                row_texts = [c["text"] for c in cells if c["row"] == r and c["text"]]
                if row_texts and sum(1 for t in row_texts if _is_numeric(t)) / len(row_texts) <= 0.5:
                    header_rows = r + 1
                else:
                    break
            target.table_header_rows = header_rows
            target.chart_type = "table"
            return len(cells)
        except Exception:
            return 0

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
        return out

    def _try_vector_markers(self, target, panel, legend_styles=None,
                            legend_words=None) -> bool:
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

        try:
            markers = extract_pdf_markers(page, target.transform, panel.bbox_analysis)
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
        if len(markers) < 2:
            return False
  # 【E1】矢量误差棒（断线横杠式在矢量层无断线）：茎签名提取 + 按 x
        # 配对 → error_pixel_upper/lower → recalc 自动换算 ±sd（-sd 列数据）
        from ..markers.vector_errorbars import (attach_errorbars,
                                                 errorbar_pixel_fields,
                                                 extract_pdf_errorbars)
        try:
            errorbars = extract_pdf_errorbars(page, target.transform, panel.bbox_analysis)
        except Exception:
            errorbars = []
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
                extra={"marker_shape": marker.shape,
                       "marker_color": list(marker.color_bgr), "vector": True},
            )
            bar = bar_map.get(index)
            if bar is not None:
                data_point.error_pixel_upper, data_point.error_pixel_lower = \
                    errorbar_pixel_fields(bar)
                data_point.extra["errorbar_source"] = "vector"
            elif bands:
                band_hit = _band_error_at(bands, marker.center.x, marker.color_bgr)
                if band_hit is not None:
                    data_point.error_pixel_upper, data_point.error_pixel_lower = band_hit
                    data_point.extra["errorbar_source"] = "band"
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
                                    roles=("x", "y")) -> bool:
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
                ticks = ocr_axis_labels(panel_items, role)
                if not ticks or len(ticks) < 2:
                    continue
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

    def _analyze_regions(self, image, items, sub_regions, axis_detection, labels, target):
        panels = []
        for index, sub in enumerate(sub_regions):
            label = labels[index].panel_id if index < len(labels) else ("main" if len(sub_regions) == 1 else chr(ord("a") + index))
            panel = Panel(label=label, bbox_analysis=(sub.x1, sub.y1, sub.x2, sub.y2))
            panel.title = _panel_title(items, sub)   # 【E3↑】子图标题（顶部文本行）
            try:
                self._analyze_panel(image, items, sub, panel, axis_detection, target=target)
            except Exception as exc:
                logger.exception("Panel %s 分析失败", label)
                panel.warnings.append({"code": "PANEL_ANALYSIS_FAILED", "level": "ERROR", "message": str(exc)})
            panels.append(panel)
        return panels

    def _analyze_panel(self, image, items, sub: BBox, panel: Panel, page_axis_detection,
                       target=None) -> None:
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
                rescue_items = self._pdf_text_items(
                    target, 0, int(sub.y1), int(sub.x2), int(sub.y2)) or panel_items
                if len(rescue_items) < 8:
                    rescue_items = self._pdf_text_items(
                        target, 0, 0, int(sub.x2), int(sub.y2) + ext_) or rescue_items
                if self._v3_rescue_axis_from_labels(panel, rescue_items, sub):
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
            # 【V3-M3】X 缺失救援：数值标签行 → 控制点 → 轴组（date/数值标签
            # 在 panel 下方带内的图——底部词被窗口裁掉时主路径无 X 可采）
            sc_ = target.transform.scale if target else 4.0
            ext_ = int(20 * sc_)
            rescue_items = self._pdf_text_items(
                target, 0, int(sub.y2) - int(2.0 * sub.height * 0.12), int(sub.x2),
                int(sub.y2) + ext_) or []
            if len(rescue_items) < 3:
                rescue_items = self._pdf_text_items(
                    target, 0, 0, int(sub.x2), int(sub.y2) + ext_) or []
            if self._v3_rescue_axis_from_labels(panel, rescue_items, sub, roles=("x",)):
                return

        # X 刻度行聚类：刻度应位于"紧邻轴线的同一行"（y1 高度一致）；
        # 图例/显著性字母虽落在 band 内但在另一行——按最近轴线的一行取（通用规则）
        # 【Bhatia 修复回滚记录 2】纯年份 X 行抢占（_year_tick_row）曾接线：
        # Alonso 图内注记年份词（1999/2000）抢占月字母 X 轴致探针 FAIL，
        # 一并回滚。位图 X 行选择归"位图轴位检测专项"。
        x_row_items = _nearest_tick_row(detection.x_tick_items, detection.x_axis_y)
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
                x_row_items = [TextItem(
                    text=i.text,
                    bbox=_BBox(i.bbox.x1 - sx1, 0, i.bbox.x2 - sx1, 20),
                    confidence=i.confidence, source=i.source) for i in label_row]
        # 【P1-7 收尾】右轴数字词剔除：右轴刻度词（'100','150'）落在 X 刻度
        # 带内且贴 plot 右侧（右缘带 = max(15px, 8% plot 宽)；此前 15px 定值
        # 对位图/大图除不净）。补充判据：词的数值与任一 Y 组刻度值相同 = 右
        # 轴词实锤（X 刻度值不会与 Y 刻度值全集撞车）
        if detection.plot_bbox is not None and x_row_items:
            _right = detection.plot_bbox.x2
            _band = max(15.0, 0.08 * detection.plot_bbox.width)
            y_vals = {round(t.value, 2) for g in panel.axis_groups
                      if g.role == "y" for t in g.ticks} if panel.axis_groups else set()
            def _right_axis_word(i):
                if not _is_numeric(i.text):
                    return False
                if i.bbox.x1 <= _right - _band:
                    return False
                try:
                    v = round(float(i.text.replace("−", "-")), 2)
                except Exception:
                    return False
                return True          # 贴右缘的纯数字（Y 值撞车判据需 Y 组已建——
                                      # 此处 Y 组后建，退化为位置判据）
            x_row_items = [i for i in x_row_items if not _right_axis_word(i)]
        x_group = self._build_axis_group("x", "bottom", x_row_items, panel)
        # 注意：ticks 局部→全局的偏移统一由下方 _shift_axis_groups_to_global
        # 处理（P1 重构后）——此处不得再单独 +sx1（曾因残留导致双重偏移：
        # 右列/下排 panel 的 X 值整体外推错，且自洽检验全部同向掩盖）
        if x_group is None:
            # 【V3-M3】X 救援（正确挂点=主路径采不到刻度行时，轴位有无均可）：
            # 数值/日期标签行 → 控制点 → 六模型竞争 → X 组（FORCED_REVIEW）
            sc_ = target.transform.scale if target else 4.0
            ext_ = int(20 * sc_)
            rescue_items = self._pdf_text_items(
                target, 0, int(sub.y1), int(sub.x2), int(sub.y2) + ext_) or panel_items
            if self._v3_rescue_axis_from_labels(panel, rescue_items, sub, roles=("x",)):
                x_group = panel.group("x")
        if x_group is None:
            # 占位 X 轴组（问题2）：X 必须始终可定标——用户可在定标页
            # 「图上添加刻度」补 ≥2 个刻度后自动形成模型
            from .models import ReviewState as _RS
            x_group = AxisGroup(role="x", side="bottom", model_type="unknown",
                                confidence=0.0, review_state=_RS.FORCED_REVIEW)
            # 类别兜底（第二十六节精神）：语义定标失败时降级为类别索引定标，
            # 保证可取点；提示用户可人工加刻度升级为数值定标
            x_group = _category_fallback_x(detection, x_row_items, panel)
            if x_group is not None:
                panel.warnings.append({
                    "code": "X_CATEGORY_FALLBACK", "level": "WARNING",
                    "message": "X 轴按类别（索引）定标——如需数值定标，请在定标页点「图上添加刻度」"})
        y_left = self._build_axis_group("y", "left", detection.y_tick_items, panel)
        if y_left is None:
            # 【V3-M3】Y 救援：左带数值标签列 → 控制点 → 轴组（挂点同 X）
            if self._v3_rescue_axis_from_labels(panel, panel_items, sub, roles=("y",)):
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
            y_right = self._build_axis_group("y", "right", right_numeric, panel)
            if y_right:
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
        # 【修复】轴标题自动读取（X 列头/导出表头的真实来源）：读图上实际
        # 写的轴名（"Month"/"周"/"O3 concentration"），读不到留空——绝不按
        # 刻度类型硬编码（用户定稿：换一篇文献是"周"，类型枚举必然错）
        for group, tick_items in ((panel.group("x"), x_row_items),
                                  (panel.group("y"), detection.y_tick_items)):
            if group is not None and not group.label:
                group.label = _axis_title_text(panel_items, detection, group.role, tick_items)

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
                self.recalc.refit_axis_group(group)

    def _local_clone_group(self, group: Optional[AxisGroup], sx1: int, sy1: int) -> Optional[AxisGroup]:
        """全局轴组 → panel 局部克隆（P1）：刻度像素平移回局部并重拟合，
        供 CV 解析器在 crop 坐标系里锚定理论 X（bar 路径还用其 a/b 换算柱值）。"""
        if group is None or len(group.ticks) < 2:
            return None
        off = sx1 if group.role == "x" else sy1
        clone = AxisGroup(role=group.role, side=group.side, model_type=group.model_type)
        clone.ticks = [AxisTick(pixel=t.pixel - off, value=t.value, text=t.text,
                                kind=t.kind, source=t.source, confidence=t.confidence)
                       for t in group.ticks]
        self.recalc.refit_axis_group(clone, force_type=group.model_type)
        if len([t for t in clone.ticks if not np.isnan(t.value)]) < 2:
            return None
        return clone

    def _parse_panel_points(self, crop, panel: Panel, target, panel_items, detection) -> bool:
        """统一取点管线（P1）：_analyze_panel（首取）与 re_extract（重取）共用。

        坐标约定：crop/panel_items/detection 为 panel 局部坐标，panel.axis_groups
        为全局坐标。矢量路径 marker 天然全局直接入表；CV 路径用局部克隆刻度
        建模在 crop 上解析，点像素统一偏移回全局，数值由全局轴组重算——
        首取与重取同一条链路，数值必然一致。
        返回是否取到数据点（False 时调用方负责提示/保留旧数据）。
        """
        sx1, sy1 = int(panel.bbox_analysis[0]), int(panel.bbox_analysis[1])
        self._panel_offset = (sx1, sy1)
        from ..models.schemas import BBox as _BBox
        from ..charts.base_parser import ParseContext
        from ..reconstruction.coordinate_mapper import CoordinateMapper

        # 无轴线时以 plot 中心构造伪轴（图例检测/解析器需要 plot_bbox）
        if detection.x_axis_y is None or detection.plot_bbox is None:
            detection.plot_bbox = _BBox(0.05 * crop.shape[1], 0.05 * crop.shape[0],
                                        0.95 * crop.shape[1], 0.95 * crop.shape[0])
            detection.x_axis_y = detection.plot_bbox.y2
            detection.y_axis_x = detection.plot_bbox.x1

        # 【E3a】框内图例样式（纯规则：LegendDetector+LegendParser 提取系列
        # 名+颜色，无 LLM 也工作）——矢量/CV 路径共用，系列按图例命名；
        # 图例不在 panel 内时（Alonso 图例带在图区上方）用全框词序命名
        legend_styles = self._panel_legend_styles(
            crop, panel_items, detection,
            _BBox(0, 0, crop.shape[1], crop.shape[0]))

        # 1) 矢量优先：出版 PDF 的 marker 是矢量小形状（填充+描边），误差棒帽
        # 是纯填充——drawing 层面天然可分，精确且确定；<2 个回退 CV 路径
        # 【P1-5】frame 级词序命名禁用：全框重复词对"同排子图标题"型布局
        # 无可靠判据（'ilex'/'ballota' 反复污染系列名）；系列语义命名交给
        # LLM（caption "圆点为 CFA" 映射）与 panel 内真图例区样式两条路径
        if self._try_vector_markers(target, panel, legend_styles, legend_words=None):
            self._mark_significance(panel, target, panel_items)
            self._postprocess_points(panel)
            panel.warnings.append({"code": "VECTOR_SOURCE", "level": "INFO",
                                   "message": "数据点来自 PDF 矢量图元（精确提取）"})
            return True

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
        )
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
            self._points_from_line(raw, panel, ctx, sx1, sy1)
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
                    cleared = 0
                    for s_ in panel.series:
                        for p_ in s_.points:
                            if p_.error is not None or p_.error_upper is not None                                     or p_.error_lower is not None:
                                p_.error = p_.error_upper = p_.error_lower = None
                                p_.extra.pop("errorbar_source", None)
                                cleared += 1
                    if cleared:
                        panel.warnings.append({
                            "code": "ERROR_FORM_UNSUPPORTED", "level": "WARNING",
                            "message": f"本图误差画法非常规（{_res.data['note']}）——"
                                       f"{cleared} 点误差已清空，请人工核对"})
        except Exception:
            return

    def _metric_domain_filter(self, panel, target) -> None:
        """【批2·项4】参数域过滤：LLM 判定系列是否为目标科研参数（对照
        78 xlsx 指标词表）——非参数系列记入 target.non_metric_series，
        导出长表跳过+问题中心提示。LLM off/失败 → 不过滤（现状）。"""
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
                                   f"（{res.data['reason']}）——已标注，导出长表将跳过"})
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

    def _count_vector_bars(self, target) -> int:
        """【P4】框内矢量柱计数（填充矩形签名，与 _try_vector_bars 同判据）
        ——≥8 根判定为柱状图布局。异常/非 PDF 返回 0。"""
        if target is None or getattr(target, "transform", None) is None:
            return 0
        doc = getattr(self.document, "_doc", None)
        if doc is None:
            return 0
        try:
            page = doc[target.page_no - 1]
            clip = target.transform.clip_pt or target.transform.bbox_pt
            scale = target.transform.scale
            count = 0
            for d in page.get_drawings():
                if "f" not in d.get("type", ""):
                    continue
                items = d.get("items") or []
                if not any(i[0] in ("re", "qu") for i in items):
                    continue
                rect = d.get("rect")
                if rect is None or rect.width <= 0 or rect.height <= 0:
                    continue
                if not (3.0 <= rect.width <= 15.0 and rect.height >= 5.0
                        and rect.width / max(rect.height, 1e-6) < 0.5):
                    continue
                cx_pt = (rect.x0 + rect.x1) / 2
                cx = (cx_pt - clip[0]) * scale
                if -4 <= cx <= (target.transform.bbox_pt[2] - target.transform.bbox_pt[0]) * scale + 4:
                    count += 1
            return count
        except Exception:
            return 0

    def _try_vector_bars(self, target, panel) -> bool:
        """【P4】矢量柱提取：填充矩形签名（type 'f'、w 3-15pt、h ≥5pt、
        高瘦 w/h<0.5）→ 每柱一点（x=柱中心、y=柱顶），按填充色归系列。
        误差帽（h≤1.5pt）与 marker（≤8pt 见方）天然排除。"""
        if target is None or getattr(target, "transform", None) is None:
            return False
        if self.document is None or getattr(self.document, "_doc", None) is None:
            return False
        try:
            page = self.document._doc[target.page_no - 1]
        except Exception:
            return False
        from ..markers.vector_markers import _to_bgr

        try:
            drawings = page.get_drawings()
        except Exception:
            return False
        clip = target.transform.clip_pt or target.transform.bbox_pt
        scale = target.transform.scale
        candidates = []
        for d in drawings:
            if "f" not in d.get("type", ""):
                continue
            items = d.get("items") or []
            if not any(i[0] in ("re", "qu") for i in items):
                continue    # 只要矩形填充（排除曲线填充形状）
            rect = d.get("rect")
            if rect is None or rect.width <= 0 or rect.height <= 0:
                continue
            w_pt, h_pt = rect.width, rect.height
            if not (3.0 <= w_pt <= 15.0 and h_pt >= 5.0 and w_pt / h_pt < 0.5):
                continue
            cx_pt = (rect.x0 + rect.x1) / 2
            px = (cx_pt - clip[0]) * scale
            top_py = (rect.y0 - clip[1]) * scale
            bottom_py = (rect.y1 - clip[1]) * scale
            if not (panel.bbox_analysis[0] - 4 <= px <= panel.bbox_analysis[2] + 4
                    and panel.bbox_analysis[1] - 4 <= top_py <= panel.bbox_analysis[3] + 4):
                continue
            candidates.append({
                "x": px, "top": top_py, "bottom": bottom_py,
                "color_bgr": _to_bgr(d.get("fill") or d.get("color")),
                "w_pt": w_pt, "h_pt": h_pt,
            })
        if len(candidates) < 2:
            return False
        # 系列归属：颜色+宽度聚类（同组三柱 CFA/NFA/NFA+40 颜色不同）
        by_key: dict[tuple, list] = {}
        for bar in candidates:
            color = bar["color_bgr"]
            key = None
            for (k_color, k_w), bars in by_key.items():
                if (abs(k_w - bar["w_pt"]) <= 1.5
                        and float(np.linalg.norm(np.array(k_color) - np.array(color))) <= 60):
                    key = (k_color, k_w)
                    break
            if key is None:
                key = (color, bar["w_pt"])
                by_key.setdefault(key, [])
            by_key[key].append(bar)
        y_left = panel.group("y", "left") or panel.group("y")
        y_left_id = y_left.group_id if y_left else ""
        series_list: list[Series] = []
        for index, ((color, _w), bars) in enumerate(
                sorted(by_key.items(), key=lambda kv: -len(kv[1]))):
            bars.sort(key=lambda b: b["x"])
            series = Series(name=f"Bar {index + 1}", axis_group_id=y_left_id)
            for bar in bars:
                series.points.append(DataPoint(
                    pixel_x=bar["x"], pixel_y=bar["top"],
                    confidence=0.9, source="auto",
                    extra={"layer": "bar", "vector": True,
                           "marker_color": list(color), "bar_height_pt": bar["h_pt"]}))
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

    def apply_legend_selection(self, target, page_no: int, bbox_pt) -> str:
        """【E3b】补充图例框选：图例不在图内 → 用户第二次框选图例区 →
        LegendParser 提取系列名+颜色 → 全 panel 系列重命名 + 点按颜色重归属
        （纯规则，无 LLM 也工作）。"""
        if self.document is None:
            return "未打开文档"
        # 按框选区域高分辨率渲染 + PDF 文本层词（与目标分析同链路）
        dummy = ExtractionTarget(
            page_no=page_no, bbox_pt=tuple(float(v) for v in bbox_pt),
            kind="chart", selection_method=SelectionMethod.MANUAL)
        image = self._build_analysis_image(dummy)
        items = self._pdf_text_items(dummy, 0, 0, image.shape[1], image.shape[0])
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
                res = run_semantic_task("legend_semantics", {"entries": entries}, llm_cfg)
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
            return self._rename_by_legend_words(target, styles)
        for panel in target.panels:
            # 点按颜色重归属（彩色图例）：按**原系列**整体映射（系列主色 →
            # 最近图例样式，色距 ≤60 生效；>60 保留原名——单点不做归属，
            # 防顺序混乱/单点误归属——用户实测"取点全是混乱"的来源）
            order: list[str] = []
            new_series: dict[str, Series] = {}
            for series in panel.series:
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
                panel.series = [new_series[n] for n in order]
                renamed += sum(1 for s in panel.series
                               if not s.name.startswith(("Series", "Unknown", "bar", "scatter")))
                self.recalc.recompute_panel(panel)
        return (f"图例已应用：{len(styles)} 个系列名"
                f"（{', '.join(s.name for s in styles[:6])}），重命名后 {renamed} 个系列")

    def _rename_by_legend_words(self, target, styles) -> str:
        """黑白图例（样式近同色）：颜色重归属无意义——按样式词序给未命名
        系列（Series/Unknown 前缀）重命名，不重归属点。"""
        renamed = 0
        unnamed = [s for p in target.panels for s in p.series
                   if s.name.startswith(("Series", "Unknown"))]
        for series, style in zip(unnamed, styles * max(1, len(unnamed))):
            series.name = style.name
            renamed += 1
        if renamed:
            return (f"图例已应用（黑白按词序）：{renamed} 个系列重命名为 "
                    f"{', '.join(s.name for s in styles[:6])}——如与实际不符可手动改")
        return "图例样式与系列对不上（黑白图例按词序命名仅对未命名系列生效）"

    def _points_from_line(self, raw, panel: Panel, ctx, sx1: int, sy1: int) -> None:
        """line 解析点 → 系列归属 + 全局像素存储（误差棒端一并偏移）。"""
        markers = [p.marker for p in raw.points]
        assignment = self._tracker.assign_series(markers, ctx.legend_styles or raw.series_styles)

        y_left = panel.group("y", "left") or panel.group("y")
        y_left_id = y_left.group_id if y_left else ""
        by_name: dict[str, Series] = {}
        for index, point_detection in enumerate(raw.points):
            name = assignment.get(index, "Unknown Series")
            series = by_name.get(name)
            if series is None:
                # 系列→Y 轴归属由 _postprocess_points 按数据越界比例统一判定
                # （P6：替代"第 2+ 系列挂 Y2"的顺序启发式）
                series = Series(name=name, axis_group_id=y_left_id)
                by_name[name] = series
            marker = point_detection.marker
            data_point = DataPoint(
                pixel_x=marker.center.x + sx1, pixel_y=marker.center.y + sy1,
                confidence=marker.score, source="auto",
                extra={"marker_shape": marker.shape, "marker_color": list(marker.color_bgr)},
            )
            if point_detection.errorbar is not None:
                data_point.error_pixel_upper = point_detection.errorbar.upper_y + sy1
                data_point.error_pixel_lower = point_detection.errorbar.lower_y + sy1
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
                point.review_state = (
                    ReviewState.AUTO_PASSED if point.confidence >= 0.85
                    else ReviewState.FORCED_REVIEW if point.confidence < 0.6
                    else ReviewState.PENDING
                )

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
        """【P0-2】panel 自身轴变量词：Y=左/右外侧紧邻带（±90px）内 1-4 字母
        纯字母词（轴标题变量名，如 'A'/'gs'——数字刻度词与含符号单位词不算）；
        X=底/顶带。取词频最高者（外扩采集带里的轴标题词在带内竖排/横排出现）。
        空返回=本 panel 无轴变量词可校验。"""
        try:
            px1, py1, px2, py2 = panel.bbox_analysis
            if role == "y":
                sx1, sy1, sx2, sy2 = int(px1) - 90, int(py1), int(px1) + 90, int(py2)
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
        成功兄弟的轴组（共享轴 → 刻度像素在全局坐标系直接通用）。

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
            clone.ticks = [
                AxisTick(pixel=t.pixel, value=t.value, text=t.text, kind=t.kind,
                         source=f"inherited:{donor.label}", confidence=t.confidence)
                for t in src.ticks
            ]
            self.recalc.refit_axis_group(clone, force_type=src.model_type)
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

    def _bar_to_series(self, ctx, panel: Panel):
        """柱状图：每根柱 → 一点（x=组中心像素, y=柱顶像素经 Y 轴换算）。"""
        from ..charts.bar_chart_parser import BarChartParser, bar_values

        result = BarChartParser().parse(ctx)
        values = bar_values(ctx, result.bars)
        if not values:
            panel.warnings.append({"code": "NO_BARS", "level": "WARNING", "message": "未检出柱体"})
            return result
        series = Series(name="bar", axis_group_id=panel.group("y").group_id if panel.group("y") else "")
        y_left = panel.group("y")
        from ..workbench.recalc import axis_model_of

        y_model = axis_model_of(y_left) if y_left else None
        for value in values:
            point = DataPoint(pixel_x=value["group_x_pixel"] + getattr(self, "_panel_offset", (0, 0))[0],
                              pixel_y=value["bbox"][1] + getattr(self, "_panel_offset", (0, 0))[1],
                              confidence=min(0.9, value.get("score", 0.7)), source="auto",
                              extra={"layer": "bar", "height_value": value["height_value"]})
            if y_model is not None:
                point.y_value = float(y_model.pixel_to_value(point.pixel_y))
            series.points.append(point)
        x_group = panel.group("x")
        if x_group is not None:
            from ..workbench.recalc import axis_model_of as _am

            x_model = _am(x_group)
            for point in series.points:
                point.x_value = float(x_model.pixel_to_value(point.pixel_x))
        panel.series = [series]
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

    def _build_axis_group(self, role: str, side: str, tick_items, panel) -> Optional[AxisGroup]:
        if len(tick_items) < 2:
            return None
        ticks = items_to_ticks(tick_items, axis=role)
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
        if len(group.ticks) < 2:
            return None
        # 【log 轴】10^n 连读归一序列（kind=pow10）→ 强制 log10 拟合：
        # 两控制点下 log 与 linear 数学打平，linear 误判会让对数轴上的
        # GT 数据换算全错（refit 的 force_type 机制现成）
        has_pow10 = sum(1 for t in group.ticks if t.kind == "pow10") >= 2
        self.recalc.refit_axis_group(group, force_type="log10" if has_pow10 else None)
        return group

    def re_extract(self, target) -> str:
        """重新取点（问题5 重取=更新）：按当前轴组重跑与首取相同的解析管线。

        适用：用户补/改了 X 刻度（占位组生效）或想重新自动取点。
        【P1】与首取共用 _parse_panel_points（矢量优先 / CV 局部克隆刻度），
        点像素全局存储、数值由全局轴组重算——首取/重取数值必然一致；
        未取到点的 panel 明确提示并保留原有数据（不再静默覆盖失败）。
        """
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

    def _reextract_panel(self, target, panel: Panel, image) -> Optional[bool]:
        """单 panel 重取（re_extract 与同列 X 继承共用）。

        坐标契约与首取一致（_parse_panel_points）：解析在 panel 局部 crop、
        数值由全局轴组重算。返回 None=刻度不足跳过；True=已更新；False=0 点
        （调用方负责提示/保留旧数据）。
        """
        from ..models.schemas import BBox as _BBox

        x_group = panel.group("x")
        y_group = panel.group("y")
        if x_group is None or y_group is None or len(x_group.ticks) < 2 or len(y_group.ticks) < 2:
            return None
        sx1, sy1 = int(panel.bbox_analysis[0]), int(panel.bbox_analysis[1])
        sx2, sy2 = int(panel.bbox_analysis[2]), int(panel.bbox_analysis[3])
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
            crop, panel_items, _BBox(0, 0, crop.shape[1], crop.shape[0]))
        return self._parse_panel_points(crop, panel, target, panel_items, detection)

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

    def get_analysis_image(self, target: ExtractionTarget) -> Optional[np.ndarray]:
        image = getattr(target, "_analysis_image", None)
        if image is None and target.transform is not None:
            image = self._build_analysis_image(target)
        return image

    def _ocr_page(self, image, page_no: int) -> OCRPageResult:
        if self._ocr_engine is None and self._ocr_provider is not None:
            self._ocr_engine = self._ocr_provider()
        if self._ocr_engine is None:
            return OCRPageResult(page=page_no, degraded=True, notes=["OCR 引擎未注入"])
        return self._ocr_engine.process_page(image, page_no)


# ------------------------------------------------------------------ 辅助

def _items_to_text(ocr: OCRPageResult) -> list[TextItem]:
    """OCR items → TextItem；连写月份 token（'JFMAM'）按字符拆分为多个刻度。

    紧排的月字母刻度常被 OCR 读成一个词；字符 x 位置按 bbox 等分估计
    （字符宽近似），拆开后走单字母月份序列推断。
    """
    from ..utils.dates import MONTH_LETTER_TEMPLATE

    items: list[TextItem] = []
    for i in ocr.items:
        text = i.text.strip()
        letters = set(text.upper())
        if len(text) >= 3 and letters and letters.issubset(set(MONTH_LETTER_TEMPLATE)) and text.isalpha():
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
    best = max(rows, key=lambda row: (-min(abs(i.bbox.y1 - axis_y) for i in row), len(row)))
    return best if len(best) >= 2 else tick_items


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
    """【P3】竖排（旋转 90°）X 刻度标签行：Chaudhary 型品种/类别词竖排
    窄高（h > 1.8w，宽度 <60px）、顶部 y1 对齐成行、位于轴线下方标签带内。
    通用 _is_short 的旋转分支宽度上限（0.35×limit≈26px）会误杀 ~30px 宽的
    竖排词，此处在 workbench 层补采（共享组件不动，其他链路零影响）。"""
    candidates = [
        i for i in items
        if i.bbox.height > 1.8 * i.bbox.width and i.bbox.width < 60
        and x_min - 8 <= i.bbox.center.x <= x_max + 8
        and axis_y - 10 <= i.bbox.y1 <= axis_y + 90
    ]
    if len(candidates) < 2:
        return []
    rows: list[list] = []
    for item in sorted(candidates, key=lambda i: i.bbox.y1):
        if rows and abs(item.bbox.y1 - rows[-1][0].bbox.y1) <= 20.0:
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
        cands = [i for i in items
                 if id(i) not in tick_ids
                 and axis_y + 6 < i.bbox.y1 < axis_y + 70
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
    cuts = [float(y1r)] + sorted(row_bounds) + [float(y2r)]
    bands: list[list[float]] = [[cuts[i], cuts[i + 1]] for i in range(len(cuts) - 1)]
    # 矮带并入相邻行（框边残余/装饰线假边界）；不足 2 行不是网格
    min_h = max(36.0, 0.12 * h_px)
    rows: list[list[float]] = []
    pending: Optional[list[float]] = None
    for band in bands:
        if band[1] - band[0] < min_h:
            if rows:
                rows[-1][1] = band[1]      # 中部矮带并入上一行
            else:
                pending = band             # 头部残余并入下一行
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
    # 共享边界线两行共用：相邻行 band 在边界处各扩 4px——上一行才能含到
    # 自己的底轴线（轴线检测器在 X 线缺失时会丢弃已检出的 Y 线导致整panel
    # 空手）。4px 重叠的 marker 双取风险可忽略（实测边界 ±4pt 内 marker 2.5%）
    for i in range(len(rows) - 1):
        rows[i][1] += 4.0
        rows[i + 1][0] -= 4.0

    # ---- 列边界（跨行真脊）：x 聚类，簇 y 覆盖 ≥60% 框高、严格跨越某条
    # 行边界（两侧各 ≥20px 余量）、且段端点连续（最大段间隙 <60px——
    # 真脊切段后端点相接；三行对齐的柱/茎列在行边界带留空隙，柱底=轴线
    # 也无下侧余量——单图全框线+柱组合因此不会误判为网格）
    col_bounds: list[float] = []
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
                col_bounds.append(float(np.mean([s[0] for s in vcluster])))

    for seg in sorted(v_segs):
        if vcluster and seg[0] - vcluster[-1][0] <= 12.0:
            vcluster.append(seg)
        else:
            _flush_cols()
            vcluster = [seg]
    _flush_cols()
    if not col_bounds:
        return None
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
    for (a, b), margin in zip(columns, columns_margin):
        out.append(BBox(region.x1 + max(0, a - margin), region.y1,
                        region.x1 + min(width, b + margin), y2_cut))
    return out
