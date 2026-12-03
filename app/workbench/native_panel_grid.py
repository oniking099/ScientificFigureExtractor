"""Read independently labelled native plot backgrounds and their physical tick strokes."""
from __future__ import annotations

from math import isfinite
import re
from statistics import median

from ..models.schemas import BBox
from .calibration_recovery import _horizontal_marks
from .models import AxisGroup, AxisTick, Panel, ReviewState
from .recalc import validate_axis_group


def _box(rect, transform):
    return (*transform.page_to_analysis(rect.x0, rect.y0),
            *transform.page_to_analysis(rect.x1, rect.y1))


def _backgrounds(drawings, transform, width, height):
    backgrounds = []
    for drawing in drawings:
        parts = drawing['items']
        fill = drawing.get('fill')
        if not fill or min(fill) < .8 or len(parts) != 1 or parts[0][0] != 're':
            continue
        frame = BBox(*_box(drawing['rect'], transform))
        if (.07*width < frame.width < .93*width and .15*height < frame.height < 1.02*height
                and 0 <= frame.x1 < frame.x2 <= width and frame.y1 >= 0):
            backgrounds.append(frame)
    return backgrounds


def _local_y(engine, frame, marks, items):
    axes = []
    for side, edge in [('left', frame.x1), ('right', frame.x2)]:
        strokes = [y for x1,x2,y in marks if .006*frame.width < x2-x1 < .10*frame.width and
                   abs((x2 if side=='left' else x1)-edge) <= .006*frame.width and
                   frame.y1-.01*frame.height <= y <= frame.y2+.01*frame.height]
        pairs = []
        for item in items:
            try:
                value = float(item.text.strip().replace('−','-'))
            except ValueError:
                continue
            if not isfinite(value):
                continue
            box = item.bbox
            gap = edge-box.x2 if side=='left' else box.x1-edge
            if not -.01*frame.width <= gap <= .25*frame.width:
                continue
            near = [y for y in strokes if abs(y-box.center.y) < .55*box.height]
            if near and max(near)-min(near) < .1*box.height:
                pairs.append((item, median(near)))
        if len(pairs) < 3 or max(y for _,y in pairs)-min(y for _,y in pairs) < .45*frame.height:
            continue
        anchors = {(i.bbox.x1,i.bbox.y1,i.bbox.x2,i.bbox.y2):y for i,y in pairs}
        group = engine._build_axis_group('y', side, [i for i,_ in pairs], None, pixel_anchors=anchors)
        if group and group.model_type == 'linear' and validate_axis_group(group)[0]:
            axes.append(group)
    return axes[0] if len(axes) == 1 else None


def _rows(boxes):
    rows = []
    for f in sorted(boxes,key=lambda f:f.center.y):
        if not rows or abs(f.center.y-rows[-1][0].center.y) > .1*f.height:
            rows.append([])
        rows[-1].append(f)
    return [sorted(row,key=lambda f:f.x1) for row in rows]


def _category(engine, labels):
    group = AxisGroup(role='x', side='bottom', model_type='category', review_state=ReviewState.FORCED_REVIEW)
    if len(labels) >= 2:
        group.ticks = [AxisTick(text=text, value=float(i), pixel=x, kind='category', source='printed-label')
                       for i,(x,text) in enumerate(labels)]
        engine.recalc.refit_axis_group(group, force_type='category')
    return group


def _marker_key(drawing):
    kinds = [item[0] for item in drawing['items']]
    if kinds == ['re']:
        return 'square'
    if kinds == ['c']*4:
        return 'circle'
    return None


