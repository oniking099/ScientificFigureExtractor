"""置信度合成（第三十五节）：各阶段置信度加权为最终值。

final = Σ w_i·c_i / Σ w_i（缺失通道剔除后重归一）
低于 low_confidence_threshold 的记录必须进入人工审核列表。
"""

from __future__ import annotations

from typing import Optional

DEFAULT_WEIGHTS = {
    "marker": 0.35,
    "axis": 0.30,
    "mapping": 0.20,
    "errorbar": 0.15,
}


class ConfidenceCombiner:
    def __init__(self, weights: Optional[dict[str, float]] = None) -> None:
        self._weights = dict(DEFAULT_WEIGHTS)
        if weights:
            self._weights.update(weights)

    def combine(
        self,
        marker_conf: Optional[float] = None,
        axis_conf: Optional[float] = None,
        mapping_conf: Optional[float] = None,
        errorbar_conf: Optional[float] = None,
    ) -> float:
        channels = {
            "marker": marker_conf,
            "axis": axis_conf,
            "mapping": None if mapping_conf is None else max(0.0, min(1.0, mapping_conf)),
            "errorbar": errorbar_conf,
        }
        total_weight = 0.0
        weighted = 0.0
        for name, value in channels.items():
            if value is None:
                continue
            weight = self._weights.get(name, 0.0)
            if weight <= 0:
                continue
            weighted += weight * max(0.0, min(1.0, value))
            total_weight += weight
        if total_weight <= 0:
            return 0.0
        return weighted / total_weight


def needs_review(confidence: float, threshold: float = 0.6) -> bool:
    return confidence < threshold
