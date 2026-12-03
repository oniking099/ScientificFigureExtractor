"""Explicit subplot candidates. Does not participate in the normal splitter."""
from copy import deepcopy
import hashlib
import json
from math import isfinite

from app.workbench.models import Panel, AxisGroup, Series
from .axis_evidence import AxisEvidence, safe_text
from .propose import to_png


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def image_identity(target, engine):
    image = engine.get_analysis_image(target)
    return digest(dict(target_id=target.target_id, page=target.page_no, bbox=target.bbox_pt,
        transform=target.to_dict()['transform'], image_sha256=hashlib.sha256(to_png(image)).hexdigest()))


def reading_bounds(box, frames, size):
    x1,y1,x2,y2 = box; w,h = x2-x1,y2-y1
    bounds = [max(0.,x1-.24*w),max(0.,y1-.12*h),min(float(size[0]),x2+.24*w),min(float(size[1]),y2+.18*h)]
    for a,b,c,d in frames:
        if [a,b,c,d] == list(box): continue
        if b<y2 and d>y1:
            if c<=x1: bounds[0]=max(bounds[0],(c+x1)/2)
            if a>=x2: bounds[2]=min(bounds[2],(a+x2)/2)
        if a<x2 and c>x1:
            if d<=y1: bounds[1]=max(bounds[1],(d+y1)/2)
            if b>=y2: bounds[3]=min(bounds[3],(b+y2)/2)
    return bounds


def geometry_layout(target, engine):
    image = engine.get_analysis_image(target); h,w = image.shape[:2]
    evidence = AxisEvidence(target, Panel(bbox_analysis=(0,0,w,h)), image, engine.document)
    frames = sorted(evidence.frames, key=lambda b:(round(b[1]/max(1,h*.03)),b[0]))
    identity = image_identity(target, engine)
    rows = [dict(id=digest([identity,list(box)]), label=f'坐标系 {i+1}', bbox=list(box),
        axes=[dict(role='x',side='bottom'),dict(role='y',side='left')], shared=[], legend_source=None,
        reading_bbox=reading_bounds(box,frames,(w,h)),
        uncertainties=['轴配置、共享标签及图例关系需对照原图确认。']) for i,box in enumerate(frames)]
    for row in rows:
        for other in rows:
            if row is other: continue
            if all(abs(row['bbox'][k]-other['bbox'][k])<.015*(row['bbox'][2]-row['bbox'][0]) for k in (0,2)):
                row['shared'].append(dict(role='x', source_id=other['id'], status='candidate_only'))
    return dict(version=1, identity=identity, source=evidence.source, panels=rows,
                image_size=[w,h], origin=[0,0], scale=1, rotation=0, review='geometry_candidates')


def preferred_candidate(layout, roi):
    if roi is None: return None
    rows = [r for r in layout['panels'] if all(roi[k]<=r['bbox'][k] and r['bbox'][k+2]<=roi[k+2] for k in (0,1))]
    return rows[0]['id'] if len(rows)==1 else None


