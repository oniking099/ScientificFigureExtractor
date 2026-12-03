"""Evidence-bound legend labels and axis units; never write measurements.

Recognition operates on a detached target. The GUI owns the commit/undo token.
Internal extraction series are retained: treatment is a per-point semantic value.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
import time
from xml.sax.saxutils import escape

from .figure_schema import FigureSchema
from .metric_units import metric_id, parse_unit
from .models import ExtractionTarget
from .semantic_capture import apply_proposals


def state_digest(target):
    return hashlib.sha256(json.dumps(target.to_dict(), ensure_ascii=False,
                                    sort_keys=True, default=str).encode('utf-8')).hexdigest()


def measurement_signature(target):
    """Invalidate saved suggestions when their source layout or measurements changed."""
    rows = []
    for panel in target.panels:
        rows.append((panel.panel_id, panel.bbox_analysis, panel.plot_bbox_analysis,
                     [(a.group_id,a.model_type,a.model_params,[t.to_dict() for t in a.ticks]) for a in panel.axis_groups],
                     [(s.series_id,s.axis_group_id,[(p.point_id,p.pixel_x,p.pixel_y,p.x_value,p.y_value,
                        p.error,p.error_upper,p.error_lower) for p in s.points]) for s in panel.series]))
    return hashlib.sha256(_json((target.page_no,target.bbox_pt,target.caption,rows)).encode('utf-8')).hexdigest()


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _ocr_items(result):
    items = getattr(result, 'items', [])
    if callable(items):
        items = []
    rows = []
    for item in items:
        box = getattr(item, 'bbox', None)
        rows.append({'text': str(getattr(item, 'raw_text', '') or getattr(item, 'text', '')),
                     'confidence': float(getattr(item, 'confidence', 0)),
                     'bbox': [float(getattr(box, k, 0)) for k in ('x1','y1','x2','y2')]})
    return rows


def build_evidence(target, *, document=None, ocr=None, source_hash=''):
    """Retain full caption, local axis OCR and labelled original-PDF crops."""
    import cv2
    bundle = {'target_id': target.target_id, 'source_hash': source_hash,
              'before': state_digest(target), 'figure_no': target.figure_no,
              'caption': target.caption, 'evidence': [], 'images': [], 'panels': [], 'warnings': []}

    def add(eid, kind, *, image=None, **fields):
        entry = {'id': eid, 'kind': kind, 'has_image': image is not None, **fields}
        if image is not None and image.size:
            # Each crop remains an individual image, rather than a shrunken page mosaic.
            limit = 2400
            scale = min(1., limit/max(image.shape[:2]))
            if scale < 1:
                image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            ok, encoded = cv2.imencode('.png', image)
            if not ok:
                raise ValueError('无法编码图例或单位证据图')
            entry['image_index'] = len(bundle['images']) + 1
            bundle['images'].append(encoded.tobytes())
        bundle['evidence'].append(entry)
        return entry

    add('caption', 'caption', text=target.caption)
    if document:
        add('page_context', 'page_context', image=document.render_page(target.page_no, 120),
            note='仅供确认本 Figure 范围；其他 Figure 的图例、坐标不能借用')
    figure = document.render_crop(target.page_no, target.bbox_pt, target.analysis_dpi) if document else None
    add('figure', 'figure', image=figure, text=target.figure_no,
        bbox_pt=list(target.bbox_pt), panel_ids=[p.panel_id for p in target.panels])

    def crop(box):
        if document is None or target.transform is None or box is None:
            return None
        x1,y1,x2,y2 = map(float,box)
        if not all(math.isfinite(v) for v in (x1,y1,x2,y2)) or x2<=x1 or y2<=y1:
            return None
        page_box = (*target.transform.analysis_to_page(x1,y1),
                    *target.transform.analysis_to_page(x2,y2))
        return document.render_crop(target.page_no,page_box,target.analysis_dpi)

    for panel in target.panels:
        pid = panel.panel_id
        box = panel.plot_bbox_analysis or panel.bbox_analysis
        info = {'panel_id':pid,'label':panel.label,'title':panel.title,'axes':[],'series':[]}
        panel_image = crop(panel.bbox_analysis)
        add('panel:'+pid, 'panel', image=panel_image, panel_id=pid,
            bbox_analysis=list(panel.bbox_analysis) if panel.bbox_analysis is not None else None)
        for axis in panel.axis_groups:
            eid = f'axis:{pid}:{axis.group_id}'
            readings = []
            for warning in panel.warnings:
                ev = warning.get('evidence', {})
                if (axis.role == 'y' and isinstance(ev,dict)
                        and metric_id(ev.get('name','')) == metric_id(axis.label)):
                    readings.extend({'text':v,'source':'saved_ocr'} for v in ev.get('readings',[]) if isinstance(v,str))
            strip = None;pdf_text = ''
            if box:
                x1,y1,x2,y2 = box;w,h=x2-x1,y2-y1
                if axis.role=='y':
                    area = (x2,y1-.12*h,x2+.24*w,y2+.08*h) if axis.side=='right' else (x1-.24*w,y1-.12*h,x1,y2+.08*h)
                else:
                    area = (x1-.06*w,y1-.22*h,x2+.06*w,y1) if axis.side=='top' else (x1-.06*w,y2,x2+.06*w,y2+.25*h)
                try:
                    strip = crop(area)
                    if document is not None and target.transform is not None:
                        page_box=(*target.transform.analysis_to_page(area[0],area[1]),
                                  *target.transform.analysis_to_page(area[2],area[3]))
                        pdf_text=document._doc[target.page_no-1].get_textbox(page_box).strip()
                except Exception as exc:
                    bundle['warnings'].append(f'{pid} 轴图读取失败：{type(exc).__name__}')
                if strip is not None and axis.role=='y':
                    strip = cv2.rotate(strip, cv2.ROTATE_90_CLOCKWISE)
            if strip is not None and ocr is not None:
                try:
                    readings.extend(_ocr_items(ocr(strip,target.page_no)))
                except Exception as exc:
                    bundle['warnings'].append(f'{pid} OCR 未完成：{type(exc).__name__}；保留原图供复核')
            add(eid,'axis',image=strip,panel_id=pid,axis_group_id=axis.group_id,
                role=axis.role,side=axis.side,ocr=readings,pdf_text=pdf_text)
            info['axes'].append({'axis_group_id':axis.group_id,'role':axis.role,'side':axis.side,
                                 'label':axis.label,'unit':axis.unit,'evidence_id':eid})
        for series in panel.series:
            item = {'series_id':series.series_id,'name':series.name,'axis_group_id':series.axis_group_id,
                    'color_rgb':list(reversed(series.color_bgr)) if series.color_bgr else None,
                    'marker_shape':series.marker_shape,'points':[]}
            for point in series.points:
                field = {'point_id':point.point_id,
                         'manual_treatment': 'series' in point.extra.get('manual_fields',[]),
                         'current_treatment':point.extra.get('table_values',{}).get('series',series.name)}
                if series.color_bgr is None and box:
                    # A sample shows the existing point's surroundings, not a newly estimated point.
                    radius = max(4., .045*min(box[2]-box[0],box[3]-box[1]))
                    sample = crop((point.pixel_x-radius,point.pixel_y-radius,point.pixel_x+radius,point.pixel_y+radius))
                    eid = 'point:'+point.point_id
                    add(eid,'point_style',image=sample,panel_id=pid,series_id=series.series_id,point_id=point.point_id)
                    field['evidence_id'] = eid
                item['points'].append(field)
            info['series'].append(item)
        bundle['panels'].append(info)
    return bundle


def _shape(obj, allowed, required=()):
    if not isinstance(obj,dict) or set(obj)-set(allowed) or not set(required)<=set(obj):
        raise ValueError('模型响应字段不符合图例/单位契约')


def _text(value, *, empty=False):
    if not isinstance(value,str) or (not empty and not value.strip()):
        raise ValueError('模型语义值必须为明确文本')
    return value.strip()


def _refs(row, evidence, *, panel=None, axis=None):
    refs = row.get('evidence_refs')
    if not isinstance(refs,list) or not refs or any(not isinstance(x,str) or x not in evidence for x in refs):
        raise ValueError('模型引用了不存在的证据')
    for ref in refs:
        item = evidence[ref]
        if item.get('panel_id') and panel and item['panel_id'] != panel:
            raise ValueError('模型证据属于另一子图')
        if item.get('axis_group_id') and axis and item['axis_group_id'] != axis:
            raise ValueError('模型证据属于另一坐标轴')


def _unique(values, key, value):
    found = [v for v in values if getattr(v,key)==value]
    if len(found)!=1:
        raise ValueError('模型对象 ID 不存在或不唯一')
    return found[0]


def _protected_point(point):
    if 'series' in point.extra.get('manual_fields',[]):
        return True
    values=point.extra.get('table_values',{})
    previous=point.extra.get('legend_semantics',{})
    return 'series' in values and values['series']!=previous.get('value')


def _protected_axis(target, panel, axis, value):
    from .calibration_adoption import adopted,protected_axis
    if adopted(panel,axis.group_id) or protected_axis(axis):return True
    from .semantic_capture import _automatic_axis_conflict
    from .metric_units import axis_unit_is_manual
    if axis_unit_is_manual(target, panel, axis):
        return True
    proposal={'field':'axis_unit','value':value,'panel_id':panel.panel_id,'axis_group_id':axis.group_id}
    for record in target.figure_schema.sources.get('semantic_capture',{}).values() if target.figure_schema else ():
        if (isinstance(record,dict) and record.get('field')=='axis_unit'
                and record.get('panel_id')==panel.panel_id and record.get('axis_group_id')==axis.group_id
                and record.get('source')!='semantic_capture_automatic'):
            return True
    return _automatic_axis_conflict(target,panel,axis,proposal)


def apply_results(target, bundle, legends, units, *, expected_digest=None, confirmed=(), only_keys=None):
    """Validate the whole response first; publish only whitelisted semantic fields.

    confirmed contains explicit GUI-reviewed candidate keys, never model decisions.
    """
    if expected_digest is not None and state_digest(target)!=expected_digest:
        raise ValueError('图表已发生变化，本次识别结果已失效；请重新识别')
    if bundle.get('target_id')!=target.target_id:
        raise ValueError('证据属于另一图表')
    evidence={e['id']:e for e in bundle['evidence']}
    legends=legends or {'target_id':target.target_id,'legends':[],'bindings':[],'unresolved':[],'conflicts':[]}
    units=units or {'target_id':target.target_id,'axes':[]}
    _shape(legends,('target_id','legends','bindings','unresolved','conflicts'),('target_id','legends','bindings'))
    _shape(units,('target_id','axes'),('target_id','axes'))
    if legends['target_id']!=target.target_id or units['target_id']!=target.target_id:
        raise ValueError('模型响应属于另一图表')
    for rows in (legends['legends'],legends['bindings'],units['axes'],legends.get('unresolved',[]),legends.get('conflicts',[])):
        if not isinstance(rows,list):
            raise ValueError('模型响应列表无效')
    definitions={}
    for entry in legends['legends']:
        _shape(entry,('legend_id','label','title','scope','applies_to_panel_ids','style','evidence_refs'),
               ('legend_id','label','scope','applies_to_panel_ids'))
        key=_text(entry['legend_id']);_text(entry['label'])
        if key in definitions or entry['scope'] not in ('local','shared','unknown'):
            raise ValueError('图例定义重复或范围无效')
        ids=entry['applies_to_panel_ids']
        if not isinstance(ids,list) or not ids or len(set(ids))!=len(ids):
            raise ValueError('图例缺少明确子图范围')
        if entry['scope']=='local' and len(ids)!=1:
            raise ValueError('局部图例只能属于一个子图')
        for pid in ids:_unique(target.panels,'panel_id',pid)
        _refs(entry,evidence,panel=ids[0] if len(ids)==1 else None)
        definitions[key]=entry
    choices={};unresolved=deepcopy(legends.get('unresolved',[])+legends.get('conflicts',[]))
    for row in legends['bindings']:
        _shape(row,('panel_id','series_id','point_id','legend_id','status','evidence_refs'),
               ('panel_id','legend_id','status'))
        panel=_unique(target.panels,'panel_id',row['panel_id'])
        if row.get('legend_id') not in definitions:
            raise ValueError('绑定引用不存在的图例')
        entry=definitions[row['legend_id']]
        if panel.panel_id not in entry['applies_to_panel_ids']:
            raise ValueError('图例绑定超出共享范围')
        _refs(row,evidence,panel=panel.panel_id)
        if row['status'] not in ('supported','ambiguous','unknown'):
            raise ValueError('图例审核状态无效')
        sid=row.get('series_id');point_id=row.get('point_id')
        series=_unique(panel.series,'series_id',sid) if sid else next(
            (s for s in panel.series if any(p.point_id==point_id for p in s.points)),None)
        if series is None:raise ValueError('图例缺少系列或点归属')
        points=[_unique(series.points,'point_id',point_id)] if point_id else series.points
        if row['status']!='supported' or entry['scope']=='unknown':
            unresolved.append({'panel_id':panel.panel_id,'reason':'图例外观或共享范围待确认'})
            continue
        for point in points:
            key='point:'+panel.panel_id+':'+point.point_id
            choices.setdefault(key,[]).append((panel,series,point,entry,row))

    changes=[];candidates=[];skipped=[]
    confirmed=set(confirmed)
    for key,items in choices.items():
        pid=items[0][0].panel_id
        explicit_conflict=any(not isinstance(c,dict) or not c.get('panel_id') or c['panel_id']==pid
                              for c in legends.get('conflicts',[]))
        if explicit_conflict or len({item[3]['label'] for item in items})!=1:
            unresolved.append({'panel_id':pid,'point_id':items[0][2].point_id,
                               'reason':'同一点的图例证据冲突，保留原内容',
                               'evidence_refs':list(dict.fromkeys(ref for i in items for ref in
                                                                 i[3]['evidence_refs']+i[4]['evidence_refs'])),
                               'labels':list(dict.fromkeys(i[3]['label'] for i in items))})
            continue
        panel,series,point,entry,row=items[0]
        value=entry['label'].strip();old=point.extra.get('table_values',{}).get('series',series.name)
        if bundle.get('text_only'):
            texts=' '.join(str(evidence[r].get('text','')) for r in entry['evidence_refs']+row['evidence_refs'])
            if value not in texts or series.name.strip()!=value:
                unresolved.append({'panel_id':pid,'point_id':point.point_id,
                                   'reason':'文字证据无法可靠对应图例外观，需视觉模型或人工确认'})
                continue
        from .calibration_adoption import adopted
        if _protected_point(point) or adopted(panel):
            if old!=value:
                candidates.append({'key':key,'panel_id':panel.panel_id,'field':'treatment','old':old,'value':value,
                                   'reason':'保留人工填写或清空的内容'})
                if key not in confirmed:continue
            else:
                skipped.append({'key':key,'reason':'保留人工内容'})
                continue
        changes.append(('point',panel,point,value,{'value':value,'legend_id':entry['legend_id'],
                        'evidence_refs':row['evidence_refs'],'source_hash':bundle['source_hash'],
                        'source':'confirmed' if key in confirmed else 'automatic'}))

    axes_seen=set();axis_states=[]
    for row in units['axes']:
        _shape(row,('panel_id','axis_group_id','role','side','metric_raw','unit_raw','unit_display',
                    'ocr_status','review_status','evidence_refs','conflicts'),
               ('panel_id','axis_group_id','role','side','review_status','unit_display','evidence_refs'))
        panel=_unique(target.panels,'panel_id',row['panel_id'])
        axis=_unique(panel.axis_groups,'group_id',row['axis_group_id'])
        key='axis:'+panel.panel_id+':'+axis.group_id
        if key in axes_seen:raise ValueError('单位响应重复绑定同一轴')
        axes_seen.add(key)
        if row['role']!=axis.role or row['side']!=axis.side:raise ValueError('单位响应轴方位不匹配')
        _refs(row,evidence,panel=panel.panel_id,axis=axis.group_id)
        status=row['review_status']
        if status not in ('agree','corrected','conflict','unknown','no_unit'):
            raise ValueError('单位审核状态无效')
        if not isinstance(row.get('conflicts',[]),list):raise ValueError('单位冲突列表无效')
        axis_states.append({'panel_id':panel.panel_id,'axis_group_id':axis.group_id,'status':status})
        if status in ('unknown','conflict') or row.get('conflicts'):
            unresolved.append({'panel_id':panel.panel_id,'reason':f'{axis.label or axis.role} 单位待确认'})
            continue
        if status=='no_unit':continue
        value=_text(row['unit_display'])
        refs=[evidence[ref] for ref in row['evidence_refs']]
        if bundle.get('text_only') and not any(
                e.get('kind')=='axis' and (e.get('ocr') or e.get('pdf_text'))
                or e.get('kind')=='caption' and value in e.get('text','') for e in refs):
            unresolved.append({'panel_id':panel.panel_id,'axis_group_id':axis.group_id,
                               'reason':'文字模型没有本轴 OCR/原文单位证据，单位待确认'})
            continue
        if not any(e.get('kind')=='axis' and e.get('axis_group_id')==axis.group_id for e in refs):
            if not any(e.get('kind')=='caption' and e.get('text') and value in e['text'] for e in refs):
                raise ValueError('单位缺少本轴或明确原文证据')
        if row.get('ocr_status')=='absent' and not any(e.get('has_image') or
                (e.get('kind')=='axis' and e.get('axis_group_id')==axis.group_id and
                 any(text and ''.join(text.split()) in ''.join(e.get('pdf_text','').split())
                     for text in (value,row.get('unit_raw','')))) or
                (e.get('kind')=='caption' and value in e.get('text','')) for e in refs):
            unresolved.append({'panel_id':panel.panel_id,'reason':'OCR 缺失且无可读图像/原文单位证据'})
            continue
        if _protected_axis(target,panel,axis,value) and axis.unit!=value:
            candidates.append({'key':key,'panel_id':panel.panel_id,'field':'unit','old':axis.unit,'value':value,
                               'reason':'与原有或人工单位不同，需确认'})
            if key not in confirmed:continue
        changes.append(('axis',panel,axis,value,row))

    # Stage using the existing validated metadata writer. No row is written until all validate.
    staged=ExtractionTarget.from_dict(deepcopy(target.to_dict()))
    if staged.figure_schema is None:staged.figure_schema=FigureSchema(figure_no=target.figure_no)
    records=[]
    for kind,panel,obj,value,detail in changes:
        object_id=getattr(obj,'point_id',getattr(obj,'group_id',''))
        if only_keys is not None and kind+':'+panel.panel_id+':'+object_id not in only_keys:
            continue
        sp=_unique(staged.panels,'panel_id',panel.panel_id)
        if kind=='axis':
            proposal={'field':'axis_unit','value':value,'panel_id':panel.panel_id,
                      'axis_group_id':obj.group_id,'evidence':_json(detail['evidence_refs'])}
            apply_proposals(staged,{'id':'legend-units','source_hash':bundle['source_hash']},[proposal],
                            provenance='confirmed' if 'axis:'+panel.panel_id+':'+obj.group_id in confirmed else 'automatic')
            if 'axis:'+panel.panel_id+':'+obj.group_id in confirmed:
                from .metric_units import set_manual_axis_unit
                set_manual_axis_unit(staged,sp,_unique(sp.axis_groups,'group_id',obj.group_id),value)
            metric=next((m for m in staged.figure_schema.metrics if m.get('panel_id')==panel.panel_id
                         and m.get('axis_group_id')==obj.group_id),None)
            if obj.role=='y':
                if metric is None:
                    metric={'name':obj.label or detail.get('metric_raw') or 'Y','panel_id':panel.panel_id,
                            'axis_group_id':obj.group_id,'axis':'Y('+obj.side+')'}
                    staged.figure_schema.metrics.append(metric)
                metric['unit']=value
            if not obj.label and detail.get('metric_raw'):
                _unique(sp.axis_groups,'group_id',obj.group_id).label=_text(detail['metric_raw'])
        else:
            pt=next(p for s in sp.series for p in s.points if p.point_id==obj.point_id)
            pt.extra.setdefault('table_values',{})['series']=value
            pt.extra['legend_semantics']=deepcopy(detail)
            sp.point_table.setdefault('headers',{}).setdefault('series','treatment')
        records.append({'kind':kind,'panel_id':panel.panel_id,'id':getattr(obj,'point_id',getattr(obj,'group_id','')),
                        'value':value})
    report={'applied':records,'unresolved':unresolved,'candidates':candidates,'skipped':skipped,
            'axis_states':axis_states,'source_hash':bundle['source_hash'],
            'measurement_signature':measurement_signature(target),
            'responses':{'legends':deepcopy(legends),'units':deepcopy(units)},
            'evidence':deepcopy(bundle['evidence']),'text_only':bool(bundle.get('text_only'))}
    # Failed/ambiguous recognition remains visible and persists, never fabricates values.
    staged.figure_schema.sources['legend_units']=deepcopy(report)
    target.figure_schema=staged.figure_schema
    for panel,sp in zip(target.panels,staged.panels):
        panel.point_table=sp.point_table
        for axis,sa in zip(panel.axis_groups,sp.axis_groups):axis.label,axis.unit=sa.label,sa.unit
        for series,ss in zip(panel.series,sp.series):
            for point,pt in zip(series.points,ss.points):
                # Only these metadata keys can be published. All measurements/ownership stay intact.
                for key in ('table_values','legend_semantics'):
                    if point.extra.get(key)!=pt.extra.get(key) and key in pt.extra:
                        point.extra[key]=deepcopy(pt.extra[key])
    return report


def recognize(target, bundle, config, cache):
    """Two versioned semantic requests; cached only in this project's own cache."""
    from app.semantics.llm_resolver import LLMResolver
    from app.vlm.prompt_loader import load_prompt
    resolver=LLMResolver.from_config({**config,'max_retries':0})
    if not resolver.enabled:raise ValueError('请先在智能辅助设置中启用并配置模型')
    bundle=deepcopy(bundle)
    context={k:v for k,v in bundle.items() if k not in ('images','before')}
    images=bundle.get('images',[])
    replies=[];usage=[];accepted_cache=[]
    for filename in ('P8-图例绑定.md','P9-轴单位复核.md'):
        template,version=load_prompt(filename)
        prompt=template.replace('{evidence_json}',escape(_json(context)))
        digest=hashlib.sha256((resolver._base_url+resolver._model+version+prompt).encode('utf-8'))
        for data in images:digest.update(len(data).to_bytes(8,'big'));digest.update(data)
        key='legend_units:'+digest.hexdigest()
        started=time.perf_counter();cached=key in cache
        if cached:reply=deepcopy(cache[key])
        else:
            reply=resolver._chat_json(prompt,image_png=images or None,max_tokens=12000,disable_thinking=True)
            error=(resolver.last_error_text or '').casefold()
            image_rejected=(any(word in error for word in ('image','vision','multimodal','图片','图像'))
                            and any(word in error for word in ('not support','unsupported','不支持','text-only','only text')))
            if reply is None and images and image_rejected:
                bundle['text_only']=True;bundle['images']=[];images=[]
                for item in bundle['evidence']:
                    item['has_image']=False;item.pop('image_index',None)
                bundle['warnings'].append('模型不支持图片，本次仅使用文字证据；无法对应的图例/单位保留待确认')
                context={k:v for k,v in bundle.items() if k not in ('images','before')}
                prompt=template.replace('{evidence_json}',escape(_json(context)))
                key='legend_units:'+hashlib.sha256((resolver._base_url+resolver._model+version+prompt).encode('utf-8')).hexdigest()
                cached=key in cache
                reply=deepcopy(cache[key]) if cached else resolver._chat_json(
                    prompt,image_png=None,max_tokens=12000,disable_thinking=True)
        if not isinstance(reply,dict):
            raise ValueError('图例/单位识别未完成：'+(resolver.last_error_text or '模型没有返回有效结构；可重试'))
        replies.append(reply)
        accepted_cache.append((key,deepcopy(reply)))
        usage.append({'purpose':'图例理解' if filename.startswith('P8') else '轴单位复核',
                      'model':resolver._model,'time':time.time(),'success':True,
                      'latency_s':round(time.perf_counter()-started,2),'cached':cached})
    report=apply_results(target,bundle,*replies,expected_digest=bundle['before'])
    # Cache only responses that passed the complete local contract.
    for key,reply in accepted_cache:
        cache[key]=reply
    report['usage']=usage
    target.figure_schema.sources['legend_units']['usage']=deepcopy(usage)
    return report
