"""Problem Center（P8，第三十一节）：问题列表 → 一键定位到对应页面/对象。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QPushButton, QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget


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
    axis_id: str = ""
    actionable: bool = False
    pixel: tuple | None = None
    tick_id: str = ""

    def to_dict(self) -> dict:
        return {"code": self.code, "level": self.level, "message": self.message,
                "target_id": self.target_id, "panel_id": self.panel_id,
                "point_id": self.point_id}


def collect_problems(target) -> list[Problem]:
    """从 target/panel 收集问题（低置信度轴/点、警告、未确认项）。"""
    from app.workbench.models import ReviewState
    from app.workbench.recalc import validate_axis_group
    from app.workbench.printed_conditions import point_conflicts, repeated_condition_header

    problems: list[Problem] = []
    for number, panel in enumerate(target.panels, 1):
        from app.workbench.caption_registry import display_identity
        location = f"第{target.page_no}页 {display_identity(target)} · 子图 {number}/{len(target.panels)} {panel.label}"
        duplicate_header = repeated_condition_header(target,panel)
        if duplicate_header:
            problems.append(Problem('PRINTED_X_HEADER_CONFLICT','WARNING',duplicate_header,
                                    target_id=target.target_id,panel_id=panel.panel_id,location=location))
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
        live_point_ids = {point.point_id for series in panel.series for point in series.points}
        for warning in panel.warnings:
            if warning.get('code') == 'REEXTRACT_MANUAL_SERIES_PRESERVED':
                candidates = panel.collection.get('last_point_extraction', {}).get('review_candidates', [])
                for candidate in candidates:
                    problems.append(Problem('REEXTRACT_CANDIDATE', 'WARNING',
                        f"{candidate['series']} 候选柱或标记位于原图像素 "
                        f"({candidate['x']:.2f}, {candidate['y']:.2f})，未采用。",
                        target_id=target.target_id, panel_id=panel.panel_id, location=location))
            point_ids = warning.get("point_ids") or [warning.get("point_id", "")]
            for point_id in point_ids:
                if point_id and point_id not in live_point_ids:
                    continue
                problems.append(Problem(
                    code=warning.get("code", "WARNING"),
                    level=warning.get("level", "WARNING"),
                    message=f"子图 {panel.label}: {warning.get('message', '')}",
                    target_id=target.target_id, panel_id=panel.panel_id, point_id=point_id, location=location,
                    axis_id=warning.get("axis_group_id",""), actionable=bool(warning.get("calibration_choices")),
                    pixel=tuple(warning['pixel']) if warning.get('code','').startswith('REFRAME_')
                          and isinstance(warning.get('pixel'), (list, tuple)) and len(warning['pixel']) == 2 else None,
                    tick_id=warning.get('tick_id', ''),
                ))
        for series in panel.series:
            for point in series.points:
                for field, message in point_conflicts(target,panel,series,point):
                    problems.append(Problem("PRINTED_CONDITION_CONFLICT","WARNING",message,
                        target_id=target.target_id,panel_id=panel.panel_id,point_id=point.point_id,location=location))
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
        self.axis_notice.setStyleSheet("text-align: left; font-weight: bold; padding: 4px;")
        self.axis_notice.hide()
        self.axis_notice.clicked.connect(self._locate_axis)
        layout.addWidget(self.axis_notice)
        self.table = QTreeWidget()
        self.table.setHeaderLabels(["级别", "位置", "问题"])
        self.table.setExpandsOnDoubleClick(False)
        self.table.setMaximumHeight(150)
        layout.addWidget(self.table)
        self.table.hide()
        self.header.toggled.connect(self.table.setVisible)
        self.table.itemClicked.connect(self._on_click)
        self._axis_problem = None

    def set_problems(self, problems: list[Problem]) -> None:
        expanded = {item.data(0, Qt.UserRole) for i in range(self.table.topLevelItemCount())
                    if (item := self.table.topLevelItem(i)).isExpanded()}
        groups = {}
        for problem in problems:
            key = (problem.target_id, problem.panel_id, problem.code,
                   '' if problem.code in ('POINT_LOW_CONFIDENCE','REEXTRACT_CANDIDATE') else problem.message)
            groups.setdefault(key, []).append(problem)
        pending = sum(row[0].level != 'INFO' for row in groups.values())
        self.header.setText(f"有 {pending} 项待处理 · 详情" if pending else f"详情（{len(groups)}）")
        self._axis_problem = next((p for p in problems if p.actionable), None)
        if self._axis_problem is None:
            self._axis_problem = next((p for p in problems if p.code in
                ('AXIS_INVALID','PRINTED_CONDITION_CONFLICT','ENDPOINT_OTHER_CATEGORY')), None)
        self.axis_notice.setVisible(self._axis_problem is not None)
        if self._axis_problem:
            short = self._axis_problem.message
            self.axis_notice.setText(short[:64] + (" · 查看原图建议" if self._axis_problem.actionable else " · 定位"))
            self.axis_notice.setToolTip(self._axis_problem.message)
        self.table.clear()
        for key, grouped in groups.items():
            problem = grouped[0]
            level = {'ERROR':'错误', 'WARNING':'待核对', 'INFO':'说明'}.get(problem.level, problem.level)
            parent = self.table
            if len(grouped) > 1:
                parent = QTreeWidgetItem(self.table, [level, problem.location, f"{len(grouped)} 个点待核对（点击展开或收起）"])
                parent.setData(0, Qt.UserRole, key)
            for p in grouped:
                message = f"{p.message} · {p.point_id}" if p.point_id else p.message
                leaf = QTreeWidgetItem(parent, [level, p.location, message])
                leaf.setData(0, Qt.UserRole, p)
                leaf.setToolTip(2, message)
            if parent is not self.table:
                parent.setExpanded(key in expanded)
        self.table.resizeColumnToContents(1)

    def _locate_axis(self) -> None:
        if self._axis_problem is not None:
            self.locate_requested.emit(self._axis_problem)

    def _on_click(self, item, _column):
        if item.childCount():
            item.setExpanded(not item.isExpanded())
        else:
            self.locate_requested.emit(item.data(0, Qt.UserRole))
