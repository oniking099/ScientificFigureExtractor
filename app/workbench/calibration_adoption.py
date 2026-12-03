"""Pure dependency/authority checks. No GUI, model calls, fitting or measurement math."""
from copy import deepcopy
import hashlib
import json


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,default=str,separators=(',',':')).encode()).hexdigest()


def calibration_axis_data(axis):
    data = axis.to_dict()
    for key in ('draft_ticks', 'table_row_order', 'table_columns', 'deleted_table_fields'):
        data.pop(key, None)
    for tick in data['ticks']:
        tick.pop('inputs', None)
    return data


def axis_digest(axis):
    data=calibration_axis_data(axis); data.pop('calibration_evidence',None)
    return digest(data)


def smart_axis_digest(axis):
    """Measurement/evidence identity, independent of human confirmation flags."""
    data = calibration_axis_data(axis)
    data.pop('review_state', None)
    data.pop('confidence', None)
    return digest(data)


def adopted(panel, axis_id=None):
    axes=panel.collection.get('calibration_state_v1',{}).get('axes',{})
    return bool(axes.get(axis_id)) if axis_id else bool(axes)


def protected_axis(axis):
    from .models import ReviewState
    return (axis.review_state in (ReviewState.CONFIRMED,ReviewState.MANUAL_CORRECTED)
            or bool(axis.reference_page_ticks) or axis.calibration_cleared
            or bool(axis.draft_ticks or axis.table_columns or axis.deleted_table_fields)
            or any(t.source=='manual' or t.manual_fields or t.inputs for t in axis.ticks))


def protected_point(point):
    from .models import ReviewState
    return (point.source=='manual' or point.review_state in (ReviewState.CONFIRMED,ReviewState.MANUAL_CORRECTED)
            or any(k.startswith('manual_') for k in point.extra))


def protected_series(series):
    from .models import ReviewState
    return (series.review_state in (ReviewState.CONFIRMED, ReviewState.MANUAL_CORRECTED)
            or any(protected_point(p) for p in series.points))


def needs_point_region(panel, target=None):
    # Older copied groups can retain needs_region after the user explicitly
    # confirmed an isolation rectangle. Its saved coordinates identify that ROI.
    saved = panel.collection.get('point_region_evidence', {})
    if (panel.isolation_bbox and saved.get('source') == 'manual'
            and tuple(saved.get('bbox') or ()) == tuple(panel.isolation_bbox)):
        return False
    if (target is not None and target.classified_multi_panel and not target.no_split
            and len(getattr(target, "_model_axis_context", target.panels)) == 1
            and panel.isolation_bbox is None and target.transform is not None
            and any(w.get("code") == "EMPTY_AXIS_TEMPLATE" for w in panel.warnings)
            and panel.plot_bbox_analysis == panel.bbox_analysis
            and not any(s.points for s in panel.series)):
        # Old failed multi-panel runs saved one empty full-crop panel. PDF clipping
        # rounds the edges to raster pixel boundaries (at most two pixels).
        transform = target.transform
        clip = transform.clip_pt or transform.bbox_pt
        width, height = transform.page_to_analysis(clip[2], clip[3])
        x1, y1, x2, y2 = panel.bbox_analysis
        if x1 == y1 == 0 and abs(x2 - width) <= 2 and abs(y2 - height) <= 2:
            return True
    if panel.collection.get('needs_region'):
        return True
    box = panel.isolation_bbox or panel.bbox_analysis
    if not box or panel.collection.get('point_region_evidence', {}).get('source') == 'manual':
        return False
    points = [p for s in panel.series for p in s.points if protected_point(p)]
    if not points:
        return False
    for role,lo,hi in (('x',box[0],box[2]),('y',box[1],box[3])):
        axis = panel.group(role)
        pixels = [t.pixel for t in axis.ticks if t.pixel is not None] if axis else []
        if len(pixels) >= 2:
            margin = .04*max(hi-lo,max(pixels)-min(pixels))
            measurements = [getattr(p, 'pixel_'+role) for p in points]
            if ((min(pixels) < lo-margin and sum(v < lo-margin for v in measurements) >= 2) or
                    (max(pixels) > hi+margin and sum(v > hi+margin for v in measurements) >= 2)):
                return True
    return False


