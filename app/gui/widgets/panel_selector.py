"""The same explicit editing scope on the calibration and points pages."""
from PySide6.QtCore import Qt, QSignalBlocker, Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QVBoxLayout, QWidget


from app.workbench.caption_registry import display_identity


def work_items(targets, pending_review=None):
    """List every saved crop, expanding charts with multiple panels in place."""
    for number, owner in enumerate(targets, 1):
        title = f"目标 {number} · {display_identity(owner)}"
        page = f"第{owner.page_no}页"
        if owner.kind == 'table' or not owner.panels:
            detail = page if owner.kind == 'table' else f"无子图 · {page}"
            yield owner, None, title, detail
            continue
        for index, panel in enumerate(owner.panels, 1):
            name = f"{title} / {panel.label}"
            if len(owner.panels) > 1:
                name += f"（{index}/{len(owner.panels)}）"
            count = sum(len(series.points) for series in panel.series)
            checked = "✓ " if count and pending_review and not pending_review(panel) else ""
            detail = f"{checked}{count} 点 · {page}"
            if panel.collection.get("needs_region"):
                detail += " · 范围待确认"
            yield owner, panel, name, detail


class PanelSelector(QComboBox):
    selected = Signal(int)
    project_item_selected = Signal(str, str)

    def __init__(self, layout):
        super().__init__()
        self._target = None
        self.targets_provider = None
        row = QHBoxLayout()
        label = QLabel("当前子图")
        label.setBuddy(self)
        row.addWidget(label)
        row.addWidget(self)
        row.addStretch(1)
        layout.addLayout(row)
        self.setAccessibleName("当前子图")
        self.setMinimumWidth(245)
        self.currentIndexChanged.connect(self._select)

    def load(self, target, current=None, pending_review=None):
        self._target = target
        self._current = current
        self._pending_review = pending_review
        targets = self.targets_provider() if self.targets_provider else [target]
        with QSignalBlocker(self):
            self.clear()
            current_index = -1
            for i, (owner, panel, name, detail) in enumerate(work_items(targets, pending_review)):
                label = f"{name} · {detail}"
                self.addItem(label, panel.panel_id if panel else owner.target_id)
                self.setItemData(i, owner.target_id, Qt.UserRole + 1)
                self.setItemData(i, label, Qt.ToolTipRole)
                if owner is target and panel is current:
                    current_index = i
            self.setCurrentIndex(current_index)

    def refresh(self):
        if self._target is not None:
            self.load(self._target, self._current, self._pending_review)

    def showPopup(self):
        self.refresh()
        self.view().setMinimumWidth(self.view().sizeHintForColumn(0) + 30)
        super().showPopup()

    def _select(self, index):
        if index < 0 or self._target is None:
            return
        panel_id = self.itemData(index)
        if self.targets_provider:
            target_id = self.itemData(index, Qt.UserRole + 1)
            self.project_item_selected.emit(target_id, '' if target_id == panel_id else panel_id)
            return
        for position, panel in enumerate(self._target.panels):
            if panel.panel_id == panel_id:
                self.selected.emit(position)
                return


class EmptyChartPage(QWidget):
    """An empty crop still belongs in the project's calibration and points navigation."""

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        self.panel_selector = PanelSelector(layout)
        hint = QLabel("此目标只有选框，尚无子图或取点结果。可从上方列表切换到其他目标。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addStretch(1)
