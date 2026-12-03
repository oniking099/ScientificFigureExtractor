"""Compare saved calibration and endpoints with independently located printed marks."""
from __future__ import annotations

from copy import deepcopy
from math import isfinite
from statistics import median
import re

from ..models.schemas import BBox, Point
from .models import AxisTick, ReviewState
from .panel_reframe import defer_open_repair
from .recalc import RecalcEngine, axis_model_of, series_y_group, validate_axis_group
from .vertical_error import adopt_candidates, recompute, set_manual_endpoint


def _number(text):
    try:
        value = float(str(text).replace('−', '-').strip())
        return value if isfinite(value) else None
    except ValueError:
        return None


def exterior_labels(items, frame, role):
    """Only the exterior band on this side can supply an otherwise absent axis."""
    if role == 'x':
        return [i for i in items if frame.x1 <= i.bbox.center.x <= frame.x2 and
                frame.y2 <= i.bbox.center.y <= frame.y2+.22*frame.height]
    return [i for i in items if frame.x1-.17*frame.width <= i.bbox.x2 <= frame.x1+.006*frame.width
            and frame.y1-.55*i.bbox.height <= i.bbox.center.y <= frame.y2+.55*i.bbox.height]


def recover_local_y(engine, panel, items, image):
    """Examine the owning frame's label column and exterior stroke evidence before inheritance."""
    from ..models.schemas import BBox
    from ..axes.raster_ticks import _matched, _outward_marks
    import cv2
    import numpy as np

    current = panel.group('y')
    if not panel.plot_bbox_analysis or panel.calibration_mode=='manual' or current and (
            current.ticks or current.manual_model_type or current.calibration_cleared):
        return
    frame = BBox(*panel.plot_bbox_analysis)
    labels = [i for i in exterior_labels(items,frame,'y') if _number(i.text) is not None]
    if len(labels)<3:
        return
    font = median(i.bbox.height for i in labels)
    labels.sort(key=lambda i:i.bbox.center.y)
    if labels[-1].bbox.center.y-labels[0].bbox.center.y < .45*frame.height:
        return
    gray = cv2.cvtColor(image,cv2.COLOR_BGR2GRAY) if image.ndim==3 else image
    marks = _outward_marks(gray<175,frame.x1,frame.y1,frame.y2,-max(1,round(.12*font)))
    matched = _matched(labels,marks,'y',font)
    if len(matched)<3:
        return
    anchors = {(i.bbox.x1,i.bbox.y1,i.bbox.x2,i.bbox.y2):y for i,y in matched}
    local=engine._build_axis_group('y','left',[i for i,_ in matched],panel,pixel_anchors=anchors)
    if not local or not validate_axis_group(local)[0]:
        panel.warnings.append(dict(code='LOCAL_Y_REQUIRES_REVIEW',level='WARNING',
                              message='本子图有独立的纵轴文字和短刻度线，局部拟合待核对。已停止从相邻子图继承。'))
        return
    if current:
        local.group_id=current.group_id
        panel.axis_groups[panel.axis_groups.index(current)]=local
    else:
        panel.axis_groups.append(local)
    panel.warnings.append(dict(code='MEASURED_LOCAL_Y',level='INFO',axis_group_id=local.group_id,
                         message='已按本子图左边框短线和其相邻的印刷数字独立定标。'))


def _horizontal_marks(drawings, transform):
    for drawing in drawings:
        if drawing.get('color') is None and drawing.get('fill') is None:
            continue
        for item in drawing.get('items', ()):
            if item[0] == 'l':
                start, end = item[1:3]
                x1,y1 = transform.page_to_analysis(start.x,start.y)
                x2,y2 = transform.page_to_analysis(end.x,end.y)
            elif item[0] == 're':
                rect = item[1]
                x1,y1 = transform.page_to_analysis(rect.x0,rect.y0)
                x2,y2 = transform.page_to_analysis(rect.x1,rect.y1)
            else:
                continue
            width = abs(x2-x1)
            if width > 0 and abs(y2-y1) < .35*width:
                yield min(x1,x2), max(x1,x2), (y1+y2)/2