def recognize_layout(target, engine, config):
    """One explicit fresh vision task; its statements remain user-reviewed candidates."""
    from .runtime import build_resolver, VISION_MAX_TOKENS
    from .prompt_loader import load_prompt
    from .model_calibration import configuration_error
    reason=configuration_error(config)
    if reason: raise ValueError(reason)
    layout=geometry_layout(target,engine)
    template,version=load_prompt('P1L-子图结构候选.md')
    prompt=template.replace('{context}',json.dumps(layout,ensure_ascii=False).replace('<','\\u003c'))
    resolver=build_resolver({**config,'max_retries':0},timeout_s=30)
    data=resolver._chat_json(prompt,image_png=to_png(engine.get_analysis_image(target)),
                             max_tokens=VISION_MAX_TOKENS,disable_thinking=True)
    if not isinstance(data,dict) or not isinstance(data.get('panels'),list) or not 1<=len(data['panels'])<=64:
        raise ValueError('未得到可核对的子图清单，已有组和点保留。')
    w,h=layout['image_size']; rows=[]; raw_ids={}
    for item in data['panels']:
        if not isinstance(item,dict): raise ValueError('子图清单格式无效。')
        try:
            box=list(map(float,item['bbox']))
            if len(box)!=4 or not all(isfinite(x) for x in box): raise ValueError()
            if not (0<=box[0]<box[2]<=w and 0<=box[1]<box[3]<=h): raise ValueError()
            axes=item['axes']
            pairs=[(a['role'],a['side']) for a in axes]
            if (len(set(pairs))!=len(pairs) or sum(a[0]=='x' for a in pairs)!=1
                    or not any(a[0]=='y' for a in pairs) or any(a not in
                        [('x','top'),('x','bottom'),('y','left'),('y','right')] for a in pairs)): raise ValueError()
            old_id=str(item['id'])
            if not old_id or old_id in raw_ids: raise ValueError()
        except (KeyError,TypeError,ValueError):
            raise ValueError('子图范围或轴配置不明确，请使用单图框选并人工核对。') from None
        # Use a unique independently measured frame when supported; never average it with model coordinates.
        matching=[r for r in layout['panels'] if max(abs(a-b) for a,b in zip(box,r['bbox']))<.035*min(box[2]-box[0],box[3]-box[1])]
        if len(matching)==1: box=list(matching[0]['bbox'])
        ident=digest([layout['identity'],box]); raw_ids[old_id]=ident
        rows.append(dict(id=ident,label=safe_text(item.get('label'),80) or f'坐标系 {len(rows)+1}',bbox=box,
            axes=[dict(role=a,side=b) for a,b in pairs],shared=[],legend_source=None,
            uncertainties=[safe_text(v,180) for v in item.get('uncertainties',[])[:20]],
            geometry='measured_frame' if len(matching)==1 else 'human_scope_required'))
    if len({r['id'] for r in rows})!=len(rows): raise ValueError('模型重复描述同一坐标系，请核对。')
    for i,a in enumerate(rows):
        for b in rows[i+1:]:
            x=max(0,min(a['bbox'][2],b['bbox'][2])-max(a['bbox'][0],b['bbox'][0]))
            y=max(0,min(a['bbox'][3],b['bbox'][3])-max(a['bbox'][1],b['bbox'][1]))
            if x*y>.05*min((a['bbox'][2]-a['bbox'][0])*(a['bbox'][3]-a['bbox'][1]),
                            (b['bbox'][2]-b['bbox'][0])*(b['bbox'][3]-b['bbox'][1])):
                raise ValueError('子图候选重叠，不能直接建立独立坐标系。')
    for row,raw in zip(rows,data['panels']):
        for role,key in [('x','shared_x_from'),('legend','legend_source')]:
            ref=raw.get(key)
            if ref is None or ref=='': continue
            if str(ref) not in raw_ids: raise ValueError('共享来源不在子图清单内。')
            if role=='legend': row['legend_source']=raw_ids[str(ref)]
            else: row['shared'].append(dict(role='x',source_id=raw_ids[str(ref)],status='model_candidate'))
        row['reading_bbox']=reading_bounds(row['bbox'],[r['bbox'] for r in rows],(w,h))
    layout.update(panels=rows,source='model_structure',review='requires_human_selection',
                  prompt_version=version,model=safe_text(config.get('model'),100))
    return layout


def adopt_structure(target, original, layout, chosen_id, engine):
    if layout.get('identity')!=image_identity(target,engine): raise ValueError('原图已变化，请重新识别结构。')
    matches=[r for r in layout['panels'] if r['id']==chosen_id]
    if len(matches)!=1: raise ValueError('请选择唯一坐标系。')
    row=matches[0]
    existing=[p for p in target.panels if p.collection.get('coordinate_system_id')==chosen_id
              and p.collection.get('calibration_layout',{}).get('identity')==layout['identity']
              and list(p.bbox_analysis)==row['bbox']
              and [(g.role,g.side) for g in p.axis_groups]==[(a['role'],a['side']) for a in row['axes']]]
    if len(existing)>1: raise ValueError('多个组具有同一坐标身份，请先核对子图管理。')
    if existing: return existing[0]
    panel=engine.add_manual_panel(target,row['bbox'],row['label'],rescue=True)
    panel.axis_groups=[AxisGroup(role=a['role'],side=a['side']) for a in row['axes']]
    panel.series=[Series(name='系列 1',axis_group_id=next(g.group_id for g in panel.axis_groups if g.role=='y'))]
    roi=original.isolation_bbox
    panel.isolation_bbox=tuple(roi) if preferred_candidate(layout,roi)==chosen_id else tuple(row['bbox'])
    panel.collection.update(coordinate_system_id=chosen_id,calibration_layout=deepcopy(layout),
                            reading_bbox=row['reading_bbox'],origin_panel_id=original.panel_id)
    return panel


