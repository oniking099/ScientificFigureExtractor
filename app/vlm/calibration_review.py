"""Separate visual reread and text-only evidence audit. Neither grants write authority."""
from copy import deepcopy
import hashlib
import json
from math import isfinite

from .prompt_loader import load_prompt
from .runtime import build_resolver, VISION_MAX_TOKENS
from .propose import to_png
from .axis_evidence import safe_response, safe_text
from .calibration_context import CalibrationIssue
from app.workbench.calibration_adoption import digest

FIELDS=('identity','ticks','axis_type','shared_source','scale','unit','metric','manual_constraints')


def check_smart_visual(candidate, response, context):
    """Visual verdict + observed positions + held-out printed ticks, never verdict alone."""
    if isinstance(response, dict) and 'candidate_axes' in response:
        from .calibration_candidates import check_bound_visual
        return check_bound_visual(candidate,response)
    from app.workbench.smart_calibration import calibration_digest
    from app.workbench.recalc import axis_model_of
    from .model_calibration import smart_control, smart_unit_observation, _numeric_label
    from app.axes.tick_ocr import parse_tick
    import re
    import unicodedata
    normal = lambda s: re.sub(r'[\s_]+', '', unicodedata.normalize('NFKC', str(s)))
    if not isinstance(response, dict) or response.get('candidate_digest') != calibration_digest(candidate):
        raise ValueError('视觉复核没有绑定最终定标候选。')
    rows = response.get('axes', [])
    if len(rows) != len(candidate.axis_groups) or {a.get('axis_id') for a in rows} != {g.group_id for g in candidate.axis_groups}:
        raise ValueError('视觉复核未覆盖全部坐标轴。')
    report = dict(status='passed', checks=[], limitations=[])
    for group in candidate.axis_groups:
        raw = next(a for a in rows if a['axis_id'] == group.group_id)
        evidence = group.calibration_evidence
        if (raw.get('verdict') != 'pass' or raw.get('issues')
                or (raw.get('role'), raw.get('side'), raw.get('axis_type')) != (group.role, group.side, group.model_type)
                or raw.get('shared_source_id', '') != evidence['shared_source_id']):
            raise ValueError('视觉复核发现轴、共享关系或刻度存在冲突。')
        observation = smart_unit_observation(raw.get('unit'), group, candidate, context)
        if any(normal(observation[k]) != normal(evidence['unit'][k]) for k in ('status', 'text', 'metric_text')):
            raise ValueError('视觉复核发现物理量或单位不一致。')
        scale = 1.
        if raw.get('scale'):
            note = raw['scale']
            context.visible_box(note['image_id'], note['bbox'])
            scale = _numeric_label(re.sub(r'^[×x*]\s*', '', str(note['text']).strip()))
        if scale != evidence['scale_factor']:
            raise ValueError('视觉复核发现倍率不一致。')
        controls = sorted((smart_control(c, group, candidate, context) for c in raw.get('controls', [])), key=lambda c:c['pixel'])
        if len(controls) != len(group.ticks):
            raise ValueError('视觉复核未逐项核对控制点或完整类别。')
        along = 0 if group.role == 'x' else 1
        span = candidate.bbox_analysis[along+2] - candidate.bbox_analysis[along]
        tolerance = max(1., .005 * span)
        model = axis_model_of(group)
        for tick, control in zip(group.ticks, controls):
            if normal(tick.text) != normal(control['text']) or abs(tick.pixel - control['pixel']) > tolerance:
                raise ValueError('复核刻度原文或定位与候选不一致。')
            if abs(model.value_to_pixel(tick.value) - control['pixel']) > tolerance:
                raise ValueError('定标反投影没有落回原图刻度位置。')
        check_rows = raw.get('check_ticks', [])
        if group.model_type != 'category':
            need_check = evidence['additional_ticks_visible'] or evidence['visible_tick_count'] > 2
            if not check_rows:
                if need_check or raw.get('only_two_visible') is not True:
                    raise ValueError('缺少未参与拟合的原图刻度检验。')
                report['limitations'].append(f'{group.role}/{group.side} 仅两处可读刻度，须人工核对。')
            for row in check_rows:
                control = smart_control(row, group, candidate, context)
                if min(abs(control['pixel'] - t.pixel) for t in group.ticks) < .03 * span:
                    raise ValueError('复核刻度重复使用了拟合控制点。')
                parsed = parse_tick(control['text']) if group.model_type == 'datetime' else None
                value = parsed[1] if parsed else _numeric_label(control['text'])
                if value is None or not isfinite(value):
                    raise ValueError('复核刻度原文无法解析。')
                predicted = model.value_to_pixel(value * scale)
                if not isfinite(predicted) or abs(predicted - control['pixel']) > tolerance:
                    raise ValueError('未参与拟合的刻度反投影不符，定标未采用。')
                report['checks'].append(dict(axis_id=group.group_id, text=control['text'],
                                             observed_pixel=control['pixel'], projected_pixel=predicted,
                                             value=value*scale))
    return report


