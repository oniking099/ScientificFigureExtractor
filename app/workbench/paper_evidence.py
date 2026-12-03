"""Read missing export labels from the saved plot geometry and a caption-backed legend."""
from __future__ import annotations

import re
from functools import lru_cache

import cv2
import numpy as np

from .metric_units import metric_id, parse_unit


def _spans(mask):
    indices = np.flatnonzero(mask)
    return [(part[0], part[-1]+1) for part in np.split(indices, np.where(np.diff(indices)>1)[0]+1)
            if part.size]


def _trim(mask):
    ys, xs = np.nonzero(mask)
    return mask[ys.min():ys.max()+1, xs.min():xs.max()+1]


def _holes(mask):
    contours, hierarchy = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    return sum(h[3] >= 0 and cv2.contourArea(c) >= .012*mask.shape[0]**2
               for c,h in zip(contours, hierarchy[0])) if hierarchy is not None else 0


@lru_cache(maxsize=512)
def _word_shapes(word):
    """Render typographic alternatives, including the prefix and raised exponent."""
    from PIL import Image, ImageDraw, ImageFont
    base, exponent = re.fullmatch(r'([a-zA-Zµ]+)(-?\d+)?', word).groups()
    shapes = []
    for font in ('arial.ttf', 'arialbd.ttf', 'calibri.ttf', 'times.ttf'):
        try:
            normal = ImageFont.truetype(font, 56)
            small = ImageFont.truetype(font, 36)
        except OSError:
            continue
        canvas = Image.new('L', (350, 110))
        draw = ImageDraw.Draw(canvas)
        draw.text((2,73), base, font=normal, fill=255, anchor='ls')
        if exponent:
            draw.text((2+draw.textlength(base,font=normal),53), exponent,
                      font=small, fill=255, anchor='ls')
        mask = _trim((np.asarray(canvas)>100).astype(np.uint8))
        shapes.append((mask, _holes(mask)))
    return shapes


def _word_score(observed, word):
    height, width = observed.shape
    count = _holes(observed)
    best = 0.
    for shape,holes in _word_shapes(word):
        if holes != count:
            continue
        h,w = shape.shape
        aspect = (width/height)/(w/h)
        resized = cv2.resize(shape, (width,height), interpolation=cv2.INTER_NEAREST)
        overlap = np.logical_and(resized, observed).sum()/np.logical_or(resized, observed).sum()
        best = max(best, overlap*min(aspect, 1/aspect)**.5)
    return best


def _printed_unit(mask, text):
    """An OCR spelling alone cannot distinguish mol/µmol or m²/m⁻²."""
    tokens = text.replace('μ','µ').split()
    if not tokens or any(not re.fullmatch(r'[A-Za-zµ]+(?:-?\d+)?',t) for t in tokens):
        return ''
    spans = _spans(mask.any(axis=0))
    if len(spans)<len(tokens)+2:
        return ''
    # Parentheses bracket the units. Both rise above and descend below the baseline.
    heights = [np.ptp(np.where(mask[:,left:right])[0])+1 for left,right in spans]
    bracket = [i for i,(l,r) in enumerate(spans) if heights[i]>=.85*max(heights)
               and (r-l)<.42*heights[i]]
    if len(bracket)<2 or bracket[-1]!=len(spans)-1:
        return ''
    spans = spans[bracket[-2]+1:-1]
    if len(spans)<len(tokens):
        return ''
    gaps = sorted(((spans[i+1][0]-spans[i][1],i+1) for i in range(len(spans)-1)), reverse=True)
    splits = sorted(i for _,i in gaps[:len(tokens)-1])
    if splits and (gaps[len(splits)-1][0] < .19*max(heights) or
                   len(gaps)>len(splits) and gaps[len(splits)-1][0]<1.35*gaps[len(splits)][0]):
        return ''
    words = []
    for token,start,end in zip(tokens,[0,*splits],[*splits,len(spans)]):
        spelling,power = re.fullmatch(r'([A-Za-zµ]+)(-?\d+)?',token).groups()
        bases = {spelling}
        # A dropped SI prefix can change a concentration by orders of magnitude.
        if spelling.endswith('mol'):
            bases = {prefix+'mol' for prefix in ('','µ','m','n','p','f','k','M')}
        powers = ('',) if not power else (power.lstrip('-'), '-'+power.lstrip('-'))
        obs = _trim(mask[:,spans[start][0]:spans[end-1][1]])
        scores = sorted(((_word_score(obs,base+exp),base+exp) for base in bases for exp in powers),
                        reverse=True)
        if scores[0][0]<.55 or len(scores)>1 and scores[0][0]-scores[1][0]<.065:
            return ''
        words.append(scores[0][1])
    result = ' '.join(words)
    return result if parse_unit(result) else ''


