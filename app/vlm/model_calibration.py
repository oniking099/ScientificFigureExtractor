"""Explicit, fresh axis recognition. No extraction or writes to the live panel."""
from copy import copy, deepcopy
from contextlib import contextmanager
from dataclasses import replace
import hashlib
import json
import re
from math import ceil, floor, isfinite

import numpy as np

from app.axes.tick_ocr import parse_tick, normalize_minus
from app.ocr.text_normalizer import normalize
from app.workbench.models import AxisTick, ReviewState, CropTransform
from app.workbench.recalc import (axis_model_of, calibrated_x_value, recompute_y_error,
                                 series_y_group, validate_axis_group)
from .prompt_loader import load_prompt
from .propose import TICK_R2_GATE, to_png
from .runtime import build_resolver, VISION_MAX_TOKENS
from .axis_evidence import AxisEvidence, safe_response, safe_text


def scope_error(target, panel, engine, project=None):
    if panel.collection.get('unresolved_multi_panel'):
        return '当前范围包含多个坐标系，请先框选单个子图。'
    image = engine.get_analysis_image(target)
    evidence = AxisEvidence(target, panel, image, engine.document)
    error = evidence.scope_error()
    if error:
        return error
    # Old caches lack target IDs. Attribute only an exact saved classifier reason,
    # never another target's unassociated multi-panel response.
    notes = list(target.auto_evidence or [])
    cache = (getattr(project, 'vlm_cache', {}) or {}).values()
    multi = any(isinstance(v, dict) and v.get('is_multi_panel') is True and v.get('reason')
                and any('reason=' + str(v['reason'])[:60] in str(n) for n in notes) for v in cache)
    h,w = image.shape[:2]
    x1,y1,x2,y2 = panel.bbox_analysis
    if multi and x1 <= .02*w and y1 <= .02*h and x2 >= .98*w and y2 >= .98*h:
        return '当前组含多个坐标系，请点击“框选单个子图”，确认独立子图后再定标。'
    return ''


def configuration_error(config):
    if not config or not config.get('enabled') or not str(config.get('base_url', '')).strip() or not str(config.get('model', '')).strip():
        return '请在顶部“智能辅助设置”中启用并配置支持图像的模型。'
    if config.get('supports_vision') is False or config.get('supports_images') is False:
        return '当前模型不支持图像，请在顶部“智能辅助设置”中更换视觉模型。'
    return ''


def smart_configuration_error(config, verify_config):
    """Preflight for the explicit smart route; ordinary calibration is unchanged."""
    from .calibration_client import configuration_error as client_configuration_error
    reason = client_configuration_error(config)
    if reason:
        return reason
    if verify_config is not None and not isinstance(verify_config, dict):
        return '文字审核模型配置格式无效，未清空数据。'
    if verify_config and verify_config.get('enabled'):
        return client_configuration_error(verify_config, vision=False)
    return ''


def _protected(tick, group):
    return (tick.source == 'manual' or bool(tick.manual_fields) or tick.tick_id in group.reference_page_ticks
            or group.review_state == ReviewState.CONFIRMED)


def _numeric_label(text):
    numeric = normalize(normalize_minus(text)).normalized.strip().rstrip('%').replace(',', '')
    superscripts = str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻', '0123456789+-')
    numeric = re.sub(r'10([⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+)', lambda m: '10^' + m[1].translate(superscripts), numeric)
    power = re.fullmatch(r'(?:([-+]?\d*\.?\d+)\s*[×*]\s*)?10\s*\^\s*\(?([-+]?\d+)\)?', numeric)
    try:
        return float(power[1] or '1') * 10. ** int(power[2]) if power else float(numeric)
    except (ValueError, OverflowError):
        return None


def smart_control(row, group, panel, context):
    """Check a directly located control against its own axis and label source."""
    from .calibration_context import _line
    position = context.point(row['image_id'], row['position'])
    box = panel.bbox_analysis
    along, cross = (0, 1) if group.role == 'x' else (1, 0)
    span = box[along+2] - box[along]
    line = _line(box, group.role, group.side)
    if (not box[along] <= position[along] <= box[along+2]
            or abs(position[cross] - line[0][cross]) > max(1., .015 * span)):
        raise ValueError('控制点不在当前子图对应轴上，不能采用邻图坐标。')
    text = safe_text(row.get('text'), 200).strip()
    if not text or text == 'UNREADABLE':
        raise ValueError('控制点的原文未读清。')
    label = context.visible_box(row.get('text_image_id', row['image_id']), row['label_bbox'])
    layout = panel.collection['smart_layout']
    spec = next(a for a in layout['unit']['axes'] if (a['role'], a['side']) == (group.role, group.side))
    shared = spec.get('shared')
    source_box, source_side = box, group.side
    if shared:
        source = next(r for r in layout['units'] + layout['references'] if str(r['id']) == str(shared['source_id']))
        source_box, source_side = source['bbox'], shared['side']
    source_line = _line(source_box, group.role, source_side)
    source_span = source_box[along+2] - source_box[along]
    center = (label[along] + label[along+2]) / 2
    fraction = (position[along] - box[along]) / span
    expected = source_box[along] + fraction * source_span
    outward = 1 if source_side in ('bottom', 'right') else -1
    distance = ((label[cross] + label[cross+2])/2 - source_line[0][cross]) * outward
    if (abs(center - expected) > max(2., .04 * source_span)
            or not -max(2., .015*source_span) <= distance <= .3*source_span):
        raise ValueError('刻度文字与本轴控制点或声明的共享来源不对应。')
    return dict(pixel=position[along], position=list(position), text=text, label_bbox=label,
                shared_source_id=str(shared['source_id']) if shared else '')


