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
        for t in group.ticks if t.pixel is not None and t.value is not None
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


def _axis_control_error(group: AxisGroup) -> str:
    if len(group.ticks) < 2:
        return "至少需要两个不同位置的刻度"
    model_type = group.manual_model_type or group.model_type
    if model_type not in ("linear", "log10", "ln", "datetime", "category"):
        return "请选择有效的坐标类型"
    try:
        pixels = np.array([t.pixel for t in group.ticks], dtype=float)
        values = np.array([t.value for t in group.ticks], dtype=float)
    except (TypeError, ValueError):
        return "刻度位置和值必须是有限数值"
    if not np.all(np.isfinite(pixels)) or (model_type != "category" and not np.all(np.isfinite(values))):
        return "刻度位置和值必须是有限数值"
    if len(np.unique(pixels)) != len(pixels):
        return "刻度位置重复，请选择不同位置"
    if model_type == "category":
        return "类别标签不能为空" if any(not t.text.strip() for t in group.ticks) else ""
    if model_type in ("log10", "ln") and np.any(values <= 0):
        return "对数轴刻度值必须大于零"
    differences = np.diff(values[np.argsort(pixels)])
    if not (np.all(differences > 0) or np.all(differences < 0)):
        return "刻度值须随位置严格递增或递减"
    return ""


def validate_axis_group(group: AxisGroup) -> tuple[bool, str]:
    """Shared validity gate for automatic and human calibration."""
    reason = _axis_control_error(group)
    if reason:
        return False, reason
    if group.manual_model_type and group.model_type != group.manual_model_type:
        return False, "当前拟合不符合手选坐标类型，请重新定标"
    try:
        a, b = float(group.model_params["a"]), float(group.model_params["b"])
        valid = np.isfinite(a) and np.isfinite(b) and a != 0
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        return False, "尚未建立有效定标，请补充刻度并重新拟合"
    fit = group.fit_error or {}
    if not group.model_params.get("broken") and group.model_type != "category":
        r2 = fit.get("r2", 1.0)
        error = fit.get("normalized_rmse", 0.0)
        if (not np.isfinite(r2) or not np.isfinite(error)
                or r2 < .95 or error > .05 or fit.get("monotonic") is False):
            return False, "刻度与定标不一致，请检查相邻子图刻度或重新定标"
    return True, ""


def _invalidate_point_values(point: DataPoint, invalid: list[str]) -> None:
    point.extra["calibration_pending"] = invalid
    point.review_state = ReviewState.FORCED_REVIEW
    point.extra.setdefault("uncalibrated_values", {
        name: getattr(point, name) for name in
        ("x_value", "y_value", "error", "error_upper", "error_lower")})
    if "X" in invalid and "manual_x_value" not in point.extra:
        point.x_value = None
        for key in ('error_x_left', 'error_x_right'):
            if key in point.extra:
                point.extra['uncalibrated_values'].setdefault(key, point.extra[key])
                point.extra[key] = None
    if "Y" in invalid:
        if "manual_y_value" not in point.extra:
            point.y_value = None
        if "manual_error_value" not in point.extra:
            point.error = point.error_upper = point.error_lower = None


def invalid_saved_axis_roles(panel: Panel, series: Series) -> list[str]:
    """A stored transform can be disproven; imported numeric tables have no axis."""
    y = series_y_group(panel, series)
    return [role for role, group in (('X', panel.group('x')), ('Y', y))
            if group is not None and group.model_params and not group.manual_model_type
            and not validate_axis_group(group)[0]]


def series_y_group(panel: Panel, series: Series) -> Optional[AxisGroup]:
    """Explicit ownership must survive deletion; never fall back to a different Y."""
    groups = [g for g in panel.axis_groups if g.role == 'y']
    if series.axis_group_id:
        return next((g for g in groups if g.group_id == series.axis_group_id), None)
    return groups[0] if len(groups) == 1 else None