def smart_projection(candidate, context):
    from app.workbench.recalc import axis_model_of
    from app.workbench.smart_calibration import smart_state
    from .calibration_context import _line
    import cv2
    image = context.images['analysis'].copy()
    rows = []
    box = candidate.bbox_analysis
    retained = smart_state(candidate).get('retained_axes', {})
    for group in candidate.axis_groups:
        if group.group_id in retained:
            continue
        model = axis_model_of(group)
        line = _line(box, group.role, group.side)
        cv2.line(image, tuple(map(round, line[0])), tuple(map(round, line[1])), (230, 80, 0), 2)
        if group.calibration_evidence.get('source') == 'smart_ocr_candidates':
            from .calibration_candidates import project_bound_axis
            observed = project_bound_axis(group)
            values = [(row['value'], row['raw_text']) for row in observed]
            line = group.calibration_evidence['axis_line_analysis']
        else:
            values = [(t.value, t.text) for t in group.ticks]
        for value, text in values:
            pixel = model.value_to_pixel(value)
            if not isfinite(pixel):
                raise ValueError('反投影产生无效坐标。')
            point = (round(pixel), round(line[0][1])) if group.role == 'x' else (round(line[0][0]), round(pixel))
            cv2.drawMarker(image, point, (30, 80, 230), cv2.MARKER_CROSS, 16, 2)
            label = text if group.model_type == 'category' else f'{value:.6g}'
            cv2.putText(image, label, (point[0]+8, point[1]-7), cv2.FONT_HERSHEY_SIMPLEX, .55, (30, 80, 230), 1, cv2.LINE_AA)
            rows.append(dict(axis_id=group.group_id, value=value, pixel=pixel, label=label))
    return image, rows