def smart_unit_observation(raw, group, panel, context):
    if not isinstance(raw, dict) or raw.get('status') not in ('visible', 'no_unit'):
        raise ValueError('单位尚未读清；未读到不能当作无单位。')
    unit = safe_text(raw.get('text'), 180).strip()
    metric = safe_text(raw.get('metric_text'), 200).strip()
    if raw['status'] == 'no_unit':
        if unit:
            raise ValueError('无单位声明与单位文字矛盾。')
        return dict(status='no_unit', text='', metric_text=metric)
    if not unit:
        raise ValueError('可见单位缺少原文。')
    bounds = context.visible_box(raw['image_id'], raw['bbox'])
    box = panel.bbox_analysis
    along, cross = (0, 1) if group.role == 'x' else (1, 0)
    edge = box[cross+2] if group.side in ('bottom', 'right') else box[cross]
    outward = 1 if group.side in ('bottom', 'right') else -1
    distance = ((bounds[cross] + bounds[cross+2])/2 - edge) * outward
    if (distance < -max(1., .02*(box[cross+2]-box[cross]))
            or distance > .4*(box[cross+2]-box[cross])
            or bounds[along+2] < box[along] or bounds[along] > box[along+2]):
        raise ValueError('单位文字不属于当前子图的对应轴。')
    return dict(status='visible', text=unit, metric_text=metric, bbox=bounds)


def fit_smart_unit(panel, response, context, engine):
    """Two numeric controls, full categorical mapping, existing math only."""
    if isinstance(response, dict) and 'candidate_axes' in response:
        from .calibration_candidates import fit_bound_unit
        return fit_bound_unit(panel,response,context,engine)
    from .calibration_context import _line
    if (not isinstance(response, dict) or response.get('unit_id') != panel.panel_id
            or response.get('uncertainties')):
        raise ValueError('当前子图的控制点识读尚不明确。')
    rows = response.get('axes', [])
    if len(rows) != len(panel.axis_groups) or {r.get('axis_id') for r in rows} != {g.group_id for g in panel.axis_groups}:
        raise ValueError('控制点结果未逐轴对应当前子图。')
    candidate = deepcopy(panel)
    evidence = AxisEvidence(context.target, panel, context.images['analysis'], engine.document)
    for group in candidate.axis_groups:
        raw = next(r for r in rows if r['axis_id'] == group.group_id)
        if (raw.get('role'), raw.get('side')) != (group.role, group.side):
            raise ValueError('控制点的 X/Y 或左右轴归属冲突。')
        kind = raw.get('axis_type')
        if kind not in ('linear', 'log10', 'ln', 'datetime', 'category'):
            raise ValueError('该坐标类型不能由当前两点定标可靠处理。')
        controls = [smart_control(c, group, panel, context) for c in raw.get('controls', [])]
        if (kind == 'category' and (len(controls) < 2 or raw.get('categories_complete') is not True)
                or kind != 'category' and len(controls) != 2):
            raise ValueError('数值轴需要两个控制点；类别轴需要完整类别与位置表。')
        controls.sort(key=lambda c: c['pixel'])
        span = panel.bbox_analysis[2 if group.role == 'x' else 3] - panel.bbox_analysis[0 if group.role == 'x' else 1]
        if (any(a['pixel'] >= b['pixel'] for a, b in zip(controls, controls[1:]))
                or controls[-1]['pixel'] - controls[0]['pixel'] < .25 * span):
            raise ValueError('控制点重复或间距不足，无法可靠定标。')
        source = controls[0]['shared_source_id']
        if raw.get('shared_source_id', '') != source or any(c['shared_source_id'] != source for c in controls):
            raise ValueError('定标没有沿用结构阶段确认的共享来源。')
        scale, scale_record = 1., None
        if raw.get('scale'):
            if kind in ('category', 'datetime'):
                raise ValueError('类别或日期轴不能附加数值倍率。')
            note = raw['scale']
            scale = _numeric_label(re.sub(r'^[×x*]\s*', '', str(note['text']).strip()))
            if scale is None or not isfinite(scale) or scale <= 0:
                raise ValueError('轴倍率原文无法解析。')
            bounds = context.visible_box(note['image_id'], note['bbox'])
            source_box = panel.bbox_analysis
            if source:
                source_box = next(r['bbox'] for r in panel.collection['smart_layout']['units'] + panel.collection['smart_layout']['references'] if str(r['id']) == source)
            margin = .25 * max(source_box[2]-source_box[0], source_box[3]-source_box[1])
            if not all(source_box[k]-margin <= bounds[k] < bounds[k+2] <= source_box[k+2]+margin for k in (0, 1)):
                raise ValueError('倍率文字不在当前轴或共享来源附近。')
            scale_record = dict(text=str(note['text']), bbox=bounds, factor=scale)
        ticks = []
        for index, control in enumerate(controls):
            parsed = parse_tick(control['text']) if kind == 'datetime' else None
            value = float(index) if kind == 'category' else (parsed[1] if parsed else _numeric_label(control['text']))
            if value is None or not isfinite(value):
                raise ValueError('无法从控制点原文解析定标值。')
            ticks.append(AxisTick(pixel=control['pixel'], value=value*scale, text=control['text'],
                                  kind='category' if kind == 'category' else 'numeric', source='vlm',
                                  confidence=.8, image_position=tuple(control['position'])))
        found = evidence._short_lines(group, _line(panel.bbox_analysis, group.role, group.side))
        tolerance = max(1., .005 * span)
        if found and any(min(abs(c['pixel'] - x) for x in found) > tolerance for c in controls):
            raise ValueError('控制点未对齐本轴可见刻线，不能仅凭拟合通过。')
        if kind == 'category' and found and len(found) != len(controls):
            raise ValueError('类别位置表与本轴可见类别刻线数量不一致。')
        observation = smart_unit_observation(raw.get('unit'), group, panel, context)
        group.ticks, group.label, group.unit = ticks, observation['metric_text'], observation['text']
        group.manual_model_type = kind
        engine.recalc.refit_axis_group(group, robust_geometry=False)
        group.manual_model_type = ''
        if not validate_axis_group(group)[0]:
            raise ValueError('原定标公式未得到有效模型。')
        group.review_state = ReviewState.PENDING
        group.calibration_evidence = dict(source='smart_direct_controls', controls=controls,
            axis_type=kind, shared_source_id=source, scale=scale_record, scale_factor=scale,
            unit=observation, visible_tick_count=len(found),
            additional_ticks_visible=raw.get('additional_ticks_visible', True), images=context.manifest())
    return candidate