def _printed_y_ticks(group, panel, words, marks, transform):
    clicks = [t.image_position[0] for t in group.ticks if t.image_position]
    if clicks:
        spine = median(clicks)
    elif panel.plot_bbox_analysis:
        spine = panel.plot_bbox_analysis[0 if group.side=='left' else 2]
    else:
        return []
    candidates = []
    for x0,y0,x1,y1,text,*_ in words:
        value = _number(text)
        if value is None:
            continue
        x0,y0 = transform.page_to_analysis(x0,y0)
        x1,y1 = transform.page_to_analysis(x1,y1)
        font = y1-y0
        gap = spine-x1 if group.side=='left' else x0-spine
        if font <= 0 or not 0 <= gap < 1.6*font:
            continue
        nearby = [(y, right if group.side=='left' else left)
                  for left,right,y in marks if .06*font <= right-left <= .85*font and
                  abs((right if group.side=='left' else left)-spine) <= .35*font and
                  abs(y-(y0+y1)/2) <= .4*font]
        if not nearby or max(y for y,_ in nearby)-min(y for y,_ in nearby) > .08*font:
            continue
        pixel = median(y for y,_ in nearby)
        candidates.append((text, value, pixel, median(x for _,x in nearby), font))
    # Infer the owning column from at least three *already positioned* matching
    # controls. The saved panel box may be truncated in a legacy project.
    matched = [row for row in candidates if any(t.pixel is not None and
               _number(t.text)==row[1] and abs(t.pixel-row[2])<.4*row[4] for t in group.ticks)]
    if len(matched) < 3:
        return []
    first,last = min(matched,key=lambda r:r[2]), max(matched,key=lambda r:r[2])
    if first[1]==last[1] or first[2]==last[2]:
        return []
    slope = (last[2]-first[2])/(last[1]-first[1])
    rows = sorted([r for r in candidates if
                   abs(first[2]+(r[1]-first[1])*slope-r[2]) < .15*r[4]], key=lambda r:r[2])
    if not all(r in rows for r in matched) or len(set(r[1] for r in rows)) != len(rows):
        return []
    # Do not cross an unlabelled gap into the next panel on a shared spine.
    gaps = [b[2]-a[2] for a,b in zip(rows,rows[1:])]
    if len(rows)<3 or max(gaps)>2.1*median(gaps):
        return []
    return [[text,value,pixel,x] for text,value,pixel,x,_ in rows]


def _axis_warning(panel, group, page, marks, transform):
    ticks = _printed_y_ticks(group,panel,page.get_text('words'),marks,transform)
    if not ticks:
        return None
    spacing = median(abs(a[2]-b[2]) for a,b in zip(ticks,ticks[1:]))
    disagreements = [(t.text, text) for t in group.ticks if t.pixel is not None
                     for text, value, pixel, _ in ticks
                     if abs(t.pixel-pixel) < .18*spacing and _number(t.text) != value]
    if not disagreements:
        # Ordered numeric category names can be genuine. Matching positions and
        # a good linear fit alone do not disprove that choice.
        return None
    printed = '、'.join(row[0] for row in ticks)
    saved = '、'.join(t.text for t in group.ticks)
    conflicts = '，'.join(f'保存 {old} / 原文 {new}' for old,new in disagreements)
    preview = deepcopy(panel)
    preview_axis=next(g for g in preview.axis_groups if g.group_id==group.group_id)
    examples=''
    if _apply_printed_y(preview,preview_axis,ticks,confirmed=False):
        revised={p.point_id:p for s in preview.series for p in s.points}
        originals=sorted((p for s in panel.series if s.axis_group_id==group.group_id for p in s.points
                          if isinstance(p.y_value,(int,float)) and isinstance(revised[p.point_id].y_value,(int,float))),
                         key=lambda p:p.pixel_x)
        if originals:
            ends = {p.point_id:p for p in (originals[0],originals[-1])}
            examples='原值与原刻度换算：'+'、'.join(f'{p.y_value:.3g} → {revised[k].y_value:.3g}'
                                                  for k,p in ends.items())+'。'
    return dict(code='PRINTED_CONTINUOUS_Y',level='ERROR',axis_group_id=group.group_id,
                message=f'{examples}保存的 Y 轴标签为 {saved}，当前按类别序号换算。同位置的冲突为 {conflicts}。原文同列短刻度线对应 {printed}。确认后按线性 Y 轴重算该轴所属点和误差。',
                calibration_choices=['采用原文刻度与线性定标'], ticks=ticks, original_axis=deepcopy(group.to_dict()))


