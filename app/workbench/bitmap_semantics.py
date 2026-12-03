"""Pixel-backed bitmap title/legend metadata. No data values are inferred here."""
from __future__ import annotations

import re
import unicodedata

import cv2
import numpy as np

from .figure_schema import rotated_title_consensus


def split_spaced_axis_labels(image, items, plot):
    """Split OCR-joined X labels only at independently visible wide ink gaps."""
    from dataclasses import replace
    from ..models.schemas import BBox
    result = []
    for item in items:
        words = item.text.split()
        b = item.bbox
        if (len(words) < 2 or not plot.x1 <= b.center.x <= plot.x2
                or not plot.y2 <= b.y1 <= plot.y2+.18*plot.height):
            result.append(item)
            continue
        x1,y1=max(0,int(b.x1)),max(0,int(b.y1))
        x2,y2=min(image.shape[1],int(b.x2)),min(image.shape[0],int(b.y2))
        crop=image[y1:y2,x1:x2]
        if not crop.size:
            result.append(item)
            continue
        ink=(cv2.cvtColor(crop,cv2.COLOR_BGR2GRAY)<160).any(axis=0)
        occupied=np.flatnonzero(ink)
        if not len(occupied):
            result.append(item)
            continue
        gaps=[]; start=None
        for col in range(int(occupied[0]),int(occupied[-1])+1):
            if not ink[col] and start is None:
                start=col
            elif ink[col] and start is not None:
                if col-start >= .45*b.height:
                    gaps.append((start,col))
                start=None
        if len(gaps) != len(words)-1:
            result.append(item)
            continue
        spans=list(zip([int(occupied[0]),*[end for _,end in gaps]],
                       [*[start for start,_ in gaps],int(occupied[-1])+1]))
        for word,(left,right) in zip(words,spans):
            result.append(replace(item,text=word,bbox=BBox(x1+left,b.y1,x1+right,b.y2)))
    return result


def rotated_y_title(engine, image, items, detection, page_no):
    if engine._ocr_engine is None and engine._ocr_provider is None:
        return None
    plot, ticks = detection.plot_bbox, detection.y_tick_items
    if plot is None or not ticks:
        return None
    text_height = float(np.median([i.bbox.height for i in ticks]))
    tick_left = min(i.bbox.x1 for i in ticks)
    words = [i for i in items if i.bbox.x2 <= tick_left+.2*text_height
             and plot.y1+.1*plot.height <= i.bbox.center.y <= plot.y2-.1*plot.height]
    x1 = max(0, int(min((i.bbox.x1 for i in words), default=0)-.25*text_height))
    x2 = min(image.shape[1], int(tick_left))
    y1 = max(0, int(min((i.bbox.y1 for i in words), default=plot.y1)-2*text_height))
    y2 = min(image.shape[0], int(max((i.bbox.y2 for i in words), default=plot.y2)+2*text_height))
    if x2-x1 <= 0 or y2-y1 < 3*(x2-x1):
        return None
    border = max(1, round(.3*text_height))
    readings = []
    # OCR boxes can clip the very prefix that distinguishes mol from umol.
    # Check a wider crop too; agreement at two scales of one clipped crop is
    # insufficient evidence for a scientific unit.
    crops = [(x1,y1,x2,y2),
             (max(0,int(x1-.75*text_height)),max(0,int(y1-text_height)),
              x2,min(image.shape[0],int(y2+text_height)))]
    for left,top,right,bottom in crops:
        upright = cv2.rotate(image[top:bottom,left:right], cv2.ROTATE_90_CLOCKWISE)
        upright = cv2.copyMakeBorder(upright,border,border,border,border,cv2.BORDER_CONSTANT,value=(255,255,255))
        for scale in (1.5, 2):
            scaled = cv2.resize(upright,None,fx=scale,fy=scale,interpolation=cv2.INTER_CUBIC)
            result = engine._ocr_page(scaled, page_no)
            words = sorted((i for i in result.items if i.confidence >= .7), key=lambda i:i.bbox.x1)
            readings.append(' '.join(i.text.strip() for i in words))
    result = rotated_title_consensus(readings)
    if not result and readings and len(set(readings)) == 1:
        text = readings[0].strip()
        if text and len(text) <= 40 and text[0].isalpha() and all(c.isalnum() or c in ' -_' for c in text):
            result = {'name':text,'unit':'','uncertain_unit':True,'readings':readings}
    return {**(result or {'name':'','unit':'','uncertain_unit':True,'readings':readings}),
            'bbox':[x1,y1,x2,y2]}


