"""校核工作台主窗口（P5 组装，第四十一节）。

顶部：10 步流程条 + 模式状态（纯算法 / LLM 增强）
左侧：目标列表（MANUAL/AUTO 区分）+「查看原文」
中央：阶段堆叠页（原文/目标确认/XY定标/取点核验/确认导出）
底部：Problem Center
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMainWindow, QMessageBox, QPushButton, QSplitter, QStackedWidget, QStatusBar,
    QVBoxLayout, QWidget,
)

from app.core.context import AppContext
from app.core.logger import get_logger
from app.gui.pages.axis_page import AxisPage
from app.gui.pages.document_page import DocumentPage
from app.gui.pages.points_page import PointsPage
from app.gui.widgets.flow_guide import FlowGuideBar
from app.gui.widgets.problem_center import ProblemCenter, collect_problems
from app.io.document import Document
from app.workbench.engine import WorkbenchEngine
from app.workbench.llm_audit import LLMAudit
from app.workbench.models import (ExtractionTarget, SelectionMethod,
                                  WorkbenchProject)
from app.workbench.project_store import (default_project_path, load_project,
                                         save_project, verify_document)

logger = get_logger("gui.workbench")

WORKBENCH_STEPS = [
    "① 原文", "② 选择目标", "③ 图表结构", "④ XY 定标",
    "⑤ Series", "⑥ 自动取点", "⑦ 核验", "⑧ 修正", "⑨ 确认", "⑩ 导出",
]


class WorkbenchFlowBar(FlowGuideBar):
    step_clicked = Signal(int)   # 用户点击某步 → 请求跳转到该阶段

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # FlowGuideBar 是 4 步实现；这里换成 10 步展示
        from PySide6.QtWidgets import QHBoxLayout

        layout = self.layout()
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        self._labels = []
        for index, text in enumerate(WORKBENCH_STEPS):
            label = QLabel(text)
            # 可点击跳转（问题1：选到哪个就回到对应阶段）
            label.setCursor(Qt.CursorShape.PointingHandCursor)
            label.mousePressEvent = (lambda _e, step=index + 1: self.step_clicked.emit(step))
            self._labels.append(label)
            layout.addWidget(label)
            if index < len(WORKBENCH_STEPS) - 1:
                arrow = QLabel("·")
                arrow.setStyleSheet("color: #8a8a8a;")
                layout.addWidget(arrow)
        layout.addStretch(1)
        self.mode_label = QLabel("纯算法模式")
        self.mode_label.setStyleSheet("color: #0a7d32; font-weight: bold;")
        layout.addWidget(self.mode_label)
        self.set_step(1)

    def set_step(self, step: int) -> None:
        for index, label in enumerate(self._labels):
            order = index + 1
            if order < step:
                label.setText(f"✓{WORKBENCH_STEPS[index][1:]}")
                label.setStyleSheet("color: #0a7d32; font-weight: bold;")
            elif order == step:
                label.setText(WORKBENCH_STEPS[index])
                label.setStyleSheet(
                    f"color: #0a5fb8; font-weight: bold; background: #dcebfb;"
                    "border-radius: 4px; padding: 2px 6px;")
            else:
                label.setText(WORKBENCH_STEPS[index])
                label.setStyleSheet("color: #8a8a8a;")

    def set_mode(self, llm_enabled: bool, audit: LLMAudit) -> None:
        self.mode_label.setText(audit.status_text(llm_enabled))
        self.mode_label.setStyleSheet(
            "color: #0a5fb8; font-weight: bold;" if llm_enabled
            else "color: #0a7d32; font-weight: bold;")


class WorkbenchWindow(QMainWindow):
    _llm_semantics_ready = Signal(object, dict)   # 后台 LLM 完成 → GUI 线程应用
    _bg_semantics_ready = Signal(object)          # 【事故修复】后台语义升级完成 → 刷新当前页

    def __init__(self, context: AppContext, document_path: str = "") -> None:
        super().__init__()
        self._ctx = context
        self._llm_semantics_ready.connect(self._on_llm_semantics_ready)
        self._bg_semantics_ready.connect(self._on_bg_semantics_ready)
        self._document: Optional[Document] = None
        self._engine = WorkbenchEngine(
            ocr_provider=_ocr_provider_factory(context),
        )
        # 【批2】engine 层 LLM 配置入口（图例/误差判型/参数域过滤用）
        self._engine._llm_config_provider = lambda: (
            dict(self._ctx.config.get("llm") or {})
            if (self._ctx.config.get("llm.enabled", False)) else None)
        self.project = WorkbenchProject(mode="SEMI_AUTO")
        self._audit = LLMAudit()
        self._active_target: Optional[ExtractionTarget] = None
        self._active_panel_index = 0
        from app import APP_BUILD_DATE, APP_VERSION

        self.setWindowTitle(
            f"科研论文图表数据提取与人工校核工作台（{APP_VERSION} · {APP_BUILD_DATE}）")
        self.resize(1500, 950)
        self._build_ui()
        if document_path:
            self.open_document(Path(document_path))

    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)

        top = QHBoxLayout()
        self.btn_open = QPushButton("打开 PDF / Word…")
        self.btn_save = QPushButton("保存工程")
        self.btn_resume = QPushButton("恢复工程…")
        self.btn_llm = QPushButton("LLM 设置…")
        top.addWidget(self.btn_open)
        top.addWidget(self.btn_save)
        top.addWidget(self.btn_resume)
        top.addWidget(self.btn_llm)
        top.addStretch(1)
        root.addLayout(top)

        self.flow = WorkbenchFlowBar()
        root.addWidget(self.flow)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # 左：目标列表
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.addWidget(QLabel("提取目标"))
        self.target_list = QListWidget()
        self.target_list.setMaximumWidth(260)
        left_layout.addWidget(self.target_list)
        self.btn_back_doc = QPushButton("← 查看原文（回到第①②步）")
        left_layout.addWidget(self.btn_back_doc)
        self.btn_del_target = QPushButton("删除所选目标")
        left_layout.addWidget(self.btn_del_target)
        self.btn_legend = QPushButton("补充图例框选（重命名系列）")
        self.btn_legend.setToolTip(
            "图例不在图内时：点此回到原文，框选图例区域——系列将按图例文字+颜色重命名")
        left_layout.addWidget(self.btn_legend)
        splitter.addWidget(left)

        # 中：阶段堆叠
        self.stack = QStackedWidget()
        self.doc_page = DocumentPage(self._engine)
        self.axis_page = AxisPage(self._engine)
        self.points_page = PointsPage(self._engine)
        self.stack.addWidget(self.doc_page)
        self.stack.addWidget(self.axis_page)
        self.stack.addWidget(self.points_page)
        splitter.addWidget(self.stack)
        splitter.setSizes([260, 1200])
        root.addWidget(splitter, stretch=1)

        # 底：问题中心
        self.problem_center = ProblemCenter()
        root.addWidget(self.problem_center)

        self.setCentralWidget(central)
        self.setStatusBar(QStatusBar())
        self.statusBar().showMessage("第①步：打开文档（PDF / Word），在原文中框选或自动发现图表")

        # 事件
        self.btn_open.clicked.connect(self._open_document_dialog)
        self.btn_save.clicked.connect(self._save_project)
        self.btn_resume.clicked.connect(self._resume_project)
        self.btn_llm.clicked.connect(self._llm_settings)
        self.btn_back_doc.clicked.connect(self._back_to_document)
        self.btn_del_target.clicked.connect(self._delete_target)
        self.btn_legend.clicked.connect(self._start_legend_selection)
        self.doc_page.target_created.connect(self._on_manual_target)
        self.doc_page.auto_discover_requested.connect(self._on_auto_discover)
        self.doc_page.legend_selected.connect(self._on_legend_box)
        self.target_list.currentRowChanged.connect(lambda row: self._open_target(row))
        self.axis_page.confirmed.connect(self._axis_confirmed)
        self.points_page.confirmed.connect(self._points_confirmed)
        self.axis_page.recalculated.connect(self._refresh_problems)
        self.points_page.data_changed.connect(self._points_changed)
        self.axis_page.panel_switch_requested.connect(self._on_axis_panel_switch)
        self.points_page.panel_switch_requested.connect(self._on_points_panel_switch)
        self.problem_center.locate_requested.connect(self._locate_problem)
        self.flow.step_clicked.connect(self._goto_step)

    def _goto_step(self, step: int) -> None:
        """流程条点击跳转（带前置条件校验）。"""
        if step <= 2:
            if self._document is None:
                self.statusBar().showMessage("请先「打开 PDF / Word…」加载文档", 4000)
                return
            self._switch_stage("document")
            self.flow.set_step(1 if step == 1 else 2)
            self.statusBar().showMessage("已回到原文——可重新框选或切换目标")
            return
        if not self.project.targets:
            self.statusBar().showMessage("还没有提取目标——请先在原文中框选（第②步）", 5000)
            return
        if step in (3, 4, 5):
            self._active_panel_index = 0
            self._enter_panel_stage()
            return
        if step in (6, 7, 8):
            panel = self._current_panel()
            if panel is None:
                self.statusBar().showMessage("目标未分析出 Panel——请重新框选更精确区域", 5000)
                return
            self._switch_stage("points")
            self.flow.set_step(6)
            self.points_page.load_panel(self._active_target, panel)
            return
        if step >= 9:
            self._export_dialog()

    # ------------------------------------------------------------------ 文档

    def open_document(self, path: Path) -> None:
        try:
            self._document = self._engine.load_document(path)
        except Exception as exc:
            QMessageBox.critical(self, "文档打开失败", str(exc))
            return
        self.project.document_path = str(path)
        self.project.document_hash = self._document.file_hash
        self.project.targets = []
        self.doc_page.load_document(self._document)
        self._switch_stage("document")
        self.flow.set_step(1)
        self.statusBar().showMessage(
            f"已打开 {path.name}（{self._document.page_count} 页）——第②步：框选目标或点「自动发现本页图表」")

    def _open_document_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "打开文献", "", "PDF / Word (*.pdf *.docx)")
        if path:
            self.open_document(Path(path))

    def _back_to_document(self) -> None:
        if self._document is None:
            return
        self._switch_stage("document")
        self.flow.set_step(2)
        self.statusBar().showMessage("已返回原文——可重新框选或切换到其他目标")

    # ------------------------------------------------------------------ 目标

    def _build_semantic_injections(self):
        """【M7】按当前 LLM 配置构造语义注入（未配置返回 (None, None)）。"""
        try:
            from app.semantics.word_filter import make_word_row_filter
            from app.semantics.ocr_fix import make_ocr_fix_filter
            from app.semantics.layout_hint import make_layout_hint
            from app.semantics.llm_resolver import LLMResolver
            from app.semantics.semantic_layer import SemanticReport

            llm_cfg = None
            try:
                llm_cfg = dict(self._ctx.config.get("llm") or {})
            except Exception:
                llm_cfg = None
            if not llm_cfg:
                return None, None
            probe = LLMResolver.from_config(llm_cfg)
            if not probe.enabled:
                return None, None
            report = SemanticReport()
            sink = []

            def _combined(items):
                f_ocr = make_ocr_fix_filter(llm_cfg, report, sink)
                if f_ocr is not None:
                    items = f_ocr(items)
                f_row = make_word_row_filter(llm_cfg, report, sink)
                if f_row is not None:
                    items = f_row(items)
                return items

            self._pending_semantic_report = report
            self._pending_semantic_warnings = sink
            return _combined, make_layout_hint(llm_cfg, report, sink)
        except Exception:
            return None, None

    def _start_bg_semantics(self, target: ExtractionTarget) -> None:
        """【事故修复架构】后台 LLM 语义：词行分类（发现污染词→带过滤器
        重分析升级）+ 参数域过滤。全程后台线程绝不阻塞 UI；完成经信号回
        GUI 刷新；目标已删除/切换则丢弃。"""
        import threading

        try:
            llm_cfg = dict(self._ctx.config.get("llm") or {})
        except Exception:
            return
        from app.semantics.llm_resolver import LLMResolver
        try:
            if not llm_cfg or not LLMResolver.from_config(llm_cfg).enabled:
                return
        except Exception:
            return
        if target.kind == "table":
            return

        def _tick_signature(t):
            try:
                return [(len(p.axis_groups),
                         tuple((g.role, len(g.ticks)) for g in p.axis_groups))
                        for p in t.panels]
            except Exception:
                return None

        def _user_edited(before, t):
            return before is not None and _tick_signature(t) != before

        def _worker():
            try:
                from app.semantics.word_filter import (SemanticReport,
                                                       cluster_word_rows,
                                                       make_word_row_filter)
                from app.semantics.semantic_layer import run_semantic_task
                image = self._engine.get_analysis_image(target)
                if image is None:
                    return
                sig0 = _tick_signature(target)   # 用户编辑守卫快照
                items = self._engine._pdf_text_items(
                    target, 0, 0, image.shape[1], image.shape[0])
                rows = cluster_word_rows(items or [])
                payload_rows = [[(it.text or "").strip() for it in row]
                                for row in rows]
                rep = SemanticReport()
                res = run_semantic_task(
                    "word_row_classify", {"rows": payload_rows}, llm_cfg, rep)
                dirty = bool(res.ok and any(
                    r in ("caption", "body_text", "junk")
                    for r in res.data["rows"]))
                if not res.ok:
                    self.statusBar().showMessage(
                        f"LLM 词行分类未生效（{res.error[:60]}）——保持规则结果", 6000)
                # 【次序修复】重分析在前（会重建 panels），标注类在后防冲掉
                self._engine._llm_config_provider = lambda: llm_cfg
                if dirty and not _user_edited(sig0, target):
                    flt = make_word_row_filter(llm_cfg, rep)
                    try:
                        self._engine.analyze_target(target, semantic_filter=flt)
                        self.statusBar().showMessage(
                            "LLM 语义升级完成（图注/噪声词已从定标剔除）", 6000)
                    except Exception:
                        pass
                elif dirty and _user_edited(sig0, target):
                    self.statusBar().showMessage(
                        "检测到你已手动编辑定标——跳过 LLM 重分析，以你的修改为准", 8000)
                # 参数域标注 + 误差判型守卫（后台，只标注/清误差不改定标）
                for panel in target.panels:
                    try:
                        self._engine._metric_domain_filter(panel, target)
                    except Exception:
                        pass
                try:
                    self._engine.apply_error_form_guard(target)
                except Exception:
                    pass
                self._bg_semantics_ready.emit(target)
            except Exception:
                pass  # 后台失败=保持规则结果

        self.statusBar().showMessage("LLM 语义后台分析中（不阻塞操作）…", 4000)
        threading.Thread(target=_worker, daemon=True).start()

    def _on_bg_semantics_ready(self, target) -> None:
        """GUI 线程：后台语义完成后刷新（目标仍是当前活动目标才刷新）。"""
        try:
            if target is not getattr(self, "_active_target", None):
                return
            self._enter_panel_stage()
            self._refresh_problems()
        except Exception:
            pass

    def _merge_continued_table(self, target) -> None:
        """【批2·项5】续接表格合并：找主表格目标 → 列结构对齐 → cells
        并回主目标、续段目标标记 merged_into（不重复进导出）。"""
        try:
            from app.tables.table_merge import merge_table_targets
            main = next((t for t in self.project.targets
                         if t.target_id == target.continue_table_from
                         and t.kind == "table"), None)
            if main is None or not main.table_cells or not target.table_cells:
                self.statusBar().showMessage(
                    "续接失败：主表格不存在或两段都没提取到单元格——本段按独立表格保留", 6000)
                self.doc_page._last_table_target_id = target.target_id
                return
            merged, notes = merge_table_targets(
                main.table_cells, main.table_header_rows,
                target.table_cells, target.table_header_rows)
            main.table_cells = merged
            target.merged_into = main.target_id   # 导出跳过（数据已在主表）
            target.chart_type = "table"
            main.warnings = getattr(main, "warnings", [])
            main.panels = main.panels or []
            tip = "跨页表格已合并：" + "；".join(notes)
            self.statusBar().showMessage(tip, 10000)
            if not main.panels:
                from app.workbench.models import Panel
                main.panels = [Panel(label="table", bbox_analysis=(0, 0, 1, 1))]
            main.panels[0].warnings.append(
                {"code": "TABLE_MERGED", "level": "INFO", "message": tip})
            self.doc_page._last_table_target_id = main.target_id
        except Exception as exc:
            self.statusBar().showMessage(f"表格合并失败（{exc}）——本段按独立表格保留", 6000)

    def _on_manual_target(self, target: ExtractionTarget) -> None:
        """人工框选入口（第四节：只处理框选区域，不做整页自动发现）。"""
        self._analyze_and_register(target, manual=True)

    def _on_auto_discover(self, page_no: int) -> None:
        targets = self._engine.auto_discover(page_no)
        if not targets:
            QMessageBox.information(self, "自动发现", f"第 {page_no} 页未发现 Figure/Table，可人工框选。")
            return
        names = [f"{t.kind}｜第{t.page_no}页｜{t.auto_confidence:.0%}｜{t.caption[:30]}" for t in targets]
        from PySide6.QtWidgets import QInputDialog

        which, ok = QInputDialog.getItem(self, "选择机器发现的目标", "目标：", names, 0, False)
        if not ok:
            return
        self._analyze_and_register(targets[names.index(which)], manual=False)

    def _analyze_and_register(self, target: ExtractionTarget, *, manual: bool) -> None:
        """高 DPI 重渲染 + 分析 + 进入纯目标模式（第五节）。"""
        # 【事故修复 2026-10-13】分析主路径零 LLM：同步注入被真 Key 实测冻结
        # 主线程 206 秒（deepseek-flash 推理型，8 调用 6 超时）——用户"换文献
        # 框选卡死"根因。语义全部转后台（_start_bg_semantics）：先秒级出规则
        # 结果，后台完成后若发现图注/噪声词污染 → 带过滤器自动重分析升级
        try:
            self._engine.analyze_target(target)
        except Exception as exc:
            QMessageBox.warning(self, "目标分析失败", f"{exc}\n可尝试更精确地框选。")
            return
        self._start_bg_semantics(target)
        rep = getattr(self, "_pending_semantic_report", None)
        if rep is not None:
            try:
                target.semantic_report = rep.to_dict()
            except Exception:
                pass
            self._pending_semantic_report = None
        for warn in getattr(self, "_pending_semantic_warnings", []) or []:
            if target.panels:
                target.panels[0].warnings.append(warn)
        self._pending_semantic_warnings = []
        self._apply_llm_semantics(target)   # 可选语义增强（失败不影响结果）
        self._build_target_schema(target)   # 【E3↑】语义结构（规则即时+LLM 后台）
        # 【批2·项5】跨页表格续接：列结构对齐合并到主表格（不依赖表头重复）
        if getattr(target, "continue_table_from", ""):
            self._merge_continued_table(target)
        elif target.kind == "table" and target.table_cells:
            self.doc_page._last_table_target_id = target.target_id
        if manual and not target.figure_no:
            # 【E4】登记表没匹配上 → 下拉让用户选（绝不猜），取消也可继续
            self._ask_figure_identity(target)
        self.project.targets.append(target)
        self._refresh_target_list()
        self._active_target = target
        self._active_panel_index = 0
        self._enter_panel_stage()
        self._refresh_problems()
        # 【手动兜底弹窗】自动定标不可用时明确提示转手动（用户钦定：
        # WebPlotDigitizer 式——确认后直入定标页加刻度模式）
        self._maybe_prompt_manual_calibration(target)

    def _maybe_prompt_manual_calibration(self, target) -> None:
        """检测自动定标不可用的轴 → 弹窗提示手动（确认后直入定标页加刻度）。"""
        try:
            reasons = []
            for i, panel in enumerate(target.panels):
                for role, g in (("X", panel.group("x")), ("Y", panel.group("y"))):
                    valid = [t for t in (g.ticks if g else [])
                             if t.value is not None and t.value == t.value]
                    if g is None or len(valid) < 2:
                        label = panel.label or chr(ord('a') + i)
                        reasons.append(f"子图 {label} 的 {role} 轴"
                                       f"（{'未检出' if g is None else '刻度不足'}）")
            if not reasons:
                return
            from PySide6.QtWidgets import QMessageBox
            ret = QMessageBox.question(
                self, "需要手动定标",
                "以下轴无法自动定标：\n  " + "\n  ".join(reasons[:4]) +
                "\n\n常见原因：位图小字标签 OCR 读不到。\n"
                "手动定标只需在图上点 2 个刻度位置并输入数值即可建轴。\n\n"
                "是否现在进入手动定标？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
            if ret != QMessageBox.Yes:
                return
            self._switch_stage("axis")
            panel = target.panels[0]
            self._active_panel_index = 0
            self.axis_page.load_panel(target, panel)
            self.axis_page.btn_add_tick.setChecked(True)
            self.statusBar().showMessage(
                "手动定标模式：点击图中刻度位置 → 输入数值；两个刻度即可建轴，"
                "完成后到取点页可「图上添加点」", 10000)
        except Exception:
            pass

    def _ask_figure_identity(self, target: ExtractionTarget) -> None:
        """【E4】图号未确认 → 登记表下拉选择（同页候选 + 全文档候选）。"""
        registry = getattr(self._engine, "caption_registry", None)
        if registry is None or not registry.entries:
            self.statusBar().showMessage(
                "图号未确认（本页无 caption 匹配，文档也未扫到登记表）——可继续取数", 6000)
            return
        from PySide6.QtWidgets import QInputDialog

        entries = registry.candidates_for_page(target.page_no) or registry.entries
        labels = [f"{e.figure_no}（第{e.page_no}页）" for e in entries]
        labels.insert(0, "跳过（保持图号未确认）")
        which, ok = QInputDialog.getItem(
            self, "图号确认", "本目标未匹配到 caption——请从登记表选择图号：",
            labels, 0, False)
        if ok and which != labels[0]:
            entry = entries[labels.index(which) - 1]
            target.figure_no = entry.figure_no
            target.caption = target.caption or entry.text
            self._refresh_target_list()
            if target.figure_schema is not None:
                target.figure_schema.figure_no = entry.figure_no
            self.statusBar().showMessage(f"图号已确认为 {entry.figure_no}", 6000)

    def _build_target_schema(self, target: ExtractionTarget) -> None:
        """【E3↑】图表语义结构：规则部分即时（图号/x_var/metrics/caption 挖掘），
        LLM 语义部分后台线程（同 _llm_semantics_worker 模式，失败静默留空）。"""
        from app.workbench.figure_schema import build_rule_schema

        target.figure_schema = build_rule_schema(target)
        llm_enabled = bool(self._ctx.config.get("llm.enabled", False))
        if not llm_enabled:
            return
        from app.semantics.llm_resolver import LLMResolver

        resolver = LLMResolver.from_config({
            "enabled": True,
            "base_url": self._ctx.config.get("llm.base_url", ""),
            "api_key": self._ctx.config.get("llm.api_key", ""),
            "model": self._ctx.config.get("llm.model", ""),
            "proxy": self._ctx.config.get("llm.proxy", ""),
            "max_retries": 0,
        })
        if not resolver.enabled:
            return
        import threading

        def _worker():
            from app.workbench.figure_schema import (apply_llm_schema,
                                                      schema_prompt_inputs)
            payload = schema_prompt_inputs(
                target, getattr(self._engine, "highlight_texts", []))
            try:
                result = self._audit.audit(
                    resolver, "resolve_figure_schema", payload, used_for="schema")
            except Exception:
                result = None
            if result:
                apply_llm_schema(target.figure_schema, result)
                self._llm_semantics_ready.emit(target, {"schema": True})

            # 【E3 环节 2】LLM 系列名规范化：Series 1/2/3 / 规则层污染名
            # （'ilex'/'-----' 等）→ 图例语义名（"CFA (■)"→"CFA"；图例语义
            # 常写在 caption 里——"圆点为 CFA"，caption 全文一并喂给 LLM）。
            # 【P1-5】触发放宽：系列名非空即触发（旧条件只认 Series/Unknown
            # 前缀，规则层污染名永远进不了 LLM——用户实测"还是 series/-----"）。
            # 【E3↑ 修复】payload 带 panel 语境（每个 panel 的标题词
            # subsp.ilex/ballota + 各系列现状）——LLM 输出 "panel:系列=名"
            # 颗粒度映射，应用时**只改对应 panel 的系列**（此前全局映射把
            # ballota 子图也标成 ilex——用户实测错误）
            try:
                legend_words = self._engine.frame_semantic_words(target)
                panel_ctx = []
                for p in target.panels:
                    # panel 标题词（子图顶部文本——'subsp. ilex' 等）作语境
                    title = " ".join(sorted({
                        (t.text or "").strip()
                        for g in p.axis_groups for t in g.ticks
                        if t.text and t.kind == "category"}))[:40]
                    panel_ctx.append({
                        "panel": p.label,
                        "panel_title_hint": title,
                        "series": [s.name for s in p.series]})
                if legend_words and any(pc["series"] for pc in panel_ctx):
                    naming = self._audit.audit(
                        resolver, "resolve_series_names",
                        legend_words, panel_ctx, target.caption, used_for="series")
                    mapping = (naming or {}).get("mapping") if naming else None
                    if isinstance(mapping, dict):
                        for panel in target.panels:
                            for series in panel.series:
                                # 分 panel 键优先（"c:Series 1"），其次全局键
                                key = f"{panel.label}:{series.name}"
                                new_name = mapping.get(key, mapping.get(series.name))
                                if new_name and str(new_name).strip() \
                                        and new_name != series.name:
                                    series.name = str(new_name).strip()
                        self._llm_semantics_ready.emit(target, {"series_names": True})
            except Exception:
                pass   # 命名失败不影响数据

        threading.Thread(target=_worker, daemon=True).start()

    # ------------------------------------------------------------------ E3b 图例框选

    def _start_legend_selection(self) -> None:
        """【E3b】补充图例框选：回原文框选图例区 → 系列按图例重命名+重归属。"""
        if self._document is None:
            self.statusBar().showMessage("请先打开文档", 4000)
            return
        if self._active_target is None:
            self.statusBar().showMessage("请先框选一个图表目标，再补充图例", 4000)
            return
        self._switch_stage("document")
        self.flow.set_step(2)
        self.doc_page.enter_legend_mode()
        self.statusBar().showMessage("请在原文中框选图例区域（成排系列名文字）…", 10000)

    def _on_legend_box(self, page_no: int, bbox_pt: tuple) -> None:
        """图例框选回调（E3b）——非图例模式忽略（正常建目标流程另发信号）。"""
        target = self._active_target
        if target is None or not bbox_pt:
            return
        try:
            message = self._engine.apply_legend_selection(target, page_no, bbox_pt)
        except Exception as exc:
            self.statusBar().showMessage(f"图例应用失败：{exc}", 8000)
            return
        self.statusBar().showMessage(message, 10000)
        # 【流程修复】图例应用后**回到定标页**（用户钦定顺序：框图→框图例/
        # 图名（可选跳过）→ XY 定标 → 取点核验）——此前直接跳取点页，用户
        # 实测"跳过定标确认环节"（错误）。重命名/重归属后的系列在定标页
        # 确认轴后进入取点
        panel = self._current_panel()
        if panel is not None:
            self.axis_page.load_panel(target, panel)
            self._switch_stage("axis")
        self._refresh_problems()

    def _refresh_target_list(self) -> None:
        self.target_list.blockSignals(True)
        self.target_list.clear()
        for target in self.project.targets:
            method = "✋" if target.selection_method == SelectionMethod.MANUAL else "🔍"
            # 【E4】目标列表带图号身份（登记表匹配）；未确认明确标注（绝不猜）
            identity = target.figure_no or "图号未确认"
            label = f"{method} {identity}｜第{target.page_no}页｜{target.caption[:18]}"
            item = QListWidgetItem(label)
            self.target_list.addItem(item)
        self.target_list.blockSignals(False)

    def _open_target(self, row: int) -> None:
        if 0 <= row < len(self.project.targets):
            self._active_target = self.project.targets[row]
            self._active_panel_index = 0
            self._enter_panel_stage()

    def _delete_target(self) -> None:
        row = self.target_list.currentRow()
        if 0 <= row < len(self.project.targets):
            self.project.targets.pop(row)
            self._refresh_target_list()
            self._back_to_document()

    # ------------------------------------------------------------------ 阶段流转

    def _enter_panel_stage(self) -> None:
        target = self._active_target
        if target is None or not target.panels:
            return
        # 【方案 3】多子图不再弹一次性选择框：定标/取点页顶部常驻
        # 「子图 a/b/c…」下拉，随时切换（每子图独立 XY 定标）
        self._active_panel_index = 0
        self._switch_stage("axis")
        self.flow.set_step(4)
        panel = self._current_panel()
        if panel is not None:
            self.axis_page.load_panel(target, panel)
            self.statusBar().showMessage(
                "第④步：确认 XY 定标（机器已自动定标）——顶部下拉切换子图；"
                "可直接拖动图中圆点/改表格数值/改坐标类型，修改立即重算；确认后进入取点")

    def _on_axis_panel_switch(self, index: int) -> None:
        """【方案 3】定标页下拉切换 panel（独立 XY 定标来回切）。"""
        target = self._active_target
        if target is None or not (0 <= index < len(target.panels)):
            return
        self._active_panel_index = index
        self.axis_page.load_panel(target, target.panels[index])

    def _on_points_panel_switch(self, index: int) -> None:
        """【方案 3】取点页下拉切换 panel。"""
        target = self._active_target
        if target is None or not (0 <= index < len(target.panels)):
            return
        self._active_panel_index = index
        self.points_page.load_panel(target, target.panels[index])

    def _axis_confirmed(self) -> None:
        self._switch_stage("points")
        self.flow.set_step(6)
        panel = self._current_panel()
        if self._active_target and panel is not None:
            self.points_page.load_panel(self._active_target, panel)
        self.statusBar().showMessage(
            "第⑥⑦步：核验数据点——表/图联动；「图上添加点」补漏；拖动圆点即改值；"
            "双击表格行可精确编辑；确认后导出")

    def _points_confirmed(self) -> None:
        """确认后的四选择：重新取点 / 重新定标 / 换图换表（累加）/ 保存并导出。"""
        from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

        self.flow.set_step(9)
        dialog = QDialog(self)
        dialog.setWindowTitle("下一步")
        layout = QVBoxLayout(dialog)
        tip = QLabel("本 Panel 数据已确认。请选择下一步：")
        tip.setStyleSheet("font-size: 14px;")
        layout.addWidget(tip)
        row = QHBoxLayout()
        style = ("QPushButton { font-size: 15px; font-weight: bold; padding: 14px 16px;"
                 " border: 2px solid #b9cfe8; border-radius: 8px; }"
                 "QPushButton:hover { background: #dcebfb; }")
        btn_reextract = QPushButton("重新取点\n按当前定标重新自动取点（更新本图数据）")
        btn_recal = QPushButton("重新定标\n回到 XY 定标修改刻度/模型")
        btn_switch = QPushButton("换图 / 换表\n回到原文选择其他目标（数据累加）")
        btn_save = QPushButton("保存并导出\nExcel / CSV / 工程 全部打包")
        for b in (btn_reextract, btn_recal, btn_switch, btn_save):
            b.setMinimumSize(190, 100)
            b.setStyleSheet(style)
            row.addWidget(b)
        layout.addLayout(row)
        choice = {"action": None}
        btn_reextract.clicked.connect(lambda: (choice.__setitem__("action", "reextract"), dialog.accept()))
        btn_recal.clicked.connect(lambda: (choice.__setitem__("action", "recal"), dialog.accept()))
        btn_switch.clicked.connect(lambda: (choice.__setitem__("action", "switch"), dialog.accept()))
        btn_save.clicked.connect(lambda: (choice.__setitem__("action", "save"), dialog.accept()))
        dialog.exec()
        action = choice["action"]
        if action == "reextract":
            target = self._active_target
            if target is None:
                return
            self.statusBar().showMessage("正在按当前定标重新取点…")
            from PySide6.QtCore import QTimer

            def _do_reextract():
                try:
                    message = self._engine.re_extract(target)
                    self.statusBar().showMessage(message or "重新取点完成（本图数据已更新）", 6000)
                except Exception as exc:
                    self.statusBar().showMessage(f"重新取点失败：{exc}", 6000)
                    return
                panel = self._current_panel()
                if panel is not None:
                    self.points_page.load_panel(target, panel)
                self._refresh_problems()

            QTimer.singleShot(0, _do_reextract)
        elif action == "recal":
            panel = self._current_panel()
            if panel is not None:
                self._switch_stage("axis")
                self.flow.set_step(4)
                self.axis_page.load_panel(self._active_target, panel)
                self.statusBar().showMessage("已回到 XY 定标——修改刻度后数据立即重算，确认后重新取点")
        elif action == "switch":
            self._back_to_document()
        elif action == "save":
            self._export_dialog()

    def _apply_llm_semantics(self, target: ExtractionTarget) -> None:
        """LLM 语义增强（可选）：caption → 误差类型/单位；定标兜底。

        网络调用全部在后台线程执行（reasoner 类模型单次可耗时数分钟，
        不能冻结 UI）；结果经信号回 GUI 线程应用（含刻度过期检查）。
        失败静默降级（第四十九节）；无 caption / LLM 关闭则跳过。
        """
        from app.semantics.llm_resolver import LLMResolver

        llm_enabled = bool(self._ctx.config.get("llm.enabled", False))
        self.flow.set_mode(llm_enabled, self._audit)
        if not llm_enabled or not target.caption:
            return
        resolver = LLMResolver.from_config({
            "enabled": True,
            "base_url": self._ctx.config.get("llm.base_url", ""),
            "api_key": self._ctx.config.get("llm.api_key", ""),
            "model": self._ctx.config.get("llm.model", ""),
            "proxy": self._ctx.config.get("llm.proxy", ""),
            "max_retries": 0,
        })
        if not resolver.enabled:
            return

        # 派发快照（后台只做网络调用；应用时校验刻度未变）
        rescue_jobs = []
        import numpy as np

        for panel_index, panel in enumerate(target.panels):
            x_group = panel.group("x")
            if x_group is None or not x_group.ticks:
                continue
            unresolved = [t for t in x_group.ticks
                          if t.kind == "category" or (t.value is None or np.isnan(t.value))]
            if len(unresolved) < max(2, len(x_group.ticks) // 2):
                continue
            rescue_jobs.append((panel_index,
                                [t.text for t in x_group.ticks],
                                len(x_group.ticks)))
        import threading

        self._llm_thread = threading.Thread(
            target=self._llm_semantics_worker,
            args=(target, resolver, rescue_jobs), daemon=True)
        self._llm_thread.start()
        self.statusBar().showMessage(
            "LLM 语义增强后台执行中（不阻塞操作）——完成后状态栏提示", 4000)

    def _llm_semantics_worker(self, target, resolver, rescue_jobs) -> None:
        """后台线程：仅网络调用，结果打包后回 GUI 线程应用。"""
        payload = {"error_type": None, "units": None, "rescues": []}
        try:
            for panel_index, texts, n_ticks in rescue_jobs:
                rescued = self._audit.audit(
                    resolver, "resolve_tick_values", texts, used_for="time_label")
                if rescued and rescued.get("values"):
                    payload["rescues"].append(
                        (panel_index, rescued["values"], rescued.get("kind", "numeric"), n_ticks))
            payload["error_type"] = self._audit.audit(
                resolver, "resolve_error_type", [target.caption], used_for="error_type")
            if payload["error_type"] is not None:
                payload["units"] = self._audit.audit(
                    resolver, "resolve_units", [], target.caption, used_for="unit")
        except Exception:
            pass  # 静默降级：LLM 失败不影响规则结果
        self._llm_semantics_ready.emit(target, payload)

    def _on_llm_semantics_ready(self, target: ExtractionTarget, payload: dict) -> None:
        """GUI 线程：应用 LLM 结果（定标兜底 + 点元数据 + 顶栏状态）。"""
        if target not in self.project.targets:
            return
        # —— 定标兜底应用（刻度被用户改过则跳过该面板）
        for panel_index, values, kind, n_ticks in payload.get("rescues", []):
            if panel_index >= len(target.panels):
                continue
            panel = target.panels[panel_index]
            x_group = panel.group("x")
            if x_group is None or len(x_group.ticks) != n_ticks:
                continue  # 用户已编辑刻度——不覆盖
            from app.workbench.models import AxisTick

            new_ticks = []
            for tick, value in zip(x_group.ticks, values):
                if value is None:
                    new_ticks.append(tick)
                else:
                    new_ticks.append(AxisTick(
                        pixel=tick.pixel, value=float(value), text=tick.text,
                        kind="full-date" if kind == "datetime" else "numeric",
                        source=tick.source, confidence=min(0.95, tick.confidence + 0.2)))
            x_group.ticks = new_ticks
            self._engine.recalc.refit_axis_group(x_group)
            self._engine.recalc.recompute_panel(panel)
            self.statusBar().showMessage(
                f"LLM 已辅助解释 X 轴刻度语义（{len([v for v in values if v is not None])} 个）"
                f"→ 模型 {x_group.model_type}，置信度 {x_group.confidence:.0%}", 10000)
        error_type = payload.get("error_type")
        units = payload.get("units")
        for panel in target.panels:
            for series in panel.series:
                for point in series.points:
                    if error_type and error_type != "Unknown":
                        point.extra["error_type"] = error_type
                    if units and isinstance(units, list) and units:
                        point.extra.setdefault("unit", units[0])
        self.project.llm_usage = self._audit.summary().get("records", [])
        self.flow.set_mode(True, self._audit)
        summary = self._audit.summary()
        self.statusBar().showMessage(
            f"LLM 语义增强已应用：误差类型={error_type or '未判定'}"
            f"（已用于：{', '.join(summary['enabled_steps']) or '无成功调用'}）", 8000)
        self._refresh_problems()

    def _points_changed(self) -> None:
        self._log_correction_snapshot()

    def _log_correction_snapshot(self) -> None:
        """把人工修正写入 corrections_log（第四十节 Corrections）。"""
        panel = self._current_panel()
        if panel is None or self._active_target is None:
            return
        for series in panel.series:
            for point in series.points:
                if (point.review_state == "MANUAL_CORRECTED"
                        and point.original_y_value is not None
                        and point.y_value != point.original_y_value
                        and not point.extra.get("logged")):
                    self.project.corrections_log.append({
                        "target_id": self._active_target.target_id,
                        "panel": panel.label, "series": series.name,
                        "point_id": point.point_id, "field": "y_value",
                        "original": point.original_y_value,
                        "corrected": point.y_value,
                        "reason": point.correction_reason or "人工修正",
                        "timestamp": __import__("time").time(),
                    })
                    point.extra["logged"] = True

    # ------------------------------------------------------------------ 问题中心

    def _refresh_problems(self) -> None:
        problems = []
        for target in self.project.targets:
            problems.extend(collect_problems(target))
        self.problem_center.set_problems(problems)

    def _locate_problem(self, problem) -> None:
        """问题定位（第三十一节）：切到定标/取点页并高亮。"""
        for index, target in enumerate(self.project.targets):
            if target.target_id == problem.target_id:
                self.target_list.setCurrentRow(index)
                self._active_target = target
                for panel_index, panel in enumerate(target.panels):
                    if panel.panel_id == problem.panel_id:
                        self._active_panel_index = panel_index
                        if problem.point_id:
                            self._switch_stage("points")
                            self.points_page.load_panel(target, panel)
                            self.flow.set_step(7)
                        else:
                            self._switch_stage("axis")
                            self.axis_page.load_panel(target, panel)
                            self.flow.set_step(4)
                        return

    # ------------------------------------------------------------------ 工程/导出/LLM

    def _save_project(self) -> None:
        if not self.project.document_path:
            QMessageBox.information(self, "保存工程", "请先打开文档")
            return
        self._log_correction_snapshot()
        work_root = self._ctx.config.resolve_path(self._ctx.config.get("tasks.work_root", "tasks"))
        path = default_project_path(work_root, self.project.document_path)
        save_project(self.project, path)
        self.statusBar().showMessage(f"工程已保存：{path}", 8000)

    def _resume_project(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "恢复工程", "", f"工程 (*{'.sfeproj'})")
        if not path:
            return
        try:
            project = load_project(Path(path))
            if not Path(project.document_path).exists():
                QMessageBox.warning(self, "恢复失败", f"原文不存在：{project.document_path}")
                return
            self.open_document(Path(project.document_path))
            ok, message = verify_document(project, self._document)
            if not ok:
                QMessageBox.warning(self, "文档变化", message)
            self.project = project
            self._refresh_target_list()
            self._refresh_problems()
            self.statusBar().showMessage(f"工程已恢复（{len(project.targets)} 个目标，人工校核状态完整保留）")
        except Exception as exc:
            QMessageBox.critical(self, "恢复失败", str(exc))

    def _export_dialog(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "选择导出目录（第⑩步）")
        if not directory:
            return
        try:
            import shutil as _shutil
            import time as _time

            from app.io.exporter import export_workbench, preview_user_sheet

            self._log_correction_snapshot()
            user_overrides = self._preview_export_headers()
            # 统一打包目录 export_<时间戳>/：xlsx + 工程 json + images/ 同处，另附整包 zip
            bundle = Path(directory) / f"export_{_time.strftime('%Y%m%d_%H%M%S')}"
            outputs = export_workbench(self.project, self._engine, bundle,
                                       user_overrides=user_overrides)
            zip_path = bundle.with_suffix(".zip")
            _shutil.make_archive(str(bundle), "zip", root_dir=str(bundle))
            self.flow.set_step(10)
            summary = "\n".join(f"{k}: {Path(str(v)).name}" for k, v in outputs.items())
            QMessageBox.information(
                self, "导出完成（统一打包）",
                f"目录：{bundle}\n整包 ZIP：{zip_path.name}\n\n{summary}\n\n"
                "Sheet1 = 用户格式（A1/表头/长表，与人工 xlsx 同构）；"
                "另有 5 个参考 sheet（Raw_Auto / Final_Confirmed / Corrections / Warnings / Traceability）")
            self.statusBar().showMessage("✅ 全流程完成——所有产物在统一目录并已打 zip 包")
        except Exception as exc:
            QMessageBox.critical(self, "导出失败", str(exc))

    def _preview_export_headers(self) -> dict:
        """【批次 5】导出前预览 A1/表头（LLM 产出可见可改可撤销）。

        对话框展示 Sheet1 的 A1 与 r4 表头及各字段来源（LLM/rule/caption），
        用户可直接编辑；取消则放弃导出。
        """
        from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout,
                                       QLabel, QLineEdit, QPushButton,
                                       QTableWidget, QTableWidgetItem, QVBoxLayout)

        from app.io.exporter import preview_user_sheet

        preview = preview_user_sheet(self.project)
        if not preview.get("header"):
            return None
        dialog = QDialog(self)
        dialog.setWindowTitle("导出预览 —— Sheet1 用户格式（可修改）")
        dialog.setMinimumWidth(720)
        layout = QVBoxLayout(dialog)
        sources = preview.get("sources") or {}
        source_text = "；".join(f"{k}←{v}" for k, v in sources.items()) or "全部来自规则"
        note = QLabel(
            f"A1 与表头来自图表语义结构（来源：{source_text}）。"
            "语义字段由 LLM/规则生成，数值 100% 来自轴定标换算——可直接修改后导出。")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray;")
        layout.addWidget(note)
        layout.addWidget(QLabel("A1（图名）："))
        a1_edit = QLineEdit(preview["a1"])
        layout.addWidget(a1_edit)
        layout.addWidget(QLabel("表头（第 4 行）："))
        table = QTableWidget(1, len(preview["header"]))
        for column, name in enumerate(preview["header"]):
            item = QTableWidgetItem(name)
            table.setItem(0, column, item)
        table.horizontalHeader().setStretchLastSection(True)
        table.setMinimumHeight(64)
        layout.addWidget(table)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return {}
        return {
            "a1": a1_edit.text().strip() or preview["a1"],
            "header": [table.item(0, c).text().strip() if table.item(0, c) else name
                       for c, name in enumerate(preview["header"])],
        }

    def _llm_settings(self) -> None:
        from app.gui.dialogs.llm_settings_dialog import LLMSettingsDialog

        dialog = LLMSettingsDialog(self._ctx.config, self)
        if dialog.exec():
            self.flow.set_mode(bool(self._ctx.config.get("llm.enabled")), self._audit)

    # ------------------------------------------------------------------ 内部

    def _current_panel(self):
        if self._active_target is None:
            return None
        panels = self._active_target.panels
        if 0 <= self._active_panel_index < len(panels):
            return panels[self._active_panel_index]
        return panels[0] if panels else None

    def _switch_stage(self, stage: str) -> None:
        self.stack.setCurrentWidget({
            "document": self.doc_page, "axis": self.axis_page, "points": self.points_page,
        }[stage])
        # 原文阶段收起左栏（整幅阅读）；目标阶段恢复目标列表（第四十三节）
        self.target_list.setVisible(stage != "document")
        self.btn_back_doc.setVisible(stage != "document")
        self.btn_del_target.setVisible(stage != "document")

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.project.targets and self.project.document_path:
            answer = QMessageBox.question(
                self, "保存工程？", "有校核中的目标，保存后下次可继续（否则人工修正将丢失）。保存？")
            if answer == QMessageBox.StandardButton.Yes:
                try:
                    self._save_project()
                except Exception:
                    pass  # 关闭路径上的保存失败不应阻塞退出
        if self._document is not None:
            self._document.close()
        event.accept()


def _ocr_provider_factory(context: AppContext):
    def provider():
        from app.ocr.ocr_engine import get_ocr_engine

        return get_ocr_engine(context.compute, context.config)
    return provider