def run_smart_calibration(target, engine, config, verify_config, scope, image_id, request_id, cancelled,
                          *, panel_id=None):
    """The only caller is the manual intelligent-calibration job."""
    from .calibration_client import request_trace, trace_snapshot
    with request_trace(request_id) as directory:
        target._smart_trace_dir = str(directory)
        trace_snapshot('start', dict(scope=list(scope), image_id=image_id, request_id=request_id))
        try:
            yield from _run_smart_calibration(target, engine, config, verify_config, scope, image_id,
                                              request_id, cancelled, panel_id=panel_id)
        except Exception as exc:
            trace_snapshot('failure', dict(error=str(exc), type=type(exc).__name__,
                                           detail=getattr(exc, 'detail', {}), target=target.to_dict()))
            raise


@contextmanager
def _smart_stage(request_id, image_id, stage, panel=None, group=None):
    """Retain the originating unit when an unpublished worker operation stops."""
    from .calibration_candidates import SmartReviewIssue
    from .axis_evidence import safe_text
    try:
        yield
    except SmartReviewIssue as issue:
        issue.detail.update(request_id=request_id, image_id=image_id)
        raise
    except Exception as exc:
        detail = dict(request_id=request_id, image_id=image_id, stage=stage)
        if panel is not None:
            detail.update(panel=panel.label, panel_id=panel.panel_id)
        if group is not None:
            axis = 'X' if group.role == 'x' else 'Y_' + group.side
            detail.update(axis=axis, axis_id=group.group_id, role=group.role, side=group.side)
        message = safe_text(exc) if isinstance(exc, ValueError) else '智能定标处理失败，原定标和取点已保留。'
        raise SmartReviewIssue(getattr(exc, 'kind', 'stage_failed'), message, detail) from exc


def _check_current_frame(panel, frame):
    """A frame observation can verify the fixed unit, never move its boundaries."""
    ownership = panel.bbox_analysis
    if not all(ownership[k] <= frame[k] < frame[k + 2] <= ownership[k + 2] for k in (0, 1)):
        raise ValueError('识别到的坐标框超出当前子图，旧定标已保留。')
    plot = panel.plot_bbox_analysis
    if plot:
        for k in (0, 1):
            overlap = min(frame[k + 2], plot[k + 2]) - max(frame[k], plot[k])
            if overlap <= .5 * max(frame[k + 2] - frame[k], plot[k + 2] - plot[k]):
                raise ValueError('识别到的坐标框与当前绘图区不对应。')


def _verify_selected_source(target, panel, group, candidates, engine):
    """Bind P1's source frame back to an explicitly selected local/page source."""
    selected = panel.collection.get('calibration_source_overrides', {}).get(group.group_id)
    if not selected:
        return
    from .calibration_context import CalibrationContext
    source_line = candidates.get('source_axis', {}).get('axis_line_analysis')
    if not source_line:
        raise ValueError('智能定标未采用人工指定的共享来源，原定标保留。')
    context = CalibrationContext(target, panel, group, engine)
    matches = []
    for source in context.sources:
        if source['kind'] != 'shared':
            continue
        line = np.asarray(source['axis_line']) + source['origin_in_analysis']
        span = np.linalg.norm(line[1] - line[0])
        if np.max(np.abs(line - source_line)) <= max(1., .015 * span):
            matches.append(source['id'])
    if matches != [selected]:
        raise ValueError('智能定标的共享来源无法与人工指定的原图轴唯一对应，原定标保留。')


