"""人工审核窗口（第三十七节）：原图 + Debug Overlay + 结构化数据 三联视图。

- 数据表可编辑（series/x/y/error/error_type/单位/图表类型），修改需填理由
- 支持删除错误点、新增漏检点
- 所有修改写入 corrections.json（original/corrected/reason）
- 审核完成可导出 xlsx/csv/json
"""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
    QMessageBox, QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)

from app.io.exporter import export_all
from app.models.schemas import DataRecord
from app.review.correction_model import ReviewSession

EDITABLE_COLUMNS = {
    "series": "系列", "x_value": "X 值", "y_value": "Y 值", "error": "误差",
    "error_type": "误差类型", "y_unit": "单位", "chart_type": "图表类型",
    "category": "类别", "significance": "显著性",
}
READONLY_COLUMNS = {
    "source_file": "文件", "page": "页", "figure_id": "图", "confidence": "置信度",
}


class ReviewWindow(QWidget):
    def __init__(self, session: ReviewSession, parent=None) -> None:
        super().__init__(parent)
        self._session = session
        self.setWindowTitle(
            f"人工审核 - {session.source_path.name if session.source_path else '结果'}"
        )
        self.resize(1280, 760)
        self._build_ui()
        self._reload_table()

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # 左：原图 / Overlay 切换
        left = QWidget()
        left_layout = QVBoxLayout(left)
        self.view_mode = QComboBox()
        self.view_mode.addItems(["原图（区域框）", "原图"])
        self.view_mode.currentIndexChanged.connect(self._refresh_image)
        left_layout.addWidget(self.view_mode)
        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setMinimumSize(560, 620)
        left_layout.addWidget(self.image_label, stretch=1)
        splitter.addWidget(left)

        # 右：数据表
        right = QWidget()
        right_layout = QVBoxLayout(right)
        toolbar = QHBoxLayout()
        self.only_low_conf = QCheckBox("只看低置信度")
        self.only_low_conf.toggled.connect(self._reload_table)
        toolbar.addWidget(self.only_low_conf)
        btn_delete = QPushButton("删除所选点…")
        btn_delete.clicked.connect(self._delete_selected)
        btn_add = QPushButton("新增漏检点")
        btn_add.clicked.connect(self._add_point)
        btn_rename = QPushButton("批量重命名系列…")
        btn_rename.clicked.connect(self._rename_series)
        btn_save = QPushButton("保存修正")
        btn_save.clicked.connect(self._save)
        btn_export = QPushButton("导出 Excel/CSV/JSON…")
        btn_export.clicked.connect(self._export)
        for widget in (btn_delete, btn_add, btn_rename, btn_save, btn_export):
            toolbar.addWidget(widget)
        toolbar.addStretch(1)
        right_layout.addLayout(toolbar)

        self.columns = list(READONLY_COLUMNS.items()) + list(EDITABLE_COLUMNS.items())
        self.table = QTableWidget(0, len(self.columns))
        self.table.setHorizontalHeaderLabels([name for _key, name in self.columns])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemChanged.connect(self._on_item_changed)
        right_layout.addWidget(self.table, stretch=1)
        self.summary_label = QLabel("-")
        right_layout.addWidget(self.summary_label)
        splitter.addWidget(right)
        splitter.setSizes([620, 640])
        layout.addWidget(splitter)
        self._refresh_image()

    def _reload_table(self) -> None:
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        low = set(self._session.low_confidence_indices())
        for index, record in enumerate(self._session.records):
            if self.only_low_conf.isChecked() and index not in low:
                continue
            if index in self._session.deleted_indices:
                continue
            row = self.table.rowCount()
            self.table.insertRow(row)
            for col, (key, _name) in enumerate(self.columns):
                value = record.get(key, "")
                item = QTableWidgetItem(str(value))
                item.setData(Qt.ItemDataRole.UserRole, (index, key))
                if key not in EDITABLE_COLUMNS:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if key == "confidence" and record.get("confidence", 1) < 0.6:
                    item.setBackground(Qt.GlobalColor.color1)
                self.table.setItem(row, col, item)
        self.table.blockSignals(False)
        stats = self._session.stats()
        self.summary_label.setText(
            f"记录 {len(self._session.records)} | 修正 {stats['total_corrections']} | "
            f"删除 {stats['deleted']} | 新增 {stats['added']} | 低置信度 {len(low)}"
        )

    # ------------------------------------------------------------------ 图像

    def _refresh_image(self) -> None:
        if self._session.source_path is None:
            return
        task_final_dir = self._session.source_path.parent.parent  # final/ 的上级 = task 目录
        candidates = []
        if self.view_mode.currentIndex() == 0:
            candidates = sorted((task_final_dir / "debug").glob("overlay_regions_*.png"))
        pages = sorted((task_final_dir / "pages").glob("page_*.png"))
        images = candidates if candidates else pages
        if not images:
            return
        # 简单轮播第一张（多图任务可在表格按页筛选，Phase 15 增强）
        pixmap = QPixmap(str(images[0]))
        if not pixmap.isNull():
            self.image_label.setPixmap(
                pixmap.scaled(
                    self.image_label.size(), Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

    # ------------------------------------------------------------------ 编辑

    def _on_item_changed(self, item) -> None:
        if self.table.signalsBlocked():
            return
        payload = item.data(Qt.ItemDataRole.UserRole)
        if not payload:
            return
        index, key = payload
        if key not in EDITABLE_COLUMNS:
            return
        new_value = item.text().strip()
        # 数值列转换
        if key in ("x_value", "y_value", "error"):
            try:
                new_value = float(new_value)
            except ValueError:
                QMessageBox.warning(self, "无效数值", f"{key} 需要数值：{item.text()}")
                self._reload_table()
                return
        reason, ok = QInputDialog_text(self, "修正理由", f"修改 {key} 的理由：")
        if not ok or not reason.strip():
            self._reload_table()  # 无理由不修改（第三十七节）
            return
        self._session.edit(index, key, new_value, reason.strip())
        self._reload_table()

    def _delete_selected(self) -> None:
        selected = self.table.selectedItems()
        if not selected:
            return
        payload = selected[0].data(Qt.ItemDataRole.UserRole)
        if not payload:
            return
        index = payload[0]
        reason, ok = QInputDialog_text(self, "删除理由", "删除该数据点的理由：")
        if not ok or not reason.strip():
            return
        self._session.delete(index, reason.strip())
        self._reload_table()
        self._refresh_image()

    def _add_point(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("新增漏检点")
        form = QVBoxLayout(dialog)
        from PySide6.QtWidgets import QDoubleSpinBox, QLineEdit

        series_edit = QLineEdit("New Series")
        x_spin = QDoubleSpinBox(); x_spin.setRange(-10 ** 9, 10 ** 9)
        y_spin = QDoubleSpinBox(); y_spin.setRange(-10 ** 9, 10 ** 9)
        y_spin.setDecimals(4); x_spin.setDecimals(4)
        reason_edit = QLineEdit("漏检补充")
        for label, widget in (("系列", series_edit), ("X", x_spin), ("Y", y_spin), ("理由", reason_edit)):
            row = QHBoxLayout()
            row.addWidget(QLabel(label))
            row.addWidget(widget)
            form.addLayout(row)
        from PySide6.QtWidgets import QDialogButtonBox

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addWidget(buttons)
        if dialog.exec():
            self._session.add({
                "source_file": self._session.records[0].get("source_file", "") if self._session.records else "",
                "page": 1, "figure_id": "manual", "panel_id": "", "chart_type": "line",
                "series": series_edit.text(), "x_value": x_spin.value(),
                "y_value": y_spin.value(), "confidence": 1.0,
                "extra": {"manually_added": True},
            }, reason_edit.text())
            self._reload_table()

    # ------------------------------------------------------------------ 保存/导出

    def _rename_series(self) -> None:
        """批量重命名系列（Series N → 真名），一次改完整列并留痕。"""
        names = self._session.series_names()
        if not names:
            return
        from PySide6.QtWidgets import QInputDialog

        old_name, ok = QInputDialog.getItem(
            self, "选择系列", "要重命名的系列：", names, 0, False
        )
        if not ok or not old_name:
            return
        new_name, ok = QInputDialog.getText(
            self, "新系列名", f"“{old_name}” 改为："
        )
        if not ok or not new_name.strip() or new_name.strip() == old_name:
            return
        reason, ok = QInputDialog.getText(
            self, "修改理由", f"重命名系列的理由："
        )
        if not ok or not reason.strip():
            return
        changed = self._session.rename_series(old_name, new_name.strip(), reason.strip())
        self._reload_table()
        self.summary_label.setText(
            f"系列 “{old_name}” → “{new_name.strip()}”（{changed} 条记录已更新）"
        )

    def _save(self) -> None:
        path = self._session.save()
        QMessageBox.information(self, "已保存", f"修正记录已写入：\n{path}")

    def _export(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "选择导出目录")
        if not directory:
            return
        records = []
        for data in self._session.effective_records():
            records.append(DataRecord.from_dict(data))
        tables = []
        if self._session.source_path:
            final = json.loads(self._session.source_path.read_text(encoding="utf-8"))
            tables = final.get("tables", [])
        paths = export_all(records, tables, Path(directory), base_name="reviewed_results")
        QMessageBox.information(
            self, "导出完成", "\n".join(f"{k}: {v}" for k, v in paths.items())
        )


def QInputDialog_text(parent, title, label):
    from PySide6.QtWidgets import QInputDialog

    return QInputDialog.getText(parent, title, label)
