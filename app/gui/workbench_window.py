"""校核工作台主窗口（P5 组装，第四十一节）。

顶部：选图、定标、取点 + 智能辅助状态
左侧：目标列表（MANUAL/AUTO 区分）+「查看原文」
中央：阶段堆叠页（原文/目标确认/XY定标/取点核验/确认导出）
底部：Problem Center
"""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from copy import deepcopy
from typing import Optional
from uuid import uuid4

from PySide6.QtCore import Qt, Signal, Slot, QSignalBlocker, QTimer
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMainWindow, QMessageBox, QPushButton, QSplitter, QStackedWidget, QStatusBar,
    QVBoxLayout, QWidget, QGridLayout, QFrame,
)

from app.core.context import AppContext
from app.core.logger import get_logger
from app.core.task_feedback import TaskCancelled, TaskControl, begin_commit, check_stop, data_step, interruptible_call, progress_checkpoint, task_feedback
from app.gui.pages.axis_page import AxisPage
from app.gui.pages.document_page import DocumentPage
from app.gui.pages.points_page import PointsPage
from app.gui.widgets.flow_guide import FlowGuideBar
from app.gui.widgets.panel_selector import EmptyChartPage, work_items
from app.gui.widgets.problem_center import ProblemCenter, collect_problems
from app.gui.workbench_view import capture_image_views, capture_position, restore_position
from app.gui.workbench_presentation import WorkbenchPresentation
from app.gui.project_autosave import ProjectAutosave, before_navigation, suspend_autosave
from app.gui.operation_status import OperationStatus, finish_panel_task, finish_candidate_task, manual_save
from app.io.document import Document
from app.workbench.engine import WorkbenchEngine
from app.workbench.caption_registry import display_identity
from app.workbench.llm_audit import LLMAudit
from app.workbench.undo_job import PendingEdit
from app.workbench.history import (adopt_history_tail, checkpoint, start_history, tracked_action, transaction, safe_model_config, prepare_candidate, commit_candidate, project_for, project_content_digest)
from app.workbench.models import (ExtractionTarget, Panel, SelectionMethod, ReviewState,
                                  WorkbenchProject)
from app.workbench.project_store import (load_project, materialize_project_source,
                                         save_project_pair, save_project, WorkbookPendingError)

logger = get_logger("gui.workbench")

WORKBENCH_STEPS = [
    "① 选图", "② 定标", "③ 取点",
]


class TargetList(QListWidget):
    def mousePressEvent(self, event):
        # Opening the identity menu should not activate another extraction target.
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
            return
        super().mousePressEvent(event)


class WorkbenchFlowBar(FlowGuideBar):
    step_clicked = Signal(int)   # 用户点击某步 → 请求跳转到该阶段

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # 三阶段展示，复用原有阶段路由。
        from PySide6.QtWidgets import QHBoxLayout

        layout = self.layout()
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(5)
        self.setObjectName('workbenchFlow')
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.hide()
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
        self.mode_label = QPushButton("智能辅助：读取中", self)
        self.refresh_colors(QApplication.palette().window().color().lightness() < 128)

    def refresh_colors(self, dark):
        self._flow_colors = (('#96edb8', '#ffffff', '#335c7b', '#c9d6e2') if dark else
                             ('#17613c', '#142c48', '#c9e4fb', '#43556a'))
        self.setStyleSheet('QFrame#workbenchFlow { background: %s; border: 1px solid %s; border-radius: 8px; }' % (
            ('#2d3540', '#a3b9cf') if dark else ('#edf2f8', '#56718a')))
        self.set_step(getattr(self, '_last_step', 1))

    def set_step(self, step: int) -> None:
        if len(self._labels) != len(WORKBENCH_STEPS):
            return super().set_step(step)  # 基类构造期间仍持有原四步控件。
        self._last_step = step
        step = 1 if step <= 2 else (2 if step <= 5 else 3)
        done, foreground, active, muted = self._flow_colors
        for index, label in enumerate(self._labels):
            order = index + 1
            if order < step:
                label.setText(f"✓{WORKBENCH_STEPS[index][1:]}")
                label.setStyleSheet(f"color: {done}; padding: 3px 6px;")
            elif order == step:
                label.setText(WORKBENCH_STEPS[index])
                label.setStyleSheet(
                    f"color: {foreground}; background: {active};"
                    "border-radius: 5px; padding: 3px 6px;")
            else:
                label.setText(WORKBENCH_STEPS[index])
                label.setStyleSheet(f"color: {muted}; padding: 3px 6px;")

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
            detail = "LLM / VLM 已开启，配置不完整。请点击顶部“设置项”。"
        else:
            text = "智能辅助：开"
            detail = "LLM / VLM 配置已就绪。"
            if config is not None and not config.get("v4.enhance", True):
                text = "智能辅助：自动复核关"
                detail += "自动视觉增强已关闭。"
        self.mode_label.setText(text)
        self.mode_label.setToolTip(detail + "\n点击打开设置项。\n开启表示允许任务使用模型，不代表已成功调用。\n" + audit.status_text(llm_enabled))