def _run_smart_calibration(target, engine, config, verify_config, scope, image_id, request_id, cancelled,
                           *, panel_id=None):
    from .calibration_layout import recognize_smart_layout
    from .calibration_context import SmartImageContext
    from .calibration_candidates import (UnreadableAxis, build_axis_candidates, locate_axis,
                                         review_bound_unit, common_frame)
    from app.workbench.models import AxisGroup
    from app.workbench.smart_calibration import STATE, calibration_digest, resolve_panel, axis_hold_reason
    from app.workbench.metric_units import axis_unit_is_manual
    reason = smart_configuration_error(config, verify_config)
    if reason:
        raise ValueError(reason)
    original = resolve_panel(target, scope, panel_id)
    with _smart_stage(request_id, image_id, 'layout', original):
        observed = recognize_smart_layout(target, engine, config, scope, cancelled)
        if len(observed) != 1:
            raise ValueError('当前子图内存在多个坐标系，请核对范围后再次定标。')
        structure = observed[0]
        # The sent crop covers whole pixels. Only the coarse layout can touch
        # its rounded edges. The measured frame below must fit the exact scope.
        bounds = original.bbox_analysis
        coarse = structure.bbox_analysis
        if all(floor(bounds[k]) <= coarse[k] < coarse[k+2] <= ceil(bounds[k+2]) for k in (0, 1)):
            coarse = (max(bounds[0], coarse[0]), max(bounds[1], coarse[1]),
                      min(bounds[2], coarse[2]), min(bounds[3], coarse[3]))
        _check_current_frame(original, coarse)
        if sorted((g.role, g.side) for g in original.axis_groups) != sorted(
                (g.role, g.side) for g in structure.axis_groups):
            raise ValueError('当前子图已有轴与原图所见轴不一致，请先核对轴与左右归属。')
        panel = deepcopy(original)
        panel.axis_groups = [AxisGroup(group_id=g.group_id, role=g.role, side=g.side, tick_color=g.tick_color)
                             for g in original.axis_groups]
        panel.series = []
        panel.collection = deepcopy(structure.collection)
        panel.collection[STATE] = dict(request_id=request_id, status='pending',
                                       image_id=image_id, scope=list(scope))
    # Source corrections can read the full original images and reference catalog.
    # The receiver is the only panel object available to the fitting stage.
    target = copy(target)
    target.panels = [panel]
    yield 'layout', [deepcopy(panel)]
    if cancelled():
        raise ValueError('任务已取消。')
    with _smart_stage(request_id, image_id, 'unit_context', panel):
        context = SmartImageContext(target, engine)
    originals = {g.group_id: g for g in original.axis_groups}
    schema = target.figure_schema
    fields = schema.sources.get('axis_manual_fields', {}) if schema else {}
    manual_fields = fields.get(original.panel_id, {})
    specs = {(a['role'], a['side']): a
             for a in panel.collection['smart_layout']['unit'].get('axes', [])}
    retained = {}
    rows = []
    measured = []
    candidate = deepcopy(panel)
    candidate.axis_groups = deepcopy(original.axis_groups)
    for index, group in enumerate(panel.axis_groups):
        if cancelled():
            raise ValueError('任务已取消。')
        old = originals[group.group_id]
        spec = specs[(group.role, group.side)]
        reason = axis_hold_reason(old) or spec.get('unresolved_labels')
        if reason:
            retained[group.group_id] = reason
            continue
        with _smart_stage(request_id, image_id, 'axis_candidates', panel, group):
            candidates = build_axis_candidates(panel, group, context)
            measured.append(candidates)
        with _smart_stage(request_id, image_id, 'axis_read', panel, group):
            try:
                reading = locate_axis(candidates, group, config, cancelled)
            except UnreadableAxis as exc:
                if candidates.get('shared_source_id'):
                    raise
                retained[group.group_id] = safe_text(exc)
                continue
            _verify_selected_source(target, original, group, candidates, engine)
        row = dict(axis_id=group.group_id, role=group.role, side=group.side,
                   candidates=candidates, observation=reading)
        with _smart_stage(request_id, image_id, 'fit', panel, group):
            # Only local binding and fitting run here. Transport, ownership,
            # common frame and final text review failures abort the whole job.
            single = replace(panel, axis_groups=[group])
            raw = dict(unit_id=panel.panel_id, candidate_axes=[row], uncertainties=[])
            try:
                fitted = fit_smart_unit(single, raw, context, engine).axis_groups[0]
                if old.manual_model_type and old.manual_model_type != fitted.model_type:
                    raise ValueError('模型轴型与当前人工指定类型冲突。')
                if ('label' in manual_fields.get(old.group_id, {}) and old.label != fitted.label
                        or axis_unit_is_manual(target, original, old) and old.unit != fitted.unit):
                    raise ValueError('与人工轴名或单位冲突。')
            except ValueError as exc:
                if candidates.get('shared_source_id'):
                    raise
                retained[group.group_id] = safe_text(exc)
                continue
            fitted.manual_model_type = old.manual_model_type
            candidate.axis_groups[index] = fitted
            rows.append(row)
    if cancelled():
        raise ValueError('任务已取消。')
    with _smart_stage(request_id, image_id, 'fit', panel):
        if not rows:
            raise ValueError('没有可独立更新的轴。' + '；'.join(retained.values()))
        _check_current_frame(original, common_frame(measured))
        # Source correction may have updated the detached layout during reading.
        candidate.collection['smart_layout'] = deepcopy(panel.collection['smart_layout'])
        if retained:
            candidate.collection[STATE]['retained_axes'] = retained
        candidate.collection[STATE]['requires_text_review'] = bool(verify_config and verify_config.get('enabled'))
    with _smart_stage(request_id, image_id, 'visual_review', panel):
        review = review_bound_unit(candidate, context, config, verify_config, cancelled, rows,
                                   originals=originals)
    retained = candidate.collection[STATE].get('retained_axes', {})
    candidate.collection[STATE].update(status='reviewed', candidate_digest=calibration_digest(candidate),
                                        review=review, prompt_version=[row['candidates']['prompt_version'] for row in rows
                                                                       if row['axis_id'] not in retained])
    yield 'unit', candidate


