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


def calibrated_y_axes(panel: Panel) -> list[AxisGroup]:
    return [g for g in panel.axis_groups if g.role == "y" and validate_axis_group(g)[0]]


def point_calibration_error(panel: Panel) -> str:
    """Point entry needs the panel's X and at least one usable Y transform."""
    x_axis = panel.group("x")
    if x_axis is None:
        return "缺少 X 轴"
    valid, reason = validate_axis_group(x_axis)
    if not valid:
        return f"X 轴：{reason}"
    if calibrated_y_axes(panel):
        return ""
    y_axis = panel.group("y")
    return f"Y 轴：{validate_axis_group(y_axis)[1]}" if y_axis else "缺少 Y 轴"


def _invalidate_point_values(point: DataPoint, invalid: list[str]) -> None:
    point.extra["calibration_pending"] = invalid
    point.review_state = ReviewState.FORCED_REVIEW
    invalid = [role for role in invalid if role not in point.extra.get("preserved_calibration_roles", ())]
    if not invalid:
        return
    point.extra.setdefault("uncalibrated_values", {
        name: getattr(point, name) for name in
        ("x_value", "y_value", "error", "error_upper", "error_lower")})
    if "X" in invalid:
        if "manual_x_value" not in point.extra:
            point.x_value = None
        for key in ('error_x_left', 'error_x_right'):
            if key in point.extra:
                point.extra['uncalibrated_values'].setdefault(key, point.extra[key])
                point.extra[key] = None
    if "Y" in invalid:
        if "manual_y_value" not in point.extra:
            point.y_value = None
        if point.error_pixel_upper is not None and point.error_pixel_lower is not None:
            for key in ("error_pixel_upper", "error_pixel_lower"):
                point.extra["uncalibrated_values"].setdefault(key, getattr(point, key))
        recompute_y_error(point, None)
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


def recompute_y_error(point: DataPoint, model: Optional[AxisModel]) -> None:
    from .vertical_error import recompute
    recompute(point, model)


def calibrated_x_value(point, model):
    if "manual_x_value" in point.extra:
        return point.extra["manual_x_value"]
    pixel = (point.extra.get("bar_group_x_pixel", point.pixel_x)
             if "x_value" not in point.extra.get("manual_fields", []) else point.pixel_x)
    return float(model.pixel_to_value(pixel))


def set_off_plot(point, axis, outside):
    roles = set(point.extra.get("manual_value_outside_plot", []))
    if outside:
        roles.add(axis)
    else:
        roles.discard(axis)
    if roles:
        point.extra["manual_value_outside_plot"] = sorted(roles)
    else:
        point.extra.pop("manual_value_outside_plot", None)


def locate_manual_value(point, axis, model, bounds):
    """A typed value owns this dimension. Rounded X alone keeps its measured pixel."""
    if axis == "x" and "x_before_rounding" in point.extra:
        return
    value = point.extra["manual_" + axis + "_value"]
    if value is None:
        set_off_plot(point, axis.upper(), False)
        return
    located = False
    if model is not None:
        try:
            pixel = model.value_to_pixel(value)
            if np.isfinite(pixel) and (not model.broken or any(
                    lo <= pixel <= hi for lo, hi, *_ in model.segments)):
                setattr(point, "pixel_" + axis, float(pixel))
                i = 0 if axis == "x" else 1
                located = not bounds or bounds[i] <= pixel < bounds[i + 2]
        except (ValueError, ArithmeticError):
            pass
    set_off_plot(point, axis.upper(), not located)


def _unscoped_legacy_review(point):
    """Old MANUAL_CORRECTED records predate per-cell provenance."""
    return (point.review_state == ReviewState.MANUAL_CORRECTED
            and not any(k.startswith("manual_") or k in ("table_values", "input_text", "category_binding")
                        for k in point.extra))


def remember_measurement_review(point):
    """A subsequent annotation must not erase a prior review of the whole measurement."""
    if point.review_state == ReviewState.CONFIRMED or _unscoped_legacy_review(point):
        point.extra["measurement_reviewed"] = True


def _keep_disproven_measurement(point):
    return (point.review_state == ReviewState.CONFIRMED or point.extra.get("measurement_reviewed")
            or (point.source == "manual" and point.extra.get("manual_added", True))
            or _unscoped_legacy_review(point))


def point_for_export(panel: Panel, series: Series, point: DataPoint) -> DataPoint:
    """Mask disproven automatic numbers on a copy; never alter source evidence."""
    from copy import deepcopy
    invalid = invalid_saved_axis_roles(panel, series)
    if invalid and not _keep_disproven_measurement(point):
        point = deepcopy(point)
        _invalidate_point_values(point, invalid)
    return point