def _right_only_warning(panel, previous, marks):
    frame = panel.plot_bbox_analysis
    left, right = panel.group('y','left'), panel.group('y','right')
    if not frame or not left or not right or not left.ticks or right.ticks or right.draft_ticks:
        return None
    if any(s.axis_group_id==right.group_id for s in panel.series):
        return None
    old = {g['side']:g for g in previous.get('axis_groups',[]) if g['role']=='y'}
    if set(old) != {'left','right'}:
        return None
    lhs,rhs = (sorted(old[side]['ticks'],key=lambda t:t['pixel']) for side in ('left','right'))
    h,w = frame[3]-frame[1],frame[2]-frame[0]
    if len(rhs)<3 or len(lhs)!=len(rhs) or any(a['text']!=b['text'] or
            abs(a['pixel']-b['pixel'])>.015*h for a,b in zip(lhs,rhs)):
        return None
    def supported(edge,side,pixel):
        return any(.002*w < x2-x1 < .055*w and abs(y-pixel)<.012*h and
                   abs((x2 if side=='left' else x1)-edge)<.005*w for x1,x2,y in marks)
    if (not all(supported(frame[2],'right',t['pixel']) for t in rhs)
            or any(supported(frame[0],'left',t['pixel']) for t in rhs)
            or len(left.ticks)<2 or not all(t.pixel is not None and any(old_t['value']==t.value and
                abs(old_t['pixel']-t.pixel)<.015*h for old_t in rhs) for t in left.ticks)):
        return None
    return dict(code='PRINTED_RIGHT_Y_ONLY',level='WARNING',axis_group_id=left.group_id,
                message='原图右边框有一列向外的刻度线，与历史左右两组读取的 '+ '、'.join(t['text'] for t in rhs) +
                        ' 对应。当前有效定标记在左侧，右侧组为空。可将有效组移到右侧并移除空组，保留点值和系列绑定。',
                calibration_choices=['将现有定标标为右轴并移除空轴组'],
                original_axis=deepcopy(left.to_dict()),empty_axis=deepcopy(right.to_dict()))


def _caption_axis_warnings(engine, target, project=None):
    """Locate printed upper-left letters, then resolve the named metric in this figure's caption."""
    caption = getattr(target, '_printed_conditions', {}).get('caption') or target.caption or ''
    mappings = re.findall(r'\(([A-Z])\)\s*([^\[\](),;]{3,100})\[([A-Za-z][A-Za-z0-9]{1,14})\]', caption)
    metrics = {letter: (label.strip(), symbol) for letter, label, symbol in mappings}
    if len(metrics) < 2 or len(metrics) != len(mappings):
        return {}
    candidates = [p for p in target.panels if not defer_open_repair(project, target, p)
                  and p.plot_bbox_analysis and p.group('y') and
                  p.group('y').label.strip() in metrics and
                  p.group('y').label not in {m[1] for m in metrics.values()}]
    if not candidates:
        return {}
    from ..tables.scientific_ocr import get_table_ocr
    image = engine.get_analysis_image(target)
    result = {}
    for panel in candidates:
        x, y, right, bottom = panel.plot_bbox_analysis
        width, height = right-x, bottom-y
        crop = image[max(0, round(y-.16*height)):max(0, round(y+.065*height)),
                     max(0, round(x-.32*width)):max(0, round(x-.05*width))]
        if not crop.size:
            continue
        words = get_table_ocr().detect(crop)
        labels = {w['text'].strip() for w in words if w['confidence']>=.93 and w['text'].strip() in metrics}
        if len(labels) != 1:
            continue
        letter = labels.pop()
        name, symbol = metrics[letter]
        group = panel.group('y')
        result[panel.panel_id] = dict(
            code='PRINTED_PANEL_METRIC', level='WARNING', axis_group_id=group.group_id,
            message=f'保存的子图名为 {panel.label}，纵轴名为 {group.label}。原图框左上角印有 {letter}，图注注明 ({letter}) {name} [{symbol}]。',
            calibration_choices=[f'采用子图 {letter} 和纵轴名 {symbol}'], original_label=panel.label,
            original_axis=deepcopy(group.to_dict()), printed_label=letter, printed_metric=symbol)
    letters = [w['printed_label'] for w in result.values()]
    return {k:w for k,w in result.items() if letters.count(w['printed_label'])==1}