def _axis_text(image, plot, read, caption):
    x,y,r,b = plot
    height, width = b-y, r-x
    top = max(0,round(y+.08*height))
    bottom = min(image.shape[0],round(b-.08*height))
    left = max(0,round(x-.25*width))
    strip = image[top:bottom,left:max(0,int(x)-1)]
    if not strip.size:
        return None
    mask = (cv2.cvtColor(strip,cv2.COLOR_BGR2GRAY)<165).astype(np.uint8)
    matches = []
    for x1,x2 in _spans(mask.any(axis=0)):
        band = mask[:,x1:x2]
        ys = _spans(band.any(axis=1))
        if (x2-x1<.025*height or not ys or ys[-1][1]-ys[0][0]<.3*height
                or ys[0][0]==0 or ys[-1][1]==band.shape[0]
                or any(n-e>.14*height for (_,e),(n,_) in zip(ys,ys[1:]))):
            continue
        crop = cv2.rotate(strip[ys[0][0]:ys[-1][1],x1:x2], cv2.ROTATE_90_CLOCKWISE)
        border = max(2,round(.25*crop.shape[0]))
        padded = cv2.copyMakeBorder(crop,border,border,border,border,cv2.BORDER_CONSTANT,value=(255,255,255))
        readings = []
        for scale in (1.,1.5):
            items = read(cv2.resize(padded,None,fx=scale,fy=scale))
            line = ' '.join(i.raw_text or i.text for i in sorted(items,key=lambda v:v.bbox.x1) if i.confidence>=.75)
            match = re.fullmatch(r'\s*([\w -]+?)\s*\(([^()]+)\)\s*', line)
            if match:
                readings.append(match.groups())
        if len(readings)!=2 or metric_id(readings[0][0])!=metric_id(readings[1][0]):
            continue
        name = readings[0][0].strip()
        if not re.search(r'(?<!\w)'+re.escape(name)+r'(?!\w)', caption, re.I):
            continue
        ink = (cv2.cvtColor(crop,cv2.COLOR_BGR2GRAY)<165).astype(np.uint8)
        units = {_printed_unit(ink, text) for _,text in readings}
        matches.append((name, units.pop() if len(units)==1 else ''))
    return matches[0] if len(matches)==1 else None