def _merge_readings(previous, supplement):
    """Merge one missing-label reply, preserving both evidence and conflicts."""
    from .calibration_context import CalibrationIssue
    if not isinstance(supplement,dict):
        return supplement
    for key in ('axis_id','role','side','axis_type','source_id','scale_note'):
        if previous.get(key) and supplement.get(key) and previous[key]!=supplement[key]:
            raise CalibrationIssue('conflict','补读改变了已读轴型、来源或倍率，旧定标保留。')
    result=deepcopy(previous);result.update(deepcopy(supplement))
    rows=[];by_id={}
    for row in list(previous.get('ticks') or [])+list(supplement.get('ticks') or []):
        if not isinstance(row,dict):continue
        key=row.get('candidate_id') or json.dumps(row.get('tick_position'),sort_keys=True)
        readable=bool(row.get('text')) and row.get('text')!='UNREADABLE' and row.get('status')!='unreadable'
        old=by_id.get(key)
        if old is not None:
            old_readable=bool(old.get('text')) and old.get('text')!='UNREADABLE' and old.get('status')!='unreadable'
            if old_readable and readable and str(old['text']).strip()!=str(row['text']).strip():
                raise CalibrationIssue('conflict','补读与首轮同一刻度原文冲突，旧定标保留。')
            if old.get('status')=='conflict' or row.get('status')=='conflict':
                raise CalibrationIssue('conflict','补读存在刻度冲突，旧定标保留。')
            if old_readable or not readable:continue
            rows.remove(old)
        row=deepcopy(row);rows.append(row);by_id[key]=row
    result['ticks']=rows
    return result


def _axis_crop(image, panel, group):
    # The full selected panel includes inset spines and labels. Do not assume
    # that a detected plot edge, or the panel's outer edge, is the true axis.
    h, w = image.shape[:2]
    x1, y1, x2, y2 = panel.bbox_analysis
    box = (max(0, int(x1)), max(0, int(y1)), min(w, int(np.ceil(x2))), min(h, int(np.ceil(y2))))
    x1, y1, x2, y2 = box
    if x2 <= x1 or y2 <= y1:
        raise ValueError('当前轴区为空，请先确认子图范围。')
    return box, image[y1:y2, x1:x2]


def _crop_coordinates(data, box):
    if not isinstance(data, dict) or data.get('coordinate_space') != 'axis_crop':
        raise ValueError('模型没有明确返回当前轴图的局部像素坐标，旧定标保留。')
    data = deepcopy(data)
    transform = CropTransform(
        1, (0,0,box[2]-box[0],box[3]-box[1]), 72, sub_origin=(box[0],box[1]))
    try:
        def point(p):
            x,y = map(float,p)
            if not (isfinite(x) and isfinite(y) and 0 <= x <= box[2]-box[0] and 0 <= y <= box[3]-box[1]):
                raise ValueError()
            return list(transform.to_analysis(x,y))
        data['axis_line'] = [point(p) for p in data['axis_line']]
        for row in data['ticks']:
            row['tick_position'] = point(row['tick_position'])
            row['axis_pixel'] = float(row['axis_pixel']) + box[0 if data['role'] == 'x' else 1]
            if row.get('label_space') == 'axis_crop':
                row['label_bbox'] = point(row['label_bbox'][:2]) + point(row['label_bbox'][2:])
            elif row.get('label_space') != 'context':
                raise ValueError()
    except (KeyError, TypeError, ValueError, IndexError):
        raise ValueError('模型局部坐标或文字区域不属于当前子图，旧定标保留。') from None
    data['coordinate_space'] = 'analysis_from_crop'
    return data