def tied_cap_warnings(point, region=None):
    """Keep all measured cap candidates. Only a human choice assigns the error."""
    candidates = point.extra.get('tied_error_endpoints')
    if (not candidates or not point.extra.get('error_review_reason')
            or point.extra.get('manual_error_endpoint') or 'manual_error_value' in point.extra):
        return []
    eligible, warnings = [], []
    for x, y in candidates:
        if region is None or region.contains(Point(x, y)):
            eligible.append([x, y])
        else:
            warnings.append(dict(code='REFRAME_CAP_CANDIDATE_OUTSIDE', level='WARNING', point_id=point.point_id,
                                 pixel=[x, y], message=f'候选端帽 ({x:.2f}, {y:.2f}) 在新框外，误差待核对。'))
    if eligible:
        labels = [f'{"上" if y<point.pixel_y else "下"}端帽 ({x:.2f}, {y:.2f})' for x, y in eligible]
        note = (f'当前框内有 {len(eligible)} 个可选。' if warnings else '')
        warnings.insert(0, dict(code='TIED_VERTICAL_CAPS', level='WARNING', point_id=point.point_id,
                                message='原图有多个与本点竖茎相接、支持度相同的端帽。'+note
                                        +'选择后按所属 Y 轴换算误差。'+'、'.join(labels),
                                calibration_choices=labels, endpoints=eligible, center=[point.pixel_x, point.pixel_y]))
    return warnings


def _point_warnings(panel,point):
    axis = panel.group('x')
    endpoint = point.extra.get('manual_error_endpoint')
    if axis and axis.model_type=='category' and endpoint and 'manual_error_value' not in point.extra:
        ticks = [t for t in axis.ticks if t.pixel is not None]
        def owning_tick(pixel):
            ranked = sorted(ticks,key=lambda t:abs(t.pixel-pixel))
            if len(ranked)>=2 and abs(ranked[0].pixel-pixel)<.25*abs(ranked[1].pixel-ranked[0].pixel):
                return ranked[0]
        first,last = owning_tick(point.pixel_x),owning_tick(endpoint['x'])
        if first and last and first is not last:
            return [dict(code='ENDPOINT_OTHER_CATEGORY',level='ERROR',point_id=point.point_id,
                         message=f'点位于 {first.text}（x={point.pixel_x:.1f}），所选垂直误差端点却位于 {last.text}（x={endpoint["x"]:.1f}）。请在取点页选中本点，并在 {first.text} 同列按原系列颜色重选端帽；现有人工记录已保留。')]
    region = BBox(*panel.bbox_analysis) if panel.collection.get('panel_reframe') else None
    return tied_cap_warnings(point, region)


def refresh_endpoint_warnings(panel):
    panel.warnings = [w for w in panel.warnings if w.get('code') not in
                      ('TIED_VERTICAL_CAPS', 'ENDPOINT_OTHER_CATEGORY', 'REFRAME_CAP_CANDIDATE_OUTSIDE')]
    for series in panel.series:
        for point in series.points:
            panel.warnings.extend(_point_warnings(panel, point))


def _unit_location(warning, panel):
    evidence = warning.get('evidence') or {}
    box = evidence.get('bbox')
    axis = panel.group('y')
    if (warning.get('code') != 'AXIS_TITLE_UNCERTAIN' or not axis or axis.unit or
            not evidence.get('uncertain_unit') or not box or len(box) != 4):
        return warning
    texts = list(dict.fromkeys(evidence.get('readings') or []))
    if not texts:
        return warning
    location = ', '.join(f'{value:.0f}' for value in box)
    return dict(warning, axis_group_id=axis.group_id,
                message=f'{axis.label or "Y"} 轴的单位待核对。当前框内印刷标题区域（左、上、右、下）为 '
                        f'({location})；原识别记录为「{texts[0]}」。请在定标页对照原图确认单位前缀和上下标。')


def _automatic_measurements(panel, group):
    if (group.manual_model_type or group.calibration_cleared or group.draft_ticks or
            group.review_state in (ReviewState.CONFIRMED, ReviewState.MANUAL_CORRECTED) or
            any(t.source == 'manual' or t.inputs for t in group.ticks)):
        return False
    for series in panel.series:
        if series_y_group(panel, series) is group:
            for point in series.points:
                if (point.source != 'auto' or point.review_state in
                        (ReviewState.CONFIRMED, ReviewState.MANUAL_CORRECTED) or
                        point.extra.get('measurement_reviewed') or any(
                            k.startswith('manual_') for k in point.extra)):
                    return False
    return True