def preserve_extraction(panel, candidate):
    """Keep each edited series intact; ambiguous detections remain review evidence."""
    locked = [series for series in panel.series if protected_series(series)]
    detected = sum(len(s.points) for s in candidate.series)
    bounds = panel.isolation_bbox or panel.plot_bbox_analysis or panel.bbox_analysis
    tolerance = .015 * min(bounds[2] - bounds[0], bounds[3] - bounds[1])
    conflicts = []
    for series in candidate.series:
        accepted = []
        for point in series.points:
            ambiguous = []
            for original in locked:
                if not original.points:
                    from .models import ReviewState
                    if (panel.collection.get('points_user_emptied')
                            or original.review_state != ReviewState.MANUAL_CORRECTED):
                        continue
                near = any(abs(point.pixel_x - p.pixel_x) <= tolerance and
                           abs(point.pixel_y - p.pixel_y) <= tolerance for p in original.points)
                distinct = ((series.marker_shape and original.marker_shape and
                             series.marker_shape != original.marker_shape) or
                            (series.color_bgr is not None and original.color_bgr is not None and
                             max(abs(a-b) for a, b in zip(series.color_bgr, original.color_bgr)) > 35))
                if near or not distinct:
                    ambiguous.append(original.series_id)
            if ambiguous:
                conflicts.append({'x': point.pixel_x, 'y': point.pixel_y, 'series': series.name,
                                  'protected_series_ids': ambiguous})
            else:
                accepted.append(point)
        series.points = accepted
    candidate.series = [series for series in candidate.series if series.points]
    retained = panel.series if conflicts and not candidate.series else locked
    candidate.series.extend(deepcopy(retained))
    report = dict(detected=detected, adopted=detected-len(conflicts), retained=sum(
        len(s.points) for s in retained), conflicts=len(conflicts), review_candidates=conflicts)
    candidate.collection['last_point_extraction'] = report
    candidate.warnings = [w for w in candidate.warnings if w.get('code') != 'REEXTRACT_MANUAL_SERIES_PRESERVED']
    if locked:
        candidate.warnings.append(dict(code='REEXTRACT_MANUAL_SERIES_PRESERVED', level='WARNING',
            message=f"已保留 {report['retained']} 个已有点。{len(conflicts)} 个候选与保护系列归属冲突，未采用。"))


def invalidate(project, target=None):
    # Runtime-only monotonic generations are never restored by persisted data undo.
    if target is None: project._calibration_generation=getattr(project,'_calibration_generation',0)+1
    else: target._calibration_generation=getattr(target,'_calibration_generation',0)+1


def dependencies(project,target, *, local_panel=None):
    image=getattr(target,'_analysis_image',None)
    panels = target.panels if local_panel is None else [local_panel]
    state = dict(session=id(project),target=id(target),generation=getattr(project,'_calibration_generation',0),
        target_generation=getattr(target,'_calibration_generation',0),document=project.document_hash,
        image=hashlib.sha256(image.tobytes()).hexdigest() if image is not None else None,
        page=target.page_no,bbox=target.bbox_pt,dpi=target.analysis_dpi,transform=target.to_dict()['transform'],
        panels=[dict(id=p.panel_id,bbox=p.bbox_analysis,roi=p.isolation_bbox,
            axes=[g.to_dict() for g in p.axis_groups],
            structure=deepcopy(p.collection.get('calibration_layout')),
            sharing=deepcopy(p.collection.get('calibration_source_overrides')),
            adoption=deepcopy(p.collection.get('calibration_state_v1')),
            point_table=deepcopy(p.point_table),
            **({'range_epoch': p._range_epoch} if getattr(p, '_range_epoch', 0) else {})) for p in panels],
        schema=target.figure_schema.to_dict() if target.figure_schema else None)
    if local_panel is not None:
        state.update(local_panel_id=local_panel.panel_id, panel_count=len(target.panels))
    return state


def dependencies_valid(project,target,before):
    if not before or not any(t is target for t in project.targets):
        return False
    local_id = before.get('local_panel_id')
    panel = next((p for p in target.panels if p.panel_id == local_id), None) if local_id else None
    return before == dependencies(project, target, local_panel=panel)