def _read_ticks(data, group, panel, image, *, evidence=None):
    name = f'{group.role.upper()}（{group.side}）'
    if not isinstance(data, dict):
        raise ValueError(f'{name} 未返回可用刻度；旧定标保留。')
    if (data.get('axis_id'), data.get('role'), data.get('side')) != (group.group_id, group.role, group.side):
        raise ValueError(f'{name} 刻度归属不明确，旧定标保留。')
    if data.get('conflict'):
        raise ValueError(f'{name} 与人工刻度冲突：{str(data["conflict"])[:200]}')
    if data.get('complete') is not True:
        raise ValueError(f'{name} 识别不完整：{str(data.get("reason") or "无法可靠读取整轴")[:200]}')
    model_type = data.get('axis_type')
    if model_type not in ('linear', 'log10', 'ln', 'datetime', 'category'):
        raise ValueError(f'{name} 坐标类型不明确。')
    if group.manual_model_type and group.manual_model_type != model_type:
        raise ValueError(f'{name} 与人工轴类型冲突。')
    raw = data.get('ticks')
    if not isinstance(raw, list) or len(raw) < 2:
        raise ValueError(f'{name} 至少需要两个清晰刻度。')
    lo, hi = (panel.bbox_analysis[0], panel.bbox_analysis[2]) if group.role == 'x' else (panel.bbox_analysis[1], panel.bbox_analysis[3])
    ticks = []
    for row in raw:
        if not isinstance(row, dict) or not isinstance(row.get('text'), str):
            raise ValueError(f'{name} 刻度缺少原文字。')
        text = row['text'].strip()
        try:
            pixel = float(row['axis_pixel'])
        except (KeyError, TypeError, ValueError):
            raise ValueError(f'{name} 刻度像素无效。') from None
        if not isfinite(pixel) or not lo <= pixel <= hi or not text or text == 'UNREADABLE':
            raise ValueError(f'{name} 存在越界或不可辨认的刻度。')
        position = row.get('tick_position')
        if panel.collection.get('single_panel_rescue') or position is not None:
            try:
                tx, ty = (float(v) for v in position)
            except (TypeError, ValueError):
                raise ValueError(f'{name} 缺少本子图的二维刻度位置，无法核对归属。') from None
            box, _ = _axis_crop(image, panel, group)
            component = tx if group.role == 'x' else ty
            if (not all(map(isfinite, (tx, ty))) or not (box[0] <= tx <= box[2] and box[1] <= ty <= box[3])
                    or abs(component-pixel) > max(1., .001*(hi-lo))):
                raise ValueError(f'{name} 刻度位置不属于当前子图轴区，旧定标保留。')
        if model_type == 'category':
            parsed = ('category', float(len(ticks)), text)
        elif model_type == 'datetime':
            parsed = parse_tick(text)
        else:
            # A printed 2000 on a numeric axis is 2000, never a calendar year.
            number = _numeric_label(text)
            if number is not None and data.get('_validated_context') is evidence and evidence is not None:
                number *= data.get('scale_factor', 1.)
            parsed = ('numeric', number, text) if number is not None else None
        if parsed is None or not isfinite(parsed[1]):
            raise ValueError(f'{name} 无法解析刻度“{text}”。')
        ticks.append(AxisTick(pixel=pixel, value=parsed[1], text=text, kind=parsed[0], source='vlm', confidence=.8,
                             image_position=(tx, ty) if position is not None else None))
    if evidence is None:
        # Compatibility for diagnostic callers: image-local evidence only.
        from app.workbench.models import ExtractionTarget
        evidence = AxisEvidence(ExtractionTarget(), panel, image)
    anchoring = evidence.anchor(group, data, ticks)
    if any(not isfinite(t.pixel) or not lo <= t.pixel <= hi for t in ticks):
        raise ValueError(f'{name} 短线锚定后的刻度越界，旧定标保留。')
    ticks.sort(key=lambda t: t.pixel)
    if any(a.pixel >= b.pixel for a, b in zip(ticks, ticks[1:])):
        raise ValueError(f'{name} 刻度位置重复。')
    if model_type == 'category':
        for i, tick in enumerate(ticks):
            tick.value = float(i)
    return ticks, model_type, anchoring


def _merge_manual(group, ticks):
    gaps = [b.pixel-a.pixel for a, b in zip(ticks, ticks[1:])]
    tolerance = .05 * min(gaps)
    for manual in group.ticks:
        if not _protected(manual, group):
            continue
        if manual.pixel is None or manual.value is None or not isfinite(manual.pixel) or not isfinite(manual.value):
            raise ValueError(f'人工刻度 {manual.tick_id} 有已清空的字段，请先补齐；旧定标保留。')
        near = [t for t in ticks if abs(t.pixel-manual.pixel) <= tolerance]
        same = [t for t in ticks if (t.text.strip() == manual.text.strip() if t.kind == 'category'
                                    else abs(t.value-manual.value) <= 1e-6 * max(abs(t.value), abs(manual.value), 1))]
        if len(near) > 1 or (near and near[0] not in same) or (same and not near):
            raise ValueError(f'人工刻度“{manual.text}”在像素 {manual.pixel:g} 与模型结果冲突；旧定标保留。')
        if near:
            ticks[ticks.index(near[0])] = deepcopy(manual)
        else:
            ticks.append(deepcopy(manual))
    ticks.sort(key=lambda t: t.pixel)
    return ticks


def _recompute_selected(panel, axis_ids):
    x = panel.group('x')
    for series in panel.series:
        y = series_y_group(panel, series)
        for point in series.points:
            roles = []
            if x and x.group_id in axis_ids:
                model = axis_model_of(x)
                point.x_value = calibrated_x_value(point, model)
                ends = point.extra.get('error_x_pixels')
                if ends is None and any(point.extra.get(k) is not None for k in ('error_x_left', 'error_x_right')):
                    raise ValueError(f'数据点 {point.point_id} 的横误差缺少像素端点；请先补齐端点，旧定标保留。')
                if ends is not None:
                    if len(ends) != 2:
                        raise ValueError('已有横误差端点不完整，旧定标保留。')
                    point.extra['error_x_left'], point.extra['error_x_right'] = [float(model.pixel_to_value(p)) for p in ends]
                roles.append('X')
            if y and y.group_id in axis_ids:
                model = axis_model_of(y)
                if ('manual_error_value' not in point.extra and point.error_pixel_upper is None
                        and point.error_pixel_lower is None
                        and any(v is not None for v in (point.error, point.error_upper, point.error_lower))):
                    raise ValueError(f'数据点 {point.point_id} 的误差缺少像素端点；请先补齐端点，旧定标保留。')
                point.y_value = (point.extra['manual_y_value'] if 'manual_y_value' in point.extra
                                 else float(model.pixel_to_value(point.pixel_y)))
                recompute_y_error(point, model)
                roles.append('Y')
            if roles:
                numbers = ([point.x_value, point.extra.get('error_x_left'), point.extra.get('error_x_right')] if 'X' in roles else [])
                numbers += [point.y_value, point.error, point.error_upper, point.error_lower] if 'Y' in roles else []
                if any(v is not None and not isfinite(v) for v in numbers):
                    raise ValueError('新定标不能有限换算已有点或误差，旧定标保留。')
                pending = [r for r in point.extra.get('calibration_pending', []) if r not in roles]
                if pending:
                    point.extra['calibration_pending'] = pending
                else:
                    point.extra.pop('calibration_pending', None)