def smart_units_from_response(data, context, scope, templates):
    """Build a replacement list, not additional acquisition groups."""
    if (not isinstance(data, dict) or data.get('uncertainties')
            or not isinstance(data.get('units'), list) or not 1 <= len(data['units']) <= 64):
        raise ValueError('子图结构尚不明确，智能定标停止；可撤回恢复。')
    if data.get('kind') != ('single' if len(data['units']) == 1 else 'multi'):
        raise ValueError('单图/组合图判断与子图清单不一致。')
    rows = deepcopy(data['units'])
    references = deepcopy(data.get('references', []))
    catalog = {}
    for row in rows + references:
        key = str(row.get('id', ''))
        if not key or key in catalog:
            raise ValueError('子图或共享来源编号重复。')
        row['source_image_id'] = row.get('image_id', 'analysis')
        row['source_pixel_bbox'] = list(row['bbox'])
        row['bbox'] = context.box(row['source_image_id'], row['bbox'])
        row['image_id'] = 'analysis'
        axes = [(a['role'], a['side']) for a in row['axes']]
        if (len(set(axes)) != len(axes) or sum(a[0] == 'x' for a in axes) != 1
                or not any(a[0] == 'y' for a in axes)
                or any(a not in [('x', 'bottom'), ('x', 'top'), ('y', 'left'), ('y', 'right')] for a in axes)):
            raise ValueError('子图的 X/Y 轴及左右归属不明确。')
        catalog[key] = row
    for row in rows:
        box = row['bbox']
        tolerance = max(1., .02 * min(box[2] - box[0], box[3] - box[1]))
        if not all(scope[k] - tolerance <= box[k] < box[k+2] <= scope[k+2] + tolerance for k in (0, 1)):
            raise ValueError('子图被框选范围截断，或把范围外的参考图当作取点单元。')
    for index, row in enumerate(rows):
        box = row['bbox']
        for other in rows[index+1:]:
            b = other['bbox']
            overlap = max(0, min(box[2], b[2])-max(box[0], b[0])) * max(0, min(box[3], b[3])-max(box[1], b[1]))
            if overlap > .05 * min((box[2]-box[0])*(box[3]-box[1]), (b[2]-b[0])*(b[3]-b[1])):
                raise ValueError('独立子图范围明显重叠，未建立定标。')
    for row in catalog.values():
        for axis in row['axes']:
            shared = axis.get('shared')
            if not shared:
                continue
            source = catalog.get(str(shared.get('source_id')))
            if (source is None or source is row or shared.get('mode') not in ('labels', 'categories', 'scale')
                    or shared.get('role') != axis['role']
                    or (shared.get('role'), shared.get('side')) not in [(a['role'], a['side']) for a in source['axes']]):
                raise ValueError('共享轴必须绑定明确的来源图、轴角色及共享内容。')
    # Sharing chains must terminate at a directly visible source.
    def visit(key, role, side, trail):
        if (key, role, side) in trail:
            raise ValueError('共享轴关系形成循环，无法确定文字来源。')
        axis = next(a for a in catalog[key]['axes'] if (a['role'], a['side']) == (role, side))
        shared = axis.get('shared')
        if shared:
            visit(str(shared['source_id']), shared['role'], shared['side'], trail + [(key, role, side)])
    for key, row in catalog.items():
        for axis in row['axes']:
            visit(key, axis['role'], axis['side'], [])
    legends = deepcopy(data.get('legends', []))
    for legend in legends:
        if 'bbox' in legend:
            legend['bbox'] = context.box(legend.get('image_id', 'analysis'), legend['bbox'])
            legend['image_id'] = 'analysis'
        elif not legend.get('location') or legend.get('image_id') not in context.images:
            raise ValueError('图例缺少可追溯的原图位置说明。')
    legend_ids = [str(x['id']) for x in legends]
    if len(set(legend_ids)) != len(legend_ids):
        raise ValueError('图例编号重复。')
    panels = []
    size = context.images['analysis'].shape[1], context.images['analysis'].shape[0]
    def matches(box):
        contained = [p for p in templates if all(p.bbox_analysis[k] <= box[k] and box[k+2] <= p.bbox_analysis[k+2] for k in (0, 1))]
        if contained:
            return sorted(contained, key=lambda p:(p.bbox_analysis[2]-p.bbox_analysis[0])*(p.bbox_analysis[3]-p.bbox_analysis[1]))
        area = (box[2]-box[0])*(box[3]-box[1])
        found = []
        for previous in templates:
            old = previous.bbox_analysis
            old_area = (old[2]-old[0])*(old[3]-old[1])
            overlap = max(0, min(old[2],box[2])-max(old[0],box[0])) * max(0, min(old[3],box[3])-max(old[1],box[1]))
            if min(area,old_area)>0 and min(overlap/area,overlap/old_area)>=.5:
                found.append(previous)
        return found
    assignments = {row['id']: matches(row['bbox']) for row in rows}
    preserved = {found[0].panel_id for found in assignments.values() if len(found)==1}
    manual_tables_preserved = all(not p.point_table or p.panel_id in preserved for p in templates)
    for row in rows:
        if any(str(key) not in legend_ids for key in row.get('legend_ids', [])):
            raise ValueError('子图引用的图例不存在。')
        box = row['bbox']
        panel = Panel(label=safe_text(row.get('label', row['id']), 80), bbox_analysis=tuple(box),
                      plot_bbox_analysis=tuple(box), isolation_bbox=tuple(box), calibration_mode='auto')
        panel.axis_groups = [AxisGroup(role=a['role'], side=a['side'], calibration_cleared=True) for a in row['axes']]
        panel.series = [Series(name='系列 1', axis_group_id=panel.group('y').group_id)]
        containing = assignments[row['id']]
        same_layouts = len({digest(p.point_table) for p in templates}) <= 1
        if len(containing)>1 and len({digest(p.point_table) for p in containing})>1:
            raise ValueError('新子图对应多份不同的人工表头，已停止；可撤回恢复。')
        if containing or same_layouts:
            template = containing[0] if containing else next(iter(templates), None)
            if template:
                panel.point_table = deepcopy(template.point_table)
                panel.point_mode = template.point_mode
        elif not manual_tables_preserved:
            raise ValueError('新子图无法可靠对应原人工表头，已停止；可撤回恢复。')
        panel.collection = dict(smart_layout=dict(unit=deepcopy(row), units=deepcopy(rows),
                                                references=deepcopy(references), legends=deepcopy(legends),
                                                figure_annotations=deepcopy(data.get('figure_annotations', []))),
                                reading_bbox=reading_bounds(box, [r['bbox'] for r in rows+references], size))
        panels.append(panel)
    return panels