class WorkbenchWindow(QMainWindow):
    _llm_semantics_ready = Signal(object, dict)   # 后台 LLM 完成 → GUI 线程应用
    _bg_semantics_ready = Signal(object)          # 【事故修复】后台语义升级完成 → 刷新当前页
    _v4_analysis_ready = Signal(object, bool, str)      # 【V4】后台判型+分析+后处理完成
    _classify_fallback = Signal(object, object, object)  # 【V4】判型需人工兜底（target, holder, vlm 结果）
    _vlm_propose_done = Signal(object, object, str)     # 【Phase 2】VLM 补点完成
    _vlm_enhance_done = Signal(object, str, bool)       # 【A8 修复】注册后 VLM 增强完成（target, 消息, 是否有变更）
    _analysis_step_changed = Signal(object, str)         # origin task token, phase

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
        self._engine.table_structure_reviewer = self._review_table_structure
        # 【批2】engine 层 LLM 配置入口（图例/误差判型/参数域过滤用）
        self._engine._llm_config_provider = lambda: (
            dict(self._ctx.config.get("llm") or {})
            if (self._ctx.config.get("llm.enabled", False)) else None)
        self.project = WorkbenchProject(mode="SEMI_AUTO")
        self._engine._verify_config_provider=lambda:dict(self._ctx.config.get('llm_verify') or {})
        self._project_file_path: Optional[Path] = None
        self._autosave_suspended = 0
        self._navigation_depth = 0
        self._operation_status = OperationStatus(self)
        self._analysis_tokens = set()
        self._smart_operation_tokens = {}
        self._autosave = ProjectAutosave(self)
        self._saved_content_digest = None
        self._migration_copy = False
        self._audit = LLMAudit()
        self._active_target: Optional[ExtractionTarget] = None
        self._active_panel_index = 0
        self._selected_panel_id = None
        # 由 GUI 线程统一调度：先语义重分析，再自动 VLM；手动 VLM 使旧语义失效。
        self._bg_semantics_running: set[int] = set()
        self._vlm_jobs: dict[int, int] = {}
        self._vlm_epochs: dict[int, int] = {}
        self._pending_vlm_enhance: dict[int, tuple] = {}
        from app import APP_BUILD_DATE, APP_VERSION

        self.setWindowTitle(
            f"科研论文图表数据提取与人工校核工作台（{APP_VERSION}.{APP_BUILD_DATE}）")
        self.resize(1500, 950)
        self._build_ui()
        from app.gui.panel_reframe import PanelReframeNavigation
        self.panel_reframe = PanelReframeNavigation(self)
        self._operation_status.changed.connect(self._operation_text_changed)
        from app.gui.semantic_capture_controller import SemanticCaptureController
        self.semantic_capture = SemanticCaptureController(self)
        from app.gui.legend_units_controller import LegendUnitsController
        self.legend_units = LegendUnitsController(self)
        self.axis_page._history_project_provider = lambda: self.project
        self.points_page._history_project_provider = lambda: self.project
        from app.gui.panel_jobs import PanelJobs
        self._panel_jobs = PanelJobs(self)
        self._panel_jobs.finished.connect(self._on_panel_job_finished)
        self._panel_jobs.status_changed.connect(self._on_model_attempt_status)
        from app.gui.smart_calibration import SmartCalibrationJobs
        self._smart_calibration_jobs = SmartCalibrationJobs(self)
        self._smart_calibration_jobs.changed.connect(self._smart_calibration_changed)
        self._smart_calibration_jobs.review_ready.connect(self._review_smart_calibration)
        self.axis_page.smart_calibration_requested.connect(self._smart_calibration_requested)
        self.axis_page.view_existing_requested.connect(lambda: self._show_points('查看已有点和问题；未重新取点。'))
        self.axis_page.panel_analysis_requested.connect(self._calibrate_new_panel)
        self.axis_page.model_calibration_requested.connect(self._model_calibrate_requested)
        self.axis_page.layout_requested.connect(self._layout_requested)
        self.axis_page.region_edit_started.connect(self._axis_region_edit_started)
        self._attach_session_undo()
        self._refresh_ai_status()
        if document_path:
            self.open_document(Path(document_path))

    def _refresh_ai_status(self) -> None:
        self.flow.set_mode(bool(self._ctx.config.get("llm.enabled", True)),
                           self._audit, self._ctx.config)

    def nativeEvent(self, event_type, message):
        presentation = getattr(self, '_presentation', None)
        native = presentation.platform_window if presentation is not None else None
        if native is not None and native.is_maximize_hover(message):
            return True, 9  # HTMAXBUTTON lets Windows 11 display its Snap Layouts flyout.
        return super().nativeEvent(event_type, message)

    @property
    def _project_file_path(self) -> Optional[Path]:
        return self.__dict__.get("_project_file_path_value")

    @_project_file_path.setter
    def _project_file_path(self, value) -> None:
        # 打开、保存、恢复、自动保存、新建文档的每一处赋值都同步到标题栏。
        self.__dict__["_project_file_path_value"] = value
        presentation = getattr(self, "_presentation", None)
        if presentation is not None:
            presentation.show_project_file(value)

    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 5, 8, 5)
        root.setSpacing(6)
        self.flow = WorkbenchFlowBar()
        self.global_toolbar = QWidget()
        self.global_toolbar.setObjectName('globalToolbar')
        top = QGridLayout(self.global_toolbar)
        top.setContentsMargins(10, 4, 10, 4)
        top.setHorizontalSpacing(16)
        files = QWidget()
        file_tools = QHBoxLayout(files)
        file_tools.setContentsMargins(0, 0, 0, 0)
        file_tools.setSpacing(4)
        self.btn_open = QPushButton("打开…")
        self.btn_open.setToolTip("打开 PDF、Word 文献或已有工程。")
        self.btn_save = QPushButton("保存")
        self.btn_save.setToolTip("保存工程和本篇文献汇总表。右键可预览 Excel。")
        self.btn_save.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
        self.btn_save.addAction("预览 Excel…", self._preview_export_headers)
        self.btn_save_as = QPushButton("另存为…")
        self.btn_llm = QPushButton("设置项")
        self.btn_llm.setToolTip('智能辅助、模型连接与自动复核设置')
        file_tools.addWidget(self.btn_open)
        file_tools.addWidget(self.btn_save)
        file_tools.addWidget(self.btn_save_as)
        self.btn_reframe = QPushButton("确认取点范围")
        self.btn_reframe.setToolTip("在整幅目标图上重新框选当前子图，保留定标和数据。")
        self.btn_reframe.hide()
        file_tools.addWidget(self.btn_reframe)
        self.history_tools = QWidget()
        self.history_tools.setObjectName('historyTools')
        history = QHBoxLayout(self.history_tools)
        history.setContentsMargins(3, 2, 3, 2)
        history.setSpacing(2)
        from app.gui.undo_controls import UndoControls
        self._undo_controls = UndoControls(self, history)
        self.btn_undo = self._undo_controls.button
        self.btn_redo = self._undo_controls.redo_button
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.VLine)
        divider.setFixedHeight(16)
        history.addSpacing(5)
        history.addWidget(divider)
        history.addWidget(self.btn_llm)
        top.addWidget(files, 0, 0, Qt.AlignmentFlag.AlignLeft)
        top.addWidget(self.flow, 0, 1, Qt.AlignmentFlag.AlignCenter)
        top.addWidget(self.history_tools, 0, 2, Qt.AlignmentFlag.AlignRight)
        side_width = max(files.sizeHint().width(), self.history_tools.sizeHint().width())
        for column in (0, 2):
            top.setColumnMinimumWidth(column, side_width)
            top.setColumnStretch(column, 1)
        root.addWidget(self.global_toolbar)
        from app.gui.widgets.operation_wait_view import OperationWaitView
        self.operation_status = OperationWaitView(central, self._operation_status)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # 左：目标列表
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.addWidget(QLabel("提取目标"))
        self.target_list = TargetList()
        self.target_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.target_list.customContextMenuRequested.connect(self._target_identity_menu)
        # 【批次1b 布局重排】目标列表定标/取点时只用于切换——压到最窄
        self.target_list.setMaximumWidth(170)
        left_layout.addWidget(self.target_list)
        self.btn_back_doc = QPushButton("原文")
        self.btn_back_doc.hide()
        left_layout.addWidget(self.btn_back_doc)
        self.btn_del_target = QPushButton("删除当前子图 / 表")
        left_layout.addWidget(self.btn_del_target)
        self.btn_legend = QPushButton("补充图例")
        self.btn_legend.hide()
        left_layout.addWidget(self.btn_legend)
        self._left_panel = left          # 【批次1d】参考栏收起/展开用
        left.hide()
        splitter.addWidget(left)

        # 中：阶段显示（【UX 修复】定标/取点时左侧保留文献参考视图）
        from PySide6.QtWidgets import QSplitter as QSplit
        self.stage_splitter = QSplit(Qt.Orientation.Horizontal)
        self.doc_page = DocumentPage(self._engine)
        self.axis_page = AxisPage(self._engine, delete_panel=self._delete_panel_from_editor)
        self.points_page = PointsPage(self._engine)
        # 右侧堆叠：定标/取点切换
        from PySide6.QtWidgets import QStackedWidget
        self.stack = QStackedWidget()
        self.stack.addWidget(self.axis_page)
        self.stack.addWidget(self.points_page)
        from app.gui.pages.table_page import TablePage
        self.table_page = TablePage(self._engine, lambda: self.project)
        self.stack.addWidget(self.table_page)
        self.empty_page = EmptyChartPage()
        self.stack.addWidget(self.empty_page)
        self._chart_stage = "points"
        for page in (self.axis_page, self.points_page, self.table_page, self.empty_page):
            page.panel_selector.targets_provider = lambda: self.project.targets
            page.panel_selector.project_item_selected.connect(self._open_work_item)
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
        self._presentation = WorkbenchPresentation(self, self.flow.mode_label, history)
        self.setStatusBar(QStatusBar())
        self.autosave_status = QLabel()
        self.statusBar().addPermanentWidget(self.autosave_status)
        self.statusBar().showMessage("打开文献后框选图表，选择自动或人工取点")

        # 事件
        self.btn_open.clicked.connect(self._open_document_dialog)
        self.btn_save.clicked.connect(self._save_project)
        self.btn_save_as.clicked.connect(self._save_project_as)
        self.btn_llm.clicked.connect(self._llm_settings)
        self.btn_back_doc.clicked.connect(self._back_to_document)
        self.btn_legend.clicked.connect(self._start_legend_selection)
        self.doc_page.legend_selected.connect(self._on_legend_box)
        self.btn_del_target.clicked.connect(self._delete_target)
        self.doc_page.target_created.connect(self._on_manual_target)
        self.doc_page.auto_discover_requested.connect(self._on_auto_discover)
        self.target_list.currentItemChanged.connect(self._document_selection_changed)
        self.target_list.itemClicked.connect(self._target_list_clicked)
        self.target_list.itemDoubleClicked.connect(lambda item: self._open_target(self.target_list.row(item)))
        self.axis_page.confirmed.connect(self._axis_confirmed)
        self.points_page.confirmed.connect(self._points_confirmed)
        self.points_page.vlm_propose_requested.connect(self._on_vlm_propose_requested)
        self.points_page.reextract_requested.connect(self._reextract_current_panel)
        self.axis_page.recalculated.connect(self._refresh_problems)
        self.axis_page.recalculated.connect(self._axis_calibration_changed)
        self.points_page.data_changed.connect(self._points_changed)
        self.points_page.x_model_changed.connect(self._points_x_model_changed)
        self.axis_page.panel_switch_requested.connect(self._on_axis_panel_switch)
        self.axis_page.panel_ownership_requested.connect(self._repair_panel_ownership)
        self.axis_page.collection_region_committed.connect(self._activate_committed_collection)
        self.axis_page.collection_region_committed.connect(self._autosave.save)
        self.points_page.panel_switch_requested.connect(self._on_points_panel_switch)
        self.points_page.panel_delete_requested.connect(self._delete_panel_from_editor)
        self.problem_center.locate_requested.connect(self._locate_problem)
        self.flow.step_clicked.connect(self._goto_step)

    @before_navigation
    def _goto_step(self, step: int) -> None:
        """流程条点击跳转（带前置条件校验）。"""
        if not self._allow_axis_scope_change():
            return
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
        if self._active_target is None:
            self._select_panel(self.project.targets[0], 0)
        if self._active_target and self._active_target.kind == 'table' and step < 9:
            self._chart_stage = 'axis' if step in (3, 4, 5) else 'points'
            self._show_table(self._active_target)
            return
        if step in (3, 4, 5):
            self._enter_panel_stage()
            return
        if step in (6, 7, 8):
            panel = self._current_panel()
            if panel is None:
                self._show_points()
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
        if not self._confirm_leaving_project():
            return False
        imported = WorkbenchProject(document_path=str(path), source_document_name=path.name)
        try:
            self._load_project_document(imported)
        except TaskCancelled:
            self.statusBar().showMessage('已取消打开文献，保留当前工程。', 8000)
            return False
        except Exception as exc:
            QMessageBox.critical(self, "文档打开失败", str(exc))
            return False
        self.statusBar().showMessage(
            f"已打开 {path.name}（{self._document.page_count} 页）——第②步：框选目标或点「自动发现本页图表」")
        return True

    @suspend_autosave
    def _load_project_document(self, project, replacement=None, *, recover_tables=False):
        with self._busy(f"正在加载 {project.source_document_name or Path(project.document_path).name}"):
            return self._install_project_document(project, replacement, recover_tables)

    def _install_project_document(self, project, replacement, recover_tables=False):
        from copy import copy
        from app.tables.recovery import has_recoverable_tables, recover_table_snapshot
        cache = self._ctx.config.resolve_path(
            self._ctx.config.get("tasks.work_root", "tasks")) / ".project_resources"
        internal = data_step(materialize_project_source, project, cache, replacement)
        previous = self._document
        staged = copy(self._engine)
        staged.document = None
        staged._paper_labels = {}
        errors = []
        try:
            document = data_step(staged.load_document, internal)
            if project.rendered_pdf_bytes is None:
                project.rendered_pdf_bytes = data_step(document.rendered_pdf_snapshot)
            if recover_tables and has_recoverable_tables(project):
                errors, tables, history = data_step(interruptible_call, recover_table_snapshot, project)
                for target in project.targets:
                    if target.target_id in tables:
                        target.table_cells, target.table_header_rows = tables[target.target_id]
                project.operation_history = history
                project._history_count = -1
            if recover_tables:
                from app.workbench.panel_reframe import pending_reframe_scope
                from app.workbench.printed_conditions import prepare_printed_conditions, prepare_point_origins
                from app.workbench.panel_identity import needs_open_review
                from app.workbench.collection_history import discard_inherited_warnings
                project._opening_reframe_scope = data_step(pending_reframe_scope, project, staged)
                data_step(prepare_printed_conditions,project)
                prepare_point_origins(project)
                discard_inherited_warnings(project)
                for target in project.targets:
                    if needs_open_review(project,target):
                        try:
                            changed = staged.reconcile_panel_ownership(project,target,compute=data_step,actor="system")
                            if changed:
                                logger.info('原件恢复 子图归属 target=%s changed=%s',target.target_id,list(changed))
                        except (ValueError,RuntimeError,OSError,ImportError) as exc:
                            errors.append(f'{display_identity(target)}：子图归属待核对（{exc}）')
                from app.workbench.calibration_recovery import review_saved_calibration
                from app.workbench.saved_bar_evidence import repair_saved_bars
                from app.workbench.saved_axis_unit import recover_printed_axis_units
                for index,target in enumerate(project.targets):
                    if target.kind!='chart' or not target.panels:
                        continue
                    # A missing OCR resource or damaged drawing may prevent optional
                    # recovery. It must not prevent opening the saved measurements.
                    candidate = copy(target)
                    candidate.panels = deepcopy(target.panels)
                    candidate.figure_schema = deepcopy(target.figure_schema)
                    local_project = copy(project)
                    local_project.targets = [candidate]
                    try:
                        bars = data_step(repair_saved_bars,staged,candidate,project=local_project)
                        units = data_step(recover_printed_axis_units,staged,local_project,candidate)
                        checks = data_step(review_saved_calibration,staged,local_project,auto_titles=True)
                    except (ValueError,RuntimeError,OSError,ImportError) as exc:
                        logger.warning('原件恢复 可选原图核验未完成 target=%s: %s',target.target_id,exc)
                        errors.append(f'{display_identity(target)}：原图证据待核，已保留工程记录。')
                        continue
                    if bars or units or checks or candidate.to_dict()!=target.to_dict():
                        details=dict(target_id=target.target_id,bars=bars,units=units,review=checks)
                        with transaction(project,'chart.printed.recover','system',details):
                            project.targets[index] = candidate
                        if bars:
                            logger.info('原件恢复 柱体证据 target=%s entries=%d',target.target_id,bars)
                        if checks:
                            logger.info('原件恢复 定标与端点证据 updated=%d',checks)
            thumbnails = data_step(self.doc_page.prepare_thumbnails, document)
            first_page = data_step(document.render_page, 1, self.doc_page._view_dpi)
            begin_commit()
        except BaseException:
            if staged.document is not None:
                staged.document.close()
            raise
        finally:
            project.__dict__.pop('_opening_reframe_scope', None)
        self._dismiss_analysis_banner()
        self._operation_status.cancel_all('工程已切换')
        self._smart_operation_tokens.clear()
        self._autosave.last_view = None
        self._engine.document = self._document = document
        self._engine._paper_labels = staged._paper_labels
        self._engine.caption_registry = staged.caption_registry
        self._engine.highlight_texts = staged.highlight_texts
        if previous is not None:
            previous.close()
        previous_session = getattr(self.project, '_session_undo', None)
        if previous_session is not None:
            previous_session.close()
        self.project = project
        self._audit = LLMAudit()
        start_history(self.project, "new_document")
        self._project_file_path = None
        self._saved_content_digest = None
        self._migration_copy = False
        self._active_target = None
        self._active_panel_index = 0
        self._selected_panel_id = None
        self.panel_reframe.reset()
        self._attach_session_undo()
        self._refresh_target_list()
        self._refresh_problems()
        saved_views = project.view_state.get("image_views", {})
        view_states = deepcopy(saved_views) if isinstance(saved_views, dict) else {}
        self.axis_page.image_view.bind_view_states(view_states)
        self.points_page.image_view.bind_view_states(view_states)
        self.doc_page.load_document(self._document, view_states=view_states, thumbnails=thumbnails, first_page=first_page)
        self._switch_stage("document")
        self.flow.set_step(1)
        return errors

    def _open_document_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "打开文献或工程", "", "文献、表格图片或工程 (*.pdf *.docx *.png *.jpg *.jpeg *.tif *.tiff *.bmp *.sfeproj)")
        if Path(path).suffix.lower() == '.sfeproj':
            self.load_project_file(path)
        elif path:
            self.open_document(Path(path))

    def _attach_session_undo(self):
        from app.workbench.session_undo import SessionUndo
        SessionUndo(self.project, self._undo_context, self._update_undo_controls)
        self._update_undo_controls()

    def _current_stage(self):
        if self.stack.isHidden():
            return 'document'
        return {self.axis_page: 'axis', self.points_page: 'points',
                self.table_page: 'table', self.empty_page: self._chart_stage}[self.stack.currentWidget()]

    def _undo_context(self):
        origin = self.panel_reframe.origin
        if origin and self.axis_page.is_panel_reframing():
            return deepcopy(origin)
        stage = self._current_stage()
        panel = self._current_panel()
        return {'stage': stage, 'target_id': self._active_target.target_id if self._active_target else '',
                'panel_id': panel.panel_id if panel else '', 'page': self.doc_page._current_page,
                'axis_tab': self.axis_page.tabs.currentIndex(), 'position': capture_position(self, stage)}

    @suspend_autosave
    def _restore_undo_context(self, context):
        self.panel_reframe.reset()
        target = next((t for t in self.project.targets if t.target_id == context.get('target_id')), None)
        panel = next((p for p in target.panels if p.panel_id == context.get('panel_id')), None) if target else None
        touched = self.project._session_undo.last_touched
        for item in self.project.targets:
            if item.target_id in touched:
                panel_ids = touched[item.target_id]
                if panel_ids is None:
                    self._retire_target_jobs(item)
                for affected in item.panels:
                    if panel_ids is None or affected.panel_id in panel_ids:
                        affected._range_epoch = getattr(affected, '_range_epoch', 0) + 1
                        self._panel_jobs.invalidate(item, affected)
                        smart = self._smart_calibration_jobs.jobs.get(id(item))
                        if smart is not None and smart.panel_id == affected.panel_id:
                            self._smart_calibration_jobs.cancel(item)
                        affected._extract_revision = getattr(affected, '_extract_revision', 0) + 1
        keep_deleting = (panel is not None and self.stack.currentWidget() is self.points_page
                         and self.points_page._panel is panel and self.points_page.btn_delete.isChecked())
        followup = getattr(self, '_panel_followup', None)
        if followup is not None:
            followup.close()
        self._active_target = target
        self._active_panel_index = target.panels.index(panel) if panel is not None else 0
        self._selected_panel_id = panel.panel_id if panel else None
        self._refresh_target_list()
        stage = context.get('stage', 'document')
        if target is None or (target.kind != 'table' and target.panels and panel is None):
            stage = 'document'
        elif stage != 'document' and target.kind == 'table':
            stage = 'table'
        if self._document:
            self.doc_page._goto(target.page_no if target else context.get('page', 1), keep_zoom=True)
        self._switch_stage(stage)
        if stage == 'table':
            self._show_table(target)
        elif stage == 'axis':
            if panel is not None:
                self.axis_page.load_panel(target, panel, restore_snapshot=True)
                self.axis_page.tabs.setCurrentIndex(context.get('axis_tab', 0))
            self.flow.set_step(4)
        elif stage == 'points':
            if panel is not None:
                self.points_page.load_panel(target, panel)
            if keep_deleting:
                self.points_page.btn_delete.setChecked(True)
            self.flow.set_step(6)
        else:
            self.flow.set_step(2 if self._document else 1)
        restore_position(self, stage, context.get('position', {}))
        self.semantic_capture.recover_pending()
        self._refresh_problems()

    @before_navigation
    def _back_to_document(self) -> None:
        if not self._allow_axis_scope_change():
            return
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
        if self._automatic_stopped(target):
            return False
        import threading
        from copy import copy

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
        panel = self._current_panel() if target is self._active_target else None
        if target.kind == 'table' or not panel:
            return False
        key = id(target)
        if self._vlm_jobs.get(key, 0):
            return False
        if key in self._bg_semantics_running:
            return True
        epoch = self._vlm_epochs.get(key, 0)
        project, document = self.project, self._document
        candidate = prepare_candidate(project, target, llm_cfg, panel_id=panel.panel_id)
        detached_panel = next(p for p in candidate.panels if p.panel_id == panel.panel_id)
        # Keep the full figure available for reading; give the domain classifier
        # only the receiver and a private list of figure-wide suggestions.
        view = copy(candidate)
        view.panels = [detached_panel]
        view.non_metric_series = list(candidate.non_metric_series)
        if self._semantic_has_manual_results(view):
            return False
        snapshot = candidate._history_job['before']
        calibration_dependencies = candidate._history_job['calibration_dependencies']
        engine = copy(self._engine)
        engine._llm_config_provider = lambda: llm_cfg
        edit = PendingEdit(project, "semantic.apply", followup=True)
        candidate._operation_token = self._begin_automatic_task('后台语义核对', target, panel)
        def cancel_background():
            self._bg_semantics_running.discard(key)
            edit.finish()
        self._operation_status.set_cancel(candidate._operation_token, cancel_background)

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
                flt, _ = self._build_semantic_injections(llm_cfg, rep, sink)
                if flt is None:
                    raise ValueError("语义预处理未启用")
                # 两种词源都检查：位图 PDF 的文本层可能只有图注。
                sources = [
                    _items_to_text(engine._ocr_page(image, candidate.page_no)),
                    engine._pdf_text_items(
                        candidate, 0, 0, image.shape[1], image.shape[0]),
                ]
                changed = False
                from app.models.schemas import BBox
                receiver = BBox(*detached_panel.bbox_analysis)
                for items in sources:
                    items = [item for item in items if receiver.contains(item.bbox.center)]
                    if items:
                        fixed = flt(items)
                        changed |= (Counter((i.text, i.bbox) for i in fixed) !=
                                    Counter((i.text, i.bbox) for i in items))
                # Whole-figure reanalysis would generate new panel/axis identities.
                # Keep OCR corrections as local evidence for the existing unit.
                engine._metric_domain_filter(detached_panel, view)
                if changed or sink:
                    detached_panel.collection['semantic_report'] = rep.to_dict()
                    detached_panel.warnings.extend(sink)
                failed = rep.summary["failed"]
                message = '当前子图语义核对完成'
                if failed:
                    message += "；部分语义任务未生效，保留对应规则结果"
                self._bg_semantics_ready.emit({
                    "target": target, "candidate": candidate, "snapshot": snapshot,
                    "project": project, "document": document, "message": message, "pending_edit": edit,
                    "vlm_epoch": epoch, "model": safe_model_config(llm_cfg),
                    "calibration_dependencies": calibration_dependencies,
                })
            except Exception as exc:
                # 错误提示也回到 GUI 线程；副本失败不改变原目标。
                self._bg_semantics_ready.emit({
                    "target": target, "candidate": candidate, "snapshot": snapshot,
                    "project": project, "document": document, "pending_edit": edit,
                    "error": type(exc).__name__,
                    "vlm_epoch": epoch, "model": safe_model_config(llm_cfg),
                    "calibration_dependencies": calibration_dependencies,
                    "message": f"LLM 语义升级未生效（{str(exc)[:60]}），保持规则结果",
                })

        self.statusBar().showMessage("LLM 语义后台分析中（不阻塞操作）…", 4000)
        self._bg_semantics_running.add(key)
        try:
            threading.Thread(target=self._operation_status.worker(candidate._operation_token, _worker), daemon=True).start()
        except Exception:
            self._bg_semantics_running.discard(key)
            edit.finish()
            self._operation_status.finish(candidate._operation_token, "未启动")
            return False
        return True

    @staticmethod
    def _semantic_has_manual_results(target) -> bool:
        from app.workbench.models import ReviewState
        from app.workbench.calibration_adoption import adopted
        if any(adopted(panel) for panel in target.panels):return True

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

    @finish_candidate_task
    def _on_bg_semantics_ready(self, result) -> None:
        """GUI 线程：同工程、同文档、同目标且值未改变才提交副本。"""
        edit = result.get("pending_edit")
        with edit.completing() if edit else nullcontext(True) as live:
            if live:
                self._apply_bg_semantics(result)
            else:
                self._bg_semantics_running.discard(id(result["target"]))

    def _apply_bg_semantics(self, result):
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
                    target.to_dict() != result["snapshot"]):
                outcome = "discarded_conflict"
                self.statusBar().showMessage(
                    "目标数据已更新，已跳过后台语义替换，保留当前修改", 8000)
                return
            candidate = result["candidate"]
            from app.workbench.calibration_adoption import dependencies_valid,background_allowed
            if (not dependencies_valid(self.project,target,result.get('calibration_dependencies'))
                    or candidate is not None and not background_allowed(target,candidate)):
                outcome='discarded_calibration_authority'
                return
            self.statusBar().showMessage(result["message"], 6000)
            if candidate is None or candidate.to_dict() == result["snapshot"]:
                outcome = "failed" if candidate is None else "unchanged"
                return
            applied = commit_candidate(self.project, candidate, 'semantic.apply', {'message': result['message']})
            if applied is None:
                outcome = 'discarded_scope_or_authority'
                self.statusBar().showMessage('后台候选已过期或超出当前子图，原结果保留。', 8000)
                return
            outcome = 'applied'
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

    @staticmethod
    def _automatic_stopped(target):
        control = getattr(target, '_automatic_control', None)
        return target.extraction_mode == 'manual' or (control is not None and control.stopped.is_set())

    def _begin_automatic_task(self, name, target, panel=None):
        control = getattr(target, '_automatic_control', None)
        if control is None:
            control = target._automatic_control = TaskControl()
        return self._operation_status.begin(name, target, panel, exclusive=False, control=control)

    def _stop_automatic_tasks(self, target):
        control = getattr(target, '_automatic_control', None)
        if control is None:
            control = target._automatic_control = TaskControl()
        control.cancel()
        target._legend_units_auto_requested = False
        self._pending_vlm_enhance.pop(id(target), None)
        for key, task in tuple(self._operation_status.tasks.items()):
            if task.control is control:
                self._operation_status.cancel(key)

    def _cancel_metadata(self, target, candidate):
        candidate._pending_edit.finish()
        target._semantic_jobs_pending = max(0, getattr(target, '_semantic_jobs_pending', 0) - 1)

    def _finish_vlm_job(self, target) -> None:
        key = id(target)
        remaining = self._vlm_jobs.get(key, 0) - 1
        if remaining > 0:
            self._vlm_jobs[key] = remaining
        else:
            self._vlm_jobs.pop(key, None)

    def _release_candidate_vlm(self, candidate):
        if getattr(candidate, '_vlm_released', False):
            return
        candidate._vlm_released = True
        original = getattr(candidate, '_history_job', {}).get('target', candidate)
        self._finish_vlm_job(original)

    def _start_pending_vlm_enhance(self, target) -> None:
        """语义结果已提交/放弃后，才允许自动 VLM 持有当前 panels。"""
        if (self._automatic_stopped(target) or
                (target.panels and all(p.collection.get('unresolved_multi_panel') for p in target.panels))):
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
        panel = self._current_panel() if self._active_target is target else None
        if panel is None:
            return
        self._begin_vlm_job(target)
        candidate = prepare_candidate(self.project, target, cfg, panel_id=panel.panel_id)
        candidate._operation_token = self._begin_automatic_task('智能取点增强', target, panel)
        candidate._pending_edit = PendingEdit(project, "vlm.enhance", followup=True)
        def cancel_enhance():
            self._release_candidate_vlm(candidate)
            candidate._pending_edit.finish()
        self._operation_status.set_cancel(candidate._operation_token, cancel_enhance)
        try:
            threading.Thread(target=self._operation_status.worker(candidate._operation_token,
                             self._v4_enhance_worker, candidate, cfg), daemon=True).start()
        except Exception:
            self._finish_vlm_job(target)
            candidate._pending_edit.finish()
            self._operation_status.finish(candidate._operation_token, "未启动")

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
                target.continue_table_from = ''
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
            target.continue_table_from = ''
            self.doc_page._last_table_target_id = target.target_id
            self.statusBar().showMessage(f"表格合并失败（{exc}）——本段按独立表格保留", 6000)

    def _on_manual_target(self, target: ExtractionTarget) -> None:
        """人工框选入口（第四节：只处理框选区域，不做整页自动发现）。"""
        if target.extraction_mode == "manual":
            try:
                self._engine.initialize_manual_target(target)
                if getattr(target, '_confirmed_kind', None):
                    target.panels[0].calibration_mode = 'manual'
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
        self._stop_automatic_tasks(target)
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
            self._stop_automatic_tasks(target)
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
        try:
            with self._busy("正在自动发现本页图表"):
                targets = self._engine.auto_discover(page_no)
        except TaskCancelled:
            return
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

        target._history_project = self.project
        target._history_engine = self._engine
        target._history_stages = []
        target._registration_edit = PendingEdit(self.project, "target.select")
        checkpoint(self.project, "target.select", "human" if manual else "algorithm",
                   {"input": deepcopy(target.to_dict())}, force=True)
        token = self._begin_automatic_task("自动分析图表", target)
        target._analysis_token = token
        self._analysis_tokens.add(token)
        def cancel_analysis():
            self._analysis_tokens.discard(token)
            target._registration_edit.finish()
        self._operation_status.set_cancel(token, cancel_analysis)
        self._operation_status.phase(token, "正在识别目标类型…")

        try:
            threading.Thread(target=self._operation_status.worker(token, self._v4_analysis_worker, target, manual),
                             daemon=True).start()
        except Exception:
            self._finish_analysis(token, "未启动")
            target._registration_edit.finish()
            raise

    def _update_banner(self, token, text: str) -> None:
        self._operation_status.phase(token, text)

    def _operation_text_changed(self, text):
        self.operation_status.setText(text)
        self.statusBar().showMessage(text)
        self._refresh_operation_controls()

    def _refresh_operation_controls(self):
        if not hasattr(self, 'axis_page'):
            return
        for widget, enabled in getattr(self, '_operation_disabled', {}).items():
            widget.setEnabled(enabled)
        self._operation_disabled = {}
        if self.axis_page._panel is not None:
            self.axis_page.refresh_model_calibration_status()
        self.points_page._update_vlm_button()
        target, panel = self._active_target, self._current_panel()
        self._update_reframe_controls()
        groups = []
        if (self.points_page._panel is panel and panel is not None
                and getattr(self.points_page, "calibration_pending", False)):
            groups.append((self.points_page, ('chk_manual', 'btn_add', 'btn_add_error', 'btn_confirm',
                           'btn_delete', 'btn_vlm', 'btn_reextract', 'bar_review', 'image_view', 'table')))
        if self._operation_status.is_busy(target, panel):
            groups.extend(((self.axis_page, ('btn_model_calibrate','btn_ocr','btn_axis','btn_add_tick','chk_manual','btn_confirm','btn_panel','btn_new_panel','image_view','tabs')),
                           (self.points_page, ('btn_vlm', 'btn_add', 'btn_add_error', 'btn_delete_panel',
                                               'btn_reextract', 'chk_labels', 'btn_confirm', 'bar_review_toggle',
                                               'bar_review', 'image_view', 'table'))))
        for page, names in groups:
            for name in names:
                widget = getattr(page, name, None)
                if widget is not None and widget not in self._operation_disabled:
                    self._operation_disabled[widget] = widget.isEnabled()
                    widget.setEnabled(False)

    def _review_smart_calibration(self, target, edit):
        if self._smart_calibration_jobs.jobs.get(id(target)) is not edit:
            return
        token = self._smart_operation_tokens.get(id(target))
        self._operation_status.phase(token, '复核完成，等待选择是否采用')
        panel = next((p for p in target.panels if p.panel_id == edit.panel_id), None)
        if (panel is None or not edit.valid() or target is not self._active_target
                or panel is not self._current_panel()):
            self._smart_calibration_jobs.cancel(target)
            return
        try:
            summary = edit.adoption_summary()
        except ValueError as exc:
            self._smart_calibration_jobs.cancel(target, f'智能定标停止：{exc}')
            return
        box = QMessageBox(self)
        box.setWindowTitle('采用当前子图智能定标？')
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f'{display_identity(target)} · 子图 {panel.label}\n{summary}\n'
                    '采用后请对照原图核对。保留点位和系列，不自动取点，可撤回、重做。')
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.No)
        reframe = box.addButton('确认取点范围', QMessageBox.ActionRole)
        reframe.setEnabled(target is self._active_target and panel is self._current_panel())
        box.exec()
        clicked = box.clickedButton()
        if self._smart_calibration_jobs.jobs.get(id(target)) is not edit:
            return
        try:
            if (target is not self._active_target or panel is not self._current_panel()
                    or not edit.valid()):
                self._smart_calibration_jobs.cancel(target, '智能定标候选已过期，未修改当前数据。')
            elif clicked is reframe:
                self._smart_calibration_jobs.cancel(target)
                if target is self._active_target and panel is self._current_panel():
                    self.panel_reframe.request()
            elif clicked is box.button(QMessageBox.Yes):
                if not self._smart_calibration_jobs.adopt(edit):
                    self.statusBar().showMessage('智能定标候选已过期，未修改当前数据。', 10000)
            else:
                self._smart_calibration_jobs.cancel(target)
        except ValueError as exc:
            self._smart_calibration_jobs.cancel(target)
            self.statusBar().showMessage(f'智能定标未采用：{exc}；已有数据保留。', 10000)
        finally:
            if token is not None and self._smart_operation_tokens.get(id(target)) is token:
                self._operation_status.finish(self._smart_operation_tokens.pop(id(target)),
                                              '已结束', '其他子图未修改')

    def _busy(self, message: str, *, cancel_for_range=False):
        """Register a synchronous operation before freezing its input state."""
        from contextlib import contextmanager

        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        @contextmanager
        def _ctx(win):
            token = win._operation_status.begin(message, win._active_target, win._current_panel(),
                                                exclusive=False, synchronous=True)
            win._operation_status.tasks[token].cancel_for_range = cancel_for_range
            win._operation_status.phase(token, '正在处理，请稍候')
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            win.statusBar().showMessage(f"⏳ {message}…", 30000)
            try:
                with win._operation_status.tasks[token].control.active(), task_feedback(
                        win.operation_status.repaint_if_due, win.operation_status.run_work):
                    yield
                    progress_checkpoint()
            except TaskCancelled:
                win._operation_status.finish(token, '已取消')
                raise
            except Exception:
                win._operation_status.finish(token, '失败', '请查看错误提示')
                raise
            else:
                win._operation_status.finish(token, '完成')
            finally:
                QApplication.restoreOverrideCursor()

        return _ctx(self)

    def _finish_analysis(self, token, outcome, detail=''):
        if token in self._analysis_tokens:
            self._analysis_tokens.remove(token)
            self._operation_status.finish(token, outcome, detail)

    def _dismiss_analysis_banner(self) -> None:
        for token in tuple(self._analysis_tokens):
            self._operation_status.cancel(token)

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

    def _review_table_structure(self, image, tokens, issues):
        from app.tables.structure_review import review_structure

        return review_structure(image, tokens, issues, self._v4_llm_cfg())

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
            token = getattr(target, "_analysis_token", None)
            confirmed = getattr(target, '_confirmed_kind', None)
            classification_cache = dict(project.vlm_cache)
            previous_cache_keys = set(classification_cache)
            if confirmed:
                result = dict(kind=target.kind, chart_type='table' if target.kind == 'table' else 'unknown',
                              no_split=target.no_split, table_truncated='true' if confirmed == 'table_cont' else 'na',
                              source='manual', confidence=1.0, evidence=['人工已确认类型和编号'])
                if target.kind == 'chart' and llm_cfg:
                    self._analysis_step_changed.emit(token, '正在识别图形细类和子图结构…')
                    try:
                        hint = classify_target(target, self._render_classify_image(target), llm_cfg,
                                               project_cache=classification_cache)
                    except Exception:
                        hint = {}
                    if hint.get('source') in ('rule', 'vlm') and hint.get('kind') == 'chart':
                        result.update(chart_type=hint.get('chart_type') or 'unknown',
                                      no_split=target.no_split or bool(hint.get('no_split')),
                                      is_multi_panel=bool(hint.get('is_multi_panel')),
                                      subtype_evidence=hint)
            else:
                self._analysis_step_changed.emit(token, "正在识别目标类型…")
                png = self._render_classify_image(target)
                try:
                    result = classify_target(target, png, llm_cfg, project_cache=classification_cache)
                except Exception:
                    result = {"kind": "chart", "chart_type": "unknown",
                              "is_multi_panel": False, "no_split": False,
                              "table_truncated": "na", "confidence": 0,
                              "source": "fallback", "evidence": [],
                              "reason": "判型异常，默认图"}
            check_stop()
            target._classification_cache = {k: classification_cache[k] for k in classification_cache.keys() - previous_cache_keys}
            if result.get("source") == "fallback":
                import threading
                holder = {"event": threading.Event(), "kind": None}
                self._classify_fallback.emit(target, holder, result)
                import time
                deadline = time.monotonic() + 30
                while not holder["event"].wait(.05) and time.monotonic() < deadline:
                    check_stop()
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
                    target._continuation_requested = True
            except Exception:
                logger.exception("判型应用失败（保持默认 chart）")

            self._analysis_step_changed.emit(token, "正在识别表格行列并逐格核对…" if target.kind == "table" else "正在分析图表…")
            check_stop()
            engine_error = ''
            try:
                from app.workbench.isolated_analysis import isolated_crop
                processed, _ = isolated_crop(self._engine, target, 'analysis')
                if not processed:
                    self._engine.analyze_target(target)
                stages.append({"stage": "engine", "result": deepcopy(target.to_dict())})
                if not confirmed:
                    self._maybe_retype_once(target, result.get('source'))
            except Exception as exc:
                from app.vlm.axis_evidence import safe_text
                engine_error = safe_text(exc) or type(exc).__name__
                if isinstance(exc,TaskCancelled):
                    raise
                logger.exception("引擎分析失败")
                stages.append({"stage": "engine", "outcome": "failed",
                               "error": type(exc).__name__, "detail": engine_error, "result": deepcopy(target.to_dict())})
                # 不抛——继续走后处理（可能 partial 结果）

            self._analysis_step_changed.emit(token, "正在清理和校验…")
            check_stop()
            try:
                summary = post_process_target(target, engine=self._engine)
                stages.append({"stage": "post_process", "result": deepcopy(target.to_dict())})
            except Exception as exc:
                stages.append({"stage": "post_process", "outcome": "failed",
                               "error": type(exc).__name__, "result": deepcopy(target.to_dict())})
                if isinstance(exc,TaskCancelled):
                    raise
                summary = "后处理跳过（异常）"
            if target.kind == 'chart':
                if engine_error:
                    summary = f'图表解析失败。{engine_error}'
                else:
                    count = sum(len(series.points) for panel in target.panels for series in panel.series)
                    summary = f'图表分析返回 {count} 个候选点。{summary}'
        except TaskCancelled:
            summary = "已取消图表分析"
            stages.append({"stage":"analysis","outcome":"cancelled"})
            logger.info("图表分析已取消 target=%s",target.target_id)
        except Exception as exc:
            from app.vlm.axis_evidence import safe_text
            reason = safe_text(exc) or type(exc).__name__
            summary = f"分析异常：{reason}"
            stages.append({"stage": "analysis", "outcome": "failed", "error": type(exc).__name__,
                           "detail": reason})
            logger.exception("V4 worker 顶层异常")
        finally:
            # 无论什么情况都必须发信号回 GUI——绝不卡死在 worker 里
            if not self._automatic_stopped(target):
                self._v4_analysis_ready.emit(target, manual, summary)

    def _v4_enhance_worker(self, target: ExtractionTarget, llm_cfg: dict) -> None:
        """注册后的缺轴/零点救援，保留时间预算；已有点不作模型复核。"""
        if target.extraction_mode == "manual":
            return
        import time as _time

        deadline = _time.monotonic() + self._VLM_ENHANCE_BUDGET_S
        notes: list[str] = []
        cache = getattr(target, "_history_job", {}).get("cache", self.project.vlm_cache)
        try:
            from app.vlm.propose import axis_ticks_rescue, propose_for_panel

            owner = target._history_job['panel_id']
            panels = [p for p in target.panels if p.panel_id == owner]
            for panel in panels:
                from app.workbench.calibration_adoption import adopted,protected_axis
                if panel.collection.get('unresolved_multi_panel'):
                    continue
                if adopted(panel) or any(protected_axis(g) for g in panel.axis_groups):continue
                if _time.monotonic() > deadline:
                    notes.append("VLM 增强时间预算耗尽，剩余子图跳过"
                                 "——可用「VLM 补点」手动触发")
                    break
                needs_rescue = all(
                    len([t for t in (g.ticks if g else [])
                         if t.value is not None]) < 2
                    for g in panel.axis_groups) or not panel.axis_groups
                if needs_rescue:
                    self._analysis_step_changed.emit(getattr(target, "_operation_token", None),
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
                for panel in panels:
                    if adopted(panel) or panel.collection.get('unresolved_multi_panel'):continue
                    if _time.monotonic() > deadline:
                        break
                    if not panel.collection.get('points_user_emptied') and not any(s.points for s in panel.series):
                        self._analysis_step_changed.emit(getattr(target, "_operation_token", None),
                            f"正在补充子图 {panel.label or '?'} 的数据点…")
                        try:
                            note = propose_for_panel(
                                target, panel, self._engine, llm_cfg,
                                cache)
                            if note:
                                notes.append(note)
                        except Exception:
                            pass
            # Existing points are inspected by the user. No background model moves/deletions.
        except ImportError:
            pass    # VLM 模块不可用，跳过
        except Exception:
            logger.exception("VLM 增强后台任务异常（不影响已注册数据）")
        finally:
            try:
                self._vlm_enhance_done.emit(target, "；".join(notes), bool(notes))
            except RuntimeError:
                pass    # 窗口已销毁（关闭/测试竞态）——无处刷新，静默收尾

    @finish_candidate_task
    def _on_vlm_enhance_done(self, target: ExtractionTarget, message: str,
                             changed: bool) -> None:
        """GUI 线程：增强完成——有变更才刷新当前页（不打断用户其它操作）。"""
        original = getattr(target, "_history_job", {}).get("target", target)
        self._release_candidate_vlm(target)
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
        if panel.collection.get('unresolved_multi_panel'):
            self.statusBar().showMessage("当前范围包含多个坐标系，请先在定标页框选单个子图。", 6000)
            return
        if target.extraction_mode == "manual" or panel.point_mode == 'manual':
            self.statusBar().showMessage("当前目标使用人工取点，请使用图上添加点或补充误差", 6000)
            return
        import threading

        llm_cfg = self._v4_llm_cfg()
        from app.vlm.bar_proposals import is_bar_panel
        bar = is_bar_panel(target, panel)
        if not llm_cfg and not bar:
            self.statusBar().showMessage(
                "VLM 补点需要先在「LLM 设置」配置并启用（可选功能）", 6000)
            return
        token = self._operation_status.begin('智能补点', target, panel)
        if token is None:
            return
        self._begin_vlm_job(target)
        candidate = prepare_candidate(self.project, target, llm_cfg, panel_id=panel.panel_id)
        candidate._operation_token = token
        def cancel_proposal():
            self._release_candidate_vlm(candidate)
            candidate._pending_edit.finish()
            self._operation_status.finish(token, '取消', '已有数据保留；迟到结果不写入')
        candidate._pending_edit = PendingEdit(self.project, "vlm.propose", cancel=cancel_proposal)
        self._operation_status.set_cancel(token, cancel_proposal)
        from app.workbench.smart_calibration import smart_state
        from app.workbench.calibration_adoption import adopted
        if smart_state(panel) or adopted(panel):
            candidate._history_job['smart_points_panel'] = panel.panel_id
        candidate_panel = next(p for p in candidate.panels if p.panel_id == panel.panel_id)
        cache = candidate._history_job["cache"]

        def _worker():
            try:
                from app.vlm.propose import axis_ticks_rescue, propose_for_panel
                from app.workbench.calibration_adoption import adopted,protected_axis
                if llm_cfg and not bar and not adopted(candidate_panel) and not any(protected_axis(g) for g in candidate_panel.axis_groups):
                    axis_ticks_rescue(candidate, candidate_panel, self._engine, llm_cfg,cache)
                note = propose_for_panel(candidate, candidate_panel, self._engine, llm_cfg,
                                         cache, chart_hint="bar" if bar else "", explicit=True)
                if any(s.points for s in candidate_panel.series):
                    candidate_panel.collection.pop('points_user_emptied', None)
                self._vlm_propose_done.emit(candidate, candidate_panel,
                                            note or "智能补点未取得可用点位，请检查问题中心或在原图上补数据点。")
            except Exception as exc:
                self._vlm_propose_done.emit(candidate, candidate_panel, f"VLM 补点失败：{exc}")

        self.statusBar().showMessage("正在核对当前子图的数据点…", 6000)
        try:
            threading.Thread(target=self._operation_status.worker(token, _worker), daemon=True).start()
        except Exception:
            self._release_candidate_vlm(candidate)
            candidate._pending_edit.finish()
            self._operation_status.finish(token, '未启动', '智能补点线程启动失败；已有数据保留')
            raise

    @finish_candidate_task
    def _on_vlm_propose_done(self, target, panel, message: str) -> None:
        """GUI 线程：补点完成刷新取点页（仍是当前目标/panel 才刷）。"""
        original = getattr(target, "_history_job", {}).get("target", target)
        self._release_candidate_vlm(target)
        token = getattr(target, '_operation_token', None)
        if message.startswith("VLM 补点失败：") and getattr(target, '_pending_edit', None):
            target._pending_edit.finish()
            self._operation_status.finish(token, '失败', message)
            self._start_pending_vlm_enhance(original)
            return
        if getattr(target, '_history_job', {}).get('smart_points_panel'):
            from app.workbench.smart_calibration import commit_smart_points
            target = commit_smart_points(self.project, target)
        else:
            target = self._commit_background_candidate(target, "vlm.propose", {"trigger": "human", "message": message},
                                      reject_reason="discarded_manual" if original.extraction_mode == "manual" else None)
        self._start_pending_vlm_enhance(original)
        if target is None:
            self._operation_status.finish(token, '结果已过期', '工程或子图已更改，补点结果未写入。')
            return
        if target is not getattr(self, "_active_target", None):
            return
        current = self._current_panel()
        if current is not None and current.panel_id == panel.panel_id:
            panel = current
            self.points_page.load_panel(target, panel)
        self._refresh_problems()
        self.statusBar().showMessage(message, 8000)

    def _maybe_retype_once(self, target: ExtractionTarget, classification_source=None) -> None:
        """Keep legacy chart recovery isolated from tentative table measurements."""
        if any(p.collection.get('unresolved_multi_panel') for p in target.panels):
            return
        try:
            if (target.kind == "chart" and target.panels
                    and all(not p.axis_groups
                            and not any(s.points for s in p.series)
                            for p in target.panels)):
                from app.tables.legacy_probe import probe_chart_table
                recovered = probe_chart_table(self._engine, target)
                if recovered:
                    target.kind, target.chart_type = 'table', 'table'
                    target.panels = []
                    target.table_cells, target.table_header_rows = recovered
                    target.auto_evidence = list(target.auto_evidence) + [
                        "[V4判型回退] chart→table（图链全灭且表格链还原出单元格）"]
            elif target.kind == 'table' and classification_source in ('vlm', 'rule'):
                from app.tables.legacy_probe import probe_chart_table
                metrics = {c['col'] for c in target.table_cells if c.get('table_role') == 'value'}
                if any(c['col'] in metrics and c['row'] >= target.table_header_rows
                       and type(c.get('text')) in (float, int) and not c.get('input_invalid')
                       for c in target.table_cells):
                    return
                if probe_chart_table(self._engine, target):
                    return
                candidate = ExtractionTarget.from_dict(deepcopy(target.to_dict()))
                candidate.kind, candidate.chart_type = 'chart', 'unknown'
                candidate.panels, candidate.table_cells = [], []
                self._engine.analyze_target(candidate)
                if any(p.axis_groups for p in candidate.panels):
                    target.__dict__.update(vars(candidate))
                    target.auto_evidence = list(target.auto_evidence) + [
                        "[V4判型回退] table→chart（原表探测无结果且图链建轴成功）"]
        except Exception:
            logger.exception("判型回退失败（保持原判）")

    def _on_classify_fallback(self, target, holder, vlm_result) -> None:
        """GUI 线程：人工四选兜底弹窗（V2 遗留交互，V4 仅兜底时出现）。"""
        edit = getattr(target, "_registration_edit", None)
        if self._automatic_stopped(target) or (edit and edit.session and not edit.session.is_live(edit.token)):
            holder["kind"] = None
            holder["event"].set()
            return
        if getattr(self, "_automation", False):
            # 【V4 批次0 §5.7】automation 模式自动应答（生产模式"人工永远优先"零影响）
            fallback = self._ctx.config.get("automation.classify_fallback", "chart")
            holder["kind"] = fallback or "chart"
            holder["event"].set()
            return
        from app.gui.pages.document_page import _ask_target_kind

        kind = _ask_target_kind(self.doc_page, target.bbox_pt)
        if kind is None:
            self._operation_status.cancel(getattr(target, '_analysis_token', None))
        holder["kind"] = kind
        holder["event"].set()

    def _on_v4_analysis_ready(self, target: ExtractionTarget, manual: bool,
                              summary: str) -> None:
        """GUI 线程：注册分析完成的目标。异常必须显示，绝不能静默卡死。"""
        if self._automatic_stopped(target):
            return
        edit = getattr(target, "_registration_edit", None)
        with edit.completing() if edit else nullcontext(True) as live:
            detail = summary if live and target.kind == 'chart' else ''
            failed = any(stage.get('outcome') == 'failed' for stage in getattr(target, '_history_stages', ()))
            self._finish_analysis(getattr(target, "_analysis_token", None),
                                  ("失败" if detail and failed else "已结束") if live else "取消", detail)
            if live or getattr(target, "_history_project", self.project) is not self.project:
                self._register_analyzed_target(target, manual, summary)

    def _register_analyzed_target(self, target, manual, summary):
        origin = getattr(target, "_history_project", self.project)
        if origin is not self.project:
            checkpoint(origin, "analysis.complete", "algorithm", {
                "target_id": target.target_id, "automatic_result": deepcopy(target.to_dict()),
                "stages": getattr(target, "_history_stages", []), "message": summary,
                "model": getattr(target, "_history_model", {}), "outcome": "discarded_context",
            }, force=True)
            self._recover_detached_project(origin)
            return
        if target.extraction_mode == "manual":
            return
        try:
            for key, value in getattr(target, '_classification_cache', {}).items():
                self.project.vlm_cache.setdefault(key, value)
            if target.kind == 'chart' and not target.panels:
                from app.workbench.manual_stages import ensure_editable_target
                ensure_editable_target(target, self._engine.get_analysis_image(target))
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
            if getattr(target, '_continuation_requested', False):
                from app.tables.table_merge import continuation_root
                main, reason = continuation_root(self.project.targets, target)
                target.continue_table_from = main.target_id if main else ''
                if reason:
                    target.auto_evidence.append(reason)
                    summary = f'{reason} {summary}'
            if getattr(target, "continue_table_from", ""):
                self._merge_continued_table(target)
            elif target.kind == "table" and target.table_cells:
                self.doc_page._last_table_target_id = target.target_id
            self.project.targets.append(target)
            checkpoint(self.project, "analysis.complete", "algorithm", {
                "target_id": target.target_id,
                "automatic_result": deepcopy(target.to_dict()),
                "stages": getattr(target, "_history_stages", []),
                "model": getattr(target, "_history_model", {}),
                "message": summary,
            }, force=True)
            if self.panel_reframe.queued or self.axis_page.is_panel_reframing():
                # Another figure can finish while the user is holding a draft.
                # Publish its data now. Present its optional follow-up on selection.
                target._deferred_analysis_followup = manual
                self._refresh_target_list()
                self._refresh_problems(prepare_conditions=False)
                return
            self._activate_registered_target(target)
            # 【UX 修复】必须进定标页（即使 panels 空也切页显示状态，
            # 绝不静默卡死在原文页）
            if target.kind == 'table':
                self._show_table(target)
            elif target.panels:
                self._enter_panel_stage()
            else:
                self._switch_stage("axis")
                self.flow.set_step(4)
                self.statusBar().showMessage(
                    "分析完成但未检出子图——可回到原文重新框选更精确区域", 8000)
            self._refresh_problems()
            self.statusBar().showMessage(f"{summary[:200]}", 8000)
            self._registered_analysis_followup(target, manual)
        except Exception as exc:
            import traceback
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.critical(
                self, "分析后注册失败",
                f"{exc}\n{traceback.format_exc()[-300:]}\n"
                f"目标数据可能不完整，可尝试重新框选。")

    def _registered_analysis_followup(self, target, manual):
        self._maybe_prompt_manual_calibration(target)
        if manual and not target.figure_no:
            self._ask_figure_identity(target)
        cfg = self._v4_llm_cfg()
        if cfg and target.kind == "chart" and self._ctx.config.get("v4.enhance", True):
            self._pending_vlm_enhance[id(target)] = (cfg, self.project, self._document)
        if not self._start_bg_semantics(target):
            self._start_pending_vlm_enhance(target)

    def _resume_registered_analysis(self, target):
        if (target is self._active_target and hasattr(target, '_deferred_analysis_followup')
                and not self.axis_page.is_panel_reframing() and not self.panel_reframe.queued):
            manual = target._deferred_analysis_followup
            del target._deferred_analysis_followup
            self._registered_analysis_followup(target, manual)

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
                if not self._autosave.save():
                    return
                # Finish this interaction before entering another page. Do not
                # open the axis picker from inside a still-visible prompt.
                dialog.close()
                if not any(item is target for item in self.project.targets):
                    return
                self._select_panel(target, first_missing)
                self._switch_stage("axis")
                self.flow.set_step(4)
                dialog._target_panel = target.panels[first_missing]
                if dialog._target_panel is not None:
                    self._stop_automatic_tasks(target)
                    self.axis_page.load_panel(target, dialog._target_panel)
                    self.axis_page.chk_manual.setChecked(True)
                self.statusBar().showMessage(
                    "已进入缺失定标的子图：用「增删坐标轴」补轴，再点「图上添加刻度」；"
                    "可随时返回原文或保存工程。", 10000)

            btn_yes.clicked.connect(_enter)
            btn_no.clicked.connect(dialog.close)
            dialog.show()
        except Exception:
            logger.exception("显示手动定标提示失败")
            self.statusBar().showMessage("请点击流程中的 XY 定标修正坐标；当前工程仍可保存。", 10000)

    def _target_identity_menu(self, position):
        from PySide6.QtWidgets import QMenu
        item = self.target_list.itemAt(position)
        if item is None:
            return
        target = next((t for t in self.project.targets if t.target_id == item.data(Qt.UserRole)), None)
        if target is None:
            return
        menu = QMenu()
        name = "表号" if target.kind == "table" else "图号"
        action = menu.addAction(("核对" if target.figure_no else "补填") + name + "…")
        panel_id = item.data(Qt.UserRole + 1)
        whole = menu.addAction("删除整张图…") if target.kind != "table" and self.stack.isHidden() else None
        chosen = menu.exec(self.target_list.viewport().mapToGlobal(position))
        if chosen is action:
            self._ask_figure_identity(target, reopen=True)
        elif whole is not None and chosen is whole and self.stack.isHidden():
            owner, index = self._resolve_work_item(target.target_id, panel_id)
            if owner is target and self._select_panel(target, index) is not False:
                self._delete_target(whole=True)

    @before_navigation
    def _ask_figure_identity(self, target: ExtractionTarget, *, reopen=False) -> None:
        """【E4 + UX 修复】图号未确认 → 非模态对话框：不阻塞主窗，
        可翻页/滚动文献查看图号；支持下拉选+手动输入。"""
        project = self.project
        if (target.figure_no and not reopen) or not any(t is target for t in project.targets):
            return
        before_identity = (target.figure_no, target.caption)
        name = "表号" if target.kind == "table" else "图号"
        later = f"可继续取数。需要补填时，点“选图”，在“提取目标”列表右键选择“补填{name}”。"
        registry = getattr(self._engine, "caption_registry", None)
        kind = "table" if target.kind == "table" else "figure"
        entries = [e for e in registry.entries if e.kind == kind] if registry is not None else []
        entries = [e for e in entries if e.page_no == target.page_no] or entries
        if not entries and not reopen:
            self.statusBar().showMessage(f"没有可选的{name}。{later}", 10000)
            return

        from PySide6.QtWidgets import (QComboBox, QDialog, QHBoxLayout,
                                        QLabel, QLineEdit, QPushButton,
                                        QVBoxLayout)

        dialog = QDialog(self)
        dialog.setWindowTitle(f"{name}确认 · 第 {target.page_no} 页 · 目标 {project.targets.index(target) + 1}")
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setModal(False)
        dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        dialog.setMinimumWidth(420)
        layout = QVBoxLayout(dialog)
        tip = QLabel(f"可以翻页对照原文，然后选择或输入{name}。" if entries else f"没有候选{name}，请直接输入原文中的编号。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: gray;")
        layout.addWidget(tip)
        labels = ["请选择"] + [
            f"{e.number}（第{e.page_no}页）" for e in entries]
        combo = QComboBox(dialog)
        combo.addItems(labels)
        combo.setMinimumWidth(300)
        if entries:
            layout.addWidget(QLabel("从登记表选择："))
            layout.addWidget(combo)
        else:
            combo.hide()
        manual_edit = QLineEdit()
        manual_edit.setPlaceholderText("例如 3、S1")
        manual_edit.setMinimumWidth(300)
        layout.addWidget(QLabel("或手动输入："))
        layout.addWidget(manual_edit)

        def _apply():
            if (self.project is not project or not any(t is target for t in project.targets)
                    or before_identity != (target.figure_no, target.caption)):
                dialog.reject()
                return
            entry = entries[combo.currentIndex() - 1] if combo.currentIndex() > 0 else None
            typed = manual_edit.text().strip()
            if not typed and entry is None:
                return
            from app.workbench.caption_registry import assign_identity, number_identity, CAPTION_HEAD
            if typed:
                match = CAPTION_HEAD.fullmatch(typed)
                if match and (match.group('kind').lower().startswith('tab') == (target.kind == 'table')):
                    typed = match.group('num')
                if not number_identity(target.kind, typed):
                    manual_edit.setFocus()
                    return
                entry = next((e for e in entries if e.number.casefold() == typed.casefold()), None)
            with transaction(project, "target.identity.edit", details={"target_id": target.target_id}):
                if entry is None and not before_identity[0]:
                    # A legacy manually entered caption can precede its number.
                    old_caption = target.caption
                    assign_identity(target, typed)
                    target.caption = old_caption
                else:
                    assign_identity(target, typed or entry.number, entry)
            self._refresh_target_list()
            page = self.stack.currentWidget()
            if page in (self.axis_page, self.points_page, self.table_page, self.empty_page):
                page.panel_selector.refresh()
            if self.table_page.target is target:
                self.table_page.refresh_title()
            self._refresh_problems()
            self.statusBar().showMessage(f"已补填{name} {target.figure_no}，点击“保存”写入工程。", 6000)
            dialog.accept()

        btn_row = QHBoxLayout()
        btn_ok = QPushButton("确认")
        btn_ok.setEnabled(False)
        def update_ok(*_):
            btn_ok.setEnabled(bool(manual_edit.text().strip()) or combo.currentIndex() > 0)
        combo.currentIndexChanged.connect(update_ok)
        manual_edit.textChanged.connect(update_ok)
        btn_ok.clicked.connect(_apply)
        btn_skip = QPushButton("取消" if reopen else "跳过")
        btn_skip.clicked.connect(dialog.reject)
        dialog.rejected.connect(lambda: self.statusBar().showMessage(later, 10000)
                                if self.project is project and not target.figure_no else None)
        btn_row.addWidget(btn_ok)
        btn_row.addWidget(btn_skip)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)
        dialog.show()

    def _build_target_schema(self, target: ExtractionTarget) -> None:
        """【E3↑】图表语义结构：规则部分即时（图号/x_var/metrics/caption 挖掘），
        LLM 语义部分后台线程（同 _llm_semantics_worker 模式，失败静默留空）。"""
        if self._automatic_stopped(target):
            return
        from app.workbench.figure_schema import build_rule_schema
        from app.workbench.metric_units import enrich_target_units

        current = self._current_panel() if self._active_target is target else None
        owner = current or next(iter(target.panels), None)
        registered = any(t is target for t in self.project.targets)
        if registered and len(target.panels) > 1:
            # Initial figure-wide metadata is frozen at registration.
            return
        enrich_target_units(target, self._document._doc if self._document else None)
        target.figure_schema = build_rule_schema(target)
        if getattr(target, '_confirmed_kind', None):
            target.figure_schema.sources['figure_no'] = 'human'
        llm_enabled = bool(self._ctx.config.get("llm.enabled", False))
        if not llm_enabled or not owner:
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
        candidate = prepare_candidate(self.project, target, self._ctx.config.get("llm") or {}, panel_id=owner.panel_id)
        candidate._operation_token = self._begin_automatic_task("图表语义识别", target, owner)
        candidate._pending_edit = PendingEdit(self.project, "semantic.schema", followup=True)
        self._operation_status.set_cancel(candidate._operation_token, lambda: self._cancel_metadata(target, candidate))
        target._legend_units_auto_requested = True
        target._legend_units_auto_panel_id = owner.panel_id
        target._semantic_jobs_pending = getattr(target, '_semantic_jobs_pending', 0) + 1
        audit = self._audit
        highlights = list(getattr(self._engine, "highlight_texts", []))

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

            # P8/P9 run after the existing metadata workers finish. They bind by ID
            # and preserve extraction series and all measured values.
            self._llm_semantics_ready.emit(candidate, {"candidate_evidence": evidence})

        try:
            threading.Thread(target=self._operation_status.worker(candidate._operation_token, _worker), daemon=True).start()
        except Exception:
            target._semantic_jobs_pending = max(0, target._semantic_jobs_pending - 1)
            candidate._pending_edit.finish()
            self._operation_status.finish(candidate._operation_token, "未启动")
            raise

    # ------------------------------------------------------------------ E3b 图例框选

    @before_navigation
    def _start_legend_selection(self) -> None:
        """【E3b】补充图例框选：回原文框选图例区 → 系列按图例重命名+重归属。"""
        if not self._allow_axis_scope_change():
            return
        if self._document is None:
            self.statusBar().showMessage("请先打开文档", 4000)
            return
        panel = self._current_panel()
        if panel is None:
            self.statusBar().showMessage("请先选择要补充图例的子图", 4000)
            return
        self._legend_owner = (self._active_target, panel)
        self._switch_stage("document")
        self.flow.set_step(2)
        self.doc_page.enter_legend_mode()
        self.statusBar().showMessage(f"请在原文框选图例，仅应用到子图 {panel.label}", 10000)

    @tracked_action("legend.apply", "human")
    def _on_legend_box(self, page_no: int, bbox_pt: tuple) -> None:
        """图例框选回调（E3b）——非图例模式忽略（正常建目标流程另发信号）。"""
        owner = getattr(self, "_legend_owner", None)
        self._legend_owner = None
        if not owner or not bbox_pt:
            return
        target, panel = owner
        try:
            with self._busy("正在按图例重命名系列", cancel_for_range=True):
                if target is not self._active_target or panel is not self._current_panel():
                    self.statusBar().showMessage("当前子图已切换，未应用原子图的图例。")
                    return
                message = self._engine.apply_legend_selection(target, page_no, bbox_pt, panel=panel)
        except TaskCancelled:
            if target is self._active_target and panel is self._current_panel():
                self._switch_stage("axis")
            self.statusBar().showMessage('已取消图例识别，当前子图的系列名称和取点保留。', 10000)
            return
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
        with QSignalBlocker(self.target_list):
            self.target_list.clear()
            for target, panel, name, detail in work_items(self.project.targets):
                if target.extraction_mode == "manual":
                    detail += " · 人工"
                item = QListWidgetItem(f"{name}\n{detail}")
                item.setData(Qt.UserRole, target.target_id)
                item.setData(Qt.UserRole + 1, panel.panel_id if panel else '')
                hint = target.caption if target.figure_no else "右键补填图号或表号"
                item.setToolTip("\n".join(filter(None, (name, detail, hint))))
                self.target_list.addItem(item)
            self._sync_target_selection()

    def _sync_target_selection(self):
        target, panel = self._active_target, self._current_panel()
        key = (target.target_id if target else None, panel.panel_id if panel else '')
        with QSignalBlocker(self.target_list):
            for row in range(self.target_list.count()):
                item = self.target_list.item(row)
                if (item.data(Qt.UserRole), item.data(Qt.UserRole + 1)) == key:
                    self.target_list.setCurrentRow(row)
                    return
            self.target_list.setCurrentRow(-1)

    def _resolve_work_item(self, target_id, panel_id):
        target = next((t for t in self.project.targets if t.target_id == target_id), None)
        if target is not None and not panel_id and (target.kind == 'table' or not target.panels):
            return target, 0
        if target is not None:
            for index, panel in enumerate(target.panels):
                if panel.panel_id == panel_id:
                    return target, index
        return None, -1

    def _activate_registered_target(self, target: ExtractionTarget) -> None:
        self._select_panel(target, 0)
        self._refresh_target_list()

    def _retire_target_jobs(self, target):
        """Keep late whole-figure results in history after the editing scope changes."""
        target._scope_revision = getattr(target, '_scope_revision', 0) + 1
        key = id(target)
        self._pending_vlm_enhance.pop(key, None)
        self._vlm_epochs[key] = self._vlm_epochs.get(key, 0) + 1

    @before_navigation
    def _select_panel(self, target, index):
        panel_id = (target.panels[index].panel_id
                    if target.kind != 'table' and 0 <= index < len(target.panels) else None)
        if (self._active_target is not target or self._active_panel_index != index or
                self._selected_panel_id != panel_id):
            self._finish_chart_table_edits()
            if self._active_target is not None:
                self._retire_target_jobs(self._active_target)
            if getattr(self, '_panel_followup', None):
                self._panel_followup.close()
        self._active_target = target
        self._active_panel_index = index
        self._selected_panel_id = panel_id
        if hasattr(target, '_deferred_analysis_followup'):
            QTimer.singleShot(0, self, lambda: self._resume_registered_analysis(target))
        self._sync_target_selection()
        self._refresh_operation_controls()
        if hasattr(self, 'semantic_capture'):
            self.semantic_capture.recover_pending()

    @before_navigation
    def _select_list_target(self, item):
        if not self._allow_axis_scope_change():
            return
        target_id, panel_id = item.data(Qt.UserRole), item.data(Qt.UserRole + 1)
        if not self.stack.isHidden():
            self._open_work_item(target_id, panel_id)
            return
        target, index = self._resolve_work_item(target_id, panel_id)
        if target is not None:
            self._select_panel(target, index)
            if self._document and self.doc_page._current_page != target.page_no:
                self.doc_page._goto(target.page_no)

    def _document_selection_changed(self, item, previous):
        if item is not None and self.stack.isHidden():
            self._select_list_target(item)

    def _target_list_clicked(self, item):
        # Clicking an already-selected item also returns to its PDF page.
        if (not self.stack.isHidden() or self._active_target is None
                or self.doc_page._current_page != self._active_target.page_no):
            self._select_list_target(item)

    @before_navigation
    def _open_target(self, row: int) -> None:
        if not self._allow_axis_scope_change():
            return
        item = self.target_list.item(row)
        if item is not None:
            target, index = self._resolve_work_item(item.data(Qt.UserRole), item.data(Qt.UserRole + 1))
            if target is not None:
                self._select_panel(target, index)
                self._enter_panel_stage()

    @before_navigation
    def _open_work_item(self, target_id, panel_id):
        if not self._allow_axis_scope_change():
            self.axis_page.panel_selector.refresh()
            self._sync_target_selection()
            return
        target, index = self._resolve_work_item(target_id, panel_id)
        if target is None:
            return
        self._select_panel(target, index)
        if self._document is not None and self.doc_page._current_page != target.page_no:
            self.doc_page._goto(target.page_no)
        if target.kind == 'table':
            self._show_table(target)
        elif self._chart_stage == 'axis':
            self._enter_panel_stage()
        else:
            self._show_points()

    def _delete_target(self, *, whole=False) -> None:
        if self.stack.isHidden():
            item = self.target_list.currentItem()
            if item is None or not item.isSelected():
                self.statusBar().showMessage("请先在提取目标中选择要删除的子图或表。", 8000)
                return
            target, index = self._resolve_work_item(item.data(Qt.UserRole), item.data(Qt.UserRole + 1))
            if target is None:
                return
            panel = target.panels[index] if target.kind != "table" and target.panels else None
        else:
            target, panel = self._active_target, self._current_panel()
        if target is not None:
            self._request_item_deletion(target, panel, whole=whole)

    def _delete_panel_from_editor(self, target, panel):
        if (panel is not None and not self.stack.isHidden()
                and target is self._active_target and panel is self._current_panel()):
            self._request_item_deletion(target, panel)

    def _request_item_deletion(self, target, panel, *, whole=False):
        operation_id = uuid4().hex
        outcome = self._delete_work_item(target, panel, whole, operation_id)
        logger.info("删除提取项 operation_id=%s target_id=%s panel_id=%s outcome=%s",
                    operation_id, target.target_id, panel.panel_id if panel else "",
                    "autosave_blocked" if outcome is False else outcome)

    @before_navigation
    def _delete_work_item(self, target, panel, whole, operation_id):
        project = self.project
        reading = self.stack.isHidden()
        page = self.stack.currentWidget()
        if target.kind != "table" and target.panels and panel is None:
            self.statusBar().showMessage("请先选择要删除的子图。", 8000)
            return "no_selection"
        remove_target = whole or panel is None or len(target.panels) == 1
        key = (target.target_id, panel.panel_id if panel else "")

        def selected():
            if (self.project is not project or not any(t is target for t in project.targets)
                    or self.stack.isHidden() != reading or self._active_target is not target
                    or self._current_panel() is not panel):
                return False
            if reading:
                item = self.target_list.currentItem()
                return (item is not None and item.isSelected()
                        and (item.data(Qt.UserRole), item.data(Qt.UserRole + 1)) == key)
            return self.stack.currentWidget() is page

        if not selected() or not self._allow_axis_scope_change():
            return "stale"
        busy_panel = None if remove_target else panel
        if self._operation_status.is_busy(target, busy_panel):
            self.statusBar().showMessage("所选图表有任务正在运行，请等待结束或取消任务后再删除。", 10000)
            return "busy"
        self._finish_chart_table_edits()
        before = deepcopy(target.to_dict())
        revision = getattr(target, "_scope_revision", 0)
        affected = target.panels if remove_target else [panel]
        count = sum(len(s.points) for p in affected for s in p.series)
        single_panel = panel is not None and not whole
        identity = f"第 {target.page_no} 页 · {display_identity(target)}"
        if single_panel and not reading and page is self.axis_page:
            accepted = self.axis_page.confirm_panel_deletion(target, panel, removes_target=remove_target)
        else:
            if single_panel:
                index = target.panels.index(panel)
                title = "删除当前子图？"
                scope = ("当前是最后一个子图，所属框选目标也会移除。" if remove_target else "同图的其他子图保留。")
                message = (f"{identity} · 子图 {index + 1}/{len(target.panels)}（{panel.label}）\n"
                           f"将移除该子图的定标、{count} 个数据点及对应误差。{scope}可撤回。")
            else:
                label = "表" if target.kind == "table" else "图"
                title = f"删除所选整张{label}？"
                contents = (f"{len(target.table_cells)} 个原表单元格" if target.kind == "table" else
                            f"{len(target.panels)} 个子图、{count} 个数据点及对应定标和误差")
                message = f"{identity}\n将删除整个框选目标（{contents}）。可撤回。"
            accepted = QMessageBox.question(self, title, message, QMessageBox.Yes | QMessageBox.No,
                                            QMessageBox.No) == QMessageBox.Yes
        if not accepted:
            return "cancelled"
        if (not selected() or target.to_dict() != before or getattr(target, "_scope_revision", 0) != revision
                or self._operation_status.is_busy(target, busy_panel)):
            self.statusBar().showMessage("确认期间目标或任务状态已改变，请重新选择要删除的图或表。", 10000)
            return "stale"

        details = {"operation_id": operation_id, "target_id": key[0], "panel_id": key[1],
                   "scope": "whole_target" if remove_target else "panel",
                   "targets_before": len(project.targets), "targets_after": len(project.targets) - int(remove_target),
                   "panels_removed": len(affected), "points_removed": count}
        action = "target.delete" if remove_target else "panel.manual.delete"
        with transaction(project, action, "human", details):
            self._retire_target_jobs(target)
            if remove_target:
                row = project.targets.index(target)
                project.targets.pop(row)
                next_target = project.targets[min(row, len(project.targets) - 1)] if project.targets else None
                next_index = 0
            else:
                index = target.panels.index(panel)
                target.remove_panel(panel)
                next_target = target
                next_index = min(index, len(target.panels) - 1)
            if next_target is None:
                self._active_target = self._selected_panel_id = None
                self._active_panel_index = 0
                self._switch_stage("document")
                self.flow.set_step(2 if self._document else 1)
            else:
                self._select_panel(next_target, next_index)
                if self._document and self.doc_page._current_page != next_target.page_no:
                    self.doc_page._goto(next_target.page_no)
                if not reading:
                    if next_target.kind == "table":
                        self._show_table(next_target)
                    elif self._chart_stage == "axis":
                        self._switch_stage("axis")
                        self.flow.set_step(4)
                        sibling = self._current_panel()
                        if sibling is not None:
                            self.axis_page.load_panel(next_target, sibling, restore_snapshot=True)
                    else:
                        self._show_points()
            self._refresh_target_list()
        self._refresh_problems()
        self.statusBar().showMessage("已删除所选项。可撤回以恢复原位置和数据。", 8000)
        return "deleted"

    # ------------------------------------------------------------------ 阶段流转

    @before_navigation
    def _enter_panel_stage(self) -> None:
        target = self._active_target
        if target and target.kind == 'table':
            self._show_table(target)
            return
        if target is None or not target.panels:
            if target is not None:
                self._switch_stage('axis')
                self.flow.set_step(4)
            return
        # 【方案 3】多子图不再弹一次性选择框：定标/取点页顶部常驻
        # 「子图 a/b/c…」下拉，随时切换（每子图独立 XY 定标）
        self._active_panel_index = max(0, min(self._active_panel_index, len(target.panels) - 1))
        self._switch_stage("axis")
        self.flow.set_step(4)
        panel = self._current_panel()
        if panel is not None:
            self.axis_page.load_panel(target, panel)
            if target.extraction_mode == "manual":
                self.statusBar().showMessage(
                    "人工定标：用「添加刻度」建立 X 轴和 Y 轴，确认定标即可进入取点。")
                return
            self.statusBar().showMessage(
                "第④步：确认 XY 定标（机器已自动定标）——顶部下拉切换子图；"
                "可直接拖动图中圆点/改表格数值/改坐标类型，修改立即重算；确认后进入取点")

    @suspend_autosave
    def _activate_committed_collection(self, index):
        # Both views must point at the committed group before saving its position.
        self._on_axis_panel_switch(index)

    def _repair_panel_ownership(self):
        target, panel = self._active_target, self._current_panel()
        if (target is None or panel is None or self.axis_page._target is not target
                or not self.axis_page.allow_scope_change()):
            return
        if self._operation_status.is_busy(target):
            self.axis_page._page_status('当前图有任务运行，结束后可核对子图归属。')
            return
        try:
            with self._busy('正在核对原图绘图区、子图角标和图注', cancel_for_range=True):
                changes = self._engine.reconcile_panel_ownership(
                    self.project, target, compute=data_step,
                    current=lambda: self._active_target is target and self._current_panel() is panel)
        except TaskCancelled:
            self.axis_page._page_status('已取消核对子图归属。')
            return
        except (ValueError,RuntimeError,OSError,ImportError) as exc:
            self.axis_page._page_status(f'未能核对原图：{exc}')
            return
        if not changes:
            self.axis_page._page_status('没有需要且能唯一确认的归属变更，现有记录已保留。')
            return
        self._retire_target_jobs(target)
        if self._active_target is target and self._current_panel() is panel:
            self.axis_page.load_panel(target, panel, restore_snapshot=True)
        self._refresh_problems()
        self.axis_page._page_status('已按原图修正子图归属。原点位、数值和误差保留，可撤回或保存工程。')

    @before_navigation
    def _on_axis_panel_switch(self, index: int) -> None:
        """【方案 3】定标页下拉切换 panel（独立 XY 定标来回切）。"""
        if not self.axis_page.allow_scope_change():
            return
        target = self._active_target
        if target is not None and self.axis_page._target is target and index == -1 and not target.panels:
            self._select_panel(target, -1)
            self._back_to_document()
            return
        if self.axis_page._target is not target or target is None or not (0 <= index < len(target.panels)):
            return
        self._select_panel(target, index)
        if self.axis_page._target is not target or self.axis_page._panel is not target.panels[index]:
            self.axis_page.load_panel(target, target.panels[index])
        self._refresh_target_list()

    @before_navigation
    def _show_table(self, target):
        self.table_page.load_target(target)
        self._switch_stage('table')
        self.flow.set_step(6)

    @before_navigation
    def _on_points_panel_switch(self, index: int) -> None:
        """【方案 3】取点页下拉切换 panel。"""
        target = self._active_target
        if self.points_page._target is not target or target is None or not (0 <= index < len(target.panels)):
            return
        self._select_panel(target, index)
        self.points_page.load_panel(target, target.panels[index])

    def _axis_confirmed(self) -> None:
        from app.workbench.manual_stages import is_manual
        panel = self._current_panel()
        target = self._active_target
        if not self.axis_page.allow_scope_change():
            return
        if panel and panel.collection.get('points_user_emptied'):
            self._show_points('已保留人工删空的子图。需要重新生成点时，请点击重新取点。')
            return
        if target and panel and is_manual(target, panel, 'points'):
            self._show_points('当前为人工取点，已有数据保持不变。')
            return
        pending_range = panel and panel.collection.get('range_reextract_pending')
        if panel and not pending_range and any(s.points for s in panel.series):
            self._retire_target_jobs(target)
            panel._extract_revision = getattr(panel, '_extract_revision', 0) + 1
            self._show_points('已打开当前子图原有取点结果。')
            return
        if self._show_points() is not False and target and panel:
            self._submit_point_extraction(target, panel, 'extract_range' if pending_range else 'extract')

    def _calibrate_new_panel(self, target, panel):
        from app.workbench.smart_calibration import smart_state
        if smart_state(panel):
            # This signal is emitted only by the explicit OCR button.
            self._smart_calibration_jobs.cancel(target)
            self._retire_target_jobs(target)
            self._panel_jobs.invalidate(target, panel)
            from app.workbench.calibration_adoption import take_over_smart_ocr
            with transaction(self.project, 'calibration.ocr.takeover', 'human'):
                take_over_smart_ocr(self.project, target, panel)
            self.axis_page.refresh_model_calibration_status()
        if self._panel_jobs.submit(self.project, target, panel, self._engine, 'calibrate'):
            self.statusBar().showMessage('新框选子图正在后台自动定标…')

    def _points_x_model_changed(self, target, panel):
        if target is not self._active_target or panel is not self._current_panel():
            return
        from app.workbench.smart_calibration import smart_state
        if smart_state(panel):
            self._axis_calibration_changed()
        else:
            self._axis_region_edit_started(target, panel)
        if self.axis_page._target is target and self.axis_page._panel is panel:
            self.axis_page._populate_tables(panel.group("x"))
            self.axis_page._draw_ticks()
        self._refresh_problems()

    def _axis_calibration_changed(self):
        from app.workbench.smart_calibration import smart_state
        from app.workbench.calibration_adoption import invalidate, refresh_human_provenance
        panel = self._current_panel()
        if panel is not None and panel.calibration_mode == 'manual':
            self._stop_automatic_tasks(self._active_target)
        if panel is not None and smart_state(panel):
            invalidate(self.project, self._active_target)
            self._smart_calibration_jobs.cancel(self._active_target)
            self._retire_target_jobs(self._active_target)
            self._panel_jobs.invalidate(self._active_target, panel)
            refresh_human_provenance(panel)
            self.axis_page.refresh_model_calibration_status()

    def _axis_region_edit_started(self, target, panel):
        if self.axis_page.is_panel_reframing():
            panel._range_epoch = getattr(panel, '_range_epoch', 0) + 1
            self._pending_vlm_enhance.pop(id(target), None)
            self._operation_status.retire_panel_writers(target, panel)
            # A smart candidate may already be in review after its task card closed.
            edit = self._smart_calibration_jobs.jobs.get(id(target))
            if edit is not None and edit.panel_id == panel.panel_id:
                self._smart_calibration_jobs.cancel(target)
        else:
            from app.workbench.calibration_adoption import invalidate
            invalidate(self.project,target)
            self._retire_target_jobs(target)
        self._panel_jobs.invalidate(target, panel)

    def _update_reframe_controls(self):
        panel = self._current_panel()
        available = panel is not None and (self._document is not None
                    or getattr(self._active_target, '_analysis_image', None) is not None)
        self.btn_reframe.setVisible(available and self._current_stage() in ('document', 'points'))
        view = self.operation_status
        owner = (self._active_target.target_id, panel.panel_id) if available else None
        editing = available and self._current_stage() == 'axis' and self.axis_page.is_panel_reframing()
        if (view.reframe_owner, view.reframing) != (owner, editing):
            view.reframe_owner, view.reframing = owner, editing
            view.refresh()

    @suspend_autosave
    def _open_reframe_editor(self, target, panel):
        self._switch_stage('axis', finish_edits=False)
        if self.axis_page._target is not target or self.axis_page._panel is not panel:
            self.axis_page.load_panel(target, panel, restore_snapshot=True)
        self.flow.set_step(4)
        self.axis_page.begin_panel_reframe()

    @suspend_autosave
    def _return_from_reframe(self, context):
        stage = context['stage']
        self._switch_stage(stage, finish_edits=False)
        if stage == 'points':
            self.points_page.load_panel(self._active_target, self._current_panel())
            self._toggle_refs(context.get('references_visible', False))
        self._chart_stage = context.get('chart_stage', self._chart_stage)
        self.flow.set_step(6 if stage == 'points' else 2)

    def _allow_axis_scope_change(self):
        if (self.stack.currentWidget() is self.axis_page and not self.stack.isHidden()
                and self.axis_page._target is self._active_target):
            return self.axis_page.allow_scope_change()
        return True

    def _reextract_current_panel(self, target, panel):
        if panel is None or target is not self._active_target or panel is not self._current_panel():
            logger.info("analysis.panel.extract request declined: stale target/panel")
            return
        from app.workbench.manual_stages import is_manual
        if is_manual(target, panel, 'points'):
            logger.info("analysis.panel.extract blocked: manual target=%s panel=%s",target.target_id,panel.panel_id)
            self.statusBar().showMessage('当前为人工取点。请先取消“人工取点”，再按当前定标重新取点。')
            return
        operation = 'extract_range' if panel.collection.get('range_reextract_pending') else 'extract'
        self._submit_point_extraction(target, panel, operation)

    def _submit_point_extraction(self, target, panel, operation):
        if self._panel_jobs.submit(self.project, target, panel, self._engine, operation):
            message = '正在按当前子图的定标和绘图区取点。'
        else:
            message = self._operation_status.terminal or '取点未启动，请核对当前任务和定标。'
        self.axis_page.operation_status.setText(message)
        self.statusBar().showMessage(message)

    def _smart_calibration_requested(self, target, scope):
        if target is not self._active_target:
            return
        panel = self._current_panel()
        if panel is None:
            return
        previous = self._smart_calibration_jobs.jobs.get(id(target))
        if previous is not None:
            if previous.valid():
                self.statusBar().showMessage(f'智能定标正在处理子图 {previous.panel.label}，请等待该任务结束。', 10000)
                return
            self._smart_calibration_jobs.cancel(target)
        token = self._operation_status.begin('智能定标', target, panel)
        if token is None:
            return
        self._smart_operation_tokens[id(target)] = token
        config = self._v4_llm_cfg()
        try:
            def before_reset():
                self._panel_jobs.invalidate(target, panel)
            self._smart_calibration_jobs.start(self.project, target, scope, self._engine, config,
                                                self._ctx.config.get('llm_verify') or {}, panel_id=panel.panel_id,
                                                before_reset=before_reset)
            self._operation_status.set_cancel(token, lambda: self._smart_calibration_jobs.cancel(
                target, '智能定标已取消；当前组添加刻度等手动操作已恢复，原定标和数据保留。'))
        except Exception as exc:
            from app.vlm.axis_evidence import safe_text
            self.axis_page.model_calibration_status.setText(safe_text(exc))
            self._operation_status.finish(self._smart_operation_tokens.pop(id(target), None), '未启动', safe_text(exc))

    def _smart_calibration_changed(self, target, message):
        token = self._smart_operation_tokens.get(id(target))
        if id(target) in self._smart_calibration_jobs.jobs:
            self._operation_status.phase(token, message)
        else:
            outcome = ('取消' if '取消' in message else '失败' if '停止' in message else
                       '未采用' if any(word in message for word in ('未采用', '过期', '已改变', '已结束')) else '完成')
            self._operation_status.finish(self._smart_operation_tokens.pop(id(target), None), outcome, message)
        if (target is self._active_target and target.panels
                and not self.axis_page.is_panel_reframing() and not self.panel_reframe.queued):
            panel = next((p for p in target.panels if p.panel_id == self._selected_panel_id), target.panels[0])
            self._active_panel_index = target.panels.index(panel)
            self._selected_panel_id = panel.panel_id
            self.axis_page.load_panel(target, panel)
            self.points_page.load_panel(target, panel)
        self._refresh_target_list()
        self._refresh_problems()
        self._refresh_operation_controls()
        self.statusBar().showMessage(message, 10000)

    def _model_calibrate_requested(self, target, panel, axis_ids):
        from app.vlm.model_calibration import configuration_error
        if target is not self._active_target or panel is not self._current_panel():
            return
        reason = configuration_error(self._ctx.config.get('llm') or {})
        if reason:
            self.axis_page.model_calibration_status.setText(reason)
            return
        if (id(target), panel.panel_id) in self._panel_jobs._pending:
            self.axis_page.model_calibration_status.setText('当前子图已有任务，请等待完成，或用撤回取消该任务。')
            return
        self._retire_target_jobs(target)
        if self._panel_jobs.submit(self.project, target, panel, self._engine, 'model_calibrate', axis_ids=axis_ids):
            self.statusBar().showMessage('模型正在重新定标；当前数据保持原状，完成后一次提交。')

    def _layout_requested(self,target,panel):
        if target is not self._active_target or panel is not self._current_panel():return
        from app.vlm.model_calibration import configuration_error
        if configuration_error(self._ctx.config.get('llm') or {}):
            from app.vlm.calibration_layout import geometry_layout
            self.axis_page.receive_layout(target,panel,geometry_layout(target,self._engine))
            return
        if self._panel_jobs.submit(self.project,target,panel,self._engine,'layout'):
            self.axis_page.model_calibration_status.setText('正在识别子图与共享关系；原组和数据保持不变。')

    @Slot(object)
    def _on_model_attempt_status(self, result):
        if (result['project'] is self.project and result['target'] is self._active_target
                and result['panel'] is self._current_panel()):
            self.axis_page.refresh_model_calibration_status()

    @Slot(object)
    @finish_panel_task
    def _on_panel_job_finished(self, result):
        from app.gui.panel_jobs import apply_panel_result, model_outcome, record_model_attempt
        from app.workbench.calibration_adoption import needs_point_region
        if result['operation']=='layout':
            from app.workbench.calibration_adoption import dependencies_valid
            edit=result.get('pending_edit')
            # The task produces a candidate only. The subsequent user choice is a separate undo action.
            with edit.completing() if edit else nullcontext(True) as live:
                valid=(live and self.project is result['project'] and not result.get('invalidated')
                       and result.get('success') and result.get('config_valid',lambda:False)()
                       and dependencies_valid(self.project,result['target'],result.get('adoption_dependencies'))
                       and result['panel'].to_dict()==result['before'])
            checkpoint(result['project'],'calibration.layout.result','algorithm',
                {'target_id':result['target'].target_id,'task_id':result['task_id'],
                 'outcome':'candidate' if valid else 'discarded','layout':result.get('layout'),
                 'error':result.get('error')},force=True)
            if valid:
                self.axis_page.receive_layout(result['target'],result['panel'],result['layout'])
            else:self.statusBar().showMessage('结构识别未完成或已过期；原组和数据保留，可重新识别或框选单图。',10000)
            return
        if result['project'] is not self.project:
            if result['operation'] == 'model_calibrate':
                record_model_attempt(result, 'expired', '工程已切换，模型响应已过期；旧结果未写入。')
            return
        if result.get('invalidated'):
            if result['operation'] == 'model_calibrate':
                record_model_attempt(result, *model_outcome(result, False))
                self._on_model_attempt_status(result)
            return
        edit = result.get('pending_edit')
        with edit.completing() if edit else nullcontext(True) as live:
            applied = live and apply_panel_result(self.project, result)
        panel, target = result['panel'], result['target']
        if result['operation'] == 'model_calibrate':
            if applied:
                self._retire_target_jobs(target)
            status, message = model_outcome(result, applied)
            record_model_attempt(result, status, message)
        elif not applied:
            message = (f"自动分析失败：{result['error']}；已有数据保留。" if result.get('error') else
                       '当前刻度无法唯一确定绘图区。请在定标页调整橙框并确认裁剪范围。'
                       if result.get('not_started') and needs_point_region(panel, target) else
                       (result.get('start_reason') or '取点未启动，请核对 X/Y 刻度和绘图区。')
                       if result.get('not_started') else
                       f"检测 0，采用 0，保留 {result['extraction_report']['retained']}，冲突 0。"
                       if result.get('extraction_report') and not result.get('success') else
                       '当前组未检测到可采用的点，已保留原有数据。'
                       if not result.get('success') and result['operation'] == 'extract' else
                       '该组已被编辑或删除，后台旧结果未覆盖人工操作。')
        elif result['operation'] == 'calibrate':
            from app.workbench.recalc import point_calibration_error
            valid = not point_calibration_error(panel)
            message = ('新子图自动定标完成，请核对后确认取点。' if valid else
                       '新子图自动定标存在缺失，请补充或勾选人工定标。')
        elif needs_point_region(panel, target):
            message = '当前刻度无法唯一确定绘图区。请在定标页调整橙框，点“确认裁剪范围”后再取点。'
        elif result.get('extraction_report') is not None:
            report = result['extraction_report']
            message = (f"检测 {report['detected']}，采用 {report['adopted']}，保留 {report['retained']}，"
                       f"冲突待核 {report['conflicts']}。")
        else:
            message = ('已生成当前组自动候选点，请核对位置和漏点；不准确可勾选人工取点。' if result.get('success') else
                       '当前组自动取点未得有效结果，可勾选人工取点；定标已保留。')
        if applied and target is self._active_target and panel is self._current_panel() and not self.stack.isHidden():
            if result['operation'] in ('extract', 'extract_range'):
                self._show_points(message)
            elif result['operation'] == 'model_calibrate' and self.stack.currentWidget() is self.points_page:
                self.points_page.load_panel(target, panel)
            else:
                self.axis_page.load_panel(target, panel)
        self._refresh_problems()
        if result['operation'] == 'model_calibrate':
            self._on_model_attempt_status(result)
        elif result['operation'] in ('calibrate', 'extract', 'extract_range') and target is self._active_target and panel is self._current_panel():
            self.axis_page.operation_status.setText(message)
        if result['operation'] in ('extract', 'extract_range'):
            result['outcome_detail'] = message
            result['outcome_status'] = ('完成' if applied else '异常' if result.get('error') else
                                        '未启动' if result.get('not_started') else
                                        '检测完成' if result.get('extraction_report') else '未采用')
        self.statusBar().showMessage(message, 10000)

    @before_navigation
    def _show_points(self, message=''):
        self._switch_stage('points')
        self.flow.set_step(6)
        panel = self._current_panel()
        if self._active_target and panel is not None:
            self.points_page.load_panel(self._active_target, panel)
        elif self._active_target is not None:
            message = "当前目标无子图，可从上方列表查看其他取点结果。"
        self.statusBar().showMessage(message or '核验当前组数据；可图上连续补点、修改表格，确认后继续取下一组或保存。')

    def _reextract_with_history(self, target):
        from app.workbench.manual_stages import is_manual
        if all(is_manual(target, p, 'points') for p in target.panels):
            return "人工取点目标不执行自动重取", "请在取点页添加或修改数据"
        from app.workbench.v4_pipeline import post_process_target
        details = {"trigger": "human", "target_id": target.target_id}
        with transaction(self.project, "analysis.reextract", "human", details, force=True):
            message = self._engine.re_extract(target)
            post_msg = post_process_target(target, engine=self._engine)
            details.update(message=message, post_process=post_msg, outcome="completed")
        return message, post_msg

    def _points_confirmed(self, target: ExtractionTarget, panel: Panel) -> None:
        """确认后的四选择（非模态：不阻塞主窗操作）。"""
        from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

        if (not any(t is target for t in self.project.targets)
                or not any(p is panel for p in target.panels)):
            return
        self.flow.set_step(9)
        if getattr(self, '_panel_followup', None):
            self._panel_followup.close()
        dialog = QDialog(self)
        self._panel_followup = dialog
        dialog.setWindowTitle("下一步（可继续操作界面）")
        dialog.setModal(False)          # 【UX 修复】非模态
        dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        dialog._main_window = self
        dialog._target = target
        dialog._panel = panel
        layout = QVBoxLayout(dialog)
        tip = QLabel(f"已确认当前子图 {panel.label}。处理已有子图时，关闭此窗后在页顶“当前子图”选择。")
        tip.setStyleSheet("font-size: 14px;")
        layout.addWidget(tip)
        row = QHBoxLayout()
        style = ("QPushButton { font-size: 15px; font-weight: bold; padding: 14px 16px;"
                 " border: 2px solid #b9cfe8; border-radius: 8px; }"
                 "QPushButton:hover { background: #dcebfb; }")
        btn_reextract = QPushButton("重新取点\n按当前定标重新自动取点")
        btn_recal = QPushButton("继续取下一组\n保留当前数据，开始新定标")
        btn_switch = QPushButton("换图 / 换表\n回到原文选择其他目标")
        btn_save = QPushButton("保存并导出\n工程 + 本篇文献 Excel")
        for b in (btn_reextract, btn_recal, btn_switch, btn_save):
            b.setMinimumSize(190, 100)
            b.setStyleSheet(style)
            row.addWidget(b)
        layout.addLayout(row)

        def _run_action(action):
            if not self._autosave.save():
                return
            dialog.close()
            win = dialog._main_window
            target = dialog._target
            if target is None or not any(t is target for t in win.project.targets):
                return
            panel = dialog._panel
            if target is not win._active_target or panel is not win._current_panel():
                win.statusBar().showMessage("当前子图已切换，原子图的操作已取消。")
                return
            if action == 'reextract':
                win._reextract_current_panel(target, panel)
            elif action == 'recal':
                win._active_target = target
                win._active_panel_index = target.panels.index(panel)
                win._switch_stage('axis')
                win.flow.set_step(4)
                win.axis_page.load_panel(target, panel)
                win.axis_page.select_new_collection_region()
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
        if self._automatic_stopped(target):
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

        current = self._current_panel() if self._active_target is target else None
        owner = current or next(iter(target.panels), None)
        if owner is None:
            return
        for panel_index, panel in enumerate(target.panels):
            if panel is not owner:
                continue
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

        candidate = prepare_candidate(self.project, target, self._ctx.config.get("llm") or {}, panel_id=owner.panel_id)
        # This worker returns metadata only. It must not replace the entire live target.
        candidate._operation_token = self._begin_automatic_task("刻度与误差语义核对", target, owner)
        candidate._pending_edit = PendingEdit(self.project, "semantic.metadata.apply", followup=True)
        self._operation_status.set_cancel(candidate._operation_token, lambda: self._cancel_metadata(target, candidate))
        candidate._metadata_response_only = True
        target._semantic_jobs_pending = getattr(target, '_semantic_jobs_pending', 0) + 1
        self._llm_thread = threading.Thread(
            target=self._operation_status.worker(candidate._operation_token, self._llm_semantics_worker,
                                                 candidate, resolver, rescue_jobs, self._audit), daemon=True)
        try:
            self._llm_thread.start()
        except Exception:
            target._semantic_jobs_pending = max(0, target._semantic_jobs_pending - 1)
            candidate._pending_edit.finish()
            self._operation_status.finish(candidate._operation_token, "未启动")
            raise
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
            # Units are reviewed with axis images and explicit IDs by P9.
        except Exception:
            pass  # 静默降级：LLM 失败不影响规则结果
        self._llm_semantics_ready.emit(target, payload)

    @finish_candidate_task
    def _on_llm_semantics_ready(self, target: ExtractionTarget, payload: dict) -> None:
        """GUI 线程：应用 LLM 结果（定标兜底 + 点元数据 + 顶栏状态）。"""
        edit = getattr(target, "_pending_edit", None) if getattr(target, "_metadata_response_only", False) else None
        original = getattr(target, "_history_job", {}).get("target", target)
        try:
            with edit.completing() if edit else nullcontext(True) as live:
                if live:
                    self._commit_llm_semantics(target, payload)
        finally:
            original._semantic_jobs_pending = max(0, getattr(original, '_semantic_jobs_pending', 0) - 1)
            if (not self._automatic_stopped(original) and not original._semantic_jobs_pending
                    and getattr(original, '_legend_units_auto_requested', False)):
                original._legend_units_auto_requested = False
                self.legend_units.request(original, automatic=True)

    def _commit_llm_semantics(self, target, payload):
        original = getattr(target, "_history_job", {}).get("target", target)
        if getattr(target, "_metadata_response_only", False):
            job = target._history_job
            origin = job["project"]
            from app.workbench.calibration_adoption import dependencies_valid
            outcome = ("discarded_context" if origin is not self.project else
                       "discarded_deleted" if not any(t is original for t in origin.targets) else
                       "discarded_dependencies" if not dependencies_valid(origin,original,job.get('calibration_dependencies')) else
                       "discarded_scope" if job.get("scope_revision", 0) != getattr(original, "_scope_revision", 0) else
                       "discarded_manual" if original.extraction_mode == "manual" else "response_received")
            checkpoint(origin, "semantic.response", "algorithm", {
                **payload, "target_id": original.target_id, "model": job["model"],
                "candidate": target.to_dict(), "outcome": outcome,
            }, force=True)
            self._recover_detached_project(origin)
            if outcome != "response_received":
                return
            self._apply_llm_semantics_payload(target, payload)
            applied = commit_candidate(self.project, target, 'semantic.metadata.apply', {'response': payload})
            if applied is not None:
                self.project.llm_usage = self._audit.summary().get("records", [])
                self._refresh_ai_status()
                self._refresh_problems()
            return
        if hasattr(target, '_history_job'):
            self._commit_background_candidate(target, 'semantic.schema', payload,
                reject_reason='discarded_manual' if original.extraction_mode == 'manual' else None)

    def _commit_background_candidate(self, candidate, action, details, *, reject_reason=None):
        job = getattr(candidate, "_history_job", {})
        origin = job.get("project", self.project)
        if job and job.get("scope_revision", 0) != getattr(job["target"], "_scope_revision", 0):
            reject_reason = "discarded_scope"
        edit = getattr(candidate, "_pending_edit", None)
        with edit.completing() if edit else nullcontext(True) as live:
            if not live:
                reject_reason = "discarded_undo"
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
        from app.workbench.calibration_adoption import adopted,protected_axis,protected_point
        owner = target._history_job["panel_id"]
        # —— 定标兜底应用（刻度被用户改过则跳过该面板）
        for rescue in payload.get("rescues", []):
            panel_index, values, kind, n_ticks = rescue[:4]
            original_group = rescue[4] if len(rescue) > 4 else None
            if not 0 <= panel_index < len(target.panels):
                continue
            panel = target.panels[panel_index]
            if panel.panel_id != owner:
                continue
            x_group = panel.group("x")
            if adopted(panel) or x_group is not None and protected_axis(x_group):continue
            if (x_group is None or len(x_group.ticks) != n_ticks or len(values) != n_ticks
                    or (original_group is not None and x_group.to_dict() != original_group)):
                continue  # 用户已编辑刻度——不覆盖
            from app.workbench.models import AxisTick

            new_ticks = []
            for tick, value in zip(x_group.ticks, values):
                if value is None:
                    new_ticks.append(tick)
                else:
                    revised=deepcopy(tick)
                    revised.value=float(value)
                    revised.kind="full-date" if kind=="datetime" else "numeric"
                    revised.confidence=min(0.95,tick.confidence+0.2)
                    new_ticks.append(revised)
            x_group.ticks = new_ticks
            self._engine.recalc.refit_axis_group(x_group)
            self._engine.recalc.recompute_panel(panel)
        error_type = payload.get("error_type")
        for panel in target.panels:
            if panel.panel_id != owner or adopted(panel):continue
            for series in panel.series:
                for point in series.points:
                    if (error_type and error_type != "Unknown"
                            and not point.extra.get("manual_error_type")
                            and not protected_point(point)):
                        point.extra["error_type"] = error_type

    def _points_changed(self) -> None:
        from app.workbench.calibration_adoption import invalidate,refresh_human_provenance
        panel = self._current_panel()
        if panel is not None:
            invalidate(self.project, self._active_target)
            refresh_human_provenance(panel)
            panel._extract_revision = getattr(panel, '_extract_revision', 0) + 1
            self._retire_target_jobs(self._active_target)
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

    def _refresh_problems(self, *, prepare_conditions=True) -> None:
        if prepare_conditions:
            from app.workbench.printed_conditions import prepare_printed_conditions
            prepare_printed_conditions(self.project)
        problems = []
        for target in self.project.targets:
            problems.extend(collect_problems(target))
        self.problem_center.set_problems(problems)

    @before_navigation
    def _locate_problem(self, problem) -> None:
        if not self._allow_axis_scope_change():
            return
        target = next((t for t in self.project.targets if t.target_id == problem.target_id), None)
        panel = next((p for p in target.panels if p.panel_id == problem.panel_id), None) if target else None
        match = None
        if panel and problem.point_id:
            match = next(((s, p) for s in panel.series for p in s.points if p.point_id == problem.point_id), None)
        if panel is None or (problem.point_id and match is None):
            self._refresh_problems()
            self.statusBar().showMessage("该问题对应的点或子图已移除。", 5000)
            return
        self._select_panel(target, target.panels.index(panel))
        if self._document is not None and self.doc_page._current_page != target.page_no:
            self.doc_page._goto(target.page_no)
        if match is None:
            self._switch_stage("axis")
            self.axis_page.load_panel(target, panel, restore_snapshot=problem.code.startswith('REFRAME_'))
            self.flow.set_step(4)
            if problem.tick_id:
                for index, axis in enumerate(panel.axis_groups):
                    if axis.group_id == problem.axis_id:
                        tick = next((t for t in (*axis.ticks, *axis.draft_ticks) if t.tick_id == problem.tick_id), None)
                        if tick is not None:
                            self.axis_page.tabs.setCurrentIndex(index)
                            self.axis_page._select_tick(axis, tick)
                        break
        else:
            page = self.points_page
            showing_panel = page.isVisible() and page._target is target and page._panel is panel
            self._switch_stage("points")
            if not showing_panel:
                page.load_panel(target, panel)
            self.flow.set_step(7)
            self.statusBar().showMessage(page.locate_problem_point(*match), 5000)
        if problem.pixel:
            view = self.points_page.image_view if match else self.axis_page.image_view
            if match and problem.code.startswith('REFRAME_ENDPOINT_'):
                self.points_page._clear_selection_anchors()
                self.points_page._draw_selection_anchor(match[1], *problem.pixel, True)
            view.centerOn(*problem.pixel)
        if not problem.actionable:
            return
        warnings = [w for w in panel.warnings if w.get('code')==problem.code
                    and w.get('point_id','')==problem.point_id
                    and w.get('axis_group_id','')==problem.axis_id and w.get('calibration_choices')]
        if len(warnings)!=1 or self._operation_status.is_busy(target,panel):
            return
        warning = warnings[0]
        from PySide6.QtWidgets import QInputDialog
        choices = warning['calibration_choices']
        selected, ok = QInputDialog.getItem(self,'核对原图并选择',warning['message'],choices,0,False)
        if not ok or self._active_target is not target or self._current_panel() is not panel:
            return
        from app.workbench.calibration_recovery import apply_calibration_suggestion
        with transaction(self.project,'calibration.printed.adopt','human',
                         dict(target_id=target.target_id,panel_id=panel.panel_id,
                              point_id=problem.point_id,axis_id=problem.axis_id,choice=selected)):
            applied = apply_calibration_suggestion(panel,warning,choices.index(selected))
        if applied:
            self._axis_region_edit_started(target,panel)
            if match is None:
                self.axis_page.load_panel(target,panel,restore_snapshot=True)
            else:
                self.points_page.load_panel(target,panel)
            self._refresh_problems()
        self.statusBar().showMessage('已采用所选原图依据，可撤回。' if applied else '输入已更改，请重新核对。',8000)

    # ------------------------------------------------------------------ 工程/导出/LLM

    def _save_project_as(self) -> bool:
        return self._save_project(as_new=True)

    @manual_save
    def _save_project(self, as_new: bool = False) -> bool:
        from app.gui.command_log import command
        with command('project.save', project=str(self._project_file_path or ''), as_new=as_new) as result:
            return self._write_project_files(as_new,result)

    def _write_project_files(self, as_new, result):
        for key, pending in list(getattr(self, "_unsaved_recovery", {}).items()):
            self._unsaved_recovery.pop(key)
            self._recover_detached_project(pending)
        if not self.project.document_path:
            result['outcome'] = 'no_document'
            QMessageBox.information(self, "保存工程", "请先打开文档")
            return False
        previous_path = self._project_file_path
        paper_name = (previous_path.stem if previous_path else
                      Path(self.project.source_document_name or self.project.document_path).stem)
        if self._migration_copy:
            paper_name += "（迁移）"
        directory = previous_path.parent if previous_path else Path(self.project.document_path).parent
        if previous_path is None or as_new:
            chosen = QFileDialog.getExistingDirectory(
                self, f"选择保存位置（{paper_name}.sfeproj + {paper_name}.xlsx）", str(directory))
            if not chosen:
                result['outcome'] = 'directory_cancelled'
                return False
            directory = Path(chosen)
        path = directory / f"{paper_name}.sfeproj"
        if path != previous_path or as_new:
            if path.exists() or path.with_suffix(".xlsx").exists():
                answer = QMessageBox.question(
                    self, "替换已有工程和汇总表？", f"保存位置已有同名文件，将更新：\n{path}\n{path.with_suffix('.xlsx')}",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
                if answer != QMessageBox.StandardButton.Yes:
                    result['outcome'] = 'overwrite_cancelled'
                    return False
        focused = QApplication.focusWidget() if QApplication.instance() is not None else None
        if focused is not None:
            focused.clearFocus()
        if any(t.kind == 'table' for t in self.project.targets):
            from app.tables.blank_dimensions import compact_project_tables
            if self._active_target is not None and self._active_target is self.table_page.target:
                self.table_page.finish_blank_edits()
            compact_project_tables(self.project)
        self._log_correction_snapshot()
        self._capture_project_view()
        from app.gui.command_log import command_id
        save_details = dict(operation_id=command_id(), project=str(path))
        result.update(project=str(path),xlsx=str(path.with_suffix('.xlsx')))
        checkpoint(self.project, "project.save.prepare", "system", save_details)
        from copy import deepcopy
        workbook_error = None
        try:
            with self._busy("正在保存完整工程和文献汇总表"):
                checkpoint(self.project, "project.save.prepare", "system", save_details)
                source_digest = (project_content_digest(self.project)
                                 if any(t.kind == 'table' for t in self.project.targets) else None)
                snapshot = WorkbenchProject.from_dict(deepcopy(self.project.to_dict()))
                snapshot.source_document_bytes = self.project.source_document_bytes
                snapshot.rendered_pdf_bytes = self.project.rendered_pdf_bytes
                data_step(save_project_pair, snapshot, path)
        except TaskCancelled:
            result['outcome'] = 'cancelled'
            self.statusBar().showMessage('已取消保存，已有工程和 Excel 保留。', 10000)
            return False
        except WorkbookPendingError as exc:
            workbook_error = str(exc)
        except Exception as exc:
            result.update(outcome='write_failed', error=type(exc).__name__)
            QMessageBox.critical(self, "保存失败", f"工程和 Excel 未完成保存：{exc}")
            return False
        unchanged_since_snapshot = source_digest is None or project_content_digest(self.project) == source_digest
        self._finish_chart_table_edits()
        self.project.source_document_bytes = snapshot.source_document_bytes
        self.project.source_document_name = snapshot.source_document_name
        self.project.updated_at = snapshot.updated_at
        if source_digest is not None and unchanged_since_snapshot:
            saved_tables = {t.target_id: t for t in snapshot.targets if t.kind == 'table'}
            for target in self.project.targets:
                saved = saved_tables.get(target.target_id)
                if saved is not None and target.table_cells != saved.table_cells:
                    target.table_cells = saved.table_cells
                    target.table_header_rows = saved.table_header_rows
            adopt_history_tail(self.project, snapshot)
        elif source_digest is None:
            adopt_history_tail(self.project, snapshot)
        self._project_file_path = path
        self._saved_content_digest = project_content_digest(snapshot)
        self._autosave.last_view = deepcopy(snapshot.view_state)
        self.autosave_status.setText('工程与本篇文献汇总表已保存')
        self.project._model_audit_dirty = False
        self._migration_copy = False
        if workbook_error is not None:
            result['outcome'] = 'project_saved_xlsx_pending'
            self.autosave_status.setText('工程已保存，Excel 待更新')
            self.statusBar().showMessage(f'工程已保存：{path}｜Excel 待更新', 15000)
            QMessageBox.warning(self, '工程已保存，Excel 待更新',
                f'工程已保存到：{path}\nExcel 未更新：{workbook_error}\n目标文件：{path.with_suffix(".xlsx")}')
            return False
        self.statusBar().showMessage(f"已保存：{path.name} 和 {path.with_suffix('.xlsx').name}｜{path.parent}", 15000)
        result['outcome'] = 'both_saved'
        return True

    def _capture_project_view(self) -> None:
        stage = self._current_stage()
        editing_axis = stage == "axis" and self.stack.currentWidget() is self.axis_page
        pending = getattr(self.axis_page, "_pending_crop_rect", None)
        self.project.view_state = {
            "stage": stage, "page": self.doc_page._current_page,
            "chart_stage": self._chart_stage,
            "target_id": self._active_target.target_id if self._active_target else "",
            "panel_index": self._active_panel_index,
            "panel_id": self._current_panel().panel_id if self._current_panel() else "",
            "doc_zoom_index": self.doc_page.zoom_combo.currentIndex(),
            "image_views": capture_image_views(self),
            "axis_tab_index": self.axis_page.tabs.currentIndex(),
            "points_focus_mode": self.points_page._focus_mode,
            "references_visible": stage != "document" and not self.doc_page.isHidden(),
            "position": capture_position(self, stage),
            "pending_crop": ([pending.x(), pending.y(), pending.width(), pending.height()]
                             if editing_axis and pending is not None else None),
        }
        if editing_axis:
            reframe = self.panel_reframe.draft()
            if reframe is not None:
                self.project.view_state["pending_reframe"] = reframe
                self.project.view_state["pending_crop"] = None
            else:
                draft = self.axis_page.collection_region_draft()
                if draft is not None:
                    self.project.view_state["pending_collection_region"] = draft

    def _restore_project_view(self) -> None:
        self.semantic_capture.recover_pending()
        state = self.project.view_state
        self.doc_page._goto(int(state.get("page", 1)))
        self._restore_project_stage(state)
        if not self.stack.isHidden():
            self._toggle_refs(bool(state.get("references_visible", False)))
        stage = state.get("stage", "points")
        restore_position(self, stage, state.get("position", {}),
                         legacy_doc_zoom=state.get("doc_zoom_index") if "image_views" not in state else None)

    def _restore_project_stage(self, state):
        self.points_page._focus_mode = bool(state.get("points_focus_mode", True))
        target_id = state.get("target_id", "")
        target = next((t for t in self.project.targets if t.target_id == target_id), None)
        if target is None and self.project.targets:
            target = self.project.targets[0]
        self._active_target = target
        self._chart_stage = state.get('chart_stage', 'points')
        if target and target.kind == 'table':
            self._active_panel_index = 0
            self._selected_panel_id = None
            self._sync_target_selection()
            if state.get('stage') == 'document':
                self._switch_stage('document')
            else:
                self._show_table(target)
            return
        if target is None or not target.panels:
            self._active_panel_index = 0
            self._selected_panel_id = None
            self._sync_target_selection()
            stage = state.get("stage")
            if target is not None and stage in ("axis", "points"):
                self._switch_stage(stage)
                self.flow.set_step(4 if stage == "axis" else 6)
            else:
                self._switch_stage("document")
            return
        legacy_index = max(0, min(int(state.get("panel_index", 0)), len(target.panels) - 1))
        self._active_panel_index = next((i for i, panel in enumerate(target.panels)
                                         if panel.panel_id == state.get("panel_id")), legacy_index)
        self._selected_panel_id = target.panels[self._active_panel_index].panel_id
        self._sync_target_selection()
        stage = state.get("stage", "points")
        panel = self._current_panel()
        self._switch_stage(stage if stage in ("document", "axis", "points") else "points")
        if stage == "axis":
            self.axis_page.load_panel(target, panel, restore_snapshot=bool(self.project.snapshot_version))
            self.axis_page.tabs.setCurrentIndex(int(state.get("axis_tab_index", 0)))
            if state.get("pending_reframe"):
                self.panel_reframe.restore(state["pending_reframe"])
            elif state.get("pending_collection_region"):
                self.axis_page.restore_collection_region(state["pending_collection_region"])
            elif state.get("pending_crop"):
                from PySide6.QtCore import QRectF
                self.axis_page.restore_pending_crop(QRectF(*state["pending_crop"]))
            self.flow.set_step(4)
        elif stage != "document":
            self.points_page.load_panel(target, panel)
            self.flow.set_step(7)

    def _resume_project(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "恢复工程", "", f"工程 (*{'.sfeproj'})")
        if not path:
            return
        self.load_project_file(path)

    def load_project_file(self, path) -> None:
        """Save the previous project; reading a new project must never write it."""
        if not self._confirm_leaving_project():
            return
        return self._restore_project_file(path)

    @suspend_autosave
    def _restore_project_file(self, path):
        path = Path(path)
        previous_path = self._project_file_path
        try:
            with self._busy("正在恢复工程"):
                project = data_step(load_project, path)
            missing_source = project.source_document_bytes is None
            legacy_docx = (Path(project.source_document_name or project.document_path).suffix.lower() == ".docx"
                           and project.rendered_pdf_bytes is None)
            replacement = None
            if missing_source:
                original = Path(project.document_path)
                if not (project.document_hash and original.is_file()
                        and Document._hash(original) == project.document_hash):
                    prompt = ("选择与旧工程 SHA256 一致的原文" if project.document_hash else
                              "旧工程未记录摘要，请人工核对并选择当时使用的原文")
                    chosen, _ = QFileDialog.getOpenFileName(self, prompt, str(path.parent),
                                                            "原文 (*.pdf *.docx)")
                    if not chosen:
                        return
                    replacement = Path(chosen)
            recovery_errors = self._load_project_document(project, replacement, recover_tables=True)
            from app.workbench.collection import reset_manual_controls
            from app.workbench.panel_reframe import pending_reframe_scope
            draft_scope = pending_reframe_scope(project, self._engine)
            with transaction(project, 'controls.manual.reset', 'system'):
                reset_manual_controls(project, keep_scope=draft_scope)
            if not project.snapshot_version:
                from app.workbench.bitmap_semantics import reconcile_frame_titles
                edited_axes = {ev.get('details', {}).get('axis_id')
                               for ev in project.operation_history.get('events', ())
                               if ev.get('action') in ('axis.label.edit', 'axis.unit.edit')}
                if draft_scope:
                    edited_axes.update(g.group_id for t in project.targets for p in t.panels
                                       if (t.target_id, p.panel_id) == draft_scope for g in p.axis_groups)
                with transaction(project, 'axis.title.recover', 'system'):
                    for target in project.targets:
                        if target.kind != 'table' and any(
                                w.get('code') in ('AXIS_TITLE_UNCERTAIN', 'AXIS_TITLE_OCR')
                                for panel in target.panels for w in panel.warnings):
                            reconcile_frame_titles(target, target.panels, self._document, edited_axes)
            self._migration_copy = missing_source or legacy_docx
            if previous_path is None or Path(previous_path).resolve() != path.resolve():
                activate = getattr(self._ctx.config, "activate_personal_models", None)
                if activate:
                    activate()
                    self._refresh_ai_status()
            self._project_file_path = path
            from app.workbench.saved_quantitative_y import recover_quantitative_y
            restored_y = recover_quantitative_y(self._engine, project, draft_scope)
            if restored_y:
                recovery_errors.append(f'已按后续人工单位和原图刻度恢复 {restored_y} 个定量 Y 轴，已重算点值和误差，可撤回。')
            self._refresh_target_list()
            self._restore_project_view()
            self._refresh_problems()
            self._capture_project_view()
            self._saved_content_digest = project_content_digest(project)
            self._autosave.last_view = deepcopy(project.view_state)
            self.statusBar().showMessage('；'.join(recovery_errors) if recovery_errors else
                f"工程已恢复（{len(project.targets)} 个目标，人工校核状态完整保留）")
            if self._migration_copy:
                note = ("旧 DOCX 工程缺少原取点版面，请先逐页核对本机渲染的图表与点位。"
                        if legacy_docx else "旧工程已重新关联原文。")
                QMessageBox.information(self, "迁移旧工程",
                    note + "核对后点击「保存工程」，将在同目录生成带“（迁移）”的新工程和 Excel。")
            logger.info("工程恢复完成 path=%s targets=%d", path, len(project.targets))
        except TaskCancelled:
            self.statusBar().showMessage('已取消打开工程，保留当前工作现场。', 10000)
        except Exception as exc:
            logger.exception("工程恢复失败 path=%s", path)
            QMessageBox.critical(self, "恢复失败", str(exc))

    def _export_dialog(self) -> None:
        if not self.project.document_path:
            QMessageBox.information(self, "导出", "请先打开文献并完成取点")
            return
        try:
            if not self._save_project():
                return
            xlsx_path = self._project_file_path.with_suffix(".xlsx")
            self.flow.set_step(10)
            QMessageBox.information(
                self, "保存与导出完成",
                f"工程：{self._project_file_path}\n汇总表：{xlsx_path}\n"
                "本篇文献的图表数据已汇总到 Sheet1。")
            self.statusBar().showMessage(
                f"工程与本篇文献汇总表已保存：{xlsx_path.parent}")
        except Exception as exc:
            QMessageBox.critical(self, "导出失败", str(exc))

    def _preview_export_headers(self):
        if not self.project.document_path:
            QMessageBox.information(self, "预览 Excel", "请先打开工程或文献。")
            return False
        from app.gui.dialogs.workbook_preview import review_visible_workbook
        self._capture_project_view()
        return review_visible_workbook(self)

    def _llm_settings(self) -> None:
        from app.gui.dialogs.llm_settings_dialog import LLMSettingsDialog

        config = self._ctx.config
        dialog = LLMSettingsDialog(config, self)
        try:
            if not dialog.exec() or dialog.saved_change is None:
                return
            before, saved = dialog.saved_change
            from app.workbench.calibration_adoption import invalidate
            invalidate(self.project)

            def restore():
                if config.user_sections(saved) != saved:
                    raise ValueError("本机智能辅助设置已被其他操作修改，无法撤回。")
                config.save_user_sections(before)
                invalidate(self.project)
                self._refresh_ai_status()

            def replay():
                if config.user_sections(saved) != before:
                    raise ValueError('本机智能辅助设置已被其他操作修改，无法重做。')
                config.save_user_sections(saved)
                invalidate(self.project)
                self._refresh_ai_status()

            with transaction(self.project, 'settings.llm.edit', 'human', force=True):
                self.project._session_undo.push_external('settings.llm.edit', restore, replay)
            self._refresh_ai_status()
        finally:
            dialog.deleteLater()
            self.axis_page.refresh_model_calibration_status()

    def _update_undo_controls(self):
        self._undo_controls.update()

    # ------------------------------------------------------------------ 内部

    def _current_panel(self):
        if self._active_target is None or self._active_target.kind == 'table':
            return None
        panels = self._active_target.panels
        if 0 <= self._active_panel_index < len(panels):
            return panels[self._active_panel_index]
        return None

    def _finish_chart_table_edits(self):
        page = self.stack.currentWidget()
        if not self.stack.isHidden() and page in (self.points_page, self.axis_page):
            page.finish_blank_edits()

    @before_navigation
    def _switch_stage(self, stage: str, *, finish_edits=True) -> None:
        reading = stage == "document"
        self.btn_del_target.setText("删除所选项" if reading else "删除当前子图 / 表")
        next_page = None if reading else {
            "axis": self.axis_page, "points": self.points_page, "table": self.table_page,
        }[stage]
        target = self._active_target
        if stage in ("axis", "points") and target is not None and target.kind != "table" and not target.panels:
            next_page = self.empty_page
            self.empty_page.panel_selector.load(target)
        if finish_edits and next_page is not self.stack.currentWidget():
            self._finish_chart_table_edits()
        if stage != "points" and self.stack.currentWidget() is self.points_page:
            self.points_page.cancel_delete_mode()
        self.btn_undo.setVisible(True)
        self.btn_redo.setVisible(True)
        show_refs = not self.stack.isHidden() and not self.doc_page.isHidden()
        if stage in ("axis", "points"):
            self._chart_stage = stage
        if next_page is not None:
            self.stack.setCurrentWidget(next_page)
        self.stack.setVisible(not reading)
        self.doc_page.setVisible(reading)
        self.doc_page.thumbnails.setVisible(reading)
        if reading:
            self._refresh_target_list()
            self.doc_page.viewer.setFocus(Qt.OtherFocusReason)
        self._left_panel.setVisible(reading and bool(self.project.targets))
        self.btn_legend.setVisible(not reading)
        self.btn_back_doc.setVisible(False)
        if not reading:
            self._toggle_refs(show_refs)
        self._update_reframe_controls()

    def _toggle_refs(self, checked: bool) -> None:
        if self.stack.isHidden():
            return
        if checked:
            self._refresh_target_list()
        self._left_panel.setVisible(checked)
        self.doc_page.setVisible(checked)
        self.btn_back_doc.setVisible(checked)
        if checked:
            width = self.stage_splitter.width() or self.width()
            self.stage_splitter.setSizes([int(width * .15), int(width * .85)])


    def _confirm_leaving_project(self) -> bool:
        return self._autosave.save()

    def closeEvent(self, event) -> None:  # noqa: N802
        if not self._confirm_leaving_project():
            event.ignore()
            return
        session = getattr(self.project, '_session_undo', None)
        if session is not None:
            session.close()
        if self._document is not None:
            self._document.close()
        event.accept()


def _ocr_provider_factory(context: AppContext):
    shared = []
    def options():
        compute, config = context.compute, context.config
        if compute is None:
            return None
        return (dict(mode=compute.requested_mode, capabilities=compute.capabilities,
                     allow_fallback=config.get('compute.allow_fallback', True),
                     min_vram_gb=config.get('compute.min_vram_gb', 1.5)),
                {key: config.get(key, default) for key, default in
                 [('ocr.lang', 'en'), ('ocr.det_limit_side_len', 1280)]})

    def provider():
        from app.ocr.worker_process import WorkbenchOCR
        if not shared:
            settings = options()
            if settings is None:
                from app.ocr.ocr_engine import NullOCREngine
                shared.append(NullOCREngine('未配置计算设备'))
            else:
                shared.append(WorkbenchOCR(*settings))
        return shared[0]
    provider.process_options = options
    return provider
