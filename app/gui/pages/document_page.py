"""原文阅读器页（P2/P3）：PDF/DOCX 查看 + 人工框选。

- 页导航 / 缩略图 / 缩放(适应宽度/页面/100-800%) / 平移 / 搜索 / 图题跳转
- 框选模式：拖出矩形 → 发射 page 坐标(pt) 框选信号（P3 人工入口）
- 「自动发现图表」：AUTO 入口（用户未框选时使用）
"""

from __future__ import annotations

from typing import Optional
from contextlib import nullcontext

from PySide6.QtCore import QEvent, Qt, Signal, QSignalBlocker
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
    QSplitter, QVBoxLayout, QWidget,
)

from app.gui.widgets.chart_image_view import ChartImageView
from app.core.task_feedback import TaskCancelled, progress_checkpoint
from app.io.document import Document
from app.workbench.engine import WorkbenchEngine

VIEW_DPI = 200.0
READING_HINT = "框选后确认图或表及编号，程序将自动取数。"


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
        self._search_rect = None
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
        for label in ("适应页面", "适应宽度", "100%", "200%", "400%", "800%"):
            self.zoom_combo.addItem(label)
        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("搜索原文")
        self.search_combo = QComboBox()
        self.search_combo.setAccessibleName("搜索结果")
        self.search_combo.setPlaceholderText("选择搜索结果")
        self.search_combo.hide()
        self.btn_search = QPushButton("搜索")
        self.btn_select = QPushButton("框选图表区域")
        self.btn_select.setCheckable(True)
        self.btn_auto = QPushButton("发现本页图表…")
        for widget in (self.btn_prev, self.page_combo, self.btn_next, self.zoom_combo,
                       self.search_box, self.btn_search, self.search_combo):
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
        self.viewer.installEventFilter(self)
        self.thumbnails.installEventFilter(self)
        splitter.addWidget(self.viewer)
        splitter.setSizes([150, 900])
        layout.addWidget(splitter, stretch=1)

        self.hint = QLabel(READING_HINT)
        self.hint.setStyleSheet("color: gray;")
        layout.addWidget(self.hint)

        # 事件
        self.btn_prev.clicked.connect(lambda: self._goto(self._current_page - 1))
        self.btn_next.clicked.connect(lambda: self._goto(self._current_page + 1))
        self.page_combo.currentIndexChanged.connect(lambda _: self._goto(self.page_combo.currentText() and int(self.page_combo.currentText()) or 1))
        self.zoom_combo.currentIndexChanged.connect(self._apply_zoom)
        self.viewer.zoom_changed.connect(self._show_zoom)
        self.btn_search.clicked.connect(self._search)
        self.search_box.returnPressed.connect(self._search)
        self.search_box.textChanged.connect(self._clear_search_results)
        self.search_combo.activated.connect(self._show_search_hit)
        self.btn_select.toggled.connect(self.viewer.set_rubber_mode)
        self.btn_auto.clicked.connect(self._auto_discover)
        self.viewer.rubber_selected.connect(self._on_rubber)
        self.thumbnails.currentRowChanged.connect(lambda row: self._goto(row + 1))

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.KeyPress and event.modifiers() == Qt.NoModifier
                and event.key() in (Qt.Key_Up, Qt.Key_Down) and self._doc is not None):
            page = self._current_page + (1 if event.key() == Qt.Key_Down else -1)
            if 1 <= page <= self._doc.page_count:
                self._goto(page)
                # Saving before navigation releases focus to commit open editors.
                watched.setFocus(Qt.OtherFocusReason)
            event.accept()
            return True
        return super().eventFilter(watched, event)

    # ------------------------------------------------------------------ 文档

    def load_document(self, doc: Document, *, view_states=None, thumbnails=None, first_page=None) -> None:
        self.viewer.bind_view_states(view_states)
        self._doc = doc
        self.cancel_information_mode()
        self.search_box.clear()
        self._clear_search_results()
        self.hint.setText(READING_HINT)
        self.page_combo.blockSignals(True)
        self.page_combo.clear()
        self.page_combo.addItems([str(i + 1) for i in range(doc.page_count)])
        self.page_combo.blockSignals(False)
        self._build_thumbnails(thumbnails)
        self._goto(1, rendered=first_page)

    @staticmethod
    def prepare_thumbnails(doc):
        result = []
        for page_no in range(1, doc.page_count + 1):
            progress_checkpoint()
            result.append(doc.render_page(page_no, 24))
        return result

    def _build_thumbnails(self, thumbnails=None) -> None:
        from PySide6.QtGui import QIcon

        from app.gui.widgets.chart_image_view import ndarray_to_pixmap

        self.thumbnails.blockSignals(True)
        self.thumbnails.clear()
        if thumbnails is None:
            thumbnails = self.prepare_thumbnails(self._doc)
        for page_no, thumb in enumerate(thumbnails, 1):
            pixmap = ndarray_to_pixmap(thumb).scaledToWidth(130)
            self.thumbnails.addItem(QListWidgetItem(QIcon(pixmap), f"第 {page_no} 页"))
        self.thumbnails.blockSignals(False)

    @property
    def _current_page(self) -> int:
        return getattr(self, "_page_no", 1)

    def _goto(self, page_no: int, *, keep_zoom=False, rendered=None) -> None:
        if self._doc is None or page_no < 1 or page_no > self._doc.page_count:
            return
        window = self.window()
        autosave = getattr(window, '_autosave', None)
        if (page_no != self._current_page and autosave is not None
                and not window._navigation_depth and not window._autosave_suspended
                and not autosave.save()):
            with QSignalBlocker(self.page_combo), QSignalBlocker(self.thumbnails):
                self.page_combo.setCurrentIndex(self._current_page - 1)
                self.thumbnails.setCurrentRow(self._current_page - 1)
            return False
        if self._information_mode:
            self._clear_information_selection()
        self._page_no = page_no
        image = self._doc.render_page(page_no, self._view_dpi) if rendered is None else rendered
        self._search_rect = None  # set_image removes the previous page's overlays
        self.viewer.set_image(image, key=f"document/{page_no}")
        with QSignalBlocker(self.page_combo), QSignalBlocker(self.thumbnails):
            self.page_combo.setCurrentIndex(page_no - 1)
            self.thumbnails.setCurrentRow(page_no - 1)
        if self.search_combo.count():
            self.search_combo.setCurrentIndex(-1)
            self.hint.setText("选择搜索结果可定位到原文中的对应文字。")

    # ------------------------------------------------------------------ 缩放/搜索

    def _apply_zoom(self) -> None:
        """zoom_to 的百分比按 100%=屏幕1:1 换算（scene 像素→屏幕像素）。"""
        text = self.zoom_combo.currentText()
        if text == "适应宽度":
            self.viewer.fit_width()
        elif text == "适应页面":
            self.viewer.reset_zoom()
        elif text.endswith("%"):
            percent = int(text.strip("%")) / 100.0
            self.viewer.zoom_to(percent * self._view_dpi / 96.0)  # 96dpi 屏幕基准

    def _show_zoom(self) -> None:
        state = self.viewer.view_state()
        with QSignalBlocker(self.zoom_combo):
            if state["mode"] != "manual":
                self.zoom_combo.setCurrentIndex(0 if state["mode"] == "fit" else 1)
                return
            for index in range(2, self.zoom_combo.count()):
                percent = int(self.zoom_combo.itemText(index).strip("%"))
                scale = min(16.0, percent * self._view_dpi / 9600.0)
                if abs(scale - state["zoom"]) < 1e-8:
                    self.zoom_combo.setCurrentIndex(index)
                    return
            self.zoom_combo.setPlaceholderText(f'{state["zoom"] * 9600 / self._view_dpi:.1f}%')
            self.zoom_combo.setCurrentIndex(-1)

    def _search(self) -> None:
        query = self.search_box.text().strip()
        self._clear_search_results()
        if not query or self._doc is None:
            return
        window = self.window()
        try:
            with window._busy('搜索原文') if hasattr(window, '_busy') else nullcontext():
                results = self._doc.search(query)
        except TaskCancelled:
            self.hint.setText('已取消搜索。')
            return
        if not results:
            self.hint.setText(f"未找到 “{query}”。")
            return
        page_counts = {}
        for hit in results:
            page_counts[hit.page] = page_counts.get(hit.page, 0) + 1
            self.search_combo.addItem(f"第 {hit.page} 页 · 本页第 {page_counts[hit.page]} 处", hit)
        self.search_combo.show()
        self._show_search_hit(0)

    def _clear_search_results(self):
        if self._search_rect is not None:
            self.viewer.scene().removeItem(self._search_rect)
            self._search_rect = None
        self.search_combo.clear()
        self.search_combo.hide()
        self.hint.clear()

    def _show_search_hit(self, index):
        hit = self.search_combo.itemData(index)
        if hit is None or self._doc is None:
            return
        if hit.page != self._current_page:
            if self._goto(hit.page, keep_zoom=True) is False:
                self.search_combo.setCurrentIndex(-1)
                return
        elif self._search_rect is not None:
            self.viewer.scene().removeItem(self._search_rect)
        self.search_combo.setCurrentIndex(index)
        scale = self._view_dpi / 72.0
        rect = self._doc.display_rect(hit.page, hit.rect)
        self._search_rect = self.viewer.add_rect(*(v * scale for v in rect), color="#16803c", width=2)
        pen = self._search_rect.pen()
        pen.setCosmetic(True)
        self._search_rect.setPen(pen)
        self._search_rect.setBrush(QColor(77, 215, 99, 64))
        self._search_rect.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.viewer.centerOn(self._search_rect.rect().center())
        self.hint.setText(f"“{hit.text}” · 第 {index + 1} / {self.search_combo.count()} 条搜索结果，绿色框为所选文字。")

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
                       self.search_box, self.search_combo, self.btn_search):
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
                       self.search_box, self.btn_search):
            widget.show()
        self.search_combo.setVisible(self.search_combo.count() > 0)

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
        choice = _ask_crop_identity(self, self._page_no, bbox_pt, getattr(self._engine, 'caption_registry', None))
        self.btn_select.setChecked(False)
        if choice is None:
            self.hint.setText("已取消此次框选。")
            return
        from app.workbench.caption_registry import assign_identity, display_identity
        kind, number, entry = choice
        target = self._engine.create_manual_target(self._page_no, bbox_pt, kind=kind)
        assign_identity(target, number, entry)
        target._confirmed_kind = kind
        target.extraction_mode = 'auto'
        self.manual_selected.emit(self._page_no, bbox_pt)
        self.target_created.emit(target)
        self.hint.setText(f"已确认 {display_identity(target)}。")

    def _auto_discover(self) -> None:
        self.auto_discover_requested.emit(self._current_page)