def _smart_layout_packet(response, context, image_keys):
    """Translate only the tested P1 protocol; normalized boxes remain coarse."""
    if not isinstance(response, dict):
        raise ValueError('子图结构或共享来源尚不明确。')
    selected = response.get('panels')
    references = response.get('references', [])
    if not isinstance(selected, list) or not selected or not isinstance(references, list):
        raise ValueError('未取得明确的子图列表。')
    roles = {'X':('x','bottom'), 'Y_left':('y','left'), 'Y_right':('y','right')}
    key_of = lambda value: safe_text(value, 80).strip('()（） ')
    catalog, rows, refs = {}, [], []
    for source, output, expected_index in ((selected, rows, 1), (references, refs, 2)):
        for item in source:
            key = key_of(item.get('id'))
            index = item.get('image_index', 1)
            if not key or key in catalog or index != expected_index or not 1 <= index <= len(image_keys):
                raise ValueError('子图身份、图像编号或范围归属冲突。')
            image_key = image_keys[index-1]
            height, width = context.images[image_key].shape[:2]
            box = item.get('plot_box', [])
            if (len(box) != 4 or any(not isinstance(v, (int,float)) or isinstance(v,bool)
                                    or not 0 <= v <= 1000 for v in box)):
                raise ValueError('子图粗边界不符合图像归一化坐标。')
            axis_names = item.get('axes', [])
            if isinstance(axis_names, dict):
                if any(name not in roles or type(flag) is not bool for name, flag in axis_names.items()):
                    raise ValueError('子图轴角色不明确。')
                axis_names = [name for name in roles if axis_names.get(name)]
            if (not isinstance(axis_names, list) or not axis_names
                    or any(not isinstance(name, str) or name not in roles for name in axis_names)
                    or len(set(axis_names)) != len(axis_names)):
                raise ValueError('子图轴角色不明确。')
            row = dict(id=key, label=key, image_id=image_key,
                       bbox=[v*(width if i%2==0 else height)/1000 for i,v in enumerate(box)],
                       axes=[dict(role=roles[name][0],side=roles[name][1]) for name in axis_names],
                       legend_ids=[], coarse_box=True)
            catalog[key] = row
            output.append(row)
    selected_ids = {row['id'] for row in rows}
    # Only a missing label on a named axis can be set aside. Older replies
    # used the same three axis fields without the explicit scope discriminator.
    doubts = response.get('uncertain') or []
    if not isinstance(doubts, list):
        raise ValueError('子图结构或共享来源尚不明确。')
    for doubt in doubts:
        if (len(rows) != 1 or not isinstance(doubt, dict)
                or set(doubt) - {'scope', 'receiver_panel', 'axis', 'issue'}
                or key_of(doubt.get('receiver_panel')) not in selected_ids
                or doubt.get('axis') not in roles
                or not isinstance(doubt.get('issue'), str) or not doubt['issue'].strip()):
            raise ValueError('子图结构或共享来源尚不明确。')
        reason = safe_text(doubt['issue'], 300)
        scope = doubt.get('scope')
        if scope is None and '刻度文字' in reason and any(
                word in reason for word in ('未显示', '未见', '缺少', '无刻度文字')):
            scope = 'axis_labels'
        if scope != 'axis_labels' or any(word in reason for word in ('边界', '重叠', '左右归属', '坐标系')):
            raise ValueError('子图结构或共享来源尚不明确。')
        axis = next((a for a in rows[0]['axes']
                     if (a['role'], a['side']) == roles[doubt['axis']]), None)
        if axis is None:
            raise ValueError('未读清的刻度无法对应当前子图的轴。')
        axis['unresolved_labels'] = reason
    for relation in response.get('shared', []):
        receiver, source = key_of(relation.get('receiver_panel')), key_of(relation.get('source_panel'))
        name, source_name = relation.get('receiver_axis'), relation.get('source_axis')
        elements = relation.get('elements')
        if (receiver not in selected_ids or source not in catalog or receiver==source
                or name not in roles or source_name!=name or not isinstance(elements,list)
                or not elements or not set(elements) <= {'tick_labels','categories','scale','title','unit'}
                or {'categories','scale'} <= set(elements) or {'categories','tick_labels'} <= set(elements)):
            raise ValueError('共享轴身份、内容或轴型冲突。')
        role, side = roles[name]
        axis = next((a for a in catalog[receiver]['axes'] if (a['role'],a['side'])==(role,side)),None)
        source_axis = next((a for a in catalog[source]['axes'] if (a['role'],a['side'])==(role,side)),None)
        if axis is None or source_axis is None:
            raise ValueError('共享关系引用了不存在的轴。')
        if axis.get('unresolved_labels'):
            raise ValueError('未读清的轴还涉及共享来源，请核对原图。')
        note = dict(source_id=source,role=role,side=side,elements=list(elements),
                    basis=safe_text(relation.get('basis'),500))
        if set(elements) & {'categories','tick_labels','scale'}:
            if axis.get('shared'):
                raise ValueError('同一轴存在多份冲突的共享刻度来源。')
            note['mode'] = 'categories' if 'categories' in elements else ('labels' if 'tick_labels' in elements else 'scale')
            axis['shared'] = note
        else:
            axis.setdefault('shared_metadata',[]).append(note)
    annotations = []
    for item in response.get('figure_annotations', []):
        index, name = item.get('image_index', 1), item.get('axis')
        applies = [key_of(x) for x in item.get('applies_to', [])]
        box = item.get('bbox_norm', [])
        raw = safe_text(item.get('raw_text'), 200).strip()
        basis = safe_text(item.get('basis'), 500).strip()
        if (item.get('kind') not in ('title', 'unit') or name not in roles
                or not isinstance(index, int) or not 1 <= index <= len(image_keys)
                or not applies or not set(applies) <= selected_ids or not raw or not basis
                or len(box) != 4 or any(not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 <= v <= 1000 for v in box)):
            raise ValueError('整图公共轴文字缺少可核对的原文、区域或归属。')
        role, side = roles[name]
        if any(not any((a['role'], a['side']) == (role, side) for a in catalog[key]['axes']) for key in applies):
            raise ValueError('整图公共文字引用了不存在的轴。')
        image_id = image_keys[index-1]
        height, width = context.images[image_id].shape[:2]
        bounds = [v*(width if i % 2 == 0 else height)/1000 for i,v in enumerate(box)]
        mapped = context.visible_box(image_id, bounds)
        annotations.append(dict(kind=item['kind'], role=role, side=side, raw_text=raw,
            image_id=image_id, box_image=bounds, box_analysis=mapped, applies_to=applies, basis=basis))
    legends = []
    for i, item in enumerate(response.get('legends', [])):
        index = item.get('image_index',1)
        applies = [key_of(x) for x in item.get('applies_to',[])]
        if not 1 <= index <= len(image_keys) or not applies or not set(applies) <= selected_ids:
            raise ValueError('图例归属超出当前子图范围。')
        identifier = 'legend'+str(i+1)
        legends.append(dict(id=identifier,location=safe_text(item.get('location'),500),
                            image_id=image_keys[index-1],applies_to=applies))
        for key in applies:
            catalog[key]['legend_ids'].append(identifier)
    return dict(kind='single' if len(rows)==1 else 'multi',units=rows,references=refs,
                legends=legends,figure_annotations=annotations,uncertainties=[])


