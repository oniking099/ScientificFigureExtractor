"""Problem Center（P8，第三十一节）：问题列表 → 一键定位到对应页面/对象。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QPushButton, QToolButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget


@dataclass(frozen=True)
class Problem:
    code: str
    level: str                    # WARNING | ERROR
    message: str
    target_id: str = ""
    panel_id: str = ""
    point_id: str = ""
    locate: Optional[Callable] = None   # 定位回调（切页/放大/高亮）
    location: str = ""

    def to_dict(self) -> dict:
        return {"code": self.code, "level": self.level, "message": self.message,
                "target_id": self.target_id, "panel_id": self.panel_id,
                "point_id": self.point_id}


def collect_problems(target) -> list[Problem]:
    """从 target/panel 收集问题（低置信度轴/点、警告、未确认项）。"""
    from app.workbench.models import ReviewState
    from app.workbench.recalc import validate_axis_group

    problems: list[Problem] = []
    for panel in target.panels:
        location = f"第{target.page_no}页 · 子图 {panel.label or '?'}"
        for role in ('x', 'y'):
            if panel.group(role) is None:
                problems.append(Problem('AXIS_INVALID', 'ERROR', f"子图 {panel.label} 缺少 {role.upper()} 轴，请定标",
                    target_id=target.target_id, panel_id=panel.panel_id, location=location))
        for group in panel.axis_groups:
            valid, reason = validate_axis_group(group)
            if not valid:
                problems.append(Problem('AXIS_INVALID', 'ERROR',
                    f"子图 {panel.label} 的 {group.role.upper()} 轴无效：{reason}",
                    target_id=target.target_id, panel_id=panel.panel_id, location=location))
            elif group.review_state == ReviewState.FORCED_REVIEW:
                problems.append(Problem(
                    code="AXIS_LOW_CONFIDENCE", level="WARNING",
                    message=f"Panel {panel.label} / {'X' if group.role == 'x' else 'Y'} 轴定标置信度 {group.confidence:.0%}（需人工确认）",
                    target_id=target.target_id, panel_id=panel.panel_id, location=location,
                ))
        for warning in panel.warnings:
            problems.append(Problem(
                code=warning.get("code", "WARNING"),
                level=warning.get("level", "WARNING"),
                message=f"子图 {panel.label}: {warning.get('message', '')}",
                target_id=target.target_id, panel_id=panel.panel_id, location=location,
            ))
        for series in panel.series:
            for point in series.points:
                if point.review_state == ReviewState.FORCED_REVIEW:
                    problems.append(Problem(
                        code="POINT_LOW_CONFIDENCE", level="WARNING",
                        message=f"{series.name} / 点 Y={point.y_value} 置信度 {point.confidence:.0%}",
                        target_id=target.target_id, panel_id=panel.panel_id,
                        point_id=point.point_id, location=location,
                    ))
    unique = {}
    for problem in problems:
        unique.setdefault((problem.code, problem.level, problem.panel_id, problem.point_id, problem.message), problem)
    return list(unique.values())


class ProblemCenter(QWidget):
    """底部问题面板：点击行 → locate 回调（切页 + 定位高亮）。"""

    locate_requested = Signal(object)     # Problem

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        self.header = QToolButton()
        self.header.setText("详情（0）")
        self.header.setCheckable(True)
        self.header.setStyleSheet("font-weight: bold;")
        layout.addWidget(self.header)
        self.axis_notice = QPushButton()
        self.axis_notice.setStyleSheet("text-align: left; color: #a52a20; background: #fff1eb; padding: 4px;")
        self.axis_notice.hide()
        self.axis_notice.clicked.connect(self._locate_axis)
        layout.addWidget(self.axis_notice)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["级别", "位置", "问题"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setMaximumHeight(150)
        layout.addWidget(self.table)
        self.table.hide()
        self.header.toggled.connect(self.table.setVisible)
        self.table.cellClicked.connect(self._on_click)
        self._problems: list[Problem] = []

    def set_problems(self, problems: list[Problem]) -> None:
        # 表中将同子图的逐点低置信提示合为一行，原明细保留在悬停和工程中。
        groups = {}
        for problem in problems:
            key = (problem.target_id, problem.panel_id, problem.code,
                   '' if problem.code == 'POINT_LOW_CONFIDENCE' else problem.message)
            groups.setdefault(key, []).append(problem)
        rows = list(groups.values())
        self._problems = [row[0] for row in rows]
        pending = sum(row[0].level != 'INFO' for row in rows)
        self.header.setText(f"有 {pending} 项待处理 · 详情" if pending else f"详情（{len(rows)}）")
        self._axis_problem = next((p for p in problems if p.code == 'AXIS_INVALID'), None)
        self.axis_notice.setVisible(self._axis_problem is not None)
        if self._axis_problem:
            short = self._axis_problem.message.split('：')[0]
            self.axis_notice.setText(short + " · 去定标")
            self.axis_notice.setToolTip(self._axis_problem.message)
        self.table.setRowCount(0)
        for grouped in rows:
            problem = grouped[0]
            row = self.table.rowCount()
            self.table.insertRow(row)
            message = f"{len(grouped)} 个点待核对（悬停查看明细）" if len(grouped) > 1 else problem.message
            level = {'ERROR':'错误', 'WARNING':'待核对', 'INFO':'说明'}.get(problem.level, problem.level)
            for col, value in enumerate((level, problem.location, message)):
                item = QTableWidgetItem(value)
                item.setToolTip('\n'.join(p.message for p in grouped))
                self.table.setItem(row, col, item)

    def _locate_axis(self) -> None:
        if self._axis_problem is not None:
            self.locate_requested.emit(self._axis_problem)

    def _on_click(self, row: int, _col: int) -> None:
        if 0 <= row < len(self._problems):
            self.locate_requested.emit(self._problems[row])