def review_smart_unit(candidate, context, config, verify_config, cancelled, candidate_axes=None):
    if candidate_axes is not None:
        from .calibration_candidates import review_bound_unit
        return review_bound_unit(candidate,context,config,verify_config,cancelled,candidate_axes)
    from app.workbench.smart_calibration import calibration_digest
    overlay, projected = smart_projection(candidate, context)
    digest_value = calibration_digest(candidate)
    template, version = load_prompt('P1S3-智能定标反投影复核.md')
    packet = dict(candidate_digest=digest_value, unit_id=candidate.panel_id,
                  layout=candidate.collection['smart_layout'], images=context.manifest(),
                  axes=[g.to_dict() for g in candidate.axis_groups], projection=projected)
    prompt = template.replace('{context}', json.dumps(packet, ensure_ascii=False).replace('<', '\\u003c'))
    if cancelled():
        raise ValueError('任务已取消。')
    images = context.pngs() + [to_png(overlay)]
    raw = build_resolver({**config, 'max_retries': 0}, timeout_s=60)._chat_json(
        prompt, image_png=images, max_tokens=VISION_MAX_TOKENS, disable_thinking=True)
    if cancelled():
        raise ValueError('任务已取消。')
    visual = check_smart_visual(candidate, raw, context)
    if not verify_config or not verify_config.get('enabled'):
        raise ValueError('文字证据审核未启用，当前定标尚未完成复核。')
    template, text_version = load_prompt('P1S4-智能定标文字审核.md')
    text_packet = dict(candidate_digest=digest_value, axes=packet['axes'], visual=visual,
                       observations=safe_response(raw), shared=packet['layout'],
                       independence='视觉定位和复核可能来自同一模型；本次文字审核未看图，不构成独立验图。')
    text_prompt = template.replace('{evidence}', json.dumps(text_packet, ensure_ascii=False).replace('<', '\\u003c'))
    answer = build_resolver({**verify_config, 'max_retries': 0}, timeout_s=90)._chat_json(
        text_prompt, max_tokens=6000, disable_thinking=False)
    if cancelled():
        raise ValueError('任务已取消。')
    fields = ('axis_ownership', 'sharing', 'axis_type', 'scale_once', 'unit_metric', 'evidence_limits')
    audit = answer.get('fields', {}) if isinstance(answer, dict) else {}
    if (not isinstance(answer, dict) or answer.get('candidate_digest') != digest_value
            or set(audit) != set(fields) or any(not isinstance(v, dict) or v.get('status') != 'consistent'
                or not str(v.get('reason', '')).strip() for v in audit.values())):
        raise ValueError('文字证据审核存在冲突或未完成；不能替代视觉复核后直接采用。')
    return dict(visual=visual, text=safe_response(answer), projection=projected,
                visual_model=safe_text(config.get('model'), 100), text_model=safe_text(verify_config.get('model'), 100),
                independence='same_model_visual_review_and_text_audit',
                prompt_version=version, text_prompt_version=text_version,
                image_sha256=[hashlib.sha256(image).hexdigest() for image in images],
                candidate_digest=digest_value)


def reading_identity(resolved):
    return {k:deepcopy(resolved[k]) for k in ('axis_id','role','side','axis_type','ticks','scale_factor','context_record')}


def unit_observation(data,ctx):
    raw=data.get('unit_evidence')
    if not isinstance(raw,dict):return dict(status='unreadable',reason='缺少单位/物理量观察')
    state=raw.get('status')
    if state=='no_unit':return dict(status='no_unit',text='',metric_text=safe_text(raw.get('metric_text'),200))
    if state!='visible':return dict(status='unreadable',reason='原文未读清')
    try:
        box=list(map(float,raw['bbox'])); bounds=ctx.reading_bbox
        if len(box)!=4 or not all(isfinite(v) for v in box):raise ValueError()
        if not all(bounds[k]<=box[k]<box[k+2]<=bounds[k+2] for k in (0,1)):raise ValueError()
        if not raw.get('text') or not raw.get('metric_text'):raise ValueError()
        role=ctx.group.role; cross=1 if role=='x' else 0
        if ctx.line:
            coordinate=ctx.line[0][cross]
            if ctx.group.side in ('bottom','right'):
                if box[cross]<coordinate-2:raise ValueError()
            elif box[cross+2]>coordinate+2:raise ValueError()
        crop=ctx.evidence.gray[int(box[1]):int(box[3])+1,int(box[0]):int(box[2])+1]
        if not crop.size or not (crop<180).any():raise ValueError()
        return dict(status='visible',text=safe_text(raw['text'],160),metric_text=safe_text(raw['metric_text'],200),bbox=box)
    except (KeyError,TypeError,ValueError):
        return dict(status='unreadable',reason='单位/物理量文字缺少本轴邻近的可读原图区域')