def background_allowed(target,candidate):
    """Fresh work still has no authority to overwrite adopted or human fields."""
    from .smart_calibration import smart_state
    origin = getattr(candidate, '_history_job', {}).get('panel_id')
    owner = next((p for p in target.panels if p.panel_id == origin), None)
    local_schema = False
    if owner and not (smart_state(owner) or adopted(owner)):
        from .history import _other_schema_fields
        local_schema = (_other_schema_fields(target.to_dict()['figure_schema'], origin, target.figure_no)
                        == _other_schema_fields(candidate.to_dict()['figure_schema'], origin, target.figure_no))
    if any(smart_state(p) for p in target.panels):
        # Figure-wide changes could alter the selected unit's shared bindings.
        for name in ('selected_panel_ids', 'figure_schema', 'confirmed_excluded_series_ids'):
            if name == 'figure_schema' and local_schema:
                continue
            if target.to_dict()[name] != candidate.to_dict()[name]:
                return False
    panels={p.panel_id:p for p in candidate.panels}
    if any(adopted(p) for p in target.panels):
        def schema(t):
            d=t.figure_schema.to_dict() if t.figure_schema else {}
            d=deepcopy(d); d.pop('sources',None); return d
        if not local_schema and schema(target)!=schema(candidate):return False
    for panel in target.panels:
        new=panels.get(panel.panel_id)
        if panel.collection.get('panel_reframe') and (
                new is None or new.bbox_analysis != panel.bbox_analysis
                or new.isolation_bbox != panel.isolation_bbox
                or new.plot_bbox_analysis != panel.plot_bbox_analysis
                or new.collection.get('point_region_evidence') != panel.collection.get('point_region_evidence')
                or new.collection.get('panel_reframe') != panel.collection['panel_reframe']):
            return False
        if adopted(panel) or smart_state(panel):
            if new is None or panel.to_dict()!=new.to_dict():return False
            continue
        axes={g.group_id:g for g in new.axis_groups} if new else {}
        for axis in panel.axis_groups:
            if protected_axis(axis) and (axis.group_id not in axes or axis.to_dict()!=axes[axis.group_id].to_dict()):return False
        points={p.point_id:(s.series_id,s.axis_group_id,p) for s in new.series for p in s.points} if new else {}
        for series in panel.series:
            for point in series.points:
                if protected_point(point) and (point.point_id not in points or
                        points[point.point_id][:2]!=(series.series_id,series.axis_group_id) or
                        points[point.point_id][2].to_dict()!=point.to_dict()):return False
    return True


def scope_signature(target,panel,image_id):
    reframe = panel.collection.get('panel_reframe')
    return digest(dict(image=image_id,target=target.target_id,page=target.page_no,bbox=target.bbox_pt,
        transform=target.to_dict()['transform'],panel=panel.panel_id,ownership=panel.bbox_analysis,roi=panel.isolation_bbox,
        **({'reframe_revision': reframe['revision']} if reframe else {}),
        structure=panel.collection.get('calibration_layout'),sharing=panel.collection.get('calibration_source_overrides'),
        axes=[dict(id=g.group_id,role=g.role,side=g.side,unit=g.unit,label=g.label) for g in panel.axis_groups],
        other_axes=[dict(id=p.panel_id,bbox=p.bbox_analysis,axes=[g.to_dict() for g in p.axis_groups]) for p in target.panels if p is not panel],
        schema=target.figure_schema.to_dict() if target.figure_schema else None))


def candidate_digest(panel,ids):
    return digest([dict(id=g.group_id,role=g.role,side=g.side,type=g.model_type,
        params=g.model_params,ticks=[dict(pixel=t.pixel,text=t.text,value=t.value,kind=t.kind) for t in g.ticks],
        unit=g.unit,label=g.label,evidence=g.calibration_evidence)
        for g in panel.axis_groups if g.group_id in ids])


def _point_axes_confirmed(panel):
    from .models import ReviewState
    from .recalc import calibrated_y_axes, validate_axis_group
    x_axis = panel.group('x')
    ys = calibrated_y_axes(panel)
    return bool(ys and x_axis and validate_axis_group(x_axis)[0]
                and all(g.review_state == ReviewState.CONFIRMED for g in [x_axis, *ys]))


