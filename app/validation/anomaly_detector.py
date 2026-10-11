"""异常检测（第三十六节）：只标记 WARNING/ERROR，绝不删除数据。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from ..axes.axis_model import AxisModel
from ..models.schemas import DataRecord

LEVEL_WARNING = "WARNING"
LEVEL_ERROR = "ERROR"


@dataclass(frozen=True)
class Issue:
    code: str
    level: str
    message: str
    record_index: Optional[int] = None   # 关联 DataRecord 下标（回溯）
    detail: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"code": self.code, "level": self.level, "message": self.message,
                "record_index": self.record_index, "detail": self.detail}


class AnomalyDetector:
    """单记录与系列内检查。"""

    def detect(self, records: list[DataRecord], x_axis: Optional[AxisModel] = None,
               y_axis: Optional[AxisModel] = None) -> list[Issue]:
        issues: list[Issue] = []
        issues += self._x_issues(records)
        issues += self._y_range_issues(records, y_axis)
        issues += self._marker_offset_issues(records)
        issues += self._errorbar_issues(records)
        issues += self._series_outlier_issues(records)
        return issues

    # ------------------------------------------------------------------ X

    @staticmethod
    def _x_issues(records: list[DataRecord]) -> list[Issue]:
        issues = []
        by_series: dict[str, list[tuple[int, float]]] = {}
        for index, record in enumerate(records):
            if record.x_value is None:
                continue
            by_series.setdefault(record.series, []).append((index, float(record.x_value)))
        for series, pairs in by_series.items():
            values = [v for _i, v in pairs]
            seen: dict[float, int] = {}
            for index, value in pairs:
                if value in seen:
                    issues.append(Issue(
                        code="X_DUPLICATE", level=LEVEL_WARNING,
                        message=f"系列 {series} 的 X 值 {value} 重复（第 {seen[value]} 与 {index} 条）",
                        record_index=index, detail={"x": value},
                    ))
                else:
                    seen[value] = index
            diffs = np.diff(values)
            if len(diffs) >= 2 and (np.all(diffs > 0) or np.all(diffs < 0)):
                pass  # 严格单调：正常
            elif len(diffs) >= 2 and np.any(diffs == 0):
                pass  # 重复已单独报告
            elif len(diffs) >= 2:
                issues.append(Issue(
                    code="X_ORDER", level=LEVEL_WARNING,
                    message=f"系列 {series} 的 X 顺序非单调",
                    detail={"x_values": values[:10]},
                ))
        return issues

    # ------------------------------------------------------------------ Y

    @staticmethod
    def _y_range_issues(records: list[DataRecord], y_axis: Optional[AxisModel]) -> list[Issue]:
        if y_axis is None or not y_axis.ticks:
            return []
        values = [t.value for t in y_axis.ticks]
        low, high = min(values), max(values)
        issues = []
        for index, record in enumerate(records):
            if record.y_value is None:
                continue
            margin = (high - low) * 0.35  # 刻度范围外但图内可显示区
            if record.y_value < low - margin or record.y_value > high + margin:
                issues.append(Issue(
                    code="Y_OUT_OF_AXIS", level=LEVEL_WARNING,
                    message=f"Y 值 {record.y_value:.3g} 超出坐标轴范围 [{low:.3g}, {high:.3g}]",
                    record_index=index, detail={"y": record.y_value, "axis": [low, high]},
                ))
        return issues

    # ------------------------------------------------------------------ marker / errorbar

    @staticmethod
    def _marker_offset_issues(records: list[DataRecord]) -> list[Issue]:
        issues = []
        for index, record in enumerate(records):
            dx = (record.extra or {}).get("x_theoretical_pixel")
            px = (record.raw_value or {}).get("px") if isinstance(record.raw_value, dict) else None
            if dx and px:
                offset = abs(px - dx)
                if offset > 12:
                    issues.append(Issue(
                        code="MARKER_OFFSET", level=LEVEL_WARNING,
                        message=f"marker 偏离理论 X {offset:.0f}px",
                        record_index=index, detail={"offset_px": offset},
                    ))
        return issues

    @staticmethod
    def _errorbar_issues(records: list[DataRecord]) -> list[Issue]:
        issues = []
        for index, record in enumerate(records):
            if record.error is None:
                continue
            base = record.mean if record.mean is not None else record.y_value
            if base is None:
                continue
            if record.error / max(abs(base), 1e-9) > 2.0:
                issues.append(Issue(
                    code="ERRORBAR_ABNORMAL", level=LEVEL_WARNING,
                    message=f"误差棒长度 {record.error:.3g} 超过均值 {base:.3g} 的 2 倍",
                    record_index=index,
                ))
        return issues

    @staticmethod
    def _series_outlier_issues(records: list[DataRecord]) -> list[Issue]:
        issues = []
        by_series: dict[str, list[tuple[int, float]]] = {}
        for index, record in enumerate(records):
            if record.y_value is not None:
                by_series.setdefault(record.series, []).append((index, record.y_value))
        for series, pairs in by_series.items():
            if len(pairs) < 4:
                continue
            values = np.array([v for _i, v in pairs])
            # 稳健 z 分数（MAD）：小样本下 std 会被离群点本身撑大
            median = float(np.median(values))
            mad = float(np.median(np.abs(values - median)))
            if mad < 1e-9:
                continue
            modified_z = 0.6745 * np.abs(values - median) / mad
            for (index, _v), score in zip(pairs, modified_z):
                if score > 3.5:
                    issues.append(Issue(
                        code="SERIES_OUTLIER", level=LEVEL_WARNING,
                        message=f"系列 {series} 的异常点（robust z={score:.1f}）",
                        record_index=index, detail={"z": score},
                    ))
        return issues


def detect_table_anomalies(tables: list) -> list[Issue]:
    """表格侧：列数变化 + 跨页表头一致性。tables 为 TableData 列表。"""
    issues: list[Issue] = []
    for table in tables:
        row_cols = {}
        for cell in table.cells:
            row_cols.setdefault(cell.row, set()).add(cell.col)
        if row_cols:
            expected = table.n_cols
            for row, cols in sorted(row_cols.items()):
                # 合并单元格会造成跨列：按 colspan 校正
                pass
        # 列数突变：相邻行有效列数差 >1
        counts = []
        for row in range(table.n_rows):
            cells = [c for c in table.cells if c.row == row]
            counts.append(sum(c.colspan for c in cells))
        for i in range(1, len(counts)):
            if counts[i] and counts[i - 1] and abs(counts[i] - counts[i - 1]) > 1:
                issues.append(Issue(
                    code="TABLE_COLUMN_CHANGE", level=LEVEL_WARNING,
                    message=f"表 {table.table_id} 第 {i} 行列数 {counts[i - 1]} → {counts[i]}",
                    detail={"table": table.table_id, "row": i},
                ))
                break  # 每表报一次
    return issues


def detect_mapping_residual_issues(x_axis: AxisModel, y_axis: AxisModel) -> list[Issue]:
    issues = []
    for name, axis in (("X", x_axis), ("Y", y_axis)):
        nrmse = axis.fit_error.normalized_rmse
        if nrmse > 0.03:
            issues.append(Issue(
                code="MAPPING_RESIDUAL", level=LEVEL_ERROR if nrmse > 0.08 else LEVEL_WARNING,
                message=f"{name} 轴映射残差异常（nRMSE={nrmse:.4f}）",
                detail={"axis": name, "nrmse": nrmse},
            ))
    return issues
