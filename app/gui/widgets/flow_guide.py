"""使用流程步骤条：① 选择文件 → ② 自动识别 → ③ 人工审核 → ④ 导出数据。

随任务状态高亮当前步骤；已完成的步骤打勾。让用户随时知道"我在哪一步、下一步做什么"。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel

STEPS = ["① 选择文件", "② 自动识别", "③ 人工审核", "④ 导出数据"]

COLOR_TODO = "#8a8a8a"
COLOR_ACTIVE = "#0a5fb8"
COLOR_DONE = "#0a7d32"


class FlowGuideBar(QFrame):
    """步骤条控件：set_step(n) 高亮第 n 步（1-based），之前的步骤标完成。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setStyleSheet(
            "FlowGuideBar { background: #f4f7fb; border: 1px solid #d7e3f0; border-radius: 6px; }"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 8, 14, 8)
        self._labels: list[QLabel] = []
        for index, text in enumerate(STEPS):
            label = QLabel(text)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._labels.append(label)
            layout.addWidget(label)
            if index < len(STEPS) - 1:
                arrow = QLabel("→")
                arrow.setStyleSheet(f"color: {COLOR_TODO}; font-weight: bold;")
                layout.addWidget(arrow)
        layout.addStretch(1)
        hint = QLabel("（低置信度结果需人工审核后导出）")
        hint.setStyleSheet(f"color: {COLOR_TODO};")
        layout.addWidget(hint)
        self.set_step(1)

    def set_step(self, step: int, *, all_done: bool = False) -> None:
        """step: 1..4 当前进行到的步骤；all_done=True 时全部标完成。"""
        for index, label in enumerate(self._labels):
            order = index + 1
            if all_done or order < step:
                label.setText(f"✓ {STEPS[index][2:]}")
                label.setStyleSheet(f"color: {COLOR_DONE}; font-weight: bold;")
            elif order == step:
                label.setText(STEPS[index])
                label.setStyleSheet(
                    f"color: {COLOR_ACTIVE}; font-weight: bold; "
                    f"background: #dcebfb; border-radius: 4px; padding: 2px 8px;"
                )
            else:
                label.setText(STEPS[index])
                label.setStyleSheet(f"color: {COLOR_TODO};")