def refresh_human_provenance(panel):
    from .smart_calibration import smart_state, calibration_digest
    from .models import ReviewState
    smart = smart_state(panel)
    changed = False
    for axis in panel.axis_groups:
        state=panel.collection.get('calibration_state_v1',{}).get('axes',{}).get(axis.group_id)
        current = smart_axis_digest(axis) if smart else axis_digest(axis)
        if smart.get('retained_digests', {}).get(axis.group_id) == current:
            # A preserved axis may carry the older non-smart digest format.
            # Merely confirming its neighbour must not rewrite its provenance.
            continue
        if state and state.get('effective_digest') != current:
            state.update(source='human_edit',review_current=False,effective_digest=current,human_check='edited')
            if smart:
                axis.review_state = ReviewState.PENDING
                changed = True
        elif smart and state and axis.review_state == ReviewState.CONFIRMED:
            state['human_check'] = 'confirmed'
    if smart and smart.get('status') in ('reviewed', 'human_edited', 'confirmed'):
        if changed or smart.get('candidate_digest') != calibration_digest(panel):
            smart.update(status='human_edited', message='人工修改后，旧模型复核已失效；请核对当前定标。')
        if not changed and _point_axes_confirmed(panel):
            smart.update(status='confirmed', message='可用于取点的 X/Y 定标已人工确认。')


def record_smart_source_choice(panel, axis_id, source_id):
    """Invalidate review without pretending a selected source was adopted."""
    from .smart_calibration import smart_state
    smart = smart_state(panel)
    if not smart:
        return False
    smart.setdefault('pending_source_changes', {})[axis_id] = source_id
    smart['status'] = 'source_pending'
    state = panel.collection.get('calibration_state_v1', {}).get('axes', {}).get(axis_id)
    if state:
        state['review_current'] = False
    return True


def smart_status_message(panel):
    from .smart_calibration import smart_state, calibration_digest, review_scope_text
    state = smart_state(panel)
    if not state:
        return ''
    if state.get('status') == 'ocr_takeover':
        return '已由用户选择 OCR 接管；智能任务已结束，请核对当前刻度。'
    confirmed = _point_axes_confirmed(panel)
    if state.get('pending_source_changes'):
        return ('所选共享来源尚未采用，旧模型复核已失效；现有刻度和点位保留。'
                + ('当前定标已人工确认。' if confirmed else '请核对当前定标后确认。'))
    if (state.get('retained_axes') and state.get('status') in ('reviewed', 'confirmed')
            and state.get('candidate_digest') == calibration_digest(panel)):
        return review_scope_text(panel) + ('有效轴已人工确认。' if confirmed else '请核对当前定标。')
    if confirmed:
        return '可用于取点的 X/Y 定标已人工确认。'
    if state.get('status') in ('reviewed', 'confirmed', 'human_edited'):
        if state.get('candidate_digest') != calibration_digest(panel):
            return '当前定标已人工修改，旧模型复核已失效；请核对后确认。'
        return '同一视觉模型读图及复读完成，待人工确认；未自动取点。'
    if state.get('status') == 'identifying':
        return '工程记录的智能定标尚未完成，可重新启动当前子图的智能定标。'
    if state.get('status') == 'pending':
        return '已识别本子图，等待智能定标复核。'
    detail = state.get('failure')
    if state.get('status') == 'failed' and detail:
        if detail.get('panel_digest') != calibration_digest(panel):
            return '当前定标已修改，上一次智能定标的争议记录已失效。'
        axis = {'Y_left': '左Y轴', 'Y_right': '右Y轴', 'X': 'X轴'}.get(detail.get('axis'), '')
        where = ' '.join(str(value) for value in (panel.label, axis, detail.get('marker_id'),
                                                  detail.get('text_id'), detail.get('raw_text')) if value)
        passed = '、'.join(detail.get('passed_axes', []))
        suffix = f' {passed} 已复核，本子图未采用。' if passed else ' 本子图未采用。'
        return f'{where}　{state.get("message", "")}{suffix}'
    return state.get('message') or '本子图尚未完成智能定标，可继续人工定标。'