def _caption_title(readings, tokens):
    """Join a split symbol only when independently read text matches the caption."""
    names = []
    for text in readings:
        if not text.strip():
            continue
        parts = re.findall(r"[^\W_]+", unicodedata.normalize('NFKC', text))
        if not parts:
            return ''
        matches = {' '.join(parts[:-n] + [''.join(parts[-n:])])
                   for n in (1, 2) if len(parts) >= n and ''.join(parts[-n:]) in tokens
                   and all(p in tokens for p in parts[:-n])}
        if len(matches) != 1:
            return ''
        names.append(matches.pop())
    return names[0] if len(names) >= 2 and len(set(names)) == 1 else ''


def _document_unit(label, original, page_text):
    """Require the printed unit to be explicitly bound to this metric on the source page."""
    from .metric_units import parse_unit
    def normalize(text):
        return unicodedata.normalize('NFKC', text).replace('−', '-').replace('–', '-')
    bracket = re.search(r'\(([^()]+)\)\s*$', normalize(original))
    if not bracket or not label:
        return ''
    # Keep all atoms and their separators. OCR can lose the sign on an exponent.
    unit = ''.join(r'\s+' if t.isspace() else
                   (r'-?' + t if t.isdecimal() else re.escape(t))
                   for t in re.findall(r'\s+|[+-]?\d+|[^\s\d]', bracket[1].strip()))
    symbol = r'(?<!\w)' + re.escape(label) + r'(?!\w)'
    text = normalize(page_text)
    candidates = re.findall(symbol + r'\s*\(\s*(' + unit + r')\s*\)', text)
    candidates += re.findall(r'(?<=\d)\s+(' + unit + r')\s+for\s+' + symbol, text)
    units = {' '.join(c.split()) for c in candidates if parse_unit(c)}
    return units.pop() if len(units) == 1 else ''


def reconcile_frame_titles(target, panels, document, protected=()):
    """Reconcile saved OCR evidence with the local caption and explicit unit statements."""
    caption = target.caption or ''
    page_text = ''
    doc = getattr(document, '_doc', None)
    if doc is not None and 1 <= target.page_no <= len(doc):
        page = doc[target.page_no-1]
        page_text = page.get_text()
        if not caption:
            x1,_,x2,y2 = target.bbox_pt
            candidates = [b for b in page.get_text('blocks') if
                          0 <= b[1]-y2 < .1*page.rect.height
                          and min(x2,b[2])-max(x1,b[0]) > .5*(x2-x1)
                          and re.match(r'^Fig(?:ure)?\.?\s*\d+', b[4].strip(), re.I)]
            if len(candidates) == 1:
                caption = candidates[0][4]
    protected = set(protected)
    if target.figure_schema:
        confirmed = target.figure_schema.sources.get('semantic_capture', {})
        protected.update(item.get('axis_group_id') for item in confirmed.values()
                         if item.get('field') in ('axis_label', 'axis_unit'))
    tokens = set(re.findall(r'\b[^\W_]+\b', unicodedata.normalize('NFKC', caption)))
    for panel in panels:
        y = panel.group('y')
        if y and not y.label and y.group_id not in protected:
            for warning in panel.warnings:
                if warning.get('code') == 'AXIS_TITLE_UNCERTAIN':
                    evidence = warning.get('evidence', {})
                    title = _caption_title(evidence.get('readings', []), tokens)
                    if title:
                        y.label = title
                        evidence['caption_verified_name'] = title
                        break
        x = panel.group('x')
        if not x or not x.label or x.group_id in protected:
            continue
        incomplete = re.fullmatch(r'([A-Za-z]{2,})[,.;]\s*(?:\(.*\))?', x.label.strip())
        if incomplete:
            matches = [t for t in tokens if re.fullmatch(re.escape(incomplete[1])+r'\d+',t)]
            if len(matches) == 1:
                panel.warnings.append({'code':'AXIS_TITLE_OCR','level':'WARNING',
                                       'message':'轴名已由图注核对，OCR 单位需要核对。',
                                       'original':x.label})
                x.label, x.unit = matches[0], ''
        for w in panel.warnings:
            if not x.unit and w.get('code') == 'AXIS_TITLE_OCR':
                unit = _document_unit(x.label, w.get('original', ''), page_text)
                if unit:
                    x.unit = unit
                    w.update(level='INFO', message='轴名已由图注核对，单位已由本页原文核对。',
                             verified_unit=unit)
    for panel in panels:
        x = panel.group('x')
        if (not x or x.group_id in protected or (x.label and x.unit) or
                not any(w.get('code')=='EXTERNAL_X_LABEL_ROW' for w in panel.warnings)):
            continue
        ticks = [(t.pixel,t.value) for t in x.ticks]
        donors = {(g.label,g.unit) for other in panels if other.bbox_analysis[1] >= panel.bbox_analysis[3]
                  for g in [other.group('x')] if g and g.label and ticks and
                  (not x.label or x.label == g.label) and ticks == [(t.pixel,t.value) for t in g.ticks]}
        if len(donors) == 1:
            label, unit = donors.pop()
            x.label, x.unit = x.label or label, x.unit or unit