def guard_loaded_project(project) -> int:
    """Make stale automatic measurements pending before GUI display; caller journals."""
    changed = 0
    for target in project.targets:
        for panel in target.panels:
            for series in panel.series:
                invalid = invalid_saved_axis_roles(panel, series)
                if not invalid:
                    continue
                for point in series.points:
                    if _keep_disproven_measurement(point):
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

    def recompute_point(self, point: DataPoint, x_group: AxisGroup, y_group: AxisGroup,
                        *, roles=("X", "Y"), bounds=None) -> DataPoint:
        """像素 → 数值（第二十八节：移动点后自动重算，不许手填像素）。"""
        groups = {role: group for role, group in (("X", x_group), ("Y", y_group)) if role in roles}
        invalid = [role for role, g in groups.items() if g is None or not validate_axis_group(g)[0]]
        if 'X' in roles and 'X' not in invalid and point.extra.get('category_binding', {}).get('deleted_tick'):
            from .category_axis import category_tick_needs_review
            if category_tick_needs_review(x_group, point):
                invalid.append('X')
        if 'preserved_calibration_roles' in point.extra:
            held = set(point.extra['preserved_calibration_roles']) - (set(roles) - set(invalid))
            if held:
                point.extra['preserved_calibration_roles'] = sorted(held)
            else:
                point.extra.pop('preserved_calibration_roles')
        pending = sorted(set(point.extra.get("calibration_pending", ())).difference(roles).union(invalid))
        if invalid:
            point.extra["calibration_pending"] = pending
            point.review_state = ReviewState.FORCED_REVIEW
            for role in invalid:
                if point.extra.get("manual_" + role.lower() + "_value") is not None:
                    locate_manual_value(point, role.lower(), None, bounds)
            # An unfinished human calibration is a draft: do not overwrite
            # previously stored values (including the other, still valid axis).
            if (len(roles) == 2 and any(g is not None and g.manual_model_type for g in groups.values())
                    and all(g is not None and not g.calibration_cleared for g in groups.values())
                    and not point.extra.get("manual_added")):
                return point
            _invalidate_point_values(point, invalid)
        if pending:
            point.extra["calibration_pending"] = pending
        else:
            point.extra.pop("calibration_pending", None)
        x_model = axis_model_of(x_group) if "X" in roles and "X" not in invalid else None
        y_model = axis_model_of(y_group) if "Y" in roles and "Y" not in invalid else None
        if x_model is not None:
            from .category_axis import category_ordinal, is_category_axis
            if "manual_x_value" in point.extra:
                # A typed quantitative override is not a category ordinal.
                # Reinterpreting it as an index could move a measured bar to another cluster.
                if not is_category_axis(x_group):
                    locate_manual_value(point, "x", x_model, bounds)
                point.x_value = point.extra["manual_x_value"]
            elif is_category_axis(x_group):
                point.x_value = category_ordinal(x_group, point)
            else:
                point.x_value = calibrated_x_value(point, x_model)
            ends = point.extra.get("error_x_pixels")
            if ends is not None and len(ends) == 2:
                for end, field in zip(ends, ("error_x_left", "error_x_right")):
                    supported = end is not None and (not x_model.broken or any(
                        lo <= end <= hi for lo,hi,*_ in x_model.segments))
                    point.extra[field] = float(x_model.pixel_to_value(end)) if supported else None
            elif roles == ("X",) and any(point.extra.get(k) is not None for k in ("error_x_left","error_x_right")):
                point.extra["uncalibrated_x_error"] = {k:point.extra.get(k) for k in ("error_x_left","error_x_right")}
                point.extra["error_x_left"] = point.extra["error_x_right"] = None
                point.extra["x_error_review_reason"] = "新 X 定标下缺少原始横误差端点，请重新定位"
        elif "X" in roles and "manual_x_value" in point.extra:
            point.x_value = point.extra["manual_x_value"]
        if y_model is not None:
            if "manual_y_value" not in point.extra:
                point.y_value = float(y_model.pixel_to_value(point.pixel_y))
            else:
                point.y_value = point.extra["manual_y_value"]
                locate_manual_value(point, "y", y_model, bounds)
            recompute_y_error(point, y_model)
        return point

    def recompute_panel(self, panel: Panel, changed_axis=None) -> Panel:
        """该 panel 下所有系列的所有点按各自轴组重算（轴/系列变更后）。"""
        x_group = panel.group("x")
        for series in panel.series:
            y_group = series_y_group(panel, series)
            if changed_axis is not None and changed_axis is not x_group and changed_axis is not y_group:
                continue
            for point in series.points:
                roles = (changed_axis.role.upper(),) if changed_axis else ("X", "Y")
                self.recompute_point(point, x_group, y_group, roles=roles,
                                     bounds=panel.plot_bbox_analysis or panel.bbox_analysis)
        return panel

    def recompute_series(self, panel: Panel, series: Series) -> Series:
        """系列换轴（第三十二节）后仅重算该系列。"""
        x_group = panel.group("x")
        y_group = series_y_group(panel, series)
        for point in series.points:
            self.recompute_point(point, x_group, y_group, roles=("Y",),
                                 bounds=panel.plot_bbox_analysis or panel.bbox_analysis)
        return series


def _dummy_base(role: str) -> AxisModel:
    return AxisModel(axis=role)