def take_over_smart_ocr(project, target, panel):
    """Called only after the explicit OCR click has cancelled the smart task."""
    from .smart_calibration import smart_state
    state = smart_state(panel)
    if not state:
        return
    if any(g.ticks for g in panel.axis_groups) or any(s.points for s in panel.series):
        raise ValueError('OCR 接管仅用于没有刻度和数据点的空组。')
    invalidate(project, target)
    state.update(status='ocr_takeover', source='ocr', message='用户已明确选择 OCR 接管。')
    panel.collection.pop('calibration_state_v1', None)
    panel.calibration_mode = 'auto'


def check_smart_point_values(panel, candidate):
    """Verify the adopted transform and existing formula at the commit boundary."""
    from math import isfinite, isclose
    from .smart_calibration import calibration_digest
    from .recalc import RecalcEngine, series_y_group, validate_axis_group
    if calibration_digest(panel) != calibration_digest(candidate):
        raise ValueError('取点期间采用的定标版本发生变化，未提交。')
    measured = deepcopy(candidate)
    for series in measured.series:
        y_group = series_y_group(measured, series)
        if series.points and (not y_group or not validate_axis_group(y_group)[0]):
            raise ValueError('取点系列没有有效的采用轴，未提交。')
    RecalcEngine().recompute_panel(measured)
    expected = {p.point_id:p for s in measured.series for p in s.points}
    def equal(left, right):
        if left is None or right is None:
            return left is right
        try:
            return isfinite(float(left)) and isfinite(float(right)) and isclose(float(left), float(right), rel_tol=1e-9, abs_tol=1e-9)
        except (TypeError, ValueError):
            return left == right
    for series in candidate.series:
        for point in series.points:
            check = expected[point.point_id]
            if (any(not equal(getattr(point, key), getattr(check, key)) for key in
                    ('x_value', 'y_value', 'error', 'error_upper', 'error_lower'))
                    or any(not equal(point.extra.get(key), check.extra.get(key)) for key in ('error_x_left', 'error_x_right'))):
                raise ValueError('取点数值或误差与采用定标的像素换算不一致，未提交。')


