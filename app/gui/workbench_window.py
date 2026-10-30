"""校核工作台主窗口（P5 组装，第四十一节）。

顶部：选图、定标、取点 + 智能辅助状态
左侧：目标列表（MANUAL/AUTO 区分）+「查看原文」
中央：阶段堆叠页（原文/目标确认/XY定标/取点核验/确认导出）
底部：Problem Center
"""

from __future__ import annotations

from pathlib import Path
from copy import deepcopy
from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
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
from app.workbench.history import (checkpoint, start_history, tracked_action, transaction, safe_model_config, prepare_candidate, commit_candidate, project_for)
from app.workbench.models import (ExtractionTarget, SelectionMethod, ReviewState,
                                  WorkbenchProject)
from app.workbench.project_store import (load_project, materialize_project_source,
                                         save_project_pair, save_project)

logger = get_logger("gui.workbench")

WORKBENCH_STEPS = [
    "① 选图", "② 定标", "③ 取点",
]


class WorkbenchFlowBar(FlowGuideBar):
    step_clicked = Signal(int)   # 用户点击某步 → 请求跳转到该阶段

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # 三阶段展示，复用原有阶段路由。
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
            label.mousePressEvent = (lambda _e, step=(1, 4, 6)[index]: self.step_clicked.emit(step))
            self._labels.append(label)
            layout.addWidget(label)
            if index < len(WORKBENCH_STEPS) - 1:
                arrow = QLabel("·")
                arrow.setStyleSheet("color: #8a8a8a;")
                layout.addWidget(arrow)
        layout.addStretch(1)
        self.mode_label = QLabel("智能辅助：读取中")
        self.mode_label.setStyleSheet("color: #0a7d32; font-weight: bold;")
        layout.addWidget(self.mode_label)
        self.set_step(1)

    def set_step(self, step: int) -> None:
        if len(self._labels) != len(WORKBENCH_STEPS):
            return super().set_step(step)  # 基类构造期间仍持有原四步控件。
        step = 1 if step <= 2 else (2 if step <= 5 else 3)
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

    def set_mode(self, llm_enabled: bool, audit: LLMAudit, config=None) -> None:
        from app.semantics.llm_providers import get_provider
        needs_key = get_provider(config.get("llm.provider", "custom")).needs_key if config else True
        required = ("base_url", "model", "api_key") if needs_key else ("base_url", "model")
        if not llm_enabled:
            text = "智能辅助：关"
            detail = "LLM / VLM 已关闭，当前使用算法。"
        elif config is not None and not all(config.get(f"llm.{k}", "")
                                           for k in required):
            text = "智能辅助：待配置"
            detail = "LLM / VLM 已开启，配置不完整。更多 → 智能辅助设置。"
        else:
            text = "智能辅助：开"
            detail = "LLM / VLM 配置已就绪。"
            if config is not None and not config.get("v4.enhance", True):
                text = "智能辅助：自动复核关"
                detail += "自动视觉增强已关闭。"
        self.mode_label.setText(text)
        self.mode_label.setToolTip(detail + "\n开启表示允许任务使用模型，不代表已成功调用。\n" + audit.status_text(llm_enabled))
        self.mode_label.setStyleSheet(
            "color: #0a5fb8; font-weight: bold;" if llm_enabled
            else "color: #0a7d32; font-weight: bold;")