def shared_external_bar_legend(image, items, frames):
    """A single aligned set of solid swatches outside all independent plots."""
    if len(frames) < 2:
        return []
    right = max(f.x2 for f in frames)
    styles = []
    h,w = image.shape[:2]
    for item in items:
        name = item.text.strip()
        if (item.bbox.x1 <= right or not any(c.isalpha() for c in name)
                or not 1 <= len(name) <= 40 or any(c in name for c in '()μµ/')):
            continue
        th = item.bbox.height
        x1,x2 = max(0,int(item.bbox.x1-3*th)),min(w,int(item.bbox.x1-.1*th))
        y1,y2 = max(0,int(item.bbox.center.y-th)),min(h,int(item.bbox.center.y+th))
        patch = image[y1:y2,x1:x2]
        if not patch.size:
            continue
        mask = (cv2.cvtColor(patch,cv2.COLOR_BGR2GRAY) < 225).astype(np.uint8)
        _,labels,stats,_ = cv2.connectedComponentsWithStats(mask,8)
        candidates = [(i,s) for i,s in enumerate(stats[1:],1)
                      if s[4] >= .5*th*th and .5 <= s[2]/max(s[3],1) <= 2
                      and s[4] >= .85*s[2]*s[3]]
        if len(candidates) != 1:
            continue
        index,(x,y,bw,bh,area) = candidates[0]
        if x+x1 <= right:
            continue  # A heading's left window may reach the last data bar.
        color = tuple(int(v) for v in np.median(patch[labels==index],axis=0))
        styles.append({'name':name,'color':color,'bbox':[int(v) for v in (x+x1,y+y1,x+x1+bw,y+y1+bh)]})
    if len(styles) < 2 or len({s['name'] for s in styles}) != len(styles):
        return []
    widths = [s['bbox'][2]-s['bbox'][0] for s in styles]
    centers = [(s['bbox'][0]+s['bbox'][2])/2 for s in styles]
    if max(centers)-min(centers) > .5*np.median(widths):
        return []
    if any(np.linalg.norm(np.array(a['color'])-b['color']) < 45
           for i,a in enumerate(styles) for b in styles[i+1:]):
        return []
    return styles