def _marker_legend(frames, drawings, transform, image, points):
    from ..tables.scientific_ocr import get_table_ocr
    keys = {(p.extra.get('marker_shape'), p.extra.get('marker_filled')) for p in points}
    if len(keys) < 2:
        return {}
    right = max(f.x2 for f in frames)
    symbols = {}
    for d in drawings:
        shape = _marker_key(d)
        if shape is None:
            continue
        x,y,r,b = _box(d['rect'],transform)
        if not (right <= x < right+.3*frames[0].width and .7 < (b-y)/max(r-x,.01) < 1.3 and
                .02*frames[0].height < b-y < .14*frames[0].height and 0 <= y < b <= image.shape[0]):
            continue
        slot = (round((x+r)/2),round((y+b)/2),shape)
        symbols.setdefault(slot, [x,y,r,b,False])
        symbols[slot][-1] |= bool(d.get('fill') and min(d['fill']) < .5)
    if len(symbols) != len(keys) or len({(s[2],v[-1]) for s,v in symbols.items()}) != len(keys):
        return {}
    if max(s[0] for s in symbols)-min(s[0] for s in symbols) > median(v[2]-v[0] for v in symbols.values()):
        return {}
    reader = get_table_ocr()
    labels = {}
    for (_,_,shape),(x,y,r,b,filled) in symbols.items():
        h = b-y
        region = image[max(0,round(y-.42*h)):round(b+.42*h), round(r+.12*h):round(r+9*h)]
        if not region.size:
            return {}
        words = reader.read_cells(region, [(0,0,region.shape[1],region.shape[0])])
        if len(words)!=1 or words[0]['confidence']<.93:
            return {}
        labels[(shape,filled)] = words[0]['text'].strip()
    return labels if set(labels)==keys and len(set(labels.values()))==len(keys) else {}


def _bar_centers(points, transform):
    edges = [p.extra.get('bar_body_bbox_pt') for p in points]
    if not points or any(not box for box in edges):
        return []
    width = median((b[2]-b[0])*transform.scale for b in edges)
    groups = []
    for p in sorted(points,key=lambda p:p.pixel_x):
        if not groups or p.pixel_x-groups[-1][-1].pixel_x > 1.4*width:
            groups.append([])
        groups[-1].append(p)
    if len(groups)<2 or min(map(len,groups))<2 or len({len(g) for g in groups})!=1:
        return []
    return [(median(p.pixel_x for p in group),group) for group in groups]


def _printed_categories(engine,target,frame,all_frames,centers):
    """Follow touching native frames down a single column to its first printed X row."""
    from ..tables.scientific_ocr import get_table_ocr
    if len(centers)<2:
        return []
    bottom = frame
    while True:
        following = [f for f in all_frames if abs(f.y1-bottom.y2)<.01*bottom.height and
                     max(abs(f.x1-bottom.x1),abs(f.x2-bottom.x2)) < .01*bottom.width]
        if len(following)!=1:
            break
        bottom = following[0]
    if bottom is not frame:
        donor_bounds = (bottom.x1,bottom.y1,bottom.x2,bottom.y2)
        bars = engine._vector_bar_candidates(target,donor_bounds,structured_only=True)
        # Each recipient cluster must also have bars in the source column at the
        # same X positions; a nearby unrelated plot cannot donate category names.
        xs = [bar['x'] for bar in bars]
        if any(not all(any(abs(p.pixel_x-x)<.008*frame.width for x in xs) for p in group)
               for _,group in centers):
            return []
    transform = target.transform
    box = (*transform.analysis_to_page(bottom.x1,bottom.y2),
           *transform.analysis_to_page(bottom.x2,bottom.y2+.16*bottom.height))
    patch = engine.document.render_crop(target.page_no,box,transform.dpi)
    if not patch.size:
        return []
    words = get_table_ocr().detect(patch)
    pitch = median(b[0]-a[0] for a,b in zip(centers,centers[1:]))
    labels = []
    for x,_ in centers:
        hits = [w for w in words if w['confidence']>=.91 and
                abs(bottom.x1+(w['bbox'][0]+w['bbox'][2])/2-x) < .3*pitch and
                re.fullmatch(r'[\w.-]+', w['text'].strip())]
        if len(hits)!=1:
            return []
        labels.append((x, hits[0]['text'].strip()))
    return labels if len(set(name for _,name in labels))==len(labels) else []