def recognize_smart_layout(target, engine, config, scope, cancelled):
    from .calibration_context import SmartImageContext
    from .prompt_loader import load_prompt
    from .calibration_client import request_json, trace_snapshot
    context = SmartImageContext(target, engine)
    height, width = context.images['analysis'].shape[:2]
    full_scope = tuple(scope)==(0.,0.,float(width),float(height))
    keys = ['analysis'] if full_scope else [context.add_crop('analysis',scope,'selection'),'analysis']
    filename = 'P1S-智能定标结构.md' if full_scope else 'P1SC-智能定标读取上下文.md'
    prompt, version = load_prompt(filename)
    if cancelled():
        raise ValueError('任务已取消。')
    record = dict(stage='layout', prompt_version=version)
    trace_snapshot('layout_context', dict(images=context.manifest(), scope=list(scope), image_keys=keys))
    response = request_json(config,prompt,context.pngs(keys),cancelled,record=record)
    # A PDF selection may itself contain just one subplot. Read the page only
    # when the first view cannot expose a possible outside label source.
    if full_scope and 'page' in context.images and (response.get('uncertain') or len(response.get('panels',[]))==1):
        first_read = record
        record = dict(stage='layout_context_supplement')
        keys = ['analysis','page']
        prompt, version = load_prompt('P1SC-智能定标读取上下文.md')
        response = request_json(config,prompt,context.pngs(keys),cancelled,record=record)
        record['initial_scope_read'] = first_read
    if cancelled():
        raise ValueError('任务已取消。')
    packet = _smart_layout_packet(response,context,keys)
    panels = smart_units_from_response(packet, context, scope, target.panels)
    # Local geometry is a veto when it provides clear evidence of a missing unit;
    # it is never the prerequisite or the source of the VLM's control points.
    from .calibration_context import _line
    image = context.images['analysis']
    from app.workbench.shared_bitmap_grid import verify_smart_raster_layout
    if not target.no_split:
        verify_smart_raster_layout(image, scope, panels)
    h, w = image.shape[:2]
    evidence = AxisEvidence(target, Panel(bbox_analysis=(0, 0, w, h)), image, engine.document)
    matched = []
    for frame in evidence.frames:
        if not all(scope[k]-2 <= frame[k] < frame[k+2] <= scope[k+2]+2 for k in (0, 1)):
            continue
        if not all(len(evidence._short_lines(AxisGroup(role=role, side=side), _line(frame, role, side))) >= 2
                   for role, side in [('x', 'bottom'), ('y', 'left')]):
            continue
        center = ((frame[0]+frame[2])/2, (frame[1]+frame[3])/2)
        owners = [p.panel_id for p in panels if all(p.bbox_analysis[k] <= center[k] <= p.bbox_analysis[k+2] for k in (0, 1))]
        if len(owners) != 1 or owners[0] in matched:
            raise ValueError('原图存在未独立列出的坐标系，或多个坐标系仍被合为一组。')
        matched.extend(owners)
    for panel in panels:
        panel.collection['smart_layout'].update(prompt_version=version, model=safe_text(config.get('model'), 100),
                                                scope=list(scope), observation=record)
    return panels