def horizontal_bar_styles(image, plot, ocr, items=()):
    """Bind solid/outlined swatches to their adjacent printed labels."""
    from ..models.schemas import SeriesStyle
    from ..charts.bar_structure import bar_face_style
    read = getattr(ocr, "recognize_label", None)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    left, top, right, bottom = plot
    rows = []
    # Restrict candidates to the header of this plot. Require four straight
    # sides by comparing contour area to its enclosing rectangle.
    mask = (gray < 205).astype(np.uint8)
    contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if not (left <= x < x+w <= right and y+h <= top+.25*(bottom-top)
                and .009*(right-left) <= w <= .14*(right-left)
                and .7*h <= w <= 4*h and cv2.contourArea(contour) >= .80*w*h):
            continue
        row = next((row for row in rows if abs(row[0][1]-y) <= .18*h
                    and abs(row[0][2]-w) <= .18*w and abs(row[0][3]-h) <= .18*h), None)
        if row is None:
            row = []
            rows.append(row)
        row.append((x,y,w,h))
    rows = [sorted(row) for row in rows if len(row) >= 2]
    if len(rows) != 1:
        return []
    row = rows[0]
    styles = []
    for k,(x,y,w,h) in enumerate(row):
        stop = row[k+1][0] if k+1 < len(row) else int(min(right, x+6*w))
        lower, upper = max(0, y-round(.25*h)), min(len(image), y+round(1.35*h))
        label = image[lower:upper, x+w:stop].copy()
        if not label.size:
            return []
        ink = cv2.cvtColor(label, cv2.COLOR_BGR2GRAY) < 185
        columns = np.flatnonzero(ink.any(axis=0))
        if not len(columns) or columns[0] > .8*h:
            return []
        gaps = np.flatnonzero(np.diff(columns) > .55*h)
        if len(gaps):
            columns = columns[:gaps[0]+1]
        label = label[:,columns[0]:columns[-1]+1]
        ink = ink[:,columns[0]:columns[-1]+1]
        # Bring small subscripts up to the printed baseline in the OCR copy.
        # Their source pixels and all measured diagram coordinates stay intact.
        parts = cv2.findContours(ink.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
        glyphs = [cv2.boundingRect(c) for c in parts]
        tallest = max(box[3] for box in glyphs)
        baseline = int(np.median([yy+hh for _,yy,_,hh in glyphs if hh >= .8*tallest]))
        for xx,yy,ww,hh in glyphs:
            if .3*tallest < hh < .75*tallest and yy+hh > baseline+.15*tallest:
                chip = label[yy:yy+hh,xx:xx+ww].copy()
                label[yy:yy+hh,xx:xx+ww] = 255
                label[baseline-hh:baseline,xx:xx+ww] = chip
        ys = np.flatnonzero((cv2.cvtColor(label, cv2.COLOR_BGR2GRAY)<185).any(axis=1))
        pad = max(1, round(.08*tallest))
        patch = cv2.copyMakeBorder(label[ys[0]:ys[-1]+1],pad,pad,pad,pad,
                                   cv2.BORDER_CONSTANT,value=(255,255,255))
        scale = 48 / tallest
        if read is not None:
            try:
                text, confidence = read(cv2.resize(patch,None,fx=scale,fy=scale))
            except (RuntimeError, ValueError):
                return []
        else:
            text_left, text_right = x+w+columns[0], x+w+columns[-1]+1
            words = [item for item in items if lower <= item.bbox.center.y < upper
                     and abs(item.bbox.x1-text_left) < .25*h
                     and abs(item.bbox.x2-text_right) < .25*h]
            if len(words) != 1:
                return []
            text, confidence = words[0].text, words[0].confidence
        if confidence < .7 or not any(c.isalpha() for c in text):
            return []
        # OCR may retain only one separator around a printed conjunction.
        text = re.sub(r"\s+&(?=\w)|(?<=\w)&\s+", " & ", text.strip())
        pigment = image[y+h//4:y+h-h//4,x+w//4:x+w-w//4]
        color = tuple(map(int, np.median(pigment.reshape(-1,3),axis=0)))
        pattern, color = bar_face_style(pigment,color)
        if any(text == s.name or (pattern == s.line_style and
               np.linalg.norm(np.array(color)-s.color_bgr)<30) for s in styles):
            return []
        styles.append(SeriesStyle(text, color, marker_shape="bar", line_style=pattern,
                                  source="printed_bar_swatch"))
    return styles


def horizontal_pattern_swatches(image):
    """Find an aligned legend strip with distinct printed hatch samples."""
    from ..charts.bar_structure import bar_fill_pattern
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    height, width = gray.shape
    _, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
    candidates = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if not (.012*width < w < .2*width and .004*height < h < .08*height and 2 < w/h < 8):
            continue
        if cv2.contourArea(contour) < .78*w*h:
            continue
        mx, my = max(1, round(.1*w)), max(1, round(.22*h))
        pattern = bar_fill_pattern(gray[y+my:y+h-my,x+mx:x+w-mx])
        if pattern:
            candidates.append((x,y,w,h,pattern))
    rows = []
    for swatch in sorted(candidates, key=lambda s:s[1]+s[3]/2):
        x,y,w,h,_ = swatch
        row = next((r for r in rows if abs(r[0][1]+r[0][3]/2-y-h/2) < .5*h
                    and .75*w <= r[0][2] <= 1.33*w and .7*h <= r[0][3] <= 1.43*h), None)
        if row is None:
            rows.append([swatch])
        else:
            row.append(swatch)
    accepted = []
    for row in rows:
        if len(row) < 2 or len({s[4] for s in row}) != len(row):
            continue
        row.sort()
        left, right = row[0][0], row[-1][0]+row[-1][2]
        # A legend sitting between unrelated plots does not demonstrate sharing.
        border_rows = np.flatnonzero((mask[:,left:right] > 0).mean(axis=1) > .85)
        if (border_rows < min(s[1] for s in row)).any() and (
                border_rows > max(s[1]+s[3] for s in row)).any():
            continue
        accepted.append(row)
    return accepted


def read_pattern_legend(rows, items):
    """Bind words to the swatch immediately on their left, including joined OCR boxes."""
    legends = []
    for row in rows:
        entries = []
        for i,(x,y,w,h,pattern) in enumerate(row):
            right = row[i+1][0] if i+1 < len(row) else x+6*w
            labels = [item for item in items if item.confidence >= .6 and
                      y-.4*h <= item.bbox.center.y <= y+1.4*h and
                      x-.2*w <= item.bbox.x1 <= x+w+1.5*h and
                      x+w+.3*h < item.bbox.x2 < right and
                      any(c.isalpha() for c in item.text)]
            if len(labels) != 1:
                break
            label = labels[0]
            entries.append(dict(pattern=pattern,name=label.text.strip(),
                                bbox=[int(x),int(y),int(x+w),int(y+h)],
                                text_bbox=[float(label.bbox.x1),float(label.bbox.y1),
                                           float(label.bbox.x2),float(label.bbox.y2)]))
        if len(entries) == len(row) and len({e['name'] for e in entries}) == len(entries):
            legends.append(entries)
    return legends


def frame_pattern_legend(legends, frame):
    """A shared outer strip applies only to the horizontal span it describes."""
    x1,y1,x2,y2 = frame
    candidates = [row for row in legends if
                  (max(e['bbox'][3] for e in row) <= y1 or min(e['bbox'][1] for e in row) >= y2)
                  and x1-.04*(x2-x1) <= row[0]['bbox'][0] <= x1+.35*(x2-x1)
                  and x1+.65*(x2-x1) <= row[-1]['text_bbox'][2] <= x2+.12*(x2-x1)]
    return {e['pattern']:e for e in candidates[0]} if len(candidates) == 1 else {}


def clicked_bar_pattern(image, frame, px, py):
    """Require a horizontal cap under the click and two long sides below it."""
    from ..charts.bar_structure import bar_fill_pattern
    left,top,right,bottom = frame
    if not (left <= px <= right and top <= py < bottom):
        return None
    w,h = right-left,bottom-top
    tolerance = max(2, round(.012*h))
    x0,x1 = max(0,int(px-.18*w)),min(image.shape[1],int(px+.18*w)+1)
    y0,y1 = max(0,int(py)-tolerance),min(image.shape[0],int(py)+tolerance+1)
    gray = cv2.cvtColor(image[y0:min(image.shape[0],int(bottom)+1),x0:x1],cv2.COLOR_BGR2GRAY)
    if not gray.size:
        return None
    _,ink = cv2.threshold(gray,0,1,cv2.THRESH_BINARY_INV|cv2.THRESH_OTSU)
    open_row = cv2.morphologyEx(ink[:y1-y0],cv2.MORPH_OPEN,
                               np.ones((1,max(3,round(.025*w))|1),np.uint8))
    matches = set()
    for x,y,bw,bh,_ in cv2.connectedComponentsWithStats(open_row,8)[2][1:]:
        if not (.025*w < bw < .32*w and bh < .12*bw and abs(x+x0+bw/2-px) < .25*bw):
            continue
        margin = max(1,round(.14*bw))
        lower = min(gray.shape[0],round(y+.8*bw))
        if lower-y < 2*margin:
            continue
        edges = [ink[y+bh:lower,max(0,k-round(.04*bw)):k+round(.04*bw)+1]
                 for k in (x,x+bw-1)]
        if any(not edge.size or np.max(np.mean(edge,axis=0)) < .8 for edge in edges):
            continue
        matches.add(bar_fill_pattern(gray[y+margin:lower,x+margin:x+bw-margin]))
    return matches.pop() if len(matches) == 1 else None