def review_axis(ctx,primary,resolved,config,verify_config,cancelled):
    observation=unit_observation(primary,ctx)
    record=dict(program='passed',visual='pending',text='pending',unit_observation=observation,
                visual_role='same_model_blind_reread',text_role='text_evidence_only')
    record['candidate_digest']=digest(dict(reading=reading_identity(resolved),unit=observation))
    context=ctx.describe()
    for row in context['candidates']:row.pop('text_hint',None)
    # Independent request: no primary text/parsed values, no successful-fit hint.
    context['manual_ticks']=[]
    template,_=load_prompt('P1R-主动重新定标.md')
    lead,version=load_prompt('P1R2-定标盲复读.md')
    images=[to_png(img) for img in ctx.images(focused=True)]
    context['images']=deepcopy(ctx.image_manifest)
    prompt=lead+'\n'+template.replace('{context}',json.dumps(context,ensure_ascii=False).replace('<','\\u003c'))
    record.update(reread_version=version,reread_prompt_sha256=digest(prompt),
                  image_sha256=[hashlib.sha256(i).hexdigest() for i in images])
    cancelled()
    try:
        reader=build_resolver({**config,'max_retries':0},timeout_s=30)
        raw=reader._chat_json(prompt,image_png=images,max_tokens=VISION_MAX_TOKENS,disable_thinking=True)
        cancelled()
        record['reread']=safe_response(raw)
        second=ctx.resolve(raw)
        observation2=unit_observation(raw,ctx)
        if reading_identity(second)!=reading_identity(resolved) or observation2!=observation:
            record.update(visual='conflict',message='盲复读与初读存在冲突，候选仅供人工核对。')
            return record
        record['visual']='consistent_same_model'
    except CalibrationIssue as exc:
        if exc.kind=='cancelled':raise
        record.update(visual='incomplete',message=safe_text(exc));return record
    except Exception:
        record.update(visual='incomplete',message='盲复读未完成，保留现有定标。');return record
    if not verify_config or not verify_config.get('enabled'):
        record.update(text='disabled',message='文本审核关闭，不能自动采用。');return record
    packet=dict(candidate_digest=record['candidate_digest'],fields=list(FIELDS),
        primary=safe_response(primary),reread=record['reread'],unit_observation=observation,
        program=reading_identity(resolved),geometry=ctx.describe(),
        native_words=[dict(source='pdf_text',**deepcopy(w)) for w in ctx.native_words],
        independence='两次视觉观察来自同模型；文本审核未看图；PDF词/几何是单独来源，缺失时必须标明。')
    template,version=load_prompt('P1R3-定标文本证据审核.md')
    prompt=template.replace('{evidence}',json.dumps(packet,ensure_ascii=False).replace('<','\\u003c'))
    record.update(text_version=version,text_prompt_sha256=digest(prompt),text_model=safe_text(verify_config.get('model'),100))
    cancelled()
    try:
        reviewer=build_resolver({**verify_config,'max_retries':0},timeout_s=90)
        answer=reviewer._chat_json(prompt,max_tokens=6000,disable_thinking=False)
        cancelled()
        if not isinstance(answer,dict) or answer.get('candidate_digest')!=record['candidate_digest']:
            raise ValueError('审核没有绑定本次候选。')
        fields=answer.get('fields')
        if not isinstance(fields,dict) or set(fields)!=set(FIELDS):raise ValueError('审核没有逐项覆盖必需字段。')
        record['fields']={k:dict(status=safe_text(v.get('status'),30),reason=safe_text(v.get('reason'),300))
                          for k,v in fields.items() if isinstance(v,dict)}
        complete=(len(record['fields'])==len(FIELDS) and all(v['status']=='supported' and v['reason'] for v in record['fields'].values())
                  and observation['status'] in ('visible','no_unit'))
        record['text']='supported' if complete else 'unresolved'
    except CalibrationIssue as exc:
        if exc.kind=='cancelled':raise
        record.update(text='incomplete',message=safe_text(exc))
    except Exception:
        record.update(text='incomplete',message='文本证据审核未完成，不能自动采用。')
    return record