def _legend(image, plots, read, caption):
    """One external swatch row above all frames, matched by outline and interior fill."""
    top = min(int(p[1]) for p in plots)
    band = image[max(0,top-round(.4*min(p[3]-p[1] for p in plots))):max(0,top-2)]
    if not band.size:
        return []
    items = read(band)
    gray = cv2.cvtColor(band,cv2.COLOR_BGR2GRAY)
    contours,_ = cv2.findContours((gray<160).astype(np.uint8),cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
    styles = []
    for it in items:
        if it.confidence<.75:
            continue
        box = it.bbox
        label = (it.raw_text or it.text).strip()
        pattern = ''.join('[O0]' if c in '0Oo' else re.escape(c) for c in label)
        names = {m.group() for m in re.finditer(r'(?<!\w)'+pattern+r'(?!\w)',caption,re.I)}
        if len(names)!=1:
            continue
        corrected = names.pop()
        name = ''.join(a if a.casefold()==b.casefold() else b for a,b in zip(label,corrected))
        colors = []
        for c in contours:
            x,y,w,h = cv2.boundingRect(c)
            if (.55*box.height<=h<=1.8*box.height and .55<=w/h<=1.8
                    and 0<=box.x1-(x+w)<=1.3*box.height and y<=box.center.y<=y+h
                    and cv2.contourArea(c)>=.8*w*h):
                core = band[y+h//4:y+h-h//4,x+w//4:x+w-w//4]
                colors.append(tuple(np.median(core.reshape(-1,3),axis=0)))
        if len(colors)==1:
            styles.append((name,colors[0]))
    return styles if len(styles)>=2 and len({n.casefold() for n,_ in styles})==len(styles) else []


def enrich_chart_export(engine, project):
    """Change only the export projection. Current axes, points and human edits stay authoritative."""
    from .history import undone_event_ids
    from .metric_units import series_metric
    from ..core.logger import get_logger
    doc = engine.document
    if doc is None or not project.document_hash or doc.file_hash!=project.document_hash:
        return
    undone = undone_event_ids(project.operation_history)
    edited = {e.get('details',{}).get('axis_id') for e in project.operation_history.get('events',[])
              if e.get('action') in ('axis.label.edit','axis.unit.edit') and e.get('event_id') not in undone}
    for target in project.targets:
        if target.kind=='table' or not target.caption or not target.transform:
            continue
        panels = [p for p in target.panels if p.plot_bbox_analysis and any(s.points for s in p.series)]
        if not panels:
            continue
        protected = {s.get('axis_group_id') for s in (target.figure_schema.sources.get('semantic_capture',{}).values()
                     if target.figure_schema else ()) if s.get('field') in ('axis_label','axis_unit')}
        axes, bars = [], []
        for p in panels:
            group = p.group('y')
            plotted = [s for s in p.series if s.points]
            if (group and group.side=='left' and len([g for g in p.axis_groups if g.role=='y'])==1
                    and group.group_id not in edited|protected and not group.unit
                    and any(w.get('code')=='AXIS_TITLE_UNCERTAIN' for w in p.warnings)):
                axes.append((p,group,series_metric(target,p,plotted[0])['name']))
            if all(s.marker_shape=='bar' and s.color_bgr is not None for s in plotted) and any(
                    re.fullmatch(r'(?:系列|series)\s*\d+',s.name,re.I) for s in plotted):
                bars.append(plotted)
        if not axes and not bars:
            continue
        try:
            def read(image):
                return engine._ocr_page(image,target.page_no).items
            plots = tuple(tuple(p.plot_bbox_analysis) for p in panels)
            cache_key = (doc.file_hash,target.page_no,tuple(target.bbox_pt),tuple(target.transform.clip_pt or ()),
                         target.analysis_dpi,plots,target.caption)
            cache = engine._paper_labels
            titles,styles = cache.setdefault(cache_key, ({},None))
            needs_pixels = any(tuple(p.plot_bbox_analysis) not in titles for p,_,_ in axes) or (bars and styles is None)
            image = engine.get_analysis_image(target) if needs_pixels else None
            if needs_pixels and image is None:
                continue
            for p,group,old in axes:
                box = tuple(p.plot_bbox_analysis)
                if box not in titles:
                    titles[box] = _axis_text(image,box,read,target.caption)
                result = titles[box]
                if result and (old=='value' or metric_id(old)==metric_id(result[0])):
                    group.label = group.label or result[0]
                    group.unit = result[1]
            if bars and styles is None:
                styles = _legend(image,plots,read,target.caption)
                cache[cache_key] = titles,styles
            for series in bars:
                names = [[name for name,col in styles if np.linalg.norm(np.array(col)-s.color_bgr)<30]
                         for s in series]
                if all(len(a)==1 for a in names) and len({a[0] for a in names})==len(series):
                    for s,match in zip(series,names):
                        if re.fullmatch(r'(?:系列|series)\s*\d+',s.name,re.I):
                            s.name = match[0]
        except (ValueError, RuntimeError, OSError, cv2.error) as exc:
            get_logger('paper.export').warning('图例或轴名不能核实，保留已有字段：%s',exc)