def _bar_legend(drawings, transform, items, panels):
    colors = {tuple(s.color_bgr) for p in panels for s in p.series if s.color_bgr}
    if len(colors)<2:
        return {}
    from ..markers.vector_markers import _to_bgr
    matches = []
    for d in drawings:
        if not d.get('fill') or len(d['items'])!=1 or d['items'][0][0]!='re':
            continue
        color = _to_bgr(d['fill'])
        if color not in colors:
            continue
        x,y,r,b = _box(d['rect'],transform)
        if not (1.7 < (r-x)/max(b-y,.01) < 7 and 0<y<b):
            continue
        h = b-y
        adjacent = [i for i in items if abs(i.bbox.center.y-(y+b)/2)<.55*h and
                    -.1*h<=i.bbox.x1-r<1.6*h and i.confidence>=.9]
        if len(adjacent)==1:
            matches.append((color,adjacent[0].text.strip(),x,h))
    for _,_,left,h in matches:
        column = {c:name for c,name,x,_ in matches if abs(x-left)<.25*h}
        if set(column)==colors and len(set(column.values()))==len(colors):
            return column
    return {}


def _row_metric(engine,target,image,frame,side):
    import cv2
    from ..tables.scientific_ocr import get_table_ocr
    from .frame_titles import _vertical_lines
    from .printed_axis_title import read_printed_y
    mirrored = side == 'right'
    source = cv2.flip(image,1) if mirrored else image
    left = image.shape[1]-frame.x2 if mirrored else frame.x1
    search = (left,frame.y1,left+max(frame.width,1.92*frame.height),frame.y2)
    results = []
    for patch,_ in _vertical_lines(source,search):
        if mirrored:
            patch = cv2.flip(patch,0)
        reading = get_table_ocr().read_cells(patch,[(0,0,patch.shape[1],patch.shape[0])])
        if not reading or reading[0]['confidence'] < .9:
            continue
        match = re.match(r'^([A-Za-z][A-Za-z0-9 ]{0,12}?)\s*\(',reading[0]['text'])
        if not match:
            continue
        name = match[1].replace(' ','')
        if not re.search(r'(?<!\w)'+re.escape(name)+r'(?!\w)',target.caption or '',re.I):
            continue
        verified = read_printed_y(engine,patch,target.page_no,target.caption)
        unit = verified[1] if verified and verified[0].casefold()==name.casefold() else ''
        results.append((name,unit,reading[0]['text']))
    return results[0] if len(results)==1 else None