class WorkbenchWindow(QMainWindow):
    _llm_semantics_ready = Signal(object, dict)   # 后台 LLM 完成 → GUI 线程应用
    _bg_semantics_ready = Signal(object)          # 【事故修复】后台语义升级完成 → 刷新当前页
    _v4_analysis_ready = Signal(object, bool, str)      # 【V4】后台判型+分析+后处理完成
    _classify_fallback = Signal(object, object, object)  # 【V4】判型需人工兜底（target, holder, vlm 结果）
    _vlm_propose_done = Signal(object, object, str)     # 【Phase 2】VLM 补点完成
    _vlm_enhance_done = Signal(object, str, bool)       # 【A8 修复】注册后 VLM 增强完成（target, 消息, 是否有变更）
    _analysis_step_changed = Signal(str)                # 【UX】分析进度逐步更新

    def __init__(self, context: AppContext, document_path: str = "",
                 automation: bool = False) -> None:
        super().__init__()
        self._ctx = context
        self._automation = automation   # 【V4 批次0】--automation 模式：判型兜底自动应答（§5.7）
        self._llm_semantics_ready.connect(self._on_llm_semantics_ready)
        self._bg_semantics_ready.connect(self._on_bg_semantics_ready)
        self._v4_analysis_ready.connect(self._on_v4_analysis_ready)
        self._classify_fallback.connect(self._on_classify_fallback)
        self._vlm_propose_done.connect(self._on_vlm_propose_done)
        self._vlm_enhance_done.connect(self._on_vlm_enhance_done)
        self._analysis_step_changed.connect(self._update_banner)
        self._document: Optional[Document] = None
        self._engine = WorkbenchEngine(
            ocr_provider=_ocr_provider_factory(context),
        )
        # 【批2】engine 层 LLM 配置入口（图例/误差判型/参数域过滤用）
        self._engine._llm_config_provider = lambda: (
            dict(self._ctx.config.get("llm") or {})
            if (self._ctx.config.get("llm.enabled", False)) else None)
        self.project = WorkbenchProject(mode="SEMI_AUTO")
        self._project_file_path: Optional[Path] = None
        self._audit = LLMAudit()
        self._active_target: Optional[ExtractionTarget] = None
        self._active_panel_index = 0
        # 由 GUI 线程统一调度：先语义重分析，再自动 VLM；手动 VLM 使旧语义失效。
        self._bg_semantics_running: set[int] = set()
        self._vlm_jobs: dict[int, int] = {}
        self._vlm_epochs: dict[int, int] = {}
        self._pending_vlm_enhance: dict[int, tuple] = {}
        from app import APP_BUILD_DATE, APP_VERSION

        self.setWindowTitle(
            f"科研论文图表数据提取与人工校核工作台（{APP_VERSION} · {APP_BUILD_DATE}）")
        self.resize(1500, 950)
        self._build_ui()
        from app.gui.semantic_capture_controller import SemanticCaptureController
        self.semantic_capture = SemanticCaptureController(self)
        self.btn_semantic_capture.clicked.connect(self.semantic_capture.open)
        self.axis_page._history_project_provider = lambda: self.project
        self.points_page._history_project_provider = lambda: self.project
        self._refresh_ai_status()
        if document_path:
            self.open_document(Path(document_path))

    def _refresh_ai_status(self) -> None:
        self.flow.set_mode(bool(self._ctx.config.get("llm.enabled", True)),
                           self._audit, self._ctx.config)

    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)

        top = QHBoxLayout()
        self.btn_open = QPushButton("打开…")
        self.btn_open.setToolTip("打开 PDF 或 Word 文献；恢复工程在“更多”菜单")
        self.btn_save = QPushButton("保存")
        self.btn_save.setToolTip("同时保存工程（自动/人工结果与操作记录）和 Excel")
        self.btn_save_as = QPushButton("另存为…")
        self.btn_resume = QPushButton("恢复工程…")
        self.btn_llm = QPushButton("LLM 设置…")
        # 【批次1d 用户拍板③】定标/取点环节"提取目标+文献参考"默认收起、
        # 一键展开（图和数据表拿满宽）；原文阶段该开关禁用（参考栏是主体）
        self.btn_toggle_refs = QPushButton("📖 参考栏")
        self.btn_toggle_refs.setCheckable(True)
        self.btn_toggle_refs.setToolTip(
            "展开/收起左侧「提取目标 + 文献参考」栏。\n"
            "定标/取点阶段默认收起（工作图和数据表更宽）；需要对照文献时点此展开。")
        top.addWidget(self.btn_open)
        top.addWidget(self.btn_save)
        self.btn_semantic_capture = QPushButton("框选补充信息")
        self.btn_semantic_capture.setToolTip(
            "回到原文选页框选，确认后返回；大模型自动补充图名、图例、单位及说明。")
        from PySide6.QtWidgets import QMenu, QToolButton
        self.btn_manual_current = QToolButton()
        self.btn_manual_current.setText("人工处理当前图")
        self.btn_manual_current.setToolTip("保留现有自动结果，改为人工处理；下拉菜单可从原框选重新人工取点")
        self.btn_manual_current.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        manual_menu = QMenu(self.btn_manual_current)
        manual_menu.addAction("从原框选重新人工取点（原结果保存在工程历史）", self._restart_manual_target)
        self.btn_manual_current.setMenu(manual_menu)
        self.btn_manual_current.clicked.connect(self._take_over_target)
        self.btn_more = QToolButton()
        self.btn_more.setText("更多")
        self.btn_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        more = QMenu(self.btn_more)
        self._more_button_actions = []
        for title, button in (("另存为…", self.btn_save_as), ("恢复工程…", self.btn_resume),
                ("智能辅助设置…", self.btn_llm), ("参考栏", self.btn_toggle_refs),
                ("框选补充信息", self.btn_semantic_capture), ("人工接管当前图", self.btn_manual_current)):
            button.setParent(self)
            button.hide()
            action = more.addAction(title, button.click)
            if button.isCheckable():
                action.setCheckable(True)
            self._more_button_actions.append((action, button))
        more.addActions(manual_menu.actions())
        more.addAction("导出审阅…", self._export_dialog)
        def sync_more():
            for action, button in self._more_button_actions:
                action.setEnabled(button.isEnabled())
                if action.isCheckable():
                    action.setChecked(button.isChecked())
        more.aboutToShow.connect(sync_more)
        self.btn_more.setMenu(more)
        top.addWidget(self.btn_more)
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
        # 【批次1b 布局重排】目标列表定标/取点时只用于切换——压到最窄
        self.target_list.setMaximumWidth(170)
        left_layout.addWidget(self.target_list)
        self.btn_back_doc = QPushButton("原文")
        left_layout.addWidget(self.btn_back_doc)
        self.btn_del_target = QPushButton("删除所选目标")
        left_layout.addWidget(self.btn_del_target)
        self.btn_legend = QPushButton("补充图例")
        self.btn_legend.setToolTip(
            "图例不在图内时：点此回到原文，框选图例区域——系列将按图例文字+颜色重命名")
        left_layout.addWidget(self.btn_legend)
        self._left_panel = left          # 【批次1d】参考栏收起/展开用
        splitter.addWidget(left)

        # 中：阶段显示（【UX 修复】定标/取点时左侧保留文献参考视图）
        from PySide6.QtWidgets import QSplitter as QSplit
        self.stage_splitter = QSplit(Qt.Orientation.Horizontal)
        self.doc_page = DocumentPage(self._engine)
        self.axis_page = AxisPage(self._engine)
        self.points_page = PointsPage(self._engine)
        # 右侧堆叠：定标/取点切换
        from PySide6.QtWidgets import QStackedWidget
        self.stack = QStackedWidget()
        self.stack.addWidget(self.axis_page)
        self.stack.addWidget(self.points_page)
        # 初始即文档阶段语义（stack 隐藏）：AVL state 的 stage 判定不变式
        # （stack.isVisible()==False ⇔ document）从启动一刻就成立
        self.stack.setVisible(False)
        # 左侧：文献参考（定标/取点时可见）+ 文献浏览（原文阶段全宽）
        self.stage_splitter.addWidget(self.doc_page)
        self.stage_splitter.addWidget(self.stack)
        # 【批次1c】工作图优先升级：文献参考降为 15%（缩略图栏在定标/取点
        # 阶段隐藏——页码导航属原文浏览），工作区拿 85%
        self.stage_splitter.setSizes([int(self.width() * 0.15),
                                      int(self.width() * 0.85)])
        self.stage_splitter.setStretchFactor(0, 3)   # 缩放分配：文献 15%
        self.stage_splitter.setStretchFactor(1, 17)  # 缩放分配：工作区 85%
        self.doc_page.setMinimumWidth(180)           # 纯预览下限
        self.stack.setMinimumWidth(520)              # 工作区下限（图+表格）
        self.stage_splitter.setCollapsible(0, False) # 文献不可折叠
        self.stage_splitter.setCollapsible(1, False) # 工作不可折叠
        splitter.addWidget(self.stage_splitter)
        splitter.setSizes([170, self.width() - 170])
        splitter.setStretchFactor(0, 0)              # 目标列表不随窗口变宽
        splitter.setStretchFactor(1, 1)
        root.addWidget(splitter, stretch=1)

        # 底：问题中心
        self.problem_center = ProblemCenter()
        root.addWidget(self.problem_center)

        self.setCentralWidget(central)
        self.setStatusBar(QStatusBar())
        self.statusBar().showMessage("打开文献后框选图表，选择自动或人工取点")

        # 事件
        self.btn_open.clicked.connect(self._open_document_dialog)
        self.btn_save.clicked.connect(self._save_project)
        self.btn_save_as.clicked.connect(self._save_project_as)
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
        self.points_page.vlm_propose_requested.connect(self._on_vlm_propose_requested)
        self.axis_page.recalculated.connect(self._refresh_problems)
        self.points_page.data_changed.connect(self._points_changed)
        self.axis_page.panel_switch_requested.connect(self._on_axis_panel_switch)
        self.points_page.panel_switch_requested.connect(self._on_points_panel_switch)
        self.problem_center.locate_requested.connect(self._locate_problem)
        self.flow.step_clicked.connect(self._goto_step)
        self.btn_toggle_refs.toggled.connect(self._toggle_refs)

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
            if not self._manual_panel_ready(panel):
                return
            self._switch_stage("points")
            self.flow.set_step(6)
            self.points_page.load_panel(self._active_target, panel)
            return
        if step >= 9:
            self._export_dialog()

    # ------------------------------------------------------------------ 文档

    def open_document(self, path: Path) -> bool:
        """打开文档（含进度提示——大 PDF 渲染需数秒）。"""
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self.statusBar().showMessage(f"⏳ 正在加载 {path.name}…", 30000)
        QApplication.processEvents()       # 立即刷新状态栏
        try:
            import hashlib
            payload = Path(path).read_bytes()
            imported = WorkbenchProject(
                document_path=str(path), document_hash=hashlib.sha256(payload).hexdigest(),
                source_document_name=Path(path).name, source_document_bytes=payload)
            cache = self._ctx.config.resolve_path(
                self._ctx.config.get("tasks.work_root", "tasks")) / ".project_resources"
            internal = materialize_project_source(imported, cache)
            previous = self._document
            self._document = self._engine.load_document(internal)
            if previous is not None:
                previous.close()
        except Exception as exc:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "文档打开失败", str(exc))
            return False
        QApplication.restoreOverrideCursor()
        self.project = imported
        self._audit = LLMAudit()
        start_history(self.project, "new_document")
        self._project_file_path = None
        self._active_target = None
        self._active_panel_index = 0
        self._refresh_target_list()
        self._refresh_problems()
        self.doc_page.load_document(self._document)
        self._switch_stage("document")
        self.flow.set_step(1)
        self.statusBar().showMessage(
            f"已打开 {path.name}（{self._document.page_count} 页）——第②步：框选目标或点「自动发现本页图表」")
        return True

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

    def _build_semantic_injections(self, llm_cfg, report, sink):
        """后台专用：先拆 OCR 连读，再滤词行；同一词流复用结果。"""
        try:
            from app.semantics.word_filter import make_word_row_filter
            from app.semantics.ocr_fix import make_ocr_fix_filter
            from app.semantics.layout_hint import make_layout_hint
            from app.semantics.llm_resolver import LLMResolver
            if not llm_cfg:
                return None, None
            probe = LLMResolver.from_config(llm_cfg)
            if not probe.enabled:
                return None, None
            f_ocr = make_ocr_fix_filter(llm_cfg, report, sink)
            f_row = make_word_row_filter(llm_cfg, report, sink)
            cache = {}

            def _combined(items):
                if not items:
                    return items
                key = tuple((it.text, it.bbox, it.confidence, it.source,
                             getattr(it, "color", None)) for it in items)
                if key in cache:
                    return list(cache[key])
                if f_ocr is not None:
                    items = f_ocr(items)
                if f_row is not None:
                    items = f_row(items)
                cache[key] = list(items)
                return items

            return _combined, make_layout_hint(llm_cfg, report, sink)
        except Exception:
            return None, None

    def _start_bg_semantics(self, target: ExtractionTarget) -> bool:
        """在副本上后台预处理和重分析，GUI 线程核对快照后应用。"""
        if target.extraction_mode == "manual":
            return False
        import threading
        from copy import copy, deepcopy

        try:
            llm_cfg = dict(self._ctx.config.get("llm") or {})
        except Exception:
            return False
        from app.semantics.llm_resolver import LLMResolver
        try:
            if not llm_cfg or not LLMResolver.from_config(llm_cfg).enabled:
                return False
        except Exception:
            return False
        if target.kind == "table" or self._semantic_has_manual_results(target):
            return False
        key = id(target)
        if self._vlm_jobs.get(key, 0):
            return False
        if key in self._bg_semantics_running:
            return True
        epoch = self._vlm_epochs.get(key, 0)
        snapshot = deepcopy(target.to_dict())
        # 图像只读共享，轴/点/报告等可变状态独立；不重置主引擎的注入。
        image = getattr(target, "_analysis_image", None)
        candidate = ExtractionTarget.from_dict(deepcopy(snapshot))
        if image is not None:
            candidate._analysis_image = image
        engine = copy(self._engine)
        engine._llm_config_provider = lambda: llm_cfg
        project, document = self.project, self._document

        def _worker():
            try:
                from collections import Counter
                from app.semantics.semantic_layer import SemanticReport
                from app.workbench.engine import _items_to_text

                image = engine.get_analysis_image(candidate)
                if image is None:
                    raise ValueError("无分析图像")
                rep = SemanticReport()
                sink = []
                flt, layout = self._build_semantic_injections(llm_cfg, rep, sink)
                if flt is None:
                    raise ValueError("语义预处理未启用")
                # 两种词源都检查：位图 PDF 的文本层可能只有图注。
                sources = [
                    _items_to_text(engine._ocr_page(image, candidate.page_no)),
                    engine._pdf_text_items(
                        candidate, 0, 0, image.shape[1], image.shape[0]),
                ]
                changed = False
                for items in sources:
                    if items:
                        fixed = flt(items)
                        changed |= (Counter((i.text, i.bbox) for i in fixed) !=
                                    Counter((i.text, i.bbox) for i in items))
                if changed:
                    from app.workbench.crop_isolation import compute_isolation_bbox
                    from app.workbench.v4_pipeline import post_process_target

                    # 手工裁剪尚无单独来源字段；不同于规则计算框即视为人工框。
                    manual_crops = [
                        (p.bbox_analysis, p.isolation_bbox) for p in candidate.panels
                        if p.isolation_bbox is not None and
                        tuple(p.isolation_bbox) != compute_isolation_bbox(p)]
                    engine.analyze_target(candidate, semantic_filter=flt,
                                          layout_hint=layout)
                    for bbox, crop in manual_crops:
                        matches = [p for p in candidate.panels if p.bbox_analysis == bbox]
                        if len(matches) != 1:
                            raise ValueError("子图布局已变化，保留人工裁剪范围与原结果")
                        matches[0].isolation_bbox = crop
                    post_process_target(candidate, engine=engine)
                for panel in candidate.panels:
                    try:
                        engine._metric_domain_filter(panel, candidate)
                    except Exception:
                        pass
                try:
                    engine.apply_error_form_guard(candidate)
                except Exception:
                    pass
                if candidate.to_dict() != snapshot:
                    candidate.semantic_report = rep.to_dict()
                    if candidate.panels:
                        candidate.panels[0].warnings.extend(sink)
                failed = rep.summary["failed"]
                message = ("LLM 语义升级完成（OCR 拆词/词行过滤已应用）" if changed
                           else "LLM 语义分析完成")
                if failed:
                    message += "；部分语义任务未生效，保留对应规则结果"
                self._bg_semantics_ready.emit({
                    "target": target, "candidate": candidate, "snapshot": snapshot,
                    "project": project, "document": document, "message": message,
                    "vlm_epoch": epoch, "model": safe_model_config(llm_cfg),
                })
            except Exception as exc:
                # 错误提示也回到 GUI 线程；副本失败不改变原目标。
                self._bg_semantics_ready.emit({
                    "target": target, "candidate": candidate, "snapshot": snapshot,
                    "project": project, "document": document,
                    "error": type(exc).__name__,
                    "vlm_epoch": epoch, "model": safe_model_config(llm_cfg),
                    "message": f"LLM 语义升级未生效（{str(exc)[:60]}），保持规则结果",
                })

        self.statusBar().showMessage("LLM 语义后台分析中（不阻塞操作）…", 4000)
        self._bg_semantics_running.add(key)
        try:
            threading.Thread(target=_worker, daemon=True).start()
        except Exception:
            self._bg_semantics_running.discard(key)
            return False
        return True

    @staticmethod
    def _semantic_has_manual_results(target) -> bool:
        from app.workbench.models import ReviewState

        if target.extraction_mode == "manual":
            return True
        protected = {ReviewState.CONFIRMED, ReviewState.MANUAL_CORRECTED}
        for panel in target.panels:
            for group in panel.axis_groups:
                if (group.review_state in protected or
                        any(t.source == "manual" for t in group.ticks)):
                    return True
            for series in panel.series:
                if series.review_state in protected or any(
                        p.review_state in protected or p.source == "manual"
                        for p in series.points):
                    return True
        return False

    def _on_bg_semantics_ready(self, result) -> None:
        """GUI 线程：同工程、同文档、同目标且值未改变才提交副本。"""
        outcome = "discarded_context"
        try:
            target = result["target"]
            key = id(target)
            if (self.project is not result["project"] or
                    self._document is not result["document"] or
                    target is not self._active_target or
                    not any(t is target for t in self.project.targets)):
                return
            if result.get("error"):
                outcome = "failed"
                self.statusBar().showMessage(result["message"], 6000)
                return
            if (self._vlm_jobs.get(key, 0) or
                    self._vlm_epochs.get(key, 0) != result["vlm_epoch"] or
                    self._semantic_has_manual_results(target) or
                    target.to_dict() != result["snapshot"]):
                outcome = "discarded_conflict"
                self.statusBar().showMessage(
                    "目标数据已更新，已跳过后台语义替换，保留当前修改", 8000)
                return
            candidate = result["candidate"]
            self.statusBar().showMessage(result["message"], 6000)
            if candidate is None or candidate.to_dict() == result["snapshot"]:
                outcome = "failed" if candidate is None else "unchanged"
                return
            with transaction(self.project, "semantic.apply", "algorithm", {"target_id": target.target_id, "candidate": deepcopy(candidate.to_dict())}):
                target.__dict__.update(candidate.__dict__)
            outcome = "applied"
            self._enter_panel_stage()
            self._refresh_problems()
        except Exception:
            outcome = "failed"
        finally:
            target = result["target"]
            if result.get("project") is not None:
                candidate = result.get("candidate")
                checkpoint(result["project"], "semantic.complete", "algorithm", {
                    "target_id": target.target_id, "outcome": outcome,
                    "message": result.get("message"), "model": result.get("model", {}),
                    "candidate": candidate.to_dict() if candidate is not None else None,
                    "error": result.get("error"),
                }, force=True)
                self._recover_detached_project(result["project"])
            self._bg_semantics_running.discard(id(target))
            self._start_pending_vlm_enhance(target)

    def _begin_vlm_job(self, target) -> None:
        key = id(target)
        self._vlm_jobs[key] = self._vlm_jobs.get(key, 0) + 1
        self._vlm_epochs[key] = self._vlm_epochs.get(key, 0) + 1

    def _finish_vlm_job(self, target) -> None:
        key = id(target)
        remaining = self._vlm_jobs.get(key, 0) - 1
        if remaining > 0:
            self._vlm_jobs[key] = remaining
        else:
            self._vlm_jobs.pop(key, None)

    def _start_pending_vlm_enhance(self, target) -> None:
        """语义结果已提交/放弃后，才允许自动 VLM 持有当前 panels。"""
        if target.extraction_mode == "manual":
            self._pending_vlm_enhance.pop(id(target), None)
            return
        import threading

        key = id(target)
        if key in self._bg_semantics_running or self._vlm_jobs.get(key, 0):
            return
        job = self._pending_vlm_enhance.pop(key, None)
        if job is None:
            return
        cfg, project, document = job
        if (self.project is not project or self._document is not document or
                not any(t is target for t in self.project.targets)):
            return
        self._begin_vlm_job(target)
        try:
            threading.Thread(target=self._v4_enhance_worker,
                             args=(prepare_candidate(self.project, target, cfg), cfg), daemon=True).start()
        except Exception:
            self._finish_vlm_job(target)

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
        if target.extraction_mode == "manual":
            try:
                self._engine.initialize_manual_target(target)
                with transaction(self.project, "target.manual.create", "human",
                                 {"target_id": target.target_id}):
                    self.project.targets.append(target)
                self._activate_registered_target(target)
                self._enter_panel_stage()
                self._refresh_problems()
            except Exception as exc:
                QMessageBox.warning(self, "人工目标创建失败", f"{exc}\n请返回原文重新框选。")
            return
        self._analyze_and_register(target, manual=True)

    def _take_over_target(self) -> None:
        """Stop automatic writes to this target while retaining its observations."""
        target = self._active_target
        if target is None or target.kind != "chart":
            self.statusBar().showMessage("请先选择图表目标，或在原文点击「人工取点（框选）」", 8000)
            return
        if not target.panels:
            self._restart_manual_target()
            return
        with transaction(self.project, "target.manual.takeover", "human",
                         {"target_id": target.target_id}, force=True):
            target.extraction_mode = "manual"
        self._pending_vlm_enhance.pop(id(target), None)
        self._vlm_epochs[id(target)] = self._vlm_epochs.get(id(target), 0) + 1
        self._refresh_target_list()
        self._enter_panel_stage()
        self.statusBar().showMessage("已转为人工处理，现有定标和数据保留；自动原结果及后续修改会保存在工程历史。", 10000)

    def _restart_manual_target(self) -> None:
        """Replace current working state only after an empty manual target is ready.

        The same target identity avoids exporting automatic and manual duplicates;
        the transaction retains the complete original result, including bad panels.
        """
        target = self._active_target
        if target is None or target.kind != "chart":
            self.statusBar().showMessage("请先选择图表目标", 6000)
            return
        try:
            image = self._engine.get_analysis_image(target)
            if image is None:
                raise ValueError("找不到原框选图像，请回到原文重新框选")
            replacement = ExtractionTarget.from_dict(deepcopy(target.to_dict()))
            replacement.extraction_mode = "manual"
            replacement.panels = []
            replacement.selected_panel_ids = []
            replacement.figure_schema = None
            replacement.semantic_report = None
            replacement.semantic_attachments = []
            replacement.confirmed_excluded_series_ids = []
            replacement.non_metric_series = []
            replacement._analysis_image = image.copy()
            self._engine.initialize_manual_target(replacement)
            index = next(i for i, item in enumerate(self.project.targets) if item is target)
            with transaction(self.project, "target.manual.restart", "human",
                             {"target_id": target.target_id}, force=True):
                self.project.targets[index] = replacement
            self._pending_vlm_enhance.pop(id(target), None)
            self._vlm_epochs[id(target)] = self._vlm_epochs.get(id(target), 0) + 1
            self._activate_registered_target(replacement)
            self._enter_panel_stage()
            self._refresh_problems()
            self.statusBar().showMessage("已从原框选开始人工取点；原自动/人工结果完整保存在工程历史，当前不重复导出。", 10000)
        except Exception as exc:
            logger.exception("重新人工取点失败")
            self.statusBar().showMessage(f"无法开始人工取点：{exc}；原结果保留。", 10000)

    def _on_auto_discover(self, page_no: int) -> None:
        with self._busy("正在自动发现本页图表"):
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
        """【V4 Phase 1】后台分析：判型 → analyze → 后处理 → 信号回 GUI 注册。"""
        if target.extraction_mode == "manual":
            self.statusBar().showMessage("人工取点目标不进入自动分析", 6000)
            return
        import threading

        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QLabel

        target._history_project = self.project
        target._history_engine = self._engine
        target._history_stages = []
        checkpoint(self.project, "target.select", "human" if manual else "algorithm",
                   {"input": deepcopy(target.to_dict())}, force=True)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        self._analysis_banner = QLabel("① 正在识别目标类型…")
        self._analysis_banner.setStyleSheet(
            "background: rgba(10,95,184,0.93); color: white; font-size: 14px;"
            "font-weight: bold; padding: 12px 20px; border-radius: 8px;"
            "min-width: 300px;")
        self._analysis_banner.setWindowFlags(
            Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint)
        _center = self.mapToGlobal(self.rect().center())
        self._analysis_banner.move(_center.x() - 180, _center.y() - 60)
        self._analysis_banner.show()

        threading.Thread(target=self._v4_analysis_worker,
                         args=(target, manual), daemon=True).start()

    def _update_banner(self, text: str) -> None:
        """主线程安全：更新进度 banner + 状态栏。"""
        banner = getattr(self, "_analysis_banner", None)
        if banner is not None:
            try:
                banner.setText(f"⏳ {text}")
            except Exception:
                pass
        self.statusBar().showMessage(f"⏳ {text}…", 60000)

    def _busy(self, message: str):
        """【批次3 §十一-3】>1s 同步操作统一反馈：繁忙光标 + 状态栏"⏳ …"
        + 立即刷新（异常也恢复光标——不恢复=永久沙漏）。用法 with self._busy(…):"""
        from contextlib import contextmanager

        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        @contextmanager
        def _ctx(win):
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            win.statusBar().showMessage(f"⏳ {message}…", 30000)
            QApplication.processEvents()
            try:
                yield
            finally:
                QApplication.restoreOverrideCursor()

        return _ctx(self)

    def _dismiss_analysis_banner(self) -> None:
        from PySide6.QtWidgets import QApplication
        QApplication.restoreOverrideCursor()
        banner = getattr(self, "_analysis_banner", None)
        if banner is not None:
            try:
                banner.close()
                banner.deleteLater()
            except Exception:
                pass
            self._analysis_banner = None

    def _render_classify_image(self, target) -> bytes:
        """判型用降采样图（150dpi 视图裁剪 → PNG）。"""
        try:
            import cv2

            img = self._engine.document.render_crop(
                target.page_no, target.bbox_pt, 150)
            ok, buf = cv2.imencode(".png", img)
            return buf.tobytes() if ok else b""
        except Exception:
            return b""

    def _v4_llm_cfg(self):
        """当前可用的 LLM 配置（未启用返回 None）。"""
        try:
            cfg = dict(self._ctx.config.get("llm") or {})
            from app.semantics.llm_resolver import LLMResolver

            if cfg and LLMResolver.from_config(cfg).enabled:
                return cfg
        except Exception:
            pass
        return None

    # 【A8 修复】注册后 VLM 增强总预算（轴救援+B 路径+自动修正共用一本账；
    # 90s=用户等待上限，超时跳过留「VLM 补点」按钮手动触发）
    _VLM_ENHANCE_BUDGET_S = 90

    def _v4_analysis_worker(self, target: ExtractionTarget, manual: bool) -> None:
        """后台分析（真正 fail-safe：任何 VLM 步骤失败/超时都跳过，
        基础流程（判型→引擎分析→后处理）必须走完，绝不卡死）。

        【A8 修复】VLM 增强（轴救援/B 路径/自动修正）不再跑在本 worker 里
        ——旧版在注册关键路径上，用户要等全部 VLM 步骤跑完才能进定标页
        （verify 每批 ≤180s × N 批 = "永远在验证数据点"）。现在 worker 只做
        基础流程，注册后另起 _v4_enhance_worker 后台增强。"""
        if target.extraction_mode == "manual":
            return
        llm_cfg = self._v4_llm_cfg()
        project = getattr(target, "_history_project", self.project)
        target._history_model = safe_model_config(llm_cfg)
        stages = getattr(target, "_history_stages", [])
        target._history_stages = stages
        try:
            from app.vlm.classify import apply_classification, classify_target
            from app.workbench.v4_pipeline import post_process_target

            # ── 基础流程（必须完成，无 VLM 也能跑）──────────────────
            self._analysis_step_changed.emit("正在识别目标类型…")
            png = self._render_classify_image(target)
            try:
                result = classify_target(target, png, llm_cfg,
                                         project_cache=project.vlm_cache)
            except Exception:
                result = {"kind": "chart", "chart_type": "unknown",
                          "is_multi_panel": False, "no_split": False,
                          "table_truncated": "na", "confidence": 0,
                          "source": "fallback", "evidence": [],
                          "reason": "判型异常，默认图"}
            if result.get("source") == "fallback":
                import threading
                holder = {"event": threading.Event(), "kind": None}
                self._classify_fallback.emit(target, holder, result)
                holder["event"].wait(timeout=30)   # 人工兜底也限时 30s
                kind = holder.get("kind") or "chart"
                result = {
                    "kind": "table" if kind in ("table", "table_cont") else "chart",
                    "chart_type": "unknown", "is_multi_panel": False,
                    "no_split": kind == "chart_sub",
                    "table_truncated": "true" if kind == "table_cont" else "na",
                    "confidence": 1.0, "source": "manual",
                    "evidence": ["人工兜底"], "reason": "人工选择",
                }
            try:
                apply_classification(target, result)
                stages.append({"stage": "classification", "result": deepcopy(result)})
                if (target.kind == "table"
                        and result.get("table_truncated") == "true"):
                    prev = next((t for t in reversed(project.targets)
                                 if t.kind == "table" and t.table_cells
                                 and t.target_id != target.target_id), None)
                    if prev is not None:
                        target.continue_table_from = prev.target_id
            except Exception:
                logger.exception("判型应用失败（保持默认 chart）")

            self._analysis_step_changed.emit("正在分析图表…")
            try:
                self._engine.analyze_target(target)
                stages.append({"stage": "engine", "result": deepcopy(target.to_dict())})
                self._maybe_retype_once(target)
            except Exception as exc:
                logger.exception("引擎分析失败")
                stages.append({"stage": "engine", "outcome": "failed",
                               "error": type(exc).__name__, "result": deepcopy(target.to_dict())})
                # 不抛——继续走后处理（可能 partial 结果）

            self._analysis_step_changed.emit("正在清理和校验…")
            try:
                summary = post_process_target(target, engine=self._engine)
                stages.append({"stage": "post_process", "result": deepcopy(target.to_dict())})
            except Exception as exc:
                stages.append({"stage": "post_process", "outcome": "failed",
                               "error": type(exc).__name__, "result": deepcopy(target.to_dict())})
                summary = "后处理跳过（异常）"
        except Exception as exc:
            import traceback
            summary = f"分析异常：{exc}"
            logger.exception("V4 worker 顶层异常")
        finally:
            # 无论什么情况都必须发信号回 GUI——绝不卡死在 worker 里
            self._v4_analysis_ready.emit(target, manual, summary)

    def _v4_enhance_worker(self, target: ExtractionTarget, llm_cfg: dict) -> None:
        """【A8 修复】注册后的 VLM 增强链（轴救援→B 路径→自动修正）：
        墙钟总帽 _VLM_ENHANCE_BUDGET_S，verify 每批回报进度，任何失败跳过。"""
        if target.extraction_mode == "manual":
            return
        import time as _time

        deadline = _time.monotonic() + self._VLM_ENHANCE_BUDGET_S
        notes: list[str] = []
        cache = getattr(target, "_history_job", {}).get("cache", self.project.vlm_cache)
        try:
            from app.vlm.autofix import autofix_target
            from app.vlm.propose import axis_ticks_rescue, propose_for_panel

            chart_hint = "bar" if (target.chart_type or "") == "bar" else ""
            for panel in target.panels:
                if _time.monotonic() > deadline:
                    notes.append("VLM 增强时间预算耗尽，剩余子图跳过"
                                 "——可用「VLM 补点」手动触发")
                    break
                needs_rescue = all(
                    len([t for t in (g.ticks if g else [])
                         if t.value is not None]) < 2
                    for g in panel.axis_groups) or not panel.axis_groups
                if needs_rescue:
                    self._analysis_step_changed.emit(
                        f"正在读取子图 {panel.label or '?'} 的刻度…")
                    try:
                        note = axis_ticks_rescue(
                            target, panel, self._engine, llm_cfg,
                            cache)
                        if note:
                            notes.append(note)
                    except Exception:
                        pass    # 跳过此 panel
            if self._ctx.config.get("v4.bpath", True):
                for panel in target.panels:
                    if _time.monotonic() > deadline:
                        break
                    if not any(s.points for s in panel.series):
                        self._analysis_step_changed.emit(
                            f"正在补充子图 {panel.label or '?'} 的数据点…")
                        try:
                            note = propose_for_panel(
                                target, panel, self._engine, llm_cfg,
                                cache, chart_hint=chart_hint)
                            if note:
                                notes.append(note)
                        except Exception:
                            pass
            if _time.monotonic() < deadline:
                self._analysis_step_changed.emit("正在验证数据点…")
                # 【Phase3】验证模型第二票（llm_verify 配好才启用删点门）
                verify_cfg = None
                v = self._ctx.config.get("llm_verify") or {}
                if v.get("enabled") and v.get("api_key") and v.get("model"):
                    verify_cfg = dict(v)
                    verify_cfg.setdefault("base_url", llm_cfg.get("base_url", ""))
                try:
                    fix_note = autofix_target(
                        target, self._engine, llm_cfg,
                        cache, deadline=deadline,
                        progress_cb=lambda s: self._analysis_step_changed.emit(s),
                        verify_cfg=verify_cfg,
                        auto_fix_enabled=bool(
                            self._ctx.config.get("auto_fix.enabled", True)))
                    if fix_note:
                        notes.append(fix_note)
                except Exception:
                    pass
        except ImportError:
            pass    # VLM 模块不可用，跳过
        except Exception:
            logger.exception("VLM 增强后台任务异常（不影响已注册数据）")
        finally:
            try:
                self._vlm_enhance_done.emit(target, "；".join(notes), bool(notes))
            except RuntimeError:
                pass    # 窗口已销毁（关闭/测试竞态）——无处刷新，静默收尾

    def _on_vlm_enhance_done(self, target: ExtractionTarget, message: str,
                             changed: bool) -> None:
        """GUI 线程：增强完成——有变更才刷新当前页（不打断用户其它操作）。"""
        original = getattr(target, "_history_job", {}).get("target", target)
        self._finish_vlm_job(original)
        target = self._commit_background_candidate(target, "vlm.enhance", {"message": message},
                                  reject_reason="discarded_manual" if original.extraction_mode == "manual" else None)
        if target is None or target is not getattr(self, "_active_target", None):
            return
        if changed:
            current = self._current_panel()
            if current is not None:
                page = self.stack.currentWidget()
                if page is self.axis_page:
                    self.axis_page.load_panel(target, current)
                elif page is self.points_page:
                    self.points_page.load_panel(target, current)
            self._refresh_problems()
        self.statusBar().showMessage(
            ("智能辅助：" + message) if message else "智能辅助已结束，未取得有效复核结果", 8000)

    def _on_vlm_propose_requested(self, target, panel) -> None:
        """【Phase 2】取点页「VLM 补点」手动触发：救援轴 → B 路径补点（后台）。"""
        if target.extraction_mode == "manual":
            self.statusBar().showMessage("当前目标使用人工取点，请使用图上添加点或补充误差", 6000)
            return
        import threading

        llm_cfg = self._v4_llm_cfg()
        if not llm_cfg:
            self.statusBar().showMessage(
                "VLM 补点需要先在「LLM 设置」配置并启用（可选功能）", 6000)
            return
        self._begin_vlm_job(target)
        candidate = prepare_candidate(self.project, target, llm_cfg)
        candidate_panel = next(p for p in candidate.panels if p.panel_id == panel.panel_id)
        cache = candidate._history_job["cache"]

        def _worker():
            try:
                from app.vlm.propose import axis_ticks_rescue, propose_for_panel
                axis_ticks_rescue(candidate, candidate_panel, self._engine, llm_cfg,
                                  cache)
                note = propose_for_panel(candidate, candidate_panel, self._engine, llm_cfg,
                                         cache,
                                         chart_hint=(
                                             "bar" if (target.chart_type or "") == "bar" else ""))
                self._vlm_propose_done.emit(candidate, candidate_panel,
                                            note or "VLM 补点未产出（见问题中心提示）")
            except Exception as exc:
                self._vlm_propose_done.emit(candidate, candidate_panel, f"VLM 补点失败：{exc}")

        self.statusBar().showMessage("VLM 补点后台执行中（不阻塞操作）…", 6000)
        try:
            threading.Thread(target=_worker, daemon=True).start()
        except Exception:
            self._finish_vlm_job(target)
            raise

    def _on_vlm_propose_done(self, target, panel, message: str) -> None:
        """GUI 线程：补点完成刷新取点页（仍是当前目标/panel 才刷）。"""
        original = getattr(target, "_history_job", {}).get("target", target)
        self._finish_vlm_job(original)
        target = self._commit_background_candidate(target, "vlm.propose", {"trigger": "human", "message": message},
                                  reject_reason="discarded_manual" if original.extraction_mode == "manual" else None)
        self._start_pending_vlm_enhance(original)
        if target is None or target is not getattr(self, "_active_target", None):
            return
        current = self._current_panel()
        if current is not None and current.panel_id == panel.panel_id:
            panel = current
            self.points_page.load_panel(target, panel)
        self._refresh_problems()
        self.statusBar().showMessage(message, 8000)

    def _maybe_retype_once(self, target: ExtractionTarget) -> None:
        """【V4】判型错误自愈（只回退一次，留痕不循环）：图链全灭且表链出格 →
        chart→table；表链 0 单元格且图链建轴 → table→chart。"""
        try:
            if (target.kind == "chart" and target.panels
                    and all(not p.axis_groups
                            and not any(s.points for s in p.series)
                            for p in target.panels)):
                target.kind = "table"
                target.panels = []
                self._engine.analyze_target(target)
                if target.table_cells:
                    target.auto_evidence = list(target.auto_evidence) + [
                        "[V4判型回退] chart→table（图链全灭且表格链还原出单元格）"]
                    return
                target.kind = "chart"      # 都失败：还原 chart 原判
            elif target.kind == "table" and not target.table_cells:
                target.kind = "chart"
                self._engine.analyze_target(target)
                if any(p.axis_groups for p in target.panels):
                    target.auto_evidence = list(target.auto_evidence) + [
                        "[V4判型回退] table→chart（表格链 0 单元格且图链建轴成功）"]
                    return
                target.kind = "table"
        except Exception:
            logger.exception("判型回退失败（保持原判）")

    def _on_classify_fallback(self, target, holder, vlm_result) -> None:
        """GUI 线程：人工四选兜底弹窗（V2 遗留交互，V4 仅兜底时出现）。"""
        if getattr(self, "_automation", False):
            # 【V4 批次0 §5.7】automation 模式自动应答（生产模式"人工永远优先"零影响）
            fallback = self._ctx.config.get("automation.classify_fallback", "chart")
            holder["kind"] = fallback or "chart"
            holder["event"].set()
            return
        from app.gui.pages.document_page import _ask_target_kind

        kind = _ask_target_kind(self, target.bbox_pt)
        holder["kind"] = kind if kind else "chart"
        holder["event"].set()

    def _on_v4_analysis_ready(self, target: ExtractionTarget, manual: bool,
                              summary: str) -> None:
        """GUI 线程：注册分析完成的目标。异常必须显示，绝不能静默卡死。"""
        origin = getattr(target, "_history_project", self.project)
        if origin is not self.project:
            checkpoint(origin, "analysis.complete", "algorithm", {
                "target_id": target.target_id, "automatic_result": deepcopy(target.to_dict()),
                "stages": getattr(target, "_history_stages", []), "message": summary,
                "model": getattr(target, "_history_model", {}), "outcome": "discarded_context",
            }, force=True)
            self._recover_detached_project(origin)
            return
        self._dismiss_analysis_banner()
        if target.extraction_mode == "manual":
            return
        try:
            if "失败" in summary and not target.panels and not target.table_cells:
                checkpoint(self.project, "analysis.complete", "algorithm", {
                    "target_id": target.target_id, "automatic_result": deepcopy(target.to_dict()),
                    "stages": getattr(target, "_history_stages", []), "message": summary,
                    "model": getattr(target, "_history_model", {}), "outcome": "failed",
                }, force=True)
                from PySide6.QtWidgets import QMessageBox
                QMessageBox.warning(self, "目标分析失败",
                                    f"{summary[:500]}\n可尝试更精确地框选。")
                return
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
            self._apply_llm_semantics(target)
            self._build_target_schema(target)
            if getattr(target, "continue_table_from", ""):
                self._merge_continued_table(target)
            elif target.kind == "table" and target.table_cells:
                self.doc_page._last_table_target_id = target.target_id
            if manual and not target.figure_no:
                self._ask_figure_identity(target)
            self.project.targets.append(target)
            checkpoint(self.project, "analysis.complete", "algorithm", {
                "target_id": target.target_id,
                "automatic_result": deepcopy(target.to_dict()),
                "stages": getattr(target, "_history_stages", []),
                "model": getattr(target, "_history_model", {}),
                "message": summary,
            }, force=True)
            self._activate_registered_target(target)
            # 【UX 修复】必须进定标页（即使 panels 空也切页显示状态，
            # 绝不静默卡死在原文页）
            if target.panels:
                self._enter_panel_stage()
            else:
                self._switch_stage("axis")
                self.flow.set_step(4)
                self.statusBar().showMessage(
                    "分析完成但未检出子图——可回到原文重新框选更精确区域", 8000)
            self._refresh_problems()
            self._maybe_prompt_manual_calibration(target)
            self.statusBar().showMessage(f"{summary[:200]}", 8000)
            cfg = self._v4_llm_cfg()
            if (cfg and target.kind == "chart" and
                    bool(self._ctx.config.get("v4.enhance", True))):
                self._pending_vlm_enhance[id(target)] = (
                    cfg, self.project, self._document)
            if not self._start_bg_semantics(target):
                self._start_pending_vlm_enhance(target)
        except Exception as exc:
            import traceback
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.critical(
                self, "分析后注册失败",
                f"{exc}\n{traceback.format_exc()[-300:]}\n"
                f"目标数据可能不完整，可尝试重新框选。")

    def _maybe_prompt_manual_calibration(self, target) -> None:
        """检测自动定标不可用的轴 → 非模态提示转手动（可继续操作主窗）。"""
        from app.workbench.recalc import validate_axis_group
        try:
            reasons = []
            first_missing = None
            for i, panel in enumerate(target.panels):
                for role, g in (("X", panel.group("x")), ("Y", panel.group("y"))):
                    valid, reason = validate_axis_group(g) if g else (False, "未检出")
                    if not valid:
                        if first_missing is None:
                            first_missing = i
                        label = panel.label or chr(ord('a') + i)
                        reasons.append(f"子图 {label} 的 {role} 轴"
                                       f"（{reason}）")
            if not reasons:
                return
            from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

            previous = getattr(self, "_calibration_dialog", None)
            if previous is not None:
                previous.close()
            dialog = QDialog(self)
            self._calibration_dialog = dialog
            dialog.setWindowTitle("需要手动定标（可继续操作界面）")
            dialog.setModal(False)
            dialog._target = target
            dialog._main_window = self
            layout = QVBoxLayout(dialog)
            tip = QLabel(
                "以下轴无法自动定标：\n  " + "\n  ".join(reasons[:4]) +
                "\n\n常见原因：位图小字标签 OCR 读不到。\n"
                "手动定标只需在图上点 2 个刻度位置并输入数值即可建轴。\n\n"
                "是否现在进入手动定标？（可稍后操作）")
            tip.setWordWrap(True)
            layout.addWidget(tip)
            btn_row = QHBoxLayout()
            btn_yes = QPushButton("现在进入手动定标")
            btn_no = QPushButton("稍后再说")
            btn_row.addWidget(btn_yes)
            btn_row.addWidget(btn_no)
            btn_row.addStretch(1)
            layout.addLayout(btn_row)

            def _enter():
                # Finish this interaction before entering another page. Do not
                # open the axis picker from inside a still-visible prompt.
                dialog.close()
                if not any(item is target for item in self.project.targets):
                    return
                self._active_target = target
                self._active_panel_index = first_missing
                self._switch_stage("axis")
                self.flow.set_step(4)
                dialog._target_panel = target.panels[first_missing]
                if dialog._target_panel is not None:
                    self.axis_page.load_panel(target, dialog._target_panel)
                self.statusBar().showMessage(
                    "已进入缺失定标的子图：用「增删坐标轴」补轴，再点「图上添加刻度」；"
                    "可随时返回原文或保存工程。", 10000)

            btn_yes.clicked.connect(_enter)
            btn_no.clicked.connect(dialog.close)
            dialog.show()
        except Exception:
            logger.exception("显示手动定标提示失败")
            self.statusBar().showMessage("请点击流程中的 XY 定标修正坐标；当前工程仍可保存。", 10000)

    def _ask_figure_identity(self, target: ExtractionTarget) -> None:
        """【E4 + UX 修复】图号未确认 → 非模态对话框：不阻塞主窗，
        可翻页/滚动文献查看图号；支持下拉选+手动输入。"""
        registry = getattr(self._engine, "caption_registry", None)
        entries = (registry.candidates_for_page(target.page_no) or registry.entries) \
            if registry is not None and registry.entries else []
        if not entries:
            self.statusBar().showMessage(
                "图号未确认（本页无 caption 匹配，文档也未扫到登记表）——"
                "可继续取数，后续在目标列表右键补填", 8000)
            return

        from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout,
                                        QLabel, QLineEdit, QPushButton,
                                        QVBoxLayout)

        dialog = QDialog(self)
        dialog.setWindowTitle("图号确认（可翻页查看文献）")
        dialog.setModal(False)
        dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        dialog.setMinimumWidth(420)
        layout = QVBoxLayout(dialog)
        tip = QLabel("本目标未匹配到 caption——请翻页/滚动文献确认图号后选择。\n"
                     "也可以直接手动输入（如 Fig. 2 / Table 3）。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: gray;")
        layout.addWidget(tip)
        labels = ["跳过（保持图号未确认）"] + [
            f"{e.figure_no}（第{e.page_no}页）" for e in entries]
        combo = QComboBox()
        combo.addItems(labels)
        combo.setMinimumWidth(300)
        layout.addWidget(QLabel("从登记表选择："))
        layout.addWidget(combo)
        manual_edit = QLineEdit()
        manual_edit.setPlaceholderText("手动输入图号（如 Fig. 2 / Table 3）")
        manual_edit.setMinimumWidth(300)
        layout.addWidget(QLabel("或手动输入："))
        layout.addWidget(manual_edit)

        def _apply():
            with transaction(self.project, "target.identity.edit", details={"target_id": target.target_id}):
                manual_text = manual_edit.text().strip()
                if manual_text:
                    target.figure_no = manual_text
                else:
                    idx = combo.currentIndex()
                    if idx > 0:
                        entry = entries[idx - 1]
                        target.figure_no = entry.figure_no
                        target.caption = target.caption or entry.text
                if target.figure_no and target.figure_schema is not None:
                    target.figure_schema.figure_no = target.figure_no
            self._refresh_target_list()
            self.statusBar().showMessage(
                f"图号已确认为 {target.figure_no}", 6000)
            dialog.close()

        btn_row = QHBoxLayout()
        btn_ok = QPushButton("确认")
        btn_ok.clicked.connect(_apply)
        btn_skip = QPushButton("跳过")
        btn_skip.clicked.connect(dialog.close)
        btn_row.addWidget(btn_ok)
        btn_row.addWidget(btn_skip)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)
        dialog.show()

    def _build_target_schema(self, target: ExtractionTarget) -> None:
        """【E3↑】图表语义结构：规则部分即时（图号/x_var/metrics/caption 挖掘），
        LLM 语义部分后台线程（同 _llm_semantics_worker 模式，失败静默留空）。"""
        if target.extraction_mode == "manual":
            return
        from app.workbench.figure_schema import build_rule_schema
        from app.workbench.metric_units import enrich_target_units

        enrich_target_units(target, self._document._doc if self._document else None)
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
        candidate = prepare_candidate(self.project, target, self._ctx.config.get("llm") or {})
        audit = self._audit
        engine = self._engine
        highlights = list(getattr(engine, "highlight_texts", []))

        def _worker():
            target = candidate
            evidence = {}

            from app.workbench.figure_schema import (apply_llm_schema,
                                                      schema_prompt_inputs)
            payload = schema_prompt_inputs(
                target, highlights)
            try:
                result = audit.audit(
                    resolver, "resolve_figure_schema", payload, used_for="schema")
            except Exception:
                result = None
            if result:
                apply_llm_schema(target.figure_schema, result)
                evidence["schema"] = result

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
                legend_words = engine.frame_semantic_words(target)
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
                    naming = audit.audit(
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
                        evidence["series_names"] = naming
            except Exception:
                pass   # 命名失败不影响数据
            self._llm_semantics_ready.emit(candidate, {"candidate_evidence": evidence})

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

    @tracked_action("legend.apply", "human")
    def _on_legend_box(self, page_no: int, bbox_pt: tuple) -> None:
        """图例框选回调（E3b）——非图例模式忽略（正常建目标流程另发信号）。"""
        target = self._active_target
        if target is None or not bbox_pt:
            return
        try:
            with self._busy("正在按图例重命名系列"):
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
            # 【E4】目标列表带图号身份（登记表匹配）；未确认明确标注（绝不猜）
            identity = target.figure_no or "框选图"
            label = f"{identity} · 第{target.page_no}页"
            if target.extraction_mode == "manual":
                label = "人工取点｜" + label
            item = QListWidgetItem(label)
            item.setToolTip(target.caption or "图号未确认，请对照原文")
            self.target_list.addItem(item)
        self.target_list.blockSignals(False)

    def _activate_registered_target(self, target: ExtractionTarget) -> None:
        self._refresh_target_list()
        self._active_target = target
        self._active_panel_index = 0

    def _open_target(self, row: int) -> None:
        if 0 <= row < len(self.project.targets):
            self._active_target = self.project.targets[row]
            self._active_panel_index = 0
            self._enter_panel_stage()

    @tracked_action("target.delete", "human")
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
            if target.extraction_mode == "manual":
                self.statusBar().showMessage(
                    "人工定标：先确认子图范围，再用「图上添加刻度」建立 X/Y；"
                    "类别或对数请先选坐标类型，完成后确认定标进入取点")
                return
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
        if not self._manual_panel_ready(target.panels[index]):
            return
        self.points_page.load_panel(target, target.panels[index])

    def _manual_panel_ready(self, panel) -> bool:
        if self._active_target is None or self._active_target.extraction_mode != "manual":
            return True
        self.axis_page.load_panel(self._active_target, panel)
        if self.axis_page.calibration_ready():
            return True
        self._switch_stage("axis")
        self.flow.set_step(4)
        return False

    def _axis_confirmed(self) -> None:
        from app.workbench.manual_stages import is_manual
        panel = self._current_panel()
        target = self._active_target
        extraction_message = ""
        if target and panel and panel.points_need_reextract and not is_manual(target, panel, 'points'):
            try:
                with transaction(project_for(self), 'analysis.reextract.panel', 'algorithm',
                                 {'target_id': target.target_id, 'panel_id': panel.panel_id}):
                    image = self._engine.get_analysis_image(target)
                    result = self._engine._reextract_panel(target, panel, image) if image is not None else None
                    if result:
                        panel.points_need_reextract = False
                    else:
                        extraction_message = "自动取点未获得有效结果，可勾选人工取点；定标已保留。"
            except Exception as exc:
                extraction_message = f"自动取点失败：{exc}；定标已保留，可勾选人工取点。"
        self._switch_stage("points")
        self.flow.set_step(6)
        panel = self._current_panel()
        if self._active_target and panel is not None:
            self.points_page.load_panel(self._active_target, panel)
        self.statusBar().showMessage(
            extraction_message or "第⑥⑦步：核验数据点——表/图联动；「图上添加点」补漏；拖动圆点即改值；"
            "双击表格行可精确编辑；确认后导出")

    def _reextract_with_history(self, target):
        if target.extraction_mode == "manual":
            return "人工取点目标不执行自动重取", "请在取点页添加或修改数据"
        from app.workbench.v4_pipeline import post_process_target
        details = {"trigger": "human", "target_id": target.target_id}
        with transaction(self.project, "analysis.reextract", "algorithm", details, force=True):
            message = self._engine.re_extract(target)
            post_msg = post_process_target(target, engine=self._engine)
            details.update(message=message, post_process=post_msg, outcome="completed")
        return message, post_msg

    def _points_confirmed(self) -> None:
        """确认后的四选择（非模态：不阻塞主窗操作）。"""
        from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

        self.flow.set_step(9)
        dialog = QDialog(self)
        dialog.setWindowTitle("下一步（可继续操作界面）")
        dialog.setModal(False)          # 【UX 修复】非模态
        dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        dialog._main_window = self
        dialog._target = self._active_target
        layout = QVBoxLayout(dialog)
        tip = QLabel("本 Panel 数据已确认。请选择下一步：")
        tip.setStyleSheet("font-size: 14px;")
        layout.addWidget(tip)
        row = QHBoxLayout()
        style = ("QPushButton { font-size: 15px; font-weight: bold; padding: 14px 16px;"
                 " border: 2px solid #b9cfe8; border-radius: 8px; }"
                 "QPushButton:hover { background: #dcebfb; }")
        btn_reextract = QPushButton("重新取点\n按当前定标重新自动取点")
        btn_recal = QPushButton("重新定标\n回到 XY 定标修改刻度/模型")
        btn_switch = QPushButton("换图 / 换表\n回到原文选择其他目标")
        btn_save = QPushButton("保存并导出\n工程 + 本篇文献 Excel")
        for b in (btn_reextract, btn_recal, btn_switch, btn_save):
            b.setMinimumSize(190, 100)
            b.setStyleSheet(style)
            row.addWidget(b)
        layout.addLayout(row)

        def _run_action(action):
            dialog.close()
            win = dialog._main_window
            target = dialog._target
            if target is None:
                return
            if action == "reextract":
                win.statusBar().showMessage("⏳ 正在按当前定标重新取点…")
                QApplication.processEvents()
                from PySide6.QtCore import QTimer

                def _do_reextract():
                    try:
                        message, post_msg = win._reextract_with_history(target)
                        win.statusBar().showMessage(
                            f"{message or '重新取点完成'}；{post_msg}", 8000)
                    except Exception as exc:
                        win.statusBar().showMessage(f"重新取点失败：{exc}", 6000)
                        return
                    panel = win._current_panel()
                    if panel is not None:
                        win.points_page.load_panel(target, panel)
                    win._refresh_problems()

                QTimer.singleShot(0, _do_reextract)
            elif action == "recal":
                panel = win._current_panel()
                if panel is not None:
                    win._switch_stage("axis")
                    win.flow.set_step(4)
                    win.axis_page.load_panel(target, panel)
                    win.statusBar().showMessage(
                        "已回到 XY 定标——修改刻度后数据立即重算，确认后重新取点")
            elif action == "switch":
                win._back_to_document()
            elif action == "save":
                win._export_dialog()

        btn_reextract.clicked.connect(lambda: _run_action("reextract"))
        btn_recal.clicked.connect(lambda: _run_action("recal"))
        btn_switch.clicked.connect(lambda: _run_action("switch"))
        btn_save.clicked.connect(lambda: _run_action("save"))
        dialog.show()

    def _apply_llm_semantics(self, target: ExtractionTarget) -> None:
        """LLM 语义增强（可选）：caption → 误差类型/单位；定标兜底。

        网络调用全部在后台线程执行（reasoner 类模型单次可耗时数分钟，
        不能冻结 UI）；结果经信号回 GUI 线程应用（含刻度过期检查）。
        失败静默降级（第四十九节）；无 caption / LLM 关闭则跳过。
        """
        if target.extraction_mode == "manual":
            return
        from app.semantics.llm_resolver import LLMResolver

        llm_enabled = bool(self._ctx.config.get("llm.enabled", False))
        self._refresh_ai_status()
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
                                len(x_group.ticks), deepcopy(x_group.to_dict())))
        import threading

        candidate = prepare_candidate(self.project, target, self._ctx.config.get("llm") or {})
        # This worker returns metadata only. It must not replace the entire live target.
        candidate._metadata_response_only = True
        self._llm_thread = threading.Thread(
            target=self._llm_semantics_worker,
            args=(candidate, resolver, rescue_jobs, self._audit), daemon=True)
        self._llm_thread.start()
        self.statusBar().showMessage(
            "LLM 语义增强后台执行中（不阻塞操作）——完成后状态栏提示", 4000)

    def _llm_semantics_worker(self, target, resolver, rescue_jobs, audit=None) -> None:
        """后台线程：仅网络调用，结果打包后回 GUI 线程应用。"""
        if target.extraction_mode == "manual":
            return
        audit = audit or self._audit
        payload = {"error_type": None, "units": None, "rescues": []}
        try:
            for panel_index, texts, n_ticks, original_group in rescue_jobs:
                rescued = audit.audit(
                    resolver, "resolve_tick_values", texts, used_for="time_label")
                if rescued and rescued.get("values"):
                    payload["rescues"].append(
                        (panel_index, rescued["values"], rescued.get("kind", "numeric"), n_ticks, original_group))
            payload["error_type"] = audit.audit(
                resolver, "resolve_error_type", [target.caption], used_for="error_type")
            if payload["error_type"] is not None:
                payload["units"] = audit.audit(
                    resolver, "resolve_units", [], target.caption, used_for="unit")
        except Exception:
            pass  # 静默降级：LLM 失败不影响规则结果
        self._llm_semantics_ready.emit(target, payload)

    def _on_llm_semantics_ready(self, target: ExtractionTarget, payload: dict) -> None:
        """GUI 线程：应用 LLM 结果（定标兜底 + 点元数据 + 顶栏状态）。"""
        original = getattr(target, "_history_job", {}).get("target", target)
        if getattr(target, "_metadata_response_only", False):
            job = target._history_job
            origin = job["project"]
            outcome = ("discarded_context" if origin is not self.project else
                       "discarded_deleted" if not any(t is original for t in origin.targets) else
                       "discarded_manual" if original.extraction_mode == "manual" else "response_received")
            checkpoint(origin, "semantic.response", "algorithm", {
                **payload, "target_id": original.target_id, "model": job["model"],
                "candidate": target.to_dict(), "outcome": outcome,
            }, force=True)
            self._recover_detached_project(origin)
            if outcome != "response_received":
                return
            target = original
        elif original.extraction_mode == "manual":
            self._commit_background_candidate(target, "semantic.schema", payload,
                                              reject_reason="discarded_manual")
            return
        elif hasattr(target, "_history_job"):
            target = self._commit_background_candidate(target, "semantic.schema", payload)
            if target is None:
                return
        if target not in self.project.targets:
            return
        with transaction(self.project, "semantic.metadata.apply", "algorithm",
                         {"target_id": target.target_id, "response": payload}, force=True):
            self._apply_llm_semantics_payload(target, payload)

    def _commit_background_candidate(self, candidate, action, details, *, reject_reason=None):
        origin = getattr(candidate, "_history_job", {}).get("project", self.project)
        if (action == "semantic.schema" and not reject_reason
                and hasattr(candidate, "_history_job") and "candidate_evidence" in details):
            from app.workbench.history import commit_schema_candidate
            applied = commit_schema_candidate(self.project, candidate, details)
        else:
            applied = commit_candidate(self.project, candidate, action, details, reject_reason=reject_reason)
        self._recover_detached_project(origin)
        return applied

    def _recover_detached_project(self, project) -> None:
        """Late results get a separate, self-contained recovery file after switching papers."""
        if project is self.project:
            return
        try:
            path = getattr(project, "_recovery_file", None)
            if path is None:
                import uuid
                root = self._ctx.config.resolve_path(self._ctx.config.get("tasks.work_root", "tasks"))
                name = Path(project.source_document_name or project.document_path or "工程").stem
                path = Path(root) / "恢复工程" / f"{name}_{uuid.uuid4().hex[:12]}.sfeproj"
                project._recovery_file = path
            save_project(project, path)
            self.statusBar().showMessage(f"上一文献的后台结果已保存到恢复工程：{path}", 30000)
            logger.info("迟到结果恢复工程：%s", path)
        except Exception as exc:
            # Retain the object for a retry when the user next saves, and report the failed write.
            self._unsaved_recovery = getattr(self, "_unsaved_recovery", {})
            self._unsaved_recovery[id(project)] = project
            self.statusBar().showMessage(f"恢复工程保存失败：{exc}；结果暂存内存，下次保存时重试", 30000)
            logger.exception("迟到结果恢复工程保存失败")

    def _apply_llm_semantics_payload(self, target: ExtractionTarget, payload: dict) -> None:
        # —— 定标兜底应用（刻度被用户改过则跳过该面板）
        for rescue in payload.get("rescues", []):
            panel_index, values, kind, n_ticks = rescue[:4]
            original_group = rescue[4] if len(rescue) > 4 else None
            if panel_index >= len(target.panels):
                continue
            panel = target.panels[panel_index]
            x_group = panel.group("x")
            if (x_group is None or len(x_group.ticks) != n_ticks
                    or (original_group is not None and x_group.to_dict() != original_group)):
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
                    if (error_type and error_type != "Unknown"
                            and not point.extra.get("manual_error_type")
                            and point.review_state != ReviewState.MANUAL_CORRECTED):
                        point.extra["error_type"] = error_type
                    if units and isinstance(units, list) and units:
                        point.extra.setdefault("unit", units[0])
        self.project.llm_usage = self._audit.summary().get("records", [])
        self._refresh_ai_status()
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

    def _save_project_as(self) -> bool:
        return self._save_project(as_new=True)

    def _save_project(self, as_new: bool = False) -> bool:
        for key, pending in list(getattr(self, "_unsaved_recovery", {}).items()):
            self._unsaved_recovery.pop(key)
            self._recover_detached_project(pending)
        if not self.project.document_path:
            QMessageBox.information(self, "保存工程", "请先打开文档")
            return False
        paper_name = Path(self.project.source_document_name or self.project.document_path).stem
        previous_path = self._project_file_path
        directory = previous_path.parent if previous_path else Path(self.project.document_path).parent
        if previous_path is None or as_new:
            chosen = QFileDialog.getExistingDirectory(
                self, f"选择保存位置（{paper_name}.sfeproj + {paper_name}.xlsx）", str(directory))
            if not chosen:
                return False
            directory = Path(chosen)
        path = directory / f"{paper_name}.sfeproj"
        if path != previous_path or as_new:
            if path.exists() or path.with_suffix(".xlsx").exists():
                answer = QMessageBox.question(
                    self, "替换已有工程和汇总表？", f"保存位置已有同名文件，将更新：\n{path}\n{path.with_suffix('.xlsx')}",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
                if answer != QMessageBox.StandardButton.Yes:
                    return False
        focused = QApplication.focusWidget() if QApplication.instance() is not None else None
        if focused is not None:
            focused.clearFocus()
        self._log_correction_snapshot()
        self._capture_project_view()
        checkpoint(self.project, "project.save.prepare", "system")
        from copy import deepcopy
        try:
            with self._busy("正在保存完整工程和文献汇总表"):
                checkpoint(self.project, "project.save.prepare", "system")
                snapshot = WorkbenchProject.from_dict(deepcopy(self.project.to_dict()))
                snapshot.source_document_bytes = self.project.source_document_bytes
                save_project_pair(snapshot, path)
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", f"工程和 Excel 未完成保存：{exc}")
            return False
        self.project.source_document_bytes = snapshot.source_document_bytes
        self.project.source_document_name = snapshot.source_document_name
        self.project.updated_at = snapshot.updated_at
        self.project.operation_history = snapshot.operation_history
        self.project._history_count = -1
        self._project_file_path = path
        self.statusBar().showMessage(f"已保存：{path.name} 和 {path.with_suffix('.xlsx').name}｜{path.parent}", 15000)
        return True

    def _capture_project_view(self) -> None:
        stage = "document" if self.stack.isHidden() else (
            "points" if self.stack.currentWidget() is self.points_page else "axis")
        pending = getattr(self.axis_page, "_pending_crop_rect", None)
        self.project.view_state = {
            "stage": stage, "page": self.doc_page._current_page,
            "target_id": self._active_target.target_id if self._active_target else "",
            "panel_index": self._active_panel_index,
            "doc_zoom_index": self.doc_page.zoom_combo.currentIndex(),
            "axis_tab_index": self.axis_page.tabs.currentIndex(),
            "points_focus_mode": self.points_page._focus_mode,
            "series_filter": self.points_page.series_filter.currentText(),
            "references_visible": self.btn_toggle_refs.isChecked(),
            "pending_crop": ([pending.x(), pending.y(), pending.width(), pending.height()]
                             if stage == "axis" and pending is not None else None),
        }

    def _restore_project_view(self) -> None:
        self.semantic_capture.recover_pending()
        state = self.project.view_state
        self.doc_page._goto(int(state.get("page", 1)))
        self.doc_page.zoom_combo.setCurrentIndex(int(state.get("doc_zoom_index", 0)))
        target_id = state.get("target_id", "")
        target = next((t for t in self.project.targets if t.target_id == target_id), None)
        if target is None and self.project.targets:
            target = self.project.targets[0]
        self._active_target = target
        if target is None or not target.panels:
            self._switch_stage("document")
            return
        self._active_panel_index = max(0, min(int(state.get("panel_index", 0)), len(target.panels) - 1))
        self.target_list.blockSignals(True)
        self.target_list.setCurrentRow(self.project.targets.index(target))
        self.target_list.blockSignals(False)
        stage = state.get("stage", "points")
        panel = self._current_panel()
        self._switch_stage(stage if stage in ("document", "axis", "points") else "points")
        if stage == "axis":
            self.axis_page.load_panel(target, panel)
            self.axis_page.tabs.setCurrentIndex(int(state.get("axis_tab_index", 0)))
            if state.get("pending_crop"):
                from PySide6.QtCore import QRectF
                self.axis_page._on_crop_edited(QRectF(*state["pending_crop"]))
                if self.axis_page._crop_rect_item is not None:
                    self.axis_page.image_view.scene().removeItem(self.axis_page._crop_rect_item)
                self.axis_page._draw_isolation_rect(reset_pending=False)
            self.flow.set_step(4)
        elif stage != "document":
            if not self._manual_panel_ready(panel):
                return
            self.points_page._focus_mode = bool(state.get("points_focus_mode", True))
            self.points_page.load_panel(target, panel)
            self.points_page.series_filter.setCurrentText(state.get("series_filter", "全部系列"))
            self.flow.set_step(7)
        if stage != "document":
            self.btn_toggle_refs.setChecked(bool(state.get("references_visible", False)))

    def _resume_project(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "恢复工程", "", f"工程 (*{'.sfeproj'})")
        if not path:
            return
        self.load_project_file(path)

    def load_project_file(self, path) -> None:
        """双击与软件内打开共用：原文和工作结果始终从工程自身读取。"""
        try:
            with self._busy("正在恢复工程"):
                project = load_project(Path(path))
                cache = self._ctx.config.resolve_path(
                    self._ctx.config.get("tasks.work_root", "tasks")) / ".project_resources"
                internal = materialize_project_source(project, cache)
                if not self.open_document(internal):
                    return
            self.project = project
            self._project_file_path = Path(path)
            self._refresh_target_list()
            self._restore_project_view()
            self._refresh_problems()
            self.statusBar().showMessage(
                f"工程已恢复（{len(project.targets)} 个目标，人工校核状态完整保留）")
        except Exception as exc:
            QMessageBox.critical(self, "恢复失败", str(exc))

    def _autofix_counts(self) -> tuple[int, int]:
        """(自动修正/删合计, 自动删点数)——导出审阅门与 §九-1 汇总行用。"""
        moved = deleted = 0
        for t in self.project.targets:
            for p in t.panels:
                for s in p.series:
                    moved += sum(1 for pt in s.points
                                 if pt.extra.get("vlm_auto_fix"))
                for w in p.warnings:
                    if w.get("code") == "VLM_AUTO_DELETED":
                        deleted += 1
        return moved, deleted

    def _export_dialog(self) -> None:
        if not self.project.document_path:
            QMessageBox.information(self, "导出", "请先打开文献并完成取点")
            return
        if not self._review_export_series():
            return
        try:
            self._log_correction_snapshot()
            autofix_n, deleted_n = self._autofix_counts()
            require_review = bool(self._ctx.config.get(
                "export.require_review_with_autofix", True))
            user_overrides = self._preview_export_headers() \
                if (autofix_n or deleted_n) and require_review else {}
            if user_overrides is None:
                return
            if user_overrides:
                with transaction(self.project, "export.headers.edit"):
                    self.project.export_overrides = user_overrides
            if not self._save_project():
                return
            xlsx_path = self._project_file_path.with_suffix(".xlsx")
            self.flow.set_step(10)
            QMessageBox.information(
                self, "保存与导出完成",
                f"工程：{self._project_file_path}\n汇总表：{xlsx_path}\n"
                "图表名称、图例、轴名和处理字段按本篇文献生成；"
                "人工修正记录保留在工程中。")
            self.statusBar().showMessage(
                f"工程与本篇文献汇总表已保存：{xlsx_path.parent}")
        except Exception as exc:
            QMessageBox.critical(self, "导出失败", str(exc))

    @tracked_action("export.series.select", "human")
    def _review_export_series(self) -> bool:
        """导出前由用户按系列 ID 明确决定哪些系列不进入 Sheet1。"""
        from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox,
                                       QScrollArea, QVBoxLayout)

        dialog = QDialog(self)
        dialog.setWindowTitle("核对导出系列")
        dialog.setMinimumWidth(620)
        layout = QVBoxLayout(dialog)
        note = QLabel("默认导出全部有点系列。仅勾选明确不需要的系列；自动疑似仅供参考。")
        note.setWordWrap(True)
        layout.addWidget(note)
        scroll = QScrollArea(dialog)
        scroll.setWidgetResizable(True)
        body = QWidget(scroll)
        rows = QVBoxLayout(body)
        selections = []
        for target in self.project.targets:
            excluded = set(target.confirmed_excluded_series_ids)
            suspected = set(target.non_metric_series)
            for panel in target.panels:
                for series in panel.series:
                    if not series.points:
                        continue
                    hint = "；自动疑似非目标" if series.name in suspected else ""
                    checkbox = QCheckBox(
                        f"排除长表｜目标 {target.target_id}｜子图 {panel.label or panel.panel_id}"
                        f"｜{series.name}｜{len(series.points)} 点{hint}", body)
                    checkbox.setChecked(series.series_id in excluded)
                    rows.addWidget(checkbox)
                    selections.append((target, series.series_id, checkbox))
        rows.addStretch(1)
        scroll.setWidget(body)
        layout.addWidget(scroll)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=dialog)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        by_target = {id(target): (target, set(target.confirmed_excluded_series_ids))
                     for target in self.project.targets}
        for target, series_id, checkbox in selections:
            selected = by_target[id(target)][1]
            if checkbox.isChecked():
                selected.add(series_id)
            else:
                selected.discard(series_id)
        for target, selected in by_target.values():
            target.confirmed_excluded_series_ids = sorted(selected)
        return True

    def _preview_export_headers(self) -> dict:
        """【批次 5】导出前预览 A1/表头（LLM 产出可见可改可撤销）。

        对话框展示 Sheet1 的 A1 与 r4 表头及各字段来源（LLM/rule/caption），
        用户可直接编辑；取消则放弃导出。
        """
        from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox,
                                       QHBoxLayout, QLabel, QLineEdit,
                                       QPushButton, QTableWidget,
                                       QTableWidgetItem, QVBoxLayout)

        from app.io.exporter import preview_user_sheet

        preview = preview_user_sheet(self.project)
        if not preview.get("header"):
            return None
        dialog = QDialog(self)
        dialog.setWindowTitle("导出预览 —— Sheet1 用户格式（可修改）")
        dialog.setMinimumWidth(720)
        layout = QVBoxLayout(dialog)
        sources = preview.get("sources") or {}
        source_text = "；".join(
            "补充信息←原文截图识别（人工修改优先）" if k == "semantic_capture"
            else f"{k}←{v}" for k, v in sources.items()) or "全部来自规则"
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
        # 【批次6 §七 Phase5】"以后直接导出"勾选：写 user.yaml
        # export.require_review_with_autofix=false（下次起跳过预览；
        # 随时可在 user.yaml 改回 true 恢复审阅）
        skip_check = QCheckBox("以后直接导出，跳过此预览（可在 user.yaml 改回）")
        layout.addWidget(skip_check)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        if skip_check.isChecked():
            try:
                self._ctx.config.save_user_section(
                    "export", {"require_review_with_autofix": False})
            except Exception:
                pass
        return {
            "a1": a1_edit.text().strip() or preview["a1"],
            "header": [table.item(0, c).text().strip() if table.item(0, c) else name
                       for c, name in enumerate(preview["header"])],
            "header_layout": preview["header_layout"],
        }

    def _llm_settings(self) -> None:
        from app.gui.dialogs.llm_settings_dialog import LLMSettingsDialog

        dialog = LLMSettingsDialog(self._ctx.config, self)
        if dialog.exec():
            self._refresh_ai_status()

    # ------------------------------------------------------------------ 内部

    def _current_panel(self):
        if self._active_target is None:
            return None
        panels = self._active_target.panels
        if 0 <= self._active_panel_index < len(panels):
            return panels[self._active_panel_index]
        return panels[0] if panels else None

    def _switch_stage(self, stage: str) -> None:
        """【UX 修复】阶段切换：原文=文献全宽；定标/取点=参考栏默认收起（可展开）。"""
        if stage == "document":
            self.stack.setVisible(False)
            self.doc_page.setVisible(True)
            self._left_panel.setVisible(True)     # 原文阶段参考栏是主体，强制全显
            self.btn_toggle_refs.blockSignals(True)
            self.btn_toggle_refs.setChecked(False)  # 复位（不触发收起副作用）
            self.btn_toggle_refs.setEnabled(False)
            self.btn_toggle_refs.blockSignals(False)
        else:
            was_hidden = not self.stack.isVisible()
            self.stack.setVisible(True)
            self.stack.setCurrentWidget({
                "axis": self.axis_page, "points": self.points_page,
            }[stage])
            if was_hidden:
                # 【批次1d】新进定标/取点：参考栏默认收起（用户拍板）；比例
                # 强制 15:85（stack 隐藏期间文献独占全宽，Qt 不自动恢复）
                w = self.stage_splitter.width() or self.width()
                self.stage_splitter.setSizes([int(w * 0.15), int(w * 0.85)])
                self.btn_toggle_refs.setEnabled(True)
                if not self.btn_toggle_refs.isChecked():
                    self._left_panel.setVisible(False)
                    self.doc_page.setVisible(False)
            elif self.btn_toggle_refs.isChecked():
                # axis↔points 互切保持用户已展开的选择（收起状态同样保持）
                w = self.stage_splitter.width() or self.width()
                self.stage_splitter.setSizes([int(w * 0.15), int(w * 0.85)])
        # 【批次1c】文献缩略图栏只在原文阶段显示（页码导航属原文浏览）——
        # 定标/取点阶段文献只剩纯预览一栏，核心工作区更宽
        self.doc_page.thumbnails.setVisible(stage == "document")
        # 原文阶段收起左栏（整幅阅读）；目标阶段恢复目标列表
        self.target_list.setVisible(stage != "document")
        self.btn_back_doc.setVisible(stage != "document")
        self.btn_del_target.setVisible(stage != "document")

    def _toggle_refs(self, checked: bool) -> None:
        """【批次1d 用户拍板③】定标/取点环节参考栏（目标列表+文献）展开/收起。"""
        from PySide6.QtWidgets import QApplication

        current = self.stack.currentWidget() if self.stack.isVisible() else None
        if current is None:
            return          # 原文阶段参考栏是主体，不响应收起
        self._left_panel.setVisible(checked)
        self.doc_page.setVisible(checked)
        QApplication.processEvents()
        if checked:
            # 展开排版：外层 [170, 其余] + 阶段 15:85（隐藏期间 splitter 尺寸
            # 已被单侧占位，显式恢复比例）
            outer = self._left_panel.parentWidget()
            if hasattr(outer, "setSizes"):
                outer.setSizes([170, max(outer.width() - 170, 100)])
            w = self.stage_splitter.width() or self.width()
            self.stage_splitter.setSizes([int(w * 0.15), int(w * 0.85)])
            QApplication.processEvents()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.project.targets and self.project.document_path:
            answer = QMessageBox.question(
                self, "保存工程？", "有校核中的目标，保存后下次可继续（否则人工修正将丢失）。保存？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No |
                QMessageBox.StandardButton.Cancel)
            if answer == QMessageBox.StandardButton.Cancel:
                event.ignore()
                return
            if answer == QMessageBox.StandardButton.Yes:
                try:
                    if not self._save_project():
                        event.ignore()
                        return
                except Exception as exc:
                    QMessageBox.critical(self, "保存工程失败", str(exc))
                    event.ignore()
                    return
        if self._document is not None:
            self._document.close()
        event.accept()


def _ocr_provider_factory(context: AppContext):
    def provider():
        from app.ocr.ocr_engine import get_ocr_engine

        return get_ocr_engine(context.compute, context.config)
    return provider
