"""原文阅读器页（P2/P3）：PDF/DOCX 查看 + 人工框选。

- 页导航 / 缩略图 / 缩放(适应宽度/页面/100-800%) / 平移 / 搜索 / 图题跳转
- 框选模式：拖出矩形 → 发射 page 坐标(pt) 框选信号（P3 人工入口）
- 「自动发现图表」：AUTO 入口（用户未框选时使用）
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
    QSplitter, QVBoxLayout, QWidget,
)

from app.gui.widgets.chart_image_view import ChartImageView
from app.io.document import Document
from app.workbench.engine import WorkbenchEngine

VIEW_DPI = 200.0


class DocumentPage(QWidget):
    """阶段①②：原文查看 + 提取目标确定。"""

    manual_selected = Signal(int, tuple)      # page_no, (x1,y1,x2,y2) page pt
    auto_discover_requested = Signal(int)
    target_created = Signal(object)           # ExtractionTarget
    legend_selected = Signal(int, tuple)      # 【E3b】图例补充框选（page_no, bbox_pt）
    information_selected = Signal(int, tuple)
    information_cancelled = Signal()

    def __init__(self, engine: WorkbenchEngine, parent=None) -> None:
        super().__init__(parent)
        self._engine = engine
        self._doc: Optional[Document] = None
        self._view_dpi = VIEW_DPI
        self._information_mode = False
        self._information_candidate = None
        self._information_rect = None
        self._build_ui()
        from PySide6.QtGui import QShortcut, QKeySequence
        self._cancel_information_shortcut = QShortcut(QKeySequence("Esc"), self)
        self._cancel_information_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._cancel_information_shortcut.activated.connect(self.cancel_information_mode)
        self.btn_select.toggled.connect(self._information_selection_toggled)

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        toolbar = QHBoxLayout()
        self.btn_prev = QPushButton("◀ 上一页")
        self.btn_next = QPushButton("下一页 ▶")
        self.page_combo = QComboBox()
        self.page_combo.setMinimumWidth(110)
        self.zoom_combo = QComboBox()
        for label in ("适应宽度", "适应页面", "100%", "200%", "400%", "800%"):
            self.zoom_combo.addItem(label)
        self.search_combo = QComboBox()
        self.search_combo.setEditable(True)
        self.search_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.search_combo.setMinimumWidth(200)
        self.btn_search = QPushButton("搜索")
        self.btn_select = QPushButton("框选图表区域")
        self.btn_select.setCheckable(True)
        self.btn_auto = QPushButton("发现本页图表…")
        self.btn_select.setStyleSheet("QPushButton:checked { background: #f0ad4e; }")
        for widget in (self.btn_prev, self.page_combo, self.btn_next, self.zoom_combo,
                       self.search_combo, self.btn_search):
            toolbar.addWidget(widget)
        toolbar.addStretch(1)
        layout.addLayout(toolbar)
        selection_bar = QHBoxLayout()
        for widget in (self.btn_select, self.btn_auto):
            selection_bar.addWidget(widget)
        selection_bar.addStretch(1)
        layout.addLayout(selection_bar)

        self.information_bar = QWidget()
        info_layout = QHBoxLayout(self.information_bar)
        info_layout.setContentsMargins(0, 0, 0, 0)
        self.information_hint = QLabel("框选要补充的图注、图例或其他文字，可切换页码。")
        self.btn_information_confirm = QPushButton("确认补充")
        self.btn_information_cancel = QPushButton("取消")
        info_layout.addWidget(self.information_hint, 1)
        info_layout.addWidget(self.btn_information_confirm)
        info_layout.addWidget(self.btn_information_cancel)
        self.information_bar.hide()
        layout.addWidget(self.information_bar)
        self.btn_information_confirm.clicked.connect(self.confirm_information_selection)
        self.btn_information_cancel.clicked.connect(self.cancel_information_mode)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.thumbnails = QListWidget()
        self.thumbnails.setFixedWidth(120)
        self.thumbnails.setIconSize(self.thumbnails.iconSize())
        splitter.addWidget(self.thumbnails)

        self.viewer = ChartImageView()
        splitter.addWidget(self.viewer)
        splitter.setSizes([150, 900])
        layout.addWidget(splitter, stretch=1)

        self.hint = QLabel("框选图表后自动定标；需要时在定标页或取点页切换人工。共享刻度请一起框入。")
        self.hint.setStyleSheet("color: gray;")
        layout.addWidget(self.hint)

        # 事件
        self.btn_prev.clicked.connect(lambda: self._goto(self._current_page - 1))
        self.btn_next.clicked.connect(lambda: self._goto(self._current_page + 1))
        self.page_combo.currentIndexChanged.connect(lambda _: self._goto(self.page_combo.currentText() and int(self.page_combo.currentText()) or 1))
        self.zoom_combo.currentIndexChanged.connect(self._apply_zoom)
        self.btn_search.clicked.connect(self._search)
        self.btn_select.toggled.connect(self.viewer.set_rubber_mode)
        self.btn_auto.clicked.connect(self._auto_discover)
        self.viewer.rubber_selected.connect(self._on_rubber)
        self.thumbnails.currentRowChanged.connect(lambda row: self._goto(row + 1))

    # ------------------------------------------------------------------ 文档

    def load_document(self, doc: Document) -> None:
        self._doc = doc
        self.cancel_information_mode()
        self.page_combo.blockSignals(True)
        self.page_combo.clear()
        self.page_combo.addItems([str(i + 1) for i in range(doc.page_count)])
        self.page_combo.blockSignals(False)
        self._build_thumbnails()
        self._goto(1)

    def _build_thumbnails(self) -> None:
        from PySide6.QtGui import QIcon

        from app.gui.widgets.chart_image_view import ndarray_to_pixmap

        self.thumbnails.blockSignals(True)
        self.thumbnails.clear()
        for page_no in range(1, self._doc.page_count + 1):
            thumb = self._doc.render_page(page_no, 24)
            pixmap = ndarray_to_pixmap(thumb).scaledToWidth(130)
            self.thumbnails.addItem(QListWidgetItem(QIcon(pixmap), f"第 {page_no} 页"))
        self.thumbnails.blockSignals(False)

    @property
    def _current_page(self) -> int:
        return getattr(self, "_page_no", 1)

    def _goto(self, page_no: int) -> None:
        if self._doc is None or page_no < 1 or page_no > self._doc.page_count:
            return
        if self._information_mode:
            self._clear_information_selection()
        self._page_no = page_no
        image = self._doc.render_page(page_no, self._view_dpi)
        self.viewer.set_image(image)
        self.zoom_combo.setCurrentIndex(0)  # 默认适应宽度（全宽显示，纵向滚动）
        self.page_combo.setCurrentIndex(page_no - 1)
        self.thumbnails.setCurrentRow(page_no - 1)

    # ------------------------------------------------------------------ 缩放/搜索

    def _apply_zoom(self) -> None:
        """zoom_to 的百分比按 100%=屏幕1:1 换算（scene 像素→屏幕像素）。"""
        text = self.zoom_combo.currentText()
        width, height = self.viewer.image_size()
        if text == "适应宽度":
            # 只匹配视口宽度（纵向滚动浏览）
            self.viewer.zoom_to(self.viewer.viewport().width() / max(width, 1.0))
        elif text == "适应页面":
            self.viewer.reset_zoom()
        else:
            percent = int(text.strip("%")) / 100.0
            self.viewer.zoom_to(percent * self._view_dpi / 96.0)  # 96dpi 屏幕基准

    def _search(self) -> None:
        query = self.search_combo.currentText().strip()
        if not query or self._doc is None:
            return
        results = self._doc.search(query)
        self.search_combo.blockSignals(True)
        self.search_combo.clear()
        self.search_combo.addItem(query)
        for hit in results[:20]:
            self.search_combo.addItem(f"第{hit.page}页")
        self.search_combo.blockSignals(False)
        if results:
            self._goto(results[0].page)
            scale = self._view_dpi / 72.0
            x1, y1, x2, y2 = results[0].rect
            self.viewer.add_rect(x1 * scale, y1 * scale, x2 * scale, y2 * scale,
                                 color="#2ecc71", width=2)
            self.hint.setText(f"“{query}” 共 {len(results)} 处（下拉框逐个跳转）；绿色框为当前命中。")
        else:
            self.hint.setText(f"未找到 “{query}”。")

    # ------------------------------------------------------------------ 框选（P3 人工入口）

    def enter_legend_mode(self) -> None:
        """【E3b】图例补充框选模式：框选只上报区域、不建目标（主窗口消费）。"""
        self.cancel_information_mode()
        self._legend_mode = True
        self.btn_select.setChecked(True)
        self.hint.setText("图例框选模式：请在原文中框选图例区域（成排系列名文字）…")

    def enter_information_mode(self, role: str = "") -> None:
        self._legend_mode = False
        self._information_mode = True
        self._clear_information_selection()
        self.information_bar.show()
        for widget in (self.btn_select, self.btn_auto,
                       self.search_combo, self.btn_search):
            widget.hide()
        self.btn_select.setChecked(True)
        self.hint.setText("框好后点击“确认补充”，自动识别并返回原页面；Esc 取消。")

    def _clear_information_selection(self) -> None:
        self._information_candidate = None
        if self._information_rect is not None:
            try:
                scene = self._information_rect.scene()
                if scene is not None:
                    scene.removeItem(self._information_rect)
            except RuntimeError:
                pass  # Changing PDF page deletes its old scene items.
            self._information_rect = None
        self.btn_information_confirm.setEnabled(False)
        self.information_hint.setText("框选要补充的图注、图例或其他文字，可切换页码。")

    def _finish_information_mode(self) -> None:
        self._information_mode = False
        self.btn_select.setChecked(False)
        self._clear_information_selection()
        self.information_bar.hide()
        for widget in (self.btn_select, self.btn_auto,
                       self.search_combo, self.btn_search):
            widget.show()

    def confirm_information_selection(self) -> None:
        if not self._information_mode or self._information_candidate is None:
            return
        page_no, bbox_pt = self._information_candidate
        self._finish_information_mode()
        self.hint.setText("已确认补充信息，返回原页面后自动识别。")
        self.information_selected.emit(page_no, bbox_pt)

    def cancel_information_mode(self) -> None:
        if self._information_mode:
            self._finish_information_mode()
            self.hint.setText("已取消补充信息框选。")
            self.information_cancelled.emit()

    def _information_selection_toggled(self, checked: bool) -> None:
        if not checked and self._information_mode:
            self.cancel_information_mode()

    def _on_rubber(self, x1: float, y1: float, x2: float, y2: float) -> None:
        if self._doc is None:
            return
        scale = self._view_dpi / 72.0
        bbox_pt = (x1 / scale, y1 / scale, x2 / scale, y2 / scale)
        if self._information_mode:
            import math
            if not all(math.isfinite(v) for v in bbox_pt) or x2 <= x1 or y2 <= y1:
                return
            self._clear_information_selection()
            self._information_candidate = (self._page_no, bbox_pt)
            self._information_rect = self.viewer.add_rect(x1, y1, x2, y2, color="#2ecc71")
            self.btn_information_confirm.setEnabled(True)
            self.information_hint.setText("已框选，可重新拖框；点击“确认补充”后返回原页面。")
            return
        if getattr(self, "_legend_mode", False):
            # 【E3b】图例框选：专用信号上报区域（不与建目标流程混淆）
            self._legend_mode = False
            self.btn_select.setChecked(False)
            self.legend_selected.emit(self._page_no, bbox_pt)
            self.hint.setText("已收到图例框选——系列重命名结果见状态栏提示。")
            return
        # 【V4 Phase 1】框选零弹窗：类型由后台三级判型决定（规则→VLM→
        # 人工兜底）；kind 先置 chart 占位，worker 会覆写
        target = self._engine.create_manual_target(
            self._page_no, bbox_pt, kind="chart",
        )
        target.extraction_mode = "auto"
        self.btn_select.setChecked(False)
        self.manual_selected.emit(self._page_no, bbox_pt)
        self.target_created.emit(target)
        self.hint.setText("已创建目标——正在自动定标；结果不准确时可在定标页选择人工定标。")

    def _auto_discover(self) -> None:
        self.auto_discover_requested.emit(self._current_page)


def _ask_target_kind(parent, bbox_pt):
    """两个大按钮选择目标类型（图表 / 表格）；取消返回 None。"""
    from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

    dialog = QDialog(parent)
    dialog.setWindowTitle("确认目标类型")
    layout = QVBoxLayout(dialog)
    size_text = f"{bbox_pt[2]-bbox_pt[0]:.0f} × {bbox_pt[3]-bbox_pt[1]:.0f} pt（第 {parent._page_no} 页）"
    info = QLabel(f"框选区域：{size_text}\n请选择类型：")
    info.setAlignment(Qt.AlignmentFlag.AlignCenter)
    info.setStyleSheet("font-size: 13px;")
    layout.addWidget(info)

    buttons = QHBoxLayout()
    style = ("QPushButton { font-size: 19px; font-weight: bold; padding: 18px 22px;"
             " border: 2px solid #b9cfe8; border-radius: 10px; }"
             "QPushButton:hover { background: #dcebfb; }")
    chart_btn = QPushButton("图表\n折线 · 柱状 · 散点 · 箱线")
    chart_btn.setMinimumSize(220, 130)
    chart_btn.setStyleSheet(style)
    table_btn = QPushButton("表格\n数据表 · 结果表")
    table_btn.setMinimumSize(220, 130)
    table_btn.setStyleSheet(style)
    sub_btn = QPushButton("这是子图\n多子图中框一个 · 不再切分")
    sub_btn.setMinimumSize(220, 130)
    sub_btn.setStyleSheet("QPushButton { font-size: 15px; font-weight: bold; padding: 14px 16px;"
                          " border: 2px solid #cfe8d0; border-radius: 10px; }"
                          "QPushButton:hover { background: #e0f2e2; }")
    cont_btn = QPushButton("表格（续接上一表格）\n跨页表格下半段")
    cont_btn.setMinimumSize(220, 130)
    cont_btn.setStyleSheet("QPushButton { font-size: 15px; font-weight: bold; padding: 14px 16px;"
                           " border: 2px solid #e8d0b9; border-radius: 10px; }"
                           "QPushButton:hover { background: #f7ecdf; }")
    buttons.addWidget(chart_btn)
    buttons.addWidget(table_btn)
    buttons.addWidget(sub_btn)
    buttons.addWidget(cont_btn)
    layout.addLayout(buttons)

    result = {"kind": None}
    chart_btn.clicked.connect(lambda: (result.__setitem__("kind", "chart"), dialog.accept()))
    table_btn.clicked.connect(lambda: (result.__setitem__("kind", "table"), dialog.accept()))
    sub_btn.clicked.connect(lambda: (result.__setitem__("kind", "chart_sub"), dialog.accept()))
    cont_btn.clicked.connect(lambda: (result.__setitem__("kind", "table_cont"), dialog.accept()))
    dialog.exec()
    return result["kind"]