def recalibrate_axes(target, panel, engine, config, axis_ids, *, attempt=None, cancelled=None):
    """Return an entirely validated detached panel, or raise without mutating input."""
    reason = configuration_error(config)
    if reason:
        raise ValueError(reason)
    if panel.collection.get('needs_region'):
        raise ValueError('请先确认当前子图范围。')
    ids = list(dict.fromkeys(axis_ids or []))
    if not ids or any(not any(g.group_id == key for g in panel.axis_groups) for key in ids):
        raise ValueError('请选择当前子图中需要重新定标的轴。')
    image = engine.get_analysis_image(target)
    if image is None or not image.size:
        raise ValueError('无法读取原图，请重新打开工程中的原文。')
    original_png = to_png(image)
    template, version = load_prompt('P1R-主动重新定标.md')
    candidate = deepcopy(panel)
    reports = []
    attempt = attempt if attempt is not None else {}
    attempt.update(model=safe_text(config['model'], 100), prompt_version=version,
                   image_sha256=hashlib.sha256(original_png).hexdigest(),
                   image_size=[image.shape[1], image.shape[0]],
                   panel_bbox=list(panel.bbox_analysis), axes=reports, source='fresh_model_response')
    evidence = AxisEvidence(target, panel, image, engine.document)
    if evidence.scope_error():
        attempt['failure_type'] = 'scope'
        raise ValueError(evidence.scope_error())
    # No project or global cache participates in an explicit redo.
    resolver = build_resolver({**config, 'max_retries': 0}, timeout_s=30)
    verify_provider = getattr(engine, '_verify_config_provider', None)
    verify_config = deepcopy(verify_provider() if verify_provider else None)
    from .calibration_context import CalibrationContext, CalibrationIssue
    def check_cancelled():
        if cancelled is not None and cancelled():
            attempt['failure_type'] = 'cancelled'
            raise CalibrationIssue('cancelled', '模型任务已取消，已有定标保留。')
    for group in candidate.axis_groups:
        if group.group_id not in ids:
            continue
        check_cancelled()
        try:
            ctx = CalibrationContext(target, panel, group, engine, image=image)
        except CalibrationIssue as exc:
            attempt['failure_type'] = exc.kind
            raise
        context = ctx.describe()
        report = dict(axis_id=group.group_id, role=group.role, side=group.side,
                      context=deepcopy(context), rounds=[])
        reports.append(report)
        previous=None
        for round_index in range(2):
            check_cancelled()
            current_context = deepcopy(context)
            if round_index:
                current_context['followup'] = '缺项补读：新增按候选ID排列的文字原图，请只补上次未读出的原文。'
                current_context['previous_failure'] = report['rejection']
                current_context['previous_readings'] = safe_response(previous).get('ticks',[])
                known={r.get('candidate_id') for r in current_context['previous_readings']
                       if r.get('text') and r.get('text')!='UNREADABLE' and r.get('status')!='unreadable'}
                source=previous.get('source_id')
                current_context['missing_candidate_ids']=[c['id'] for c in ctx.candidates
                    if c['id'] not in known and (not source or c['source_id']==source)]
            images = [to_png(img) for img in ctx.images(focused=bool(round_index))]
            current_context['images'] = deepcopy(ctx.image_manifest)
            prompt = template.replace('{context}', json.dumps(current_context, ensure_ascii=False).replace('<', '\\u003c'))
            round_report = dict(prompt_sha256=hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
                                image_sha256=[hashlib.sha256(img).hexdigest() for img in images],images=deepcopy(ctx.image_manifest))
            report['rounds'].append(round_report)
            try:
                data = resolver._chat_json(prompt, image_png=images, max_tokens=VISION_MAX_TOKENS, disable_thinking=True)
            except Exception as exc:
                timeout = 'timeout' in type(exc).__name__.lower()
                attempt['failure_type'] = 'timeout' if timeout else 'service'
                raise ValueError('模型服务超时，旧定标保留。' if timeout else '模型服务调用失败，旧定标保留，请检查智能辅助设置。') from exc
            check_cancelled()
            if data is None:
                attempt['failure_type'] = 'service'
                raise ValueError('模型服务未返回有效结果，请检查图像支持与连接；旧定标保留。')
            round_report['response'] = report['response'] = safe_response(data)
            try:
                if previous is not None:data=_merge_readings(previous,data)
                translated = ctx.resolve(data)
                ticks, kind, anchoring = _read_ticks(translated, group, panel, image, evidence=ctx.evidence)
                break
            except ValueError as exc:
                attempt['failure_type'] = getattr(exc, 'kind', 'position')
                report['rejection'] = round_report['rejection'] = safe_text(exc)
                if round_index or not ctx.candidates or attempt['failure_type'] != 'unreadable':
                    raise
                previous=deepcopy(data)
        report['anchoring'] = anchoring
        original_group = deepcopy(group)
        group.calibration_evidence = deepcopy(translated['context_record'])
        protected = {t.tick_id: deepcopy(t.to_dict()) for t in group.ticks if _protected(t, group)}
        group.ticks = _merge_manual(group, ticks)
        manual_type = group.manual_model_type
        group.manual_model_type = kind  # strict fit of the identified type, without converting it to a human choice
        engine.recalc.refit_axis_group(group, robust_geometry=False)
        valid, reason = validate_axis_group(group)
        group.manual_model_type = manual_type
        if not valid or (group.fit_error or {}).get('r2', 0) < TICK_R2_GATE:
            attempt['failure_type'] = 'fit'
            raise ValueError(f'{group.role.upper()} 定标不满足原有效性门限：{reason or "R²低于0.98"}；旧定标保留。')
        if any(t.to_dict() != protected[t.tick_id] for t in group.ticks if t.tick_id in protected):
            raise ValueError('拟合会改变人工刻度，旧定标保留。')
        group.pixel_to_value_cache = {}
        if original_group.review_state in (ReviewState.CONFIRMED, ReviewState.MANUAL_CORRECTED):
            if len(group.ticks) != len(original_group.ticks):
                raise ValueError('已确认或人工轴只能对照复核，不能增加或替换刻度。')
            group.__dict__.update(deepcopy(original_group.__dict__))
        else:
            group.review_state = ReviewState.FORCED_REVIEW
        from .calibration_review import review_axis
        report['review'] = review_axis(ctx, data, translated, config, verify_config, check_cancelled)
        if group.review_state not in (ReviewState.CONFIRMED, ReviewState.MANUAL_CORRECTED):
            group.calibration_evidence['unit_observation'] = deepcopy(report['review']['unit_observation'])

    check_cancelled()
    _recompute_selected(candidate, ids)
    attempt.pop('failure_type', None)
    candidate.collection['model_calibration'] = deepcopy(attempt)
    from app.workbench.calibration_adoption import candidate_digest
    complete = all(r['review'].get('visual') == 'consistent_same_model' and r['review'].get('text') == 'supported' for r in reports)
    # A changed unit/metric is a separate human decision, never an implicit conversion.
    for group in candidate.axis_groups:
        unit = group.calibration_evidence.get('unit_observation', {})
        if group.group_id in ids and unit.get('status') in ('visible','no_unit') and (
                unit.get('text') != group.unit or unit.get('metric_text') != group.label):
            complete = False
    state = deepcopy(panel.collection.get('calibration_state_v1', {'axes': {}}))
    state['review'] = dict(status='complete' if complete else 'incomplete',
        candidate_digest=candidate_digest(candidate, ids), program='passed',
        visual='same_model_blind_reread', text='text_evidence_only', human_check='pending',
        axes=[deepcopy(r['review']) for r in reports])
    candidate.collection['calibration_state_v1'] = state
    return candidate


