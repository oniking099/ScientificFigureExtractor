"""主窗口：设备状态面板 + 任务表格 + 日志面板。

主线程只做展示；所有耗时任务经 TaskManager 后台执行，
工作线程通过 TaskBridge 信号（自动排队到主线程）刷新界面（第四节）。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QGridLayout, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QMainWindow, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QSplitter, QStatusBar,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.core.context import AppContext
from app.core.logger import LOGGER_NAME, get_logger
from app.core.task_manager import SUPPORTED_EXTENSIONS, Task, TaskState

logger = get_logger("gui.main_window")

STATE_LABELS = {
    TaskState.WAITING: "等待中",
    TaskState.LOADING: "读取输入",
    TaskState.PREPROCESSING: "图像预处理",
    TaskState.OCR: "OCR 识别",
    TaskState.DETECTING: "区域检测",
    TaskState.CLASSIFYING: "图表分类",
    TaskState.CALIBRATING: "坐标标定",
    TaskState.PARSING: "图表解析",
    TaskState.RECONSTRUCTING: "数据重建",
    TaskState.VALIDATING: "数值校验",
    TaskState.REVIEW: "待人工审核",
    TaskState.COMPLETED: "已完成",
    TaskState.FAILED: "失败",
    TaskState.CANCELLED: "已取消",
}


class TaskBridge(QObject):
    """跨线程桥：工作线程 emit → Qt 自动排队到主线程 slot。"""

    task_updated = Signal(object)
    fallback_notice = Signal(str)
    log_message = Signal(str)


class _GuiLogHandler:
    """把 sfe logger 的记录转发到 GUI 日志面板。"""

    def __init__(self, bridge: TaskBridge) -> None:
        self._bridge = bridge

    def install(self) -> None:
        import logging

        handler = logging.Handler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S"))

        def _emit(record: logging.LogRecord) -> None:
            try:
                self._bridge.log_message.emit(handler.format(record))
            except Exception:
                pass

        handler.emit = _emit  # type: ignore[method-assign]
        root = logging.getLogger(LOGGER_NAME)
        root.addHandler(handler)


class MainWindow(QMainWindow):
    def __init__(self, context: AppContext) -> None:
        super().__init__()
        self._ctx = context
        self._tasks: dict[str, Task] = {}
        self._dismissed_tasks = set()
        self._task_fields = list(range(5))
        self._bridge = TaskBridge()
        self._bridge.task_updated.connect(self._on_task_updated)
        self._bridge.fallback_notice.connect(self._on_fallback_notice)
        self._bridge.log_message.connect(self._append_log)
        _GuiLogHandler(self._bridge).install()
        context.task_manager.on_updated(self._bridge.task_updated.emit)
        context.compute.on_fallback(self._bridge.fallback_notice.emit)

        # 显式中文字体：offscreen/部分环境下默认字体无 CJK 字形
        from PySide6.QtGui import QFontDatabase

        families = set(QFontDatabase.families())
        for family in ("Microsoft YaHei", "Noto Sans CJK SC", "SimHei", "PingFang SC"):
            if family in families:
                self.setFont(QFont(family))
                break

        from app import APP_BUILD_DATE, APP_VERSION

        self.setWindowTitle(
            f"科研论文图表数据自动提取系统 ScientificFigureExtractor（{APP_VERSION}.{APP_BUILD_DATE}）")
        self.resize(1180, 800)
        self._build_ui()
        self._refresh_device_panel()
        logger.info("主窗口初始化完成")

    def show_welcome_once(self) -> None:
        """首次启动弹使用向导（由 main.py 在窗口显示后调用，不阻塞窗口构造）。"""
        from app.gui.dialogs.welcome_dialog import WelcomeDialog

        if self._ctx.config.get("gui.wizard_shown", False):
            return
        dialog = WelcomeDialog(self)
        dialog.exec()
        if dialog.no_show_again.isChecked():
            self._ctx.config.save_user_section("gui.wizard_shown", True)
        else:
            self._ctx.config.set("gui.wizard_shown", True)  # 本次会话不再弹

    # ------------------------------------------------------------------ UI 构建

    def _build_ui(self) -> None:
        central = QWidget()
        root_layout = QVBoxLayout(central)

        # 使用流程步骤条（顶部常驻，随任务状态高亮）
        from app.gui.widgets.flow_guide import FlowGuideBar

        self.flow_guide = FlowGuideBar()
        root_layout.addWidget(self.flow_guide)

        splitter = QSplitter(Qt.Orientation.Vertical)

        top = QWidget()
        top_layout = QVBoxLayout(top)
        top_layout.addWidget(self._build_device_group())
        top_layout.addWidget(self._build_task_group(), stretch=1)
        splitter.addWidget(top)

        log_group = QGroupBox("运行日志")
        log_layout = QVBoxLayout(log_group)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(2000)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.log_view.setFont(mono)
        log_layout.addWidget(self.log_view)
        splitter.addWidget(log_group)
        splitter.setSizes([520, 240])

        root_layout.addWidget(splitter, stretch=1)
        self.setCentralWidget(central)
        self.setStatusBar(QStatusBar())

        # 帮助菜单：随时重新查看使用流程
        from PySide6.QtGui import QAction

        menu = self.menuBar().addMenu("帮助(&H)")
        action_flow = QAction("使用流程说明", self)
        action_flow.triggered.connect(self._show_flow_help)
        menu.addAction(action_flow)

    def _show_flow_help(self) -> None:
        from app.gui.dialogs.welcome_dialog import WelcomeDialog

        dialog = WelcomeDialog(self)
        dialog.setWindowTitle("使用流程说明")
        dialog.no_show_again.hide()
        dialog.exec()

    def _build_device_group(self) -> QGroupBox:
        group = QGroupBox("计算环境")
        grid = QGridLayout(group)

        grid.addWidget(QLabel("计算模式："), 0, 0)
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("自动（优先 GPU）", "auto")
        self.mode_combo.addItem("强制 CPU", "cpu")
        self.mode_combo.addItem("强制 GPU（不可用自动回退 CPU）", "gpu")
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        grid.addWidget(self.mode_combo, 0, 1)

        self.device_labels: dict[str, QLabel] = {}
        rows = [("计算设备", 1), ("GPU", 2), ("显存", 3), ("加速状态", 4), ("CPU 并行", 5)]
        for name, row in rows:
            grid.addWidget(QLabel(f"{name}："), row, 0)
            label = QLabel("-")
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.device_labels[name] = label
            grid.addWidget(label, row, 1)

        hint = QLabel("计算模式由 ComputeManager 统一管理；GPU 不可用时自动回退 CPU 并提示。")
        hint.setStyleSheet("color: gray;")
        grid.addWidget(hint, 0, 2, 6, 1)
        return group

    def _build_task_group(self) -> QGroupBox:
        group = QGroupBox("任务")
        layout = QVBoxLayout(group)

        btn_row = QHBoxLayout()
        self.btn_add = QPushButton("添加文件…")
        self.btn_add.clicked.connect(self._on_add_files)
        self.btn_review = QPushButton("审核结果…")
        self.btn_review.clicked.connect(self._on_review_selected)
        self.btn_export = QPushButton("导出结果…")
        self.btn_export.clicked.connect(self._on_export_selected)
        self.btn_llm = QPushButton("LLM 设置…")
        self.btn_llm.clicked.connect(self._on_llm_settings)
        self.btn_open_dir = QPushButton("打开任务目录")
        self.btn_open_dir.clicked.connect(self._on_open_workdir)
        self.btn_cancel = QPushButton("取消所选任务")
        self.btn_cancel.clicked.connect(self._on_cancel_selected)
        self.btn_clear = QPushButton("清除已结束任务")
        self.btn_clear.clicked.connect(self._on_clear_finished)
        for btn in (self.btn_add, self.btn_review, self.btn_export, self.btn_llm,
                    self.btn_open_dir, self.btn_cancel, self.btn_clear):
            btn_row.addWidget(btn)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)
        # 流程提示（对应步骤条 ①→④）
        self.btn_add.setToolTip("第 1 步：选择论文 PDF 或图表图片（可多选），任务立即自动开始识别")
        self.btn_review.setToolTip("第 3 步：选中「已完成」的任务后点击——核对并修正自动识别的数据")
        self.btn_export.setToolTip("第 4 步：审核后导出 Excel / CSV / JSON 三种格式")
        self.btn_llm.setToolTip("可选：配置 LLM 语义解析（选厂商→填 Key），关闭不影响基础功能")
        self.btn_open_dir.setToolTip("查看任务工作目录：页面图、OCR 结果、区域检测、Debug 图、最终数据")
        self.btn_cancel.setToolTip("取消选中的进行中任务")
        self.btn_clear.setToolTip("从列表中移除已结束的任务（不删除工作目录数据）")

        from app.gui.widgets.editable_table import EditableTable
        self._task_labels = ("任务 ID", "文件", "状态", "进度", "说明")
        self.task_table = EditableTable(0, 0)
        self.task_table.set_structure_delete_handler(self._delete_task_sections)
        self.task_table.set_structure_history(lambda: (tuple(self._task_fields), frozenset(self._dismissed_tasks)),
                                              self._restore_task_structure)
        self.task_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.task_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.task_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.task_table.itemSelectionChanged.connect(self._on_selection_changed)
        layout.addWidget(self.task_table)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        layout.addWidget(self.progress_bar)
        return group

    # ------------------------------------------------------------------ 设备面板

    def _refresh_device_panel(self) -> None:
        info = self._ctx.compute.describe()
        for name, label in self.device_labels.items():
            label.setText(info.get(name, "-"))
        if "CPU 并行" in self.device_labels:
            self.device_labels["CPU 并行"].setText(f"{self._ctx.config.cpu_workers()} 线程")
        device = self._ctx.compute.get_device()
        color = "#0a7d32" if device.is_gpu else "#8a6d00"
        self.device_labels["加速状态"].setStyleSheet(f"color: {color}; font-weight: bold;")

    def _on_mode_changed(self) -> None:
        mode = self.mode_combo.currentData()
        try:
            self._ctx.set_compute_mode(mode)
        except Exception as exc:
            QMessageBox.warning(self, "计算模式切换失败", str(exc))
            return
        self._refresh_device_panel()
        self.statusBar().showMessage(f"计算模式已切换：{self._ctx.compute.summary_line()}", 5000)

    def _on_fallback_notice(self, reason: str) -> None:
        QMessageBox.information(self, "已自动切换到 CPU", reason)
        self._refresh_device_panel()

    # ------------------------------------------------------------------ 任务操作

    def _on_add_files(self) -> None:
        exts = " ".join(f"*{ext}" for ext in sorted(SUPPORTED_EXTENSIONS))
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择 PDF / 图片文件", "",
            f"支持的文件 ({exts});;PDF (*.pdf);;图片 ({exts})",
        )
        if not files:
            return
        try:
            task = self._ctx.task_manager.submit(files)
            self.flow_guide.set_step(2)  # ② 自动识别中
            self.statusBar().showMessage(
                f"任务 {task.task_id} 已提交（{len(files)} 个文件）——正在自动识别，"
                "完成后点「审核结果…」进入下一步", 10000)
        except Exception as exc:
            QMessageBox.critical(self, "任务提交失败", str(exc))

    def _on_llm_settings(self) -> None:
        try:
            from app.gui.dialogs.llm_settings_dialog import LLMSettingsDialog

            dialog = LLMSettingsDialog(self._ctx.config, self)
            if dialog.exec():
                info = "已启用" if self._ctx.config.get("llm.enabled") else "已关闭"
                self.statusBar().showMessage(
                    f"LLM 设置已保存（{info}）：{self._ctx.config.get('llm.model', '')}",
                    6000,
                )
        except Exception as exc:
            QMessageBox.critical(self, "设置窗口打开失败", str(exc))

    def _on_review_selected(self) -> None:
        task_id = self._selected_task_id()
        task = self._tasks.get(task_id) if task_id else None
        if task is None or task.state != TaskState.COMPLETED:
            self.statusBar().showMessage("请选择一个已完成任务再审核", 4000)
            return
        finals = sorted((task.work_dir / "final").glob("results_*.json"))
        if not finals:
            QMessageBox.information(self, "无结果", "该任务没有生成结果文件")
            return
        try:
            from app.review.correction_model import ReviewSession

            session = ReviewSession.load(finals[0])
            from app.gui.review.review_window import ReviewWindow

            self._review_window = ReviewWindow(session)
            self._review_window.show()
            self.flow_guide.set_step(4)  # ④ 审核完可导出
            self.statusBar().showMessage(
                "审核窗口已打开：双击表格单元格修改数据（需填理由），改完保存修正 → 回主界面点「导出结果…」",
                12000)
        except Exception as exc:
            QMessageBox.critical(self, "审核窗口打开失败", str(exc))

    def _on_export_selected(self) -> None:
        task_id = self._selected_task_id()
        task = self._tasks.get(task_id) if task_id else None
        if task is None or task.state != TaskState.COMPLETED:
            self.statusBar().showMessage("请选择一个已完成任务再导出", 4000)
            return
        from PySide6.QtWidgets import QFileDialog

        directory = QFileDialog.getExistingDirectory(self, "选择导出目录")
        if not directory:
            return
        import json as _json
        from pathlib import Path as _Path

        from app.io.exporter import export_all
        from app.models.schemas import DataRecord

        outputs = {}
        for final_file in sorted((task.work_dir / "final").glob("results_*.json")):
            data = _json.loads(final_file.read_text(encoding="utf-8"))
            records = [DataRecord.from_dict(r) for r in data.get("records", [])]
            columns = None
            if (final_file.parent / 'corrections.json').is_file():
                from app.gui.review.review_window import review_columns
                from app.review.correction_model import ReviewSession
                session = ReviewSession.load(final_file)
                records = session.export_records()
                columns = dict(review_columns(session, records))
            outputs.update(export_all(
                records, data.get("tables", []), _Path(directory),
                validation=data.get("validation"), base_name=f"results_{data.get('source_file', 'out').rsplit('.', 1)[0]}",
                columns=columns,
            ))
        if outputs:
            self.flow_guide.set_step(4, all_done=True)  # 全流程完成 ✓
            self.statusBar().showMessage(
                "✅ 全流程完成——可继续「添加文件…」处理下一篇论文", 10000)
            QMessageBox.information(
                self, "导出完成", "\n".join(f"{k}: {v}" for k, v in outputs.items())
            )

    def _on_cancel_selected(self) -> None:
        task_id = self._selected_task_id()
        if not task_id:
            self.statusBar().showMessage("请先在表格中选择任务", 3000)
            return
        if self._ctx.task_manager.cancel(task_id):
            self.statusBar().showMessage(f"已请求取消 {task_id}", 3000)

    def _on_clear_finished(self) -> None:
        for row in range(self.task_table.rowCount() - 1, -1, -1):
            item = self.task_table.item(row, 0)
            task_id = item.data(Qt.ItemDataRole.UserRole) if item else None
            task = self._tasks.get(task_id) if task_id else None
            if task and task.state.is_terminal:
                self.task_table.removeRow(row)
                self._tasks.pop(task.task_id, None)
        if not self.task_table.rowCount():
            self.task_table.setColumnCount(0)

    def _delete_task_sections(self, kind, indices):
        if kind == 'column':
            removed = set(indices)
            self._task_fields = [key for i,key in enumerate(self._task_fields) if i not in removed]
        else:
            for row in indices:
                item = self.task_table.item(row, 0)
                if item is not None:
                    self._dismissed_tasks.add(item.data(Qt.UserRole))
        self._redraw_task_list()

    def _restore_task_structure(self, state):
        fields, dismissed = state
        self._task_fields, self._dismissed_tasks = list(fields), set(dismissed)
        self._redraw_task_list()

    def _redraw_task_list(self):
        self.task_table.setRowCount(0)
        self.task_table.setColumnCount(0)
        for task in self._tasks.values():
            self._display_task_row(task)

    def _on_open_workdir(self) -> None:
        work_root = self._ctx.config.resolve_path(self._ctx.config.get("tasks.work_root", "tasks"))
        work_root.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(work_root))  # noqa: S606
        else:
            subprocess.Popen(["xdg-open", str(work_root)])

    def _selected_task_id(self) -> str | None:
        selected = self.task_table.selectedItems()
        if not selected:
            return None
        return self.task_table.item(selected[0].row(), 0).data(Qt.ItemDataRole.UserRole)

    def _on_selection_changed(self) -> None:
        task_id = self._selected_task_id()
        if task_id and task_id in self._tasks:
            self._update_progress_bar(self._tasks[task_id])

    # ------------------------------------------------------------------ 任务刷新

    @staticmethod
    def _step_hint(task: Task) -> str:
        """说明列的"下一步"指引——告诉用户当前该做什么。"""
        if task.state == TaskState.COMPLETED:
            return "✅ 完成 → 下一步：点「审核结果…」"
        if task.state == TaskState.FAILED:
            return f"❌ 失败：{task.error or '见日志'}"
        if task.state == TaskState.CANCELLED:
            return "已取消"
        return task.detail or "自动识别中…"

    def _on_task_updated(self, task: Task) -> None:
        self._tasks[task.task_id] = task
        if task.state == TaskState.COMPLETED:
            self.flow_guide.set_step(3)  # ③ 可以审核了
        self._display_task_row(task)
        self._update_progress_bar(task)
        summary = self._ctx.task_manager.stats_summary()
        self.statusBar().showMessage(
            f"任务 {summary['total']} | 进行中 {summary['active']} | 完成 {summary['completed']}"
            f" | 失败 {summary['failed']} | 待审核 {summary['review']}"
        )

    def _display_task_row(self, task):
        if task.task_id in self._dismissed_tasks or not self._task_fields:
            return
        if self.task_table.columnCount() != len(self._task_fields):
            self.task_table.setColumnCount(len(self._task_fields))
            self.task_table.setHorizontalHeaderLabels([self._task_labels[k] for k in self._task_fields])
        row = self._find_row(task.task_id)
        if row is None:
            row = self.task_table.rowCount()
            self.task_table.insertRow(row)
            for col in range(len(self._task_fields)):
                self.task_table.setItem(row, col, QTableWidgetItem())
            self.task_table.item(row, 0).setData(Qt.ItemDataRole.UserRole, task.task_id)
        values = [
            task.task_id,
            f"{len(task.input_files)} 个",
            STATE_LABELS.get(task.state, task.state.value),
            f"{task.progress * 100:.0f}%",
            self._step_hint(task),
        ]
        for col, key in enumerate(self._task_fields):
            self.task_table.item(row, col).setText(values[key])

    def _find_row(self, task_id: str) -> int | None:
        for row in range(self.task_table.rowCount()):
            item = self.task_table.item(row, 0)
            if item and item.data(Qt.ItemDataRole.UserRole) == task_id:
                return row
        return None

    def _update_progress_bar(self, task: Task) -> None:
        self.progress_bar.setValue(int(task.progress * 100))

    def _append_log(self, message: str) -> None:
        self.log_view.appendPlainText(message)

    # ------------------------------------------------------------------ 退出

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        active = [t for t in self._tasks.values() if not t.state.is_terminal]
        if active:
            answer = QMessageBox.question(
                self, "仍有任务运行中",
                f"还有 {len(active)} 个任务未结束，退出将放弃这些任务。确定退出？",
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        self._ctx.task_manager.shutdown(wait=False)
        event.accept()
