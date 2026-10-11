"""Problem Center（P8，第三十一节）：问题列表 → 一键定位到对应页面/对象。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget


@dataclass(frozen=True)
class Problem:
    code: str
    level: str                    # WARNING | ERROR
    message: str
    target_id: str = ""
    panel_id: str = ""
    point_id: str = ""
    locate: Optional[Callable] = None   # 定位回调（切页/放大/高亮）

    def to_dict(self) -> dict:
        return {"code": self.code, "level": self.level, "message": self.message,
                "target_id": self.target_id, "panel_id": self.panel_id,
                "point_id": self.point_id}


def collect_problems(target) -> list[Problem]:
    """从 target/panel 收集问题（低置信度轴/点、警告、未确认项）。"""
    from app.workbench.models import ReviewState

    problems: list[Problem] = []
    for panel in target.panels:
        for group in panel.axis_groups:
            if group.review_state == ReviewState.FORCED_REVIEW:
                problems.append(Problem(
                    code="AXIS_LOW_CONFIDENCE", level="WARNING",
                    message=f"Panel {panel.label} / {'X' if group.role == 'x' else 'Y'} 轴定标置信度 {group.confidence:.0%}（需人工确认）",
                    target_id=target.target_id, panel_id=panel.panel_id,
                ))
            for warning in panel.warnings:
                problems.append(Problem(
                    code=warning.get("code", "WARNING"),
                    level=warning.get("level", "WARNING"),
                    message=f"Panel {panel.label}: {warning.get('message', '')}",
                    target_id=target.target_id, panel_id=panel.panel_id,
                ))
        for series in panel.series:
            for point in series.points:
                if point.review_state == ReviewState.FORCED_REVIEW:
                    problems.append(Problem(
                        code="POINT_LOW_CONFIDENCE", level="WARNING",
                        message=f"Panel {panel.label} / {series.name} / 点 Y={point.y_value} 置信度 {point.confidence:.0%}",
                        target_id=target.target_id, panel_id=panel.panel_id,
                        point_id=point.point_id,
                    ))
    return problems


class ProblemCenter(QWidget):
    """底部问题面板：点击行 → locate 回调（切页 + 定位高亮）。"""

    locate_requested = Signal(object)     # Problem

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        self.header = QLabel("问题中心（0）")
        self.header.setStyleSheet("font-weight: bold;")
        layout.addWidget(self.header)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["级别", "位置", "问题"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setMaximumHeight(150)
        layout.addWidget(self.table)
        self.table.cellClicked.connect(self._on_click)
        self._problems: list[Problem] = []

    def set_problems(self, problems: list[Problem]) -> None:
        self._problems = problems
        errors = sum(1 for p in problems if p.level == "ERROR")
        self.header.setText(f"问题中心（{len(problems)}，其中错误 {errors}）—— 点击行定位")
        self.table.setRowCount(0)
        for problem in problems:
            row = self.table.rowCount()
            self.table.insertRow(row)
            location = " / ".join(x for x in (
                problem.target_id[:12], f"panel {problem.panel_id[:8]}" if problem.panel_id else "",
                problem.point_id[:10] if problem.point_id else "") if x)
            for col, value in enumerate((problem.level, location, problem.message)):
                item = QTableWidgetItem(value)
                if problem.level == "ERROR":
                    item.setBackground(Qt.GlobalColor.color1)
                self.table.setItem(row, col, item)

    def _on_click(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._problems):
            self.locate_requested.emit(self._problems[row])