def source_candidate(target, panel, engine, ids=None, *, source='current'):
    from .calibration_layout import image_identity
    from app.workbench.calibration_adoption import scope_signature
    ids = ids or [g.group_id for g in panel.axis_groups]
    image_id = image_identity(target, engine)
    return dict(source=source, image_id=image_id, scope=scope_signature(target, panel, image_id),
                axes=[deepcopy(g.to_dict()) for g in panel.axis_groups if g.group_id in ids])


def reuse_candidate(target, panel, engine, record):
    """Explicit human adoption, preserving the original fit and numeric formulas."""
    from app.workbench.models import AxisGroup
    from app.workbench.calibration_adoption import scope_signature, candidate_digest, panel_revision, axis_digest
    from .calibration_layout import image_identity
    image_id = image_identity(target, engine)
    if record.get('image_id') != image_id or record.get('scope') != scope_signature(target, panel, image_id):
        raise ValueError('候选的原图、范围、单位或共享依赖已变化，请重新识别。')
    candidate = deepcopy(panel); ids=[]; changed=[]
    for raw in record.get('axes', []):
        proposed = AxisGroup.from_dict(deepcopy(raw))
        group = next((g for g in candidate.axis_groups if g.group_id == proposed.group_id), None)
        if group is None or (group.role,group.side) != (proposed.role,proposed.side):
            raise ValueError('候选轴身份或方位已变化。')
        if not validate_axis_group(proposed)[0]: raise ValueError('候选没有有效定标。')
        if group.manual_model_type and group.manual_model_type != proposed.model_type:
            raise ValueError('候选与当前人工轴型不符。')
        from app.workbench.metric_units import axis_unit_is_manual
        if axis_unit_is_manual(target,panel,group) and group.unit != proposed.unit:
            raise ValueError('候选不能覆盖人工单位或人工清空值，请通过原单位编辑入口修改。')
        if group.review_state in (ReviewState.CONFIRMED,ReviewState.MANUAL_CORRECTED) and axis_digest(group)!=axis_digest(proposed):
            raise ValueError('候选不能替换人工或已确认轴。')
        ticks = _merge_manual(group,deepcopy(proposed.ticks))
        if [t.to_dict() for t in ticks] != [t.to_dict() for t in proposed.ticks]:
            raise ValueError('候选不符合当前人工刻度，不能直接采用。')
        if axis_digest(group) != axis_digest(proposed): changed.append(group.group_id)
        group.__dict__.update(deepcopy(proposed.__dict__)); ids.append(group.group_id)
    if not ids: raise ValueError('没有可采用的轴。')
    if changed: _recompute_selected(candidate, changed)
    state = deepcopy(panel.collection.get('calibration_state_v1', {'axes': {}}))
    state['review'] = dict(status='human_checked',candidate_digest=candidate_digest(candidate,ids),
                           human_check='explicit',source=record.get('source'),automated_review_claim=False)
    candidate.collection['calibration_state_v1'] = state
    old = source_candidate(target,panel,engine,ids,source='previous')
    candidate.collection['calibration_candidates_v1'] = deepcopy(panel.collection.get('calibration_candidates_v1',[]))+[old]
    return panel_revision(panel,candidate,'model_calibrate',ids,human=True)