def _ask_crop_identity(parent, page_no, bbox_pt, registry):
    from PySide6.QtWidgets import QButtonGroup, QDialog, QDialogButtonBox, QSizePolicy
    from app.workbench.caption_registry import number_identity

    dialog = QDialog(parent, Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
    dialog.setObjectName('cropIdentityDialog')
    dialog.setWindowTitle(f'确认框选目标 · 第 {page_no} 页')
    dialog.setProperty('useTaskCardGeometry', True)
    dialog.setProperty('skipWorkbenchUndo', True)
    dialog.setStyleSheet("""
        QDialog#cropIdentityDialog { background: palette(window); border: 2px solid palette(mid); }
        QPushButton[cropKind="true"] { font-size: 28px; font-weight: bold; }
        QPushButton[cropKind="true"]:checked { background: palette(highlight); color: palette(highlighted-text); }
        QLineEdit#cropNumber { font-size: 21px; padding: 3px 10px; }
        QLabel { font-size: 20px; }
        QDialogButtonBox QPushButton { font-size: 18px; }
    """)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(24, 18, 24, 18)
    layout.setSpacing(12)
    options = QHBoxLayout()
    group = QButtonGroup(dialog)
    choices = {}
    matches = {}
    for kind, label in (('chart', '图'), ('table', '表')):
        button = QPushButton(label)
        button.setProperty('cropKind', True)
        button.setCheckable(True)
        button.setAutoDefault(False)
        button.setMinimumHeight(58)
        button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        group.addButton(button)
        choices[kind] = button
        options.addWidget(button, 1)
        matches[kind] = registry.match(page_no, bbox_pt, kind) if registry else None
    layout.addLayout(options, 1)

    number = QLineEdit()
    number.setObjectName('cropNumber')
    number.setAccessibleName('编号')
    number.setMinimumHeight(40)
    row = QHBoxLayout()
    label = QLabel('编号')
    label.setBuddy(number)
    row.addWidget(label)
    row.addWidget(number, 1)
    layout.addLayout(row)

    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    ok = buttons.button(QDialogButtonBox.Ok)
    ok.setText('确认')
    ok.setDefault(True)
    buttons.button(QDialogButtonBox.Cancel).setText('取消')
    for button in buttons.buttons():
        button.setMinimumSize(112, 38)
    layout.addWidget(buttons)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)

    def selected_kind():
        return 'table' if choices['table'].isChecked() else 'chart'

    numbers = {kind: entry.number if entry else '' for kind, entry in matches.items()}

    def change_kind():
        kind = selected_kind()
        number.setText(numbers[kind])
        ok.setEnabled(bool(number_identity(kind, number.text())))

    def number_changed(text):
        kind = selected_kind()
        numbers[kind] = text
        ok.setEnabled(bool(number_identity(kind, text)))

    number.textChanged.connect(number_changed)
    # Table captions sit above the crop and figure captions below it. If both
    # match on the same page, preselect the caption closest to its expected edge.
    def caption_distance(kind):
        entry = matches[kind]
        if entry is None:
            return float('inf')
        return abs(entry.bbox_pt[1] - bbox_pt[3]) if kind == 'chart' else abs(bbox_pt[1] - entry.bbox_pt[3])

    initial = choices[min(choices, key=caption_distance)]
    initial.setChecked(True)
    initial.setFocus(Qt.FocusReason.OtherFocusReason)
    group.buttonClicked.connect(change_kind)
    change_kind()
    wait_view = getattr(parent.window(), 'operation_status', None)
    if wait_view is not None:
        dialog.setGeometry(wait_view.card_geometry())
    try:
        if dialog.exec() != QDialog.Accepted:
            return None
        kind, num = selected_kind(), number.text().strip()
    finally:
        dialog.deleteLater()
    entry = matches[kind]
    if not entry or entry.number.casefold() != num.casefold():
        family = 'table' if kind == 'table' else 'figure'
        candidates = [e for e in getattr(registry, 'entries', ()) if e.kind == family
                      and e.number.casefold() == num.casefold()]
        entry = next((e for e in candidates if e.page_no == page_no), candidates[0] if candidates else None)
    return kind, num, entry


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
    style = "font-size: 19px; font-weight: bold; padding: 18px 22px; border-radius: 10px;"
    chart_btn = QPushButton("图表\n折线 · 柱状 · 散点 · 箱线")
    chart_btn.setMinimumSize(220, 130)
    chart_btn.setStyleSheet(style)
    table_btn = QPushButton("表格\n数据表 · 结果表")
    table_btn.setMinimumSize(220, 130)
    table_btn.setStyleSheet(style)
    sub_btn = QPushButton("这是子图\n多子图中框一个 · 不再切分")
    sub_btn.setMinimumSize(220, 130)
    sub_btn.setStyleSheet("font-size: 15px; font-weight: bold; padding: 14px 16px; border-radius: 10px;")
    cont_btn = QPushButton("表格（续接上一表格）\n跨页表格下半段")
    cont_btn.setMinimumSize(220, 130)
    cont_btn.setStyleSheet(sub_btn.styleSheet())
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
