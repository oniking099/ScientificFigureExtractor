"""Explicit axis type edits shared by the calibration and measurement tables."""
from copy import deepcopy
import math
import re

from app.axes.tick_ocr import normalize_minus
from app.utils.dates import parse_time
from .collection import remember_copied_y_model_choice
from .history import _merge_revision
from .recalc import validate_axis_group


AXIS_TYPES = ("linear", "log10", "ln", "datetime", "category")
_MANUAL_NUMBER = re.compile(r'[+-]?(?:(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?')


def _numeric_spelling(group, text):
    cleaned = normalize_minus(text.strip())
    return cleaned.removesuffix('%') if group.unit == '%' else cleaned


def promote_text_x_axis(group, text):
    """Infer category only on human tick entry. Explicit model changes parse strictly."""
    if (group.role != 'x' or (group.manual_model_type or group.model_type) == 'category'
            or not text.strip() or _MANUAL_NUMBER.fullmatch(_numeric_spelling(group, text))):
        return False
    group.manual_model_type = group.model_type = 'category'
    for index, tick in enumerate([*group.ticks, *group.draft_ticks]):
        label = tick.inputs.get('value', tick.text or (f'{tick.value:g}' if tick.value is not None else ''))
        if label.strip():
            tick.text, tick.kind = label, 'category'
            # The fitter assigns final ordinals in pixel order when both controls exist.
            tick.value = float(index)
    return True


def manual_tick_value(group, text):
    model_type = group.manual_model_type or group.model_type
    if model_type == "category":
        if text.strip():
            return "category", float(len(group.ticks)), text
        raise ValueError("类别刻度不能为空。")
    if model_type == "datetime":
        try:
            parsed = parse_time(normalize_minus(text))
            if parsed and math.isfinite(parsed.sortable):
                return parsed.kind, parsed.sortable, text
        except (ValueError, OverflowError, OSError):
            pass
        raise ValueError("日期刻度无法解析，请输入可识别的日期或年份。")
    cleaned = _numeric_spelling(group, text)
    if _MANUAL_NUMBER.fullmatch(cleaned):
        number = float(cleaned.replace(',', ''))
        if math.isfinite(number):
            return "numeric", number, text
    raise ValueError("数值刻度必须输入有效数值；文字类别请先选择 category 坐标类型。")


def change_axis_type(panel, group, model_type, recalc, *, allow_draft=False):
    """Fit on a detached panel and commit the affected axis and derived values together."""
    if model_type not in AXIS_TYPES:
        raise ValueError("请选择有效的坐标类型。")
    if group is None or not any(g is group for g in panel.axis_groups):
        raise ValueError("当前子图的坐标轴已变化，请重新选择。")
    if group.manual_model_type == group.model_type == model_type:
        copied = remember_copied_y_model_choice(panel, group)
        if group.role == 'y' and model_type == 'category':
            from .saved_quantitative_y import bound_unit_heading
            heading = bound_unit_heading(panel.point_table, group.group_id)
            if heading and group.calibration_evidence.get('manual_category_heading') != heading:
                group.calibration_evidence['manual_category_heading'] = heading
                return True
        return copied
    trial = deepcopy(panel)
    axis = next(g for g in trial.axis_groups if g.group_id == group.group_id)
    axis.manual_model_type = axis.model_type = model_type
    if model_type != "category":
        for tick in axis.ticks:
            if tick.kind == 'category' or 'datetime' in (group.model_type, model_type):
                try:
                    tick.kind, tick.value, _ = manual_tick_value(axis, tick.text)
                except ValueError as exc:
                    raise ValueError(f"刻度 {tick.text!r} 无法用于 {model_type}。{exc}") from exc
    recalc.refit_axis_group(axis, force_type=model_type)
    if len(axis.ticks) >= 2:
        valid, reason = validate_axis_group(axis)
        if not valid:
            raise ValueError(reason)
        recalc.recompute_panel(trial, changed_axis=axis)
        trial.points_need_reextract = True
    elif not allow_draft:
        raise ValueError("至少需要两个不同位置的有效刻度，请先到定标页补全。")
    _merge_revision(panel, trial, only_fields={"axis_groups", "series", "points_need_reextract"}, skip_equal=True)
    remember_copied_y_model_choice(panel, group)
    return True