def _apply_printed_y(panel, group, ticks, *, confirmed):
    engine = RecalcEngine()
    candidate = deepcopy(group)
    candidate.ticks = [AxisTick(text=text, value=value, pixel=pixel, image_position=(x, pixel),
                                source='pdf-tick') for text, value, pixel, x in ticks]
    candidate.manual_model_type = 'linear' if confirmed else ''
    engine.refit_axis_group(candidate, force_type='linear')
    if not validate_axis_group(candidate)[0]:
        return False
    candidate.review_state = ReviewState.CONFIRMED if confirmed else ReviewState.PENDING
    candidate.reference_page_ticks = {}
    candidate.table_row_order = []
    candidate.draft_ticks = []
    candidate.pixel_to_value_cache = {}
    candidate.calibration_evidence = {'source': 'confirmed_printed_ticks' if confirmed else 'pdf_ticks',
                                      'previous': deepcopy(group.to_dict())}
    group.__dict__.update(candidate.__dict__)
    engine.recompute_panel(panel, changed_axis=group)
    return True


def review_saved_calibration(engine,project,*,auto_titles=False):
    """Refresh only owned review items. Repeated opens leave identical state."""
    doc = getattr(engine.document,'_doc',None)
    history = project.operation_history or {}
    originals = {}
    edited_labels=set()
    for e in history.get('events',()):
        details=e.get('details') or {}
        if e.get('actor')=='human' and e.get('action') in ('axis.label.edit','axis.unit.edit','panel.label.edit'):
            edited_labels.add((details.get('target_id'),details.get('panel_id')))
        if e.get('action')=='analysis.complete' and details.get('automatic_result'):
            for p in details['automatic_result'].get('panels',()):
                originals[details.get('target_id'),p['panel_id']]=p
    changed=0
    for target in project.targets:
        if target.kind!='chart':
            continue
        page = doc[target.page_no-1] if doc is not None and target.transform and 1<=target.page_no<=len(doc) else None
        drawings = marks = None
        caption_warnings = _caption_axis_warnings(engine, target, project) if page is not None else {}
        for panel in target.panels:
            if defer_open_repair(project, target, panel):
                continue
            before = panel.warnings
            warnings = [_unit_location(w, panel) for w in before if w.get('code') not in
                        {'PRINTED_CONTINUOUS_Y','PRINTED_RIGHT_Y_ONLY','ENDPOINT_OTHER_CATEGORY','TIED_VERTICAL_CAPS',
                         'PRINTED_PANEL_METRIC'}]
            if panel.panel_id in caption_warnings:
                item=caption_warnings[panel.panel_id]
                owner=(target.target_id,panel.panel_id)
                baseline=originals.get(owner,{})
                axis=panel.group('y')
                original_axis=next((g for g in baseline.get('axis_groups',()) if g['group_id']==axis.group_id),{})
                if (auto_titles and baseline.get('label')==panel.label and original_axis.get('label')==axis.label
                        and owner not in edited_labels and (target.target_id,None) not in edited_labels
                        and not (target.figure_schema and target.figure_schema.sources.get('semantic_capture'))):
                    panel.label=item['printed_label']
                    axis.label=item['printed_metric']
                    if target.figure_schema and target.figure_schema.sources.get('metrics')=='rule':
                        for metric in target.figure_schema.metrics:
                            if (metric.get('panel_id')==panel.panel_id and metric.get('axis_group_id')==axis.group_id
                                    and metric.get('name')==original_axis.get('label')):
                                metric['name']=axis.label
                    warnings.append(dict(code='PRINTED_PANEL_METRIC_RESTORED',level='INFO',axis_group_id=axis.group_id,
                                         message=f'原图角标与图注已对应为 {panel.label} / {axis.label}。'))
                else:
                    warnings.append(item)
            category = [g for g in panel.axis_groups if g.role=='y' and g.model_type=='category'
                        and sum(_number(t.text) is not None for t in g.ticks)>=3]
            possible_duplicate = panel.group('y','left') and panel.group('y','right') and not panel.group('y','right').ticks
            if page is not None and (category or possible_duplicate):
                if drawings is None:
                    drawings=page.get_drawings()
                if marks is None:
                    marks=list(_horizontal_marks(drawings,target.transform))
                for group in category:
                    warning=_axis_warning(panel,group,page,marks,target.transform)
                    if warning and _automatic_measurements(panel, group) and _apply_printed_y(
                            panel, group, warning['ticks'], confirmed=False):
                        warnings.append(dict(code='RESTORED_PRINTED_Y', level='INFO',
                                        axis_group_id=group.group_id,
                                        message='已用同列原文数字与实测短刻度线重建自动纵轴及其点值。旧定标已留存在纵轴证据内。'))
                    elif warning:
                        warnings.append(warning)
                if possible_duplicate:
                    warning=_right_only_warning(panel,originals.get((target.target_id,panel.panel_id),{}),marks)
                    if warning:
                        warnings.append(warning)
            for series in panel.series:
                for point in series.points:
                    body=point.extra.get('bar_body_bbox_pt')
                    if (page is not None and body and point.extra.get('error_review_reason') and
                            not point.extra.get('tied_error_endpoints') and point.source=='auto' and
                            point.review_state not in (ReviewState.CONFIRMED,ReviewState.MANUAL_CORRECTED)
                            and not any(k in point.extra for k in ('manual_error_value','manual_error_endpoint'))
                            and 'error' not in point.extra.get('manual_fields',[])):
                        from ..markers.vector_errorbars import native_endpoint_candidates
                        if drawings is None:
                            drawings=page.get_drawings()
                        candidates=native_endpoint_candidates(drawings,target.transform,point.pixel_x,point.pixel_y,
                            (body[2]-body[0])*target.transform.scale,panel.plot_bbox_analysis or panel.bbox_analysis)
                        # Old pending records only gain a choice if the original tie is reproduced.
                        best = max((e.confidence for e in candidates),default=0.)
                        if len({(e.x,e.y) for e in candidates if e.confidence==best})>1:
                            adopt_candidates(point,candidates)
                    warnings.extend(_point_warnings(panel, point))
            if warnings!=before:
                panel.warnings=warnings
                changed+=1
    return changed


