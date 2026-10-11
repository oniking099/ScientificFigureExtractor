"""Validator（第四十七节接口）：Validator.validate(...) → ValidationResult。

汇总记录级异常 + 表格异常 + 映射残差；输出低置信度待审核清单。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from ..axes.axis_model import AxisModel
from ..models.schemas import DataRecord
from .anomaly_detector import (
    AnomalyDetector, Issue, detect_mapping_residual_issues, detect_table_anomalies,
)


@dataclass
class ValidationResult:
    issues: list[Issue] = field(default_factory=list)
    low_confidence_indices: list[int] = field(default_factory=list)

    @property
    def n_errors(self) -> int:
        return sum(1 for i in self.issues if i.level == "ERROR")

    @property
    def n_warnings(self) -> int:
        return sum(1 for i in self.issues if i.level == "WARNING")

    def to_dict(self) -> dict:
        return {
            "errors": self.n_errors, "warnings": self.n_warnings,
            "low_confidence_count": len(self.low_confidence_indices),
            "issues": [i.to_dict() for i in self.issues],
            "low_confidence_indices": self.low_confidence_indices,
        }


class Validator:
    def __init__(self, low_confidence_threshold: float = 0.6) -> None:
        self._threshold = low_confidence_threshold
        self._anomaly = AnomalyDetector()

    def validate(
        self,
        records: list[DataRecord],
        x_axis: Optional[AxisModel] = None,
        y_axis: Optional[AxisModel] = None,
        tables: Optional[list] = None,
    ) -> ValidationResult:
        result = ValidationResult()
        result.issues += self._anomaly.detect(records, x_axis, y_axis)
        if x_axis is not None and y_axis is not None:
            result.issues += detect_mapping_residual_issues(x_axis, y_axis)
        if tables:
            result.issues += detect_table_anomalies(tables)
        result.low_confidence_indices = [
            index for index, record in enumerate(records)
            if record.confidence < self._threshold
        ]
        return result
