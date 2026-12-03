"""Independent X calibration from same-page, horizontally aligned reference marks."""
from copy import deepcopy
from math import isfinite

from app.axes.tick_ocr import parse_tick
from .models import AxisGroup, AxisTick
from .recalc import RecalcEngine, validate_axis_group


def plot_box(panel):
    return panel.plot_bbox_analysis or panel.isolation_bbox or panel.bbox_analysis


def fit_reference_x(recalc, target, panel, observations, model_type):
    """Fit on a detached axis. Reference positions are PDF points on target.page_no."""
    transform = target.transform
    if transform is None or transform.page_no != target.page_no:
        raise ValueError("当前子图缺少与原文页对应的坐标。")
    if len(observations) < 2:
        raise ValueError("请至少指定两个不同位置的 X 刻度，并填写原文值。")
    old = panel.group("x")
    axis = deepcopy(old) if old else AxisGroup(role="x", side="bottom")
    previous_ids = {tuple(pos): key for key, pos in axis.reference_page_ticks.items()}
    axis.manual_model_type = model_type
    axis.ticks, axis.reference_page_ticks, axis.pixel_to_value_cache = [], {}, {}
    left, top, right, bottom = plot_box(panel)
    for index,(page_x,page_y,label) in enumerate(observations):
        x,_ = transform.page_to_analysis(page_x,page_y)
        if not all(map(isfinite, (page_x,page_y,x))) or not left <= x <= right:
            raise ValueError("参考刻度必须位于当前子图左右边界之间，请选择同一列的刻度。")
        text = label.strip()
        parsed = ("category",float(index),text) if model_type=="category" and text else parse_tick(text, model_type=model_type)
        if parsed is None or not isfinite(parsed[1]):
            raise ValueError(f"第 {index+1} 个刻度值无效，请核对原文。")
        tick = AxisTick(pixel=x, value=parsed[1], text=parsed[2], kind=parsed[0],
                        source="manual", click_order=index+1,
                        image_position=(x, top if axis.side=="top" else bottom))
        if (page_x, page_y) in previous_ids:
            tick.tick_id = previous_ids[page_x, page_y]
        axis.ticks.append(tick)
        axis.reference_page_ticks[tick.tick_id] = (page_x,page_y)
    recalc.refit_axis_group(axis)
    valid, reason = validate_axis_group(axis)
    if not valid:
        raise ValueError(reason)
    return axis


def apply_reference_x(panel, axis):
    """Stage numeric conversions before changing the axis or any of its observations."""
    recalc = RecalcEngine()
    updates = []
    for series in panel.series:
        for point in series.points:
            trial = deepcopy(point)
            ends = trial.extra.get("error_x_pixels")
            if ends is not None and len(ends) != 2:
                raise ValueError("原横误差端点格式不完整。")
            recalc.recompute_point(trial, axis, None, roles=("X",), bounds=plot_box(panel))
            if any(v is not None and not isfinite(v) for v in (
                    trial.x_value,trial.extra.get("error_x_left"),trial.extra.get("error_x_right"))):
                raise ValueError("按这些刻度无法换算当前子图中的 X 值。")
            updates.append((point, trial))
    old = panel.group("x")
    if old is None:
        panel.axis_groups.insert(0,axis)
    else:
        panel.axis_groups[panel.axis_groups.index(old)] = axis
    for point, trial in updates:
        point.x_value, point.pixel_x = trial.x_value, trial.pixel_x
        point.extra = trial.extra
        point.review_state = trial.review_state