def apply_calibration_suggestion(panel,warning,choice=0):
    """Apply only the current, explicitly selected suggestion inside the UI transaction."""
    if (warning not in panel.warnings or type(choice) is not int or
            not 0 <= choice < len(warning.get('calibration_choices',()))):
        return False
    group=next((g for g in panel.axis_groups if g.group_id==warning.get('axis_group_id')),None)
    if group and group.to_dict()!=warning.get('original_axis'):
        return False
    if warning['code']=='PRINTED_CONTINUOUS_Y' and group:
        if not _apply_printed_y(panel, group, warning['ticks'], confirmed=True):
            return False
    elif warning['code']=='PRINTED_PANEL_METRIC' and group:
        if panel.label != warning.get('original_label'):
            return False
        panel.label = warning['printed_label']
        group.label = warning['printed_metric']
    elif warning['code']=='PRINTED_RIGHT_Y_ONLY' and group:
        empty=panel.group('y','right')
        if not empty or empty.to_dict()!=warning.get('empty_axis') or any(s.axis_group_id==empty.group_id for s in panel.series):
            return False
        group.side='right'
        panel.axis_groups.remove(empty)
    elif warning['code']=='TIED_VERTICAL_CAPS':
        pair=next(((s,p) for s in panel.series for p in s.points if p.point_id==warning['point_id']),None)
        if not pair:
            return False
        series,point=pair
        if warning not in _point_warnings(panel, point):
            return False
        group=series_y_group(panel,series)
        if group is None or not validate_axis_group(group)[0]:
            return False
        set_manual_endpoint(point,*warning['endpoints'][choice])
        fields=point.extra.setdefault('manual_fields',[])
        if 'error' not in fields:
            fields.append('error')
        point.review_state=ReviewState.MANUAL_CORRECTED
        recompute(point,axis_model_of(group))
        panel.warnings[:] = [w for w in panel.warnings if not (
            w.get('code') == 'REFRAME_CAP_CANDIDATE_OUTSIDE' and w.get('point_id') == point.point_id)]
    else:
        return False
    panel.warnings.remove(warning)
    return True