def independent_native_panels(engine, target, items, image):
    """Return plots only for a repeated family with an independent numeric axis in every cell."""
    doc = getattr(engine.document,'_doc',None)
    if doc is None or target.no_split or not items:
        return []
    page = doc[target.page_no-1]
    drawings = page.get_drawings()
    h,w = image.shape[:2]
    all_frames = _backgrounds(drawings,target.transform,w,h)
    frames = [f for f in all_frames if f.y2<=h+.003*h]
    if len(frames)<2 or max(f.width for f in frames)>1.35*min(f.width for f in frames) or (
            max(f.height for f in frames)>1.35*min(f.height for f in frames)):
        return []
    for i,f in enumerate(frames):
        if any(min(f.x2,g.x2)-max(f.x1,g.x1)>.005*f.width and
               min(f.y2,g.y2)-max(f.y1,g.y1)>.005*f.height for g in frames[:i]):
            return []
    marks = list(_horizontal_marks(drawings,target.transform))
    rows = _rows(frames)
    adjoining = (len(rows)==1 and all(abs(a.x2-b.x1)<.012*min(a.width,b.width)
                                      for a,b in zip(rows[0],rows[0][1:])))
    repeated = len(rows)>=2 and len(rows[0])>=2 and all(len(row)==len(rows[0]) for row in rows)
    if not (adjoining or repeated):
        return []
    panels = []
    chart_form = None
    for row in rows:
        for f in row:
            y_group = _local_y(engine,f,marks,items)
            if not y_group:
                return []
            bounds = (f.x1,f.y1,f.x2,f.y2)
            panel = Panel(bbox_analysis=bounds, plot_bbox_analysis=bounds,isolation_bbox=bounds,
                          axis_groups=[y_group], label=str(len(panels)+1))
            panel.collection['point_region_evidence'] = dict(source='pdf_frame',bbox=list(bounds))
            bars = engine._try_vector_bars(target,panel,structured_only=True)
            if bars and not adjoining:
                return []
            if not bars and not engine._try_vector_markers(target,panel):
                return []
            if not bars and not repeated:
                return []
            form = 'bar' if bars else 'scatter'
            if chart_form and chart_form != form:
                return []
            chart_form = form
            panels.append(panel)
    points = [q for panel in panels for s in panel.series for q in s.points]
    legend = (_marker_legend(frames,drawings,target.transform,image,points) if chart_form=='scatter'
              else _bar_legend(drawings,target.transform,items,panels))
    if chart_form=='scatter' and not legend:
        return []
    if chart_form=='bar' and (panels[0].group('y').side!='left' or panels[-1].group('y').side!='right'):
        return []
    owners = {id(f): panel for f,panel in zip((f for row in rows for f in row),panels)}
    for row in rows:
        for side,outer in [('left',row[0]),('right',row[-1])]:
            if owners[id(outer)].group('y').side != side:
                continue
            title = _row_metric(engine,target,image,outer,side)
            for f in row:
                p = owners[id(f)]
                axis = p.group('y')
                if axis.side != side or (f is not outer and chart_form != 'scatter') or not title:
                    continue
                axis.label, axis.unit, text = title
                if not axis.unit:
                    p.warnings.append(dict(code='LOCAL_Y_UNIT_REVIEW',level='WARNING',
                        axis_group_id=axis.group_id,
                        message=f'印刷轴标题读取为「{text}」，单位前缀与指数请在原图核对。'))
    for f,panel in zip((f for row in rows for f in row),panels):
        current = [q for s in panel.series for q in s.points]
        if chart_form=='bar':
            centers = _bar_centers(current,target.transform)
            labels = _printed_categories(engine,target,f,all_frames,centers)
            if labels:
                for x,group in centers:
                    for p in group:
                        p.extra['bar_group_x_pixel'] = x
            for s in panel.series:
                if s.color_bgr and tuple(s.color_bgr) in legend:
                    s.name = legend[tuple(s.color_bgr)]
            corner = [i.text[1] for i in items if re.fullmatch(r'\([A-Za-z]\)', i.text.strip()) and
                      f.x2-.24*f.width < i.bbox.center.x < f.x2 and f.y1 < i.bbox.center.y < f.y1+.12*f.height]
            if len(corner)==1:
                panel.label = corner[0]
        else:
            labels = []
            for s in panel.series:
                keys = {(q.extra['marker_shape'],q.extra['marker_filled']) for q in s.points}
                if len(keys)==1 and next(iter(keys)) in legend:
                    s.name = legend[next(iter(keys))]
                    labels.extend((q.pixel_x,s.name) for q in s.points)
            labels.sort()
            if len(labels)!=len(current) or len(set(v for _,v in labels))!=len(labels):
                labels = []
            bottom = max(g.y2 for g in frames if g.x1<f.center.x<g.x2)
            captions = [i.text for i in items if f.x1<i.bbox.center.x<f.x2 and
                        bottom<i.bbox.center.y<bottom+.32*f.height and i.confidence>=.9]
            if len(captions)==1:
                panel.title = captions[0]
                metric = panel.group('y').label
                if metric:
                    panel.label = f'{metric} · {panel.title}'
        panel.axis_groups.insert(0,_category(engine,labels))
        if not labels:
            panel.warnings.append(dict(code='X_NEED_TICKS',level='WARNING',
                                  message='已按独立纵轴取点，X 类别缺少可对应的原文标签，请人工确认。'))
        engine._postprocess_points(panel)
    target.chart_type = chart_form
    return panels