def point_for_export(panel: Panel, series: Series, point: DataPoint) -> DataPoint:
    """Mask disproven automatic numbers on a copy; never alter source evidence."""
    from copy import deepcopy
    from .crop_isolation import manual_locked
    invalid = invalid_saved_axis_roles(panel, series)
    if invalid and not manual_locked(point):
        point = deepcopy(point)
        _invalidate_point_values(point, invalid)
    return point


def guard_loaded_project(project) -> int:
    """Make stale automatic measurements pending before GUI display; caller journals."""
    from .crop_isolation import manual_locked
    changed = 0
    for target in project.targets:
        for panel in target.panels:
            for series in panel.series:
                invalid = invalid_saved_axis_roles(panel, series)
                if not invalid:
                    continue
                for point in series.points:
                    if manual_locked(point):
                        continue
                    from copy import deepcopy
                    before = deepcopy(point.to_dict())
                    _invalidate_point_values(point, invalid)
                    changed += before != point.to_dict()
    return changed


class RecalcEngine:
    """所有重算入口（GUI 只调用这里，不直接碰算法）。"""

    def __init__(self) -> None:
        self._calibrator = AxisCalibrator()

    # ------------------------------------------------------------------ 轴

    def refit_axis_group(self, group: AxisGroup, force_type: Optional[str] = None,
                             *, robust_geometry: Optional[bool] = None) -> AxisGroup:
        """用当前 ticks 重新拟合（Tick 拖动/增删/值修改后调用）。"""
        manual = bool(group.manual_model_type)
        if any(t.pixel is None or t.value is None for t in group.ticks):
            return self._invalidate_manual_axis(group, "刻度位置或值已清空，请补充定标")
        if manual:
            if force_type:
                group.manual_model_type = force_type
            group.model_type = group.manual_model_type
            reason = _axis_control_error(group)
            if reason:
                return self._invalidate_manual_axis(group, reason)
        if robust_geometry is None:
            robust_geometry = all(t.source == "auto" for t in group.ticks)
        ticks = [
            Tick(raw_text=t.text, text=t.text, pixel=t.pixel, value=t.value,
                 kind=t.kind, confidence=t.confidence)
            for t in group.ticks if manual or not np.isnan(t.value)
        ]
        if len(ticks) < 2:
            return self._invalidate_manual_axis(group, "至少需要两个不同位置的刻度")
        if manual:
            try:
                model = self._fit_forced(group.role, sorted(ticks, key=lambda t: t.pixel),
                                         group.manual_model_type, strict=True)
            except (ValueError, FloatingPointError, np.linalg.LinAlgError):
                return self._invalidate_manual_axis(group, "所选坐标类型无法拟合，请检查刻度值")
            if group.manual_model_type == "category":
                group.ticks.sort(key=lambda tick: tick.pixel)
                for index, tick in enumerate(group.ticks):
                    tick.value, tick.kind = float(index), "category"
        else:
            model = self._calibrator.fit(group.role, ticks,
                                         robust_geometry=robust_geometry)
        if not manual and force_type and model.axis_type != force_type:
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
        if not validate_axis_group(group)[0]:
            if manual:
                return self._invalidate_manual_axis(group, "拟合参数无效，请检查刻度")
            group.review_state = ReviewState.FORCED_REVIEW
            return group
        group.review_state = (
            ReviewState.AUTO_PASSED if model.confidence >= 0.85
            else ReviewState.FORCED_REVIEW if model.confidence < 0.6
            else ReviewState.PENDING
        )
        group.calibration_cleared = False
        return group

    @staticmethod
    def _invalidate_manual_axis(group: AxisGroup, reason: str) -> AxisGroup:
        group.model_params = {}
        group.pixel_to_value_cache = {}
        group.fit_error = {"invalid_reason": reason}
        group.confidence = 0.0
        group.review_state = ReviewState.FORCED_REVIEW
        return group

    def _fit_forced(self, role: str, ticks, model_type: str, *, strict=False) -> AxisModel:
        from ..axes.axis_calibrator import AxisCalibrator as _C

        if strict and model_type == AxisType.CATEGORY:
            return self._calibrator._fit_category(AxisModel(axis=role, ticks=ticks), ticks)
        pixels = np.array([t.pixel for t in ticks], dtype=float)
        values = np.array([t.value for t in ticks], dtype=float)
        transform = _transform_of(model_type)
        candidate = _C()._fit_transform(
            _dummy_base(role), pixels, values, transform, model_type
        )
        if candidate is None:
            if strict:
                raise ValueError("手选模型拟合失败")
            candidate = _C()._fit_transform(_dummy_base(role), pixels, values, "linear", AxisType.LINEAR)
        if strict:
            candidate.confidence = self._calibrator._confidence(candidate, len(ticks))
        candidate.confidence = min(candidate.confidence, 0.9)
        return candidate

    # ------------------------------------------------------------------ 点

    def recompute_point(self, point: DataPoint, x_group: AxisGroup, y_group: AxisGroup) -> DataPoint:
        """像素 → 数值（第二十八节：移动点后自动重算，不许手填像素）。"""
        groups = (x_group, y_group)
        invalid = [role for role, g in zip(("X", "Y"), groups)
                   if g is None or not validate_axis_group(g)[0]]
        if invalid:
            point.extra["calibration_pending"] = invalid
            point.review_state = ReviewState.FORCED_REVIEW
            # An unfinished human calibration is a draft: do not overwrite
            # previously stored values (including the other, still valid axis).
            if (any(g is not None and g.manual_model_type for g in groups)
                    and all(g is not None and not g.calibration_cleared for g in groups)
                    and not point.extra.get("manual_added")):
                return point
            _invalidate_point_values(point, invalid)
        else:
            point.extra.pop("calibration_pending", None)
        x_model = axis_model_of(x_group) if "X" not in invalid else None
        y_model = axis_model_of(y_group) if "Y" not in invalid else None
        if x_model is not None and "manual_x_value" not in point.extra:
            x_pixel = (point.extra.get("bar_group_x_pixel", point.pixel_x)
                       if "x_value" not in point.extra.get("manual_fields", []) else point.pixel_x)
            point.x_value = float(x_model.pixel_to_value(x_pixel))
        elif "manual_x_value" in point.extra:
            point.x_value = point.extra["manual_x_value"]
        if y_model is not None:
            if "manual_y_value" not in point.extra:
                point.y_value = float(y_model.pixel_to_value(point.pixel_y))
            else:
                point.y_value = point.extra["manual_y_value"]
            if "manual_error_value" in point.extra:
                point.error = point.error_upper = point.error_lower = point.extra["manual_error_value"]
                return point
            if point.y_value is None:
                return point  # 用户只清空Y时，未选中的误差内容保留，不能以空Y重算端点差。
            if point.error_pixel_upper is not None:
                upper_end = float(y_model.pixel_to_value(point.error_pixel_upper))
                point.error_upper = abs(upper_end - point.y_value)
            if point.error_pixel_lower is not None:
                lower_end = float(y_model.pixel_to_value(point.error_pixel_lower))
                point.error_lower = abs(lower_end - point.y_value)
            observed = [value for value in (point.error_upper, point.error_lower)
                        if value is not None]
            if observed:
                point.error = sum(observed) / len(observed)
        return point

    def recompute_panel(self, panel: Panel) -> Panel:
        """该 panel 下所有系列的所有点按各自轴组重算（轴/系列变更后）。"""
        x_group = panel.group("x")
        for series in panel.series:
            y_group = series_y_group(panel, series)
            for point in series.points:
                self.recompute_point(point, x_group, y_group)
        return panel

    def recompute_series(self, panel: Panel, series: Series) -> Series:
        """系列换轴（第三十二节）后仅重算该系列。"""
        x_group = panel.group("x")
        y_group = series_y_group(panel, series)
        for point in series.points:
            self.recompute_point(point, x_group, y_group)
        return series


def _dummy_base(role: str) -> AxisModel:
    return AxisModel(axis=role)
