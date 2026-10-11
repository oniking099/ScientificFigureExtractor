"""局部重算引擎（P9，第三十二/三十三节）。

任何人工修改只触发受影响链路的重算：
  轴 Tick/模型变更 → 重拟合该轴 → 重算引用该轴的全部点 → 重跑 Validation
  点移动/新增      → 仅该点经轴换算
  系列换轴        → 仅该系列点重算 Y
"""

from __future__ import annotations

from typing import Optional

import numpy as np

from ..axes.axis_calibrator import AxisCalibrator
from ..axes.axis_model import AxisModel, AxisType, FitError, Tick
from .models import AxisGroup, AxisTick, DataPoint, Panel, ReviewState, Series


def axis_model_of(group: AxisGroup) -> AxisModel:
    """AxisGroup → 现有 AxisModel（复用全部数学）。"""
    ticks = [
        Tick(raw_text=t.text, text=t.text, pixel=t.pixel, value=t.value,
             kind=t.kind, confidence=t.confidence)
        for t in group.ticks
    ]
    model = AxisModel(axis=group.role, axis_type=group.model_type,
                      transform=_transform_of(group.model_type), ticks=ticks)
    params = group.model_params or {}
    model.a = params.get("a", 0.0)
    model.b = params.get("b", 0.0)
    model.broken = bool(params.get("broken", False))
    model.segments = [tuple(s) for s in params.get("segments", [])]
    error = group.fit_error or {}
    model.fit_error = FitError(
        r2=error.get("r2", 1.0), rmse=error.get("rmse", 0.0),
        normalized_rmse=error.get("normalized_rmse", 0.0),
        monotonic=error.get("monotonic", True),
    )
    model.confidence = group.confidence
    return model


def _transform_of(model_type: str) -> str:
    return {
        AxisType.LOG10: "log10", AxisType.LN: "ln", AxisType.DATETIME: "timestamp",
        AxisType.CATEGORY: "index",
    }.get(model_type, "linear")


class RecalcEngine:
    """所有重算入口（GUI 只调用这里，不直接碰算法）。"""

    def __init__(self) -> None:
        self._calibrator = AxisCalibrator()

    # ------------------------------------------------------------------ 轴

    def refit_axis_group(self, group: AxisGroup, force_type: Optional[str] = None) -> AxisGroup:
        """用当前 ticks 重新拟合（Tick 拖动/增删/值修改后调用）。"""
        ticks = [
            Tick(raw_text=t.text, text=t.text, pixel=t.pixel, value=t.value,
                 kind=t.kind, confidence=t.confidence)
            for t in group.ticks if not np.isnan(t.value)
        ]
        if len(ticks) < 2:
            group.confidence = 0.0
            group.review_state = ReviewState.FORCED_REVIEW
            return group
        model = self._calibrator.fit(group.role, ticks)
        if force_type and model.axis_type != force_type:
            # 用户强制指定模型类型（第十四节）：按该 transform 重新拟合
            model = self._fit_forced(group.role, ticks, force_type)
        group.model_type = model.axis_type
        group.model_params = {"a": model.a, "b": model.b,
                              "broken": model.broken,
                              "segments": [list(s) for s in model.segments]}
        group.fit_error = {
            "r2": model.fit_error.r2, "rmse": model.fit_error.rmse,
            "normalized_rmse": model.fit_error.normalized_rmse,
            "monotonic": model.fit_error.monotonic,
        }
        group.confidence = model.confidence
        group.review_state = (
            ReviewState.AUTO_PASSED if model.confidence >= 0.85
            else ReviewState.FORCED_REVIEW if model.confidence < 0.6
            else ReviewState.PENDING
        )
        return group

    def _fit_forced(self, role: str, ticks, model_type: str) -> AxisModel:
        from ..axes.axis_calibrator import AxisCalibrator as _C

        pixels = np.array([t.pixel for t in ticks], dtype=float)
        values = np.array([t.value for t in ticks], dtype=float)
        transform = _transform_of(model_type)
        candidate = _C()._fit_transform(
            _dummy_base(role), pixels, values, transform, model_type
        )
        if candidate is None:
            candidate = _C()._fit_transform(_dummy_base(role), pixels, values, "linear", AxisType.LINEAR)
        candidate.confidence = min(candidate.confidence, 0.9)
        return candidate

    # ------------------------------------------------------------------ 点

    def recompute_point(self, point: DataPoint, x_group: AxisGroup, y_group: AxisGroup) -> DataPoint:
        """像素 → 数值（第二十八节：移动点后自动重算，不许手填像素）。"""
        x_model = axis_model_of(x_group) if x_group and x_group.ticks else None
        y_model = axis_model_of(y_group) if y_group and y_group.ticks else None
        if x_model is not None:
            point.x_value = float(x_model.pixel_to_value(point.pixel_x))
        if y_model is not None:
            point.y_value = float(y_model.pixel_to_value(point.pixel_y))
            if point.error_pixel_upper is not None:
                upper_end = max(float(y_model.pixel_to_value(point.error_pixel_upper)), point.y_value)
                point.error_upper = upper_end - point.y_value
            if point.error_pixel_lower is not None:
                lower_end = min(float(y_model.pixel_to_value(point.error_pixel_lower)), point.y_value)
                point.error_lower = point.y_value - lower_end
            if point.error_upper is not None and point.error_lower is not None:
                point.error = (point.error_upper + point.error_lower) / 2
        return point

    def recompute_panel(self, panel: Panel) -> Panel:
        """该 panel 下所有系列的所有点按各自轴组重算（轴/系列变更后）。"""
        x_group = panel.group("x")
        for series in panel.series:
            y_group = next(
                (g for g in panel.axis_groups if g.group_id == series.axis_group_id),
                panel.group("y", "left") or panel.group("y"),
            )
            for point in series.points:
                self.recompute_point(point, x_group, y_group)
        return panel

    def recompute_series(self, panel: Panel, series: Series) -> Series:
        """系列换轴（第三十二节）后仅重算该系列。"""
        x_group = panel.group("x")
        y_group = next(
            (g for g in panel.axis_groups if g.group_id == series.axis_group_id),
            panel.group("y"),
        )
        for point in series.points:
            self.recompute_point(point, x_group, y_group)
        return series


def _dummy_base(role: str) -> AxisModel:
    return AxisModel(axis=role)
