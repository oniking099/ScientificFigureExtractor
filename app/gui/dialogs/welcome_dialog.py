"""首次启动使用向导：4 步流程一目了然。"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox, QDialog, QLabel, QPushButton, QVBoxLayout,
)

WELCOME_STEPS = [
    ("第 1 步 · 选择文件", "点「添加文件…」选入论文 PDF 或图表图片（可多选），任务立即自动开始。"),
    ("第 2 步 · 自动识别", "无需任何操作：系统自动完成 OCR、找图表、认坐标轴、读数据点。"
     "在任务列表看进度，完成后状态显示「已完成」。"),
    ("第 3 步 · 人工审核", "选中完成的任务 → 点「审核结果…」。左边看原图和识别框，右边改数据："
     "双击单元格即可修改（系列名/数值/误差类型…），改错可删、漏了可补，低置信度行已标色。"),
    ("第 4 步 · 导出数据", "审核后点「导出结果…」选目录，得到 Excel / CSV / JSON 三份文件。"
     "Excel 中低置信度行有底色标记，另有校验问题清单 sheet。"),
]


class WelcomeDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("欢迎使用 · 科研论文图表数据自动提取系统")
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)

        title = QLabel("整个流程只有 4 步：")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        layout.addWidget(title)

        for heading, body in WELCOME_STEPS:
            step_label = QLabel(heading)
            step_label.setStyleSheet("font-weight: bold; color: #0a5fb8;")
            step_label.setContentsMargins(0, 8, 0, 0)
            layout.addWidget(step_label)
            body_label = QLabel(body)
            body_label.setWordWrap(True)
            body_label.setStyleSheet("color: #444;")
            layout.addWidget(body_label)

        tips = QLabel(
            "提示：GPU 加速与 LLM 语义解析均为可选功能（主界面「LLM 设置…」/配置面板「计算模式」），"
            "不开启也不影响正常使用。"
        )
        tips.setWordWrap(True)
        tips.setStyleSheet("color: gray;")
        layout.addWidget(tips)

        self.no_show_again = QCheckBox("下次启动不再显示")
        layout.addWidget(self.no_show_again)

        start = QPushButton("开始使用")
        start.setDefault(True)
        start.clicked.connect(self.accept)
        layout.addWidget(start)