def panel_revision(panel,candidate,operation,ids=(),*,human=False,target=None):
    from .history import _merge_revision
    from .models import ReviewState
    result=deepcopy(panel)
    from .smart_calibration import smart_state
    if smart_state(panel) and operation == 'model_calibrate':
        raise ValueError('当前图由智能定标或人工操作管理，旧定标任务不能覆盖。')
    if operation=='model_calibrate':
        review=candidate.collection.get('calibration_state_v1',{}).get('review',{})
        if (review.get('status')!=('human_checked' if human else 'complete')
                or review.get('candidate_digest')!=candidate_digest(candidate,ids)):
            raise ValueError('自动复核未完成或候选已变化；保留现有定标，可查看候选并人工核对。')
        originals={g.group_id:g for g in panel.axis_groups}; revised={g.group_id:g for g in candidate.axis_groups}
        if not ids or not set(ids)<=set(originals) or set(originals)!=set(revised):raise ValueError('定标不能改变轴身份。')
        for group in result.axis_groups:
            if group.group_id not in ids:continue
            other=revised[group.group_id]
            if group.review_state in (ReviewState.CONFIRMED,ReviewState.MANUAL_CORRECTED) and axis_digest(group)!=axis_digest(other):
                raise ValueError('候选不能覆盖人工或已确认轴。')
            locked={t.tick_id:t.to_dict() for t in group.ticks if t.source=='manual' or t.manual_fields or t.inputs or t.tick_id in group.reference_page_ticks}
            found={t.tick_id:t.to_dict() for t in other.ticks}
            if any(found.get(key)!=value for key,value in locked.items()):raise ValueError('候选改变了人工刻度。')
            if (group.table_columns != other.table_columns or group.table_row_order != other.table_row_order
                    or group.draft_ticks != other.draft_ticks or group.deleted_table_fields != other.deleted_table_fields):
                raise ValueError('候选改变了人工定标表布局或草稿。')
            _merge_revision(group,other)
        # Values alone may change. Pixel locations, point identity, binding, flags and manual extras never do.
        old={(s.series_id,p.point_id):p for s in result.series for p in s.points}
        new={(s.series_id,p.point_id):p for s in candidate.series for p in s.points}
        if set(old)!=set(new):raise ValueError('定标不能增删点或改变系列归属。')
        for key,point in old.items():
            other=new[key]
            for field,manual in [('x_value','manual_x_value'),('y_value','manual_y_value'),('error','manual_error_value')]:
                if manual in point.extra and getattr(other,field)!=getattr(point,field):raise ValueError('人工数值不能被定标覆盖。')
            _merge_revision(point,other,only_fields={'x_value','y_value','error','error_upper','error_lower'})
            for field in ('error_x_left','error_x_right','calibration_pending'):
                if field in other.extra:point.extra[field]=deepcopy(other.extra[field])
                else:point.extra.pop(field,None)
        for key in ('calibration_candidates_v1','model_calibration'):
            if key in candidate.collection:result.collection[key]=deepcopy(candidate.collection[key])
        state=deepcopy(panel.collection.get('calibration_state_v1',{'axes':{}})); state['review']=deepcopy(review)
        for group in result.axis_groups:
            if group.group_id in ids:state.setdefault('axes',{})[group.group_id]=dict(
                source='human_selected' if human else 'model',adopted_by='human_check' if human else 'explicit_request',
                effective_digest=axis_digest(group),review_current=True,human_check='explicit' if human else 'pending')
        result.collection['calibration_state_v1']=state
    elif operation in ('extract','extract_range'):
        if smart_state(panel):
            check_smart_point_values(panel, candidate)
        # Original engine computes points using captured axes; never publish its axes/schema back.
        _merge_revision(result,candidate,only_fields={'series','warnings','points_need_reextract','plot_bbox_analysis'})
        if needs_point_region(panel, target):
            from .recalc import calibrated_y_axes
            evidence = candidate.collection.get('point_region_evidence', {})
            bbox = tuple(evidence.get('bbox', ()))
            if (candidate.collection.get('needs_region') or len(bbox) != 4
                    or evidence.get('axes') != [g.group_id for g in [panel.group('x'), *calibrated_y_axes(panel)[:1]] if g]
                    or evidence.get('source') not in ('pdf_frame', 'image_frame')
                    or any(len(box or ()) != 4 or max(abs(a-b) for a,b in zip(bbox, box))
                           > .001 * min(bbox[2]-bbox[0], bbox[3]-bbox[1]) for box in
                           (candidate.bbox_analysis, candidate.plot_bbox_analysis, candidate.isolation_bbox))):
                raise ValueError('本组绘图区缺少唯一原图边界，请调整橙框并确认裁剪范围。')
            result.bbox_analysis = result.isolation_bbox = result.plot_bbox_analysis = bbox
            result.collection.pop('needs_region', None)
            result.collection['point_region_evidence'] = deepcopy(evidence)
        for key in ('range_reextract_pending','points_user_emptied','last_point_extraction','raster_bar_chart'):
            if key in candidate.collection:result.collection[key]=deepcopy(candidate.collection[key])
            else:result.collection.pop(key,None)
        by_id = {s.series_id: s for s in result.series}
        for series in panel.series:
            if protected_series(series) and (series.series_id not in by_id or
                    by_id[series.series_id].to_dict() != series.to_dict()):
                raise ValueError('取点结果会改变人工或确认系列，未提交。')
        if not any(s.points for s in panel.series):
            from .point_rows import initial_sort
            initial_sort(result, target=target)
    elif operation=='calibrate':
        if smart_state(panel) and smart_state(panel).get('status') != 'ocr_takeover':
            raise ValueError('当前空组由智能任务管理；请先明确选择 OCR 接管。')
        if adopted(panel) or any(g.ticks for g in panel.axis_groups) or any(s.points for s in panel.series):
            raise ValueError('OCR空组操作不能替换已有定标或点。')
        _merge_revision(result,candidate,only_fields={'axis_groups','series','warnings','points_need_reextract','plot_bbox_analysis','isolation_bbox'})
    else:raise ValueError('本任务未获数据写入权限。')
    return result
