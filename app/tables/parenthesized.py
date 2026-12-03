"""Printed tables whose caption or footnote identifies parenthesized uncertainties."""
from dataclasses import dataclass
import math
from statistics import median
import re

import pymupdf

from app.io.paper_sheet import metric_heading
from .grouped_rows import Line, _cell, _printed, raster_table
from .orientation import native_turns
from .source_geometry import PageGeometry, padded, union


_NUMBER = r"[+−-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+−-]?\d+)?"
_PAIR = re.compile(rf"({_NUMBER})\s*\(\s*({_NUMBER})\s*\)\s*([a-zA-Z*†‡]*)")
_CAPTION = re.compile(r"^\s*(Table|Tab\.|Figure|Fig\.)\s*(S?\d+[a-z]?)\b", re.I)
_STATS = re.compile(r"\b(?:ANOVA|p[ -]?values?|statistical tests?)\b", re.I)
_YEAR = re.compile(r"(?:[A-Z][.)]\s*)?(?:year\s+)(\d{4})", re.I)


def _table_note(page, bounds, figure_no, first_measure_y):
    clip = pymupdf.Rect(bounds)
    blocks = sorted(((pymupdf.Rect(b[:4])*page.rotation_matrix, " ".join(b[4].split()))
                     for b in page.get_text("blocks", flags=0)), key=lambda b:b[0].y0)
    wanted = _CAPTION.match(figure_no or "")
    table = None
    texts = []
    for box, text in blocks:
        if min(clip.x1,box.x1) <= max(clip.x0,box.x0):
            continue
        caption = _CAPTION.match(text)
        if caption:
            if table is not None and box.y0 >= first_measure_y:
                break
            if box.y1 <= first_measure_y and clip.y0-box.y1 < .24*page.rect.height:
                table = caption if caption[1].lower().startswith('tab') else None
                title_bottom = box.y1
                texts = [text] if table else []
        elif table is not None and box.y0 < clip.y1 + .18*page.rect.height:
            texts.append(text)
    if table is None or (wanted and wanted[2].lower() != table[2].lower()):
        return None
    types = set()
    for text in texts:
        for token, pattern in [('SD',r'standard deviations?|S\.?D\.?'),
                               ('SE',r'standard errors?|S\.?E\.?')]:
            kind = rf'\b(?:{pattern})(?!\w)'
            location = r'(?:in\s+)?(?:parenthes(?:is|es)|brackets)'
            verb = r'(?:(?:is|are)\s+)?(?:(?:shown|reported|given|presented)\s+)?'
            definition = (rf'means?\s*\(\s*±?\s*{kind}\s*\)|'
                          rf'{kind}\s+{verb}{location}\b|'
                          rf'{location}\s+(?:represent|indicate|denote|are)\s+(?:the\s+)?{kind}')
            if re.search(definition,text,re.I):
                types.add(token)
    return (types.pop(),title_bottom) if len(types)==1 else None


def _rows(lines):
    height = median(l.box[3]-l.box[1] for l in lines)
    rows = []
    for line in sorted(lines,key=lambda l:l.y):
        if not rows or line.y-rows[-1][0].y > .43*height:
            rows.append([])
        rows[-1].append(line)
    return [sorted(row,key=lambda l:l.box[0]) for row in rows]


def _join(parts):
    return Line(" ".join(p.text for p in parts), union([p.box for p in parts]),
                union([p.source for p in parts]))


@dataclass
class Reading:
    line: Line
    mean: float
    error: float
    mark: str


def _readings(row):
    readings = []
    i = 0
    while i < len(row):
        line = row[i]
        match = _PAIR.fullmatch(line.text)
        if not match and re.fullmatch(_NUMBER,line.text) and i+1 < len(row):
            joined = _join(row[i:i+2])
            match = _PAIR.fullmatch(joined.text)
            if match:
                line = joined
                i += 1
        if match:
            mean, error = (float(v.replace('−','-')) for v in match.groups()[:2])
            if not math.isfinite(mean) or not math.isfinite(error) or error < 0:
                return []
            readings.append(Reading(line,mean,error,match[3]))
        i += 1
    return readings


def _header(line, col, name, role, page, pair='', unit='', stat=''):
    cell = _cell(line,0,col,role,name,page,'visible_pdf_text',pair,stat)
    cell.update(source_unit=unit, parenthesized_layout=True)
    return cell


def _measure(out, r, c, reading, page, pair, stat):
    for offset,role,value in [(0,'value',reading.mean),(1,'error',reading.error)]:
        cell = _cell(reading.line,r,c+offset,role,value,page,'visible_pdf_text',pair,stat)
        cell['parenthesized_layout'] = True
        if reading.mark:
            cell['significance_mark'] = reading.mark
        out.append(cell)


def _columns_table(rows, page, stat):
    pairs = [_readings(row) for row in rows]
    first = next((i for i, vals in enumerate(pairs) if vals),None)
    if first is None or first == 0 or len(rows)-first < 2:
        return None
    anchors = [v.line.box[0] for v in pairs[first]]
    if not anchors:
        return None
    height = median(v.line.box[3]-v.line.box[1] for v in pairs[first])
    if any(len(vals)!=len(anchors) or any(abs(v.line.box[0]-x)>.5*height
           for v,x in zip(vals,anchors)) for vals in pairs[first:]):
        return None
    heads = [l for row in rows[:first] for l in row]
    names = [l for l in heads if not l.text.startswith(('(', '['))]
    stubs = [l for l in names if l.box[2] < anchors[0]]
    if not stubs or len(names)!=len(stubs)+len(anchors):
        return None
    metrics = []
    for x in anchors:
        parts = [l for l in heads if abs(l.box[0]-x)<.5*height]
        if not parts or len([l for l in parts if l in names])!=1:
            return None
        header = _join(parts)
        name,unit = metric_heading(header.text)
        if not name or not unit:
            return None
        metrics.append((header,name,unit))
    out = [_header(l,c,l.text,'identifier',page) for c,l in enumerate(stubs)]
    for i,(line,name,unit) in enumerate(metrics):
        c = len(stubs)+2*i
        out.extend([_header(line,c,f'{name}({unit})','value',page,f'v{i}',unit,stat),
                    _header(line,c+1,f'{name}-{stat}','error',page,f'v{i}',unit,stat)])
    inherited = {}
    for r,(row,vals) in enumerate(zip(rows[first:],pairs[first:]),1):
        used = set()
        for l in row:
            if l.box[0] >= anchors[0]-.5*height:
                # An unpaired measurement column must survive via the normal reader.
                if not any(v.line.box[0]<=l.x<=v.line.box[2] for v in vals):
                    return None
                continue
            nearest = min(range(len(stubs)),key=lambda c:abs(l.box[0]-stubs[c].box[0]))
            if nearest in used or abs(l.box[0]-stubs[nearest].box[0])>.6*height:
                return None
            used.add(nearest)
            inherited[nearest] = l
            for j in range(nearest+1,len(stubs)):
                inherited.pop(j,None)
        for c,l in inherited.items():
            if c == len(stubs)-1 and c not in used:
                continue
            out.append(_cell(l,r,c,'identifier',l.text,page,'visible_pdf_text','',''))
        for i,reading in enumerate(vals):
            _measure(out,r,len(stubs)+2*i,reading,page,f'v{i}',stat)
    return out


def _section_columns(parents, leaves, statistic, anchors):
    """Accept only a complete repeated child sequence under distinct group starts."""
    groups = [l for l in parents if l.x < statistic.box[0]]
    if len(groups)<2 or len(anchors)<2:
        return None
    gap = min(b-a for a,b in zip(anchors,anchors[1:]))
    children = []
    for x in anchors:
        hits = [l for l in leaves if abs(l.box[0]-x)<.25*gap]
        if len(hits)!=1:
            return None
        children.append(hits[0])
    starts = []
    for group in groups:
        hits = [i for i,x in enumerate(anchors) if abs(group.box[0]-x)<.25*gap]
        if len(hits)!=1:
            return None
        starts.append(hits[0])
    if sorted(set(starts))!=starts or starts[0]!=0:
        return None
    sequences = [children[a:b] for a,b in zip(starts,starts[1:]+[len(children)])]
    if len(sequences[0])<2 or any([c.text for c in seq]!=[c.text for c in sequences[0]]
                                 for seq in sequences[1:]):
        return None
    return [(g,c) for g,seq in zip(groups,sequences) for c in seq]


def _section_table(rows, page, stat):
    sections = [(i,l) for i,row in enumerate(rows) for l in row if _STATS.search(l.text)]
    if len(sections)<2:
        return None
    year_labels = [(i,l,_YEAR.fullmatch(l.text)) for i,row in enumerate(rows) for l in row
                   if _YEAR.fullmatch(l.text)]
    if len(year_labels)!=len(sections):
        return None
    metrics = {}
    observations = {}
    for k,(start,stat_head) in enumerate(sections):
        year_row,year_line,match = year_labels[k]
        if abs(start-year_row)>1 or start+1>=len(rows):
            return None
        stop = min(sections[k+1][0],year_labels[k+1][0]) if k+1<len(sections) else len(rows)
        body = rows[start+2:stop]
        measured_body = [(row, _readings(row)) for row in body]
        first = next((v for _,v in measured_body if v),None)
        if not first:
            return None
        anchors = [v.line.box[0] for v in first]
        columns = _section_columns(rows[start],rows[start+1],stat_head,anchors)
        if not columns:
            return None
        height = median(v.line.box[3]-v.line.box[1] for v in first)
        contexts = {}
        for row,readings in measured_body:
            stubs = [l for l in row if l.box[2]<anchors[0]]
            if not readings:
                if not stubs or len(stubs)!=len(row):
                    return None
                for line in stubs:
                    for x in list(contexts):
                        if x >= line.box[0]-.5*height:
                            del contexts[x]
                    contexts[line.box[0]] = line
                continue
            if (not stubs or len(readings)!=len(columns) or
                    any(abs(v.line.box[0]-x)>.5*height or v.line.box[2]>=stat_head.box[0]
                        for x,v in zip(anchors,readings))):
                return None
            metric = stubs[-1]
            if any(not any(v.line.box[0]<=l.x<=v.line.box[2] for v in readings)
                   for l in row if anchors[0]-.5*height <= l.x < stat_head.box[0]-.25*height):
                return None
            name,unit = metric_heading(metric.text.replace('\ufffd','·'))
            if not name:
                return None
            if name not in metrics:
                metrics[name] = (metric,unit)
            elif metrics[name][1]!=unit:
                return None
            # A parenthesized period on the metric baseline completes the
            # season above it. It is scoped to this section and stub column.
            for line in stubs[:-1]:
                hits = [x for x in contexts if abs(line.box[0]-x)<.5*height]
                if len(hits)!=1 or not re.fullmatch(r"\([^()]+\)",line.text):
                    return None
                contexts[hits[0]] = _join([contexts[hits[0]],line])
            conditions = [contexts[x] for x in sorted(contexts)]
            probabilities = [dict(text=l.text,source_bbox=list(l.source))
                             for l in row if l.box[0]>=stat_head.box[0]-.25*height]
            for (group,child),reading in zip(columns,readings):
                dims = [(match[1],year_line)]+[(l.text,l) for l in [*conditions,group,child]]
                key = tuple(v for v,_ in dims)
                _, data = observations.setdefault(key,(dims,{}))
                if name in data:
                    return None
                data[name] = (reading, probabilities)

    widths = {len(dims) for dims,_ in observations.values()}
    if len(widths)!=1:
        return None
    width = widths.pop()
    titles = ["Year",*[f"行组 {i+1}" for i in range(width-3)],"列组","处理"]
    first_dims = next(iter(observations.values()))[0]
    out = [_header(l,c,title,'identifier',page) for c,(title,(_,l)) in enumerate(zip(titles,first_dims))]
    columns = {}
    for i,(name,(line,unit)) in enumerate(metrics.items()):
        c = width+2*i
        columns[name] = (c,f'v{i}')
        out.extend([_header(line,c,f'{name}({unit})' if unit else name,'value',page,f'v{i}',unit,stat),
                    _header(line,c+1,f'{name}-{stat}','error',page,f'v{i}',unit,stat)])
    for r,(dims,data) in enumerate(observations.values(),1):
        for c,(text,line) in enumerate(dims):
            out.append(_cell(line,r,c,'identifier',text,page,'visible_pdf_text','',''))
        for name,(reading,probs) in data.items():
            col,pair = columns[name]
            _measure(out,r,col,reading,page,pair,stat)
            out[-2]['source_statistics'] = probs
    return out


def printed_paired_cells(page,bounds,figure_no):
    if page is None or raster_table(page,bounds):
        return None
    turns,_ = native_turns(page,bounds)
    if turns != 0:
        return None
    lines = _printed(page,bounds,turns,allow_font_descent=True)
    starts = [l.source[1] for l in lines if re.search(rf'\(\s*{_NUMBER}\s*\)',l.text)]
    if not starts:
        return None
    note = _table_note(page,bounds,figure_no,min(starts))
    if not note:
        return None
    stat,title_bottom = note
    body = [l for l in lines if l.y>title_bottom]
    if not body:
        return None
    rows = _rows(body)
    return _columns_table(rows,page.number+1,stat) or _section_table(rows,page.number+1,stat)


def verify_paired_readings(image, bounds, cells, ocr):
    if ocr is None:
        return
    entries = {}
    for cell in cells:
        if cell.get('cell_role') in ('value','error'):
            entries.setdefault(cell['source_key'],[]).append(cell)
    geometry = PageGeometry(bounds,image)
    boxes = [padded(geometry.pixels(group[0]['source_bbox']),geometry.h,geometry.w,.05)
             for group in entries.values()]
    for group,reading in zip(entries.values(),ocr.read_cells(image,boxes),strict=True):
        raw = reading.get('text','')
        alternate = _PAIR.fullmatch(raw.strip())
        for cell in group:
            cell['source_readings'].append(dict(source='ocr',text=raw,confidence=reading.get('confidence',0)))
            if alternate:
                i = 1 if cell['cell_role']=='value' else 2
                if float(alternate[i].replace('−','-'))!=cell['text']:
                    cell.update(input_invalid=True,needs_review=True,input_text=cell['raw_text'],text=None)


def recover_paired_cells(project,target):
    cells = target.table_cells
    if (target.table_output.get('cells') is not None or target.extraction_mode=='manual' or target.empty_table_rows or
            not any(_PAIR.fullmatch(str(c.get('raw_text','')).strip()) and
                    (c.get('input_invalid') or c.get('cell_role')=='identifier')
                    for c in cells)):
        return None
    for event in reversed(project.operation_history.get('events',())):
        detail = event.get('details') or {}
        if detail.get('target_id')!=target.target_id:
            continue
        if event['actor']=='human' and event['action'].startswith('table.'):
            return None
        if event['action']=='analysis.complete':
            saved = detail.get('automatic_result') or {}
            if (saved.get('table_cells')!=cells or saved.get('page_no')!=target.page_no or
                    tuple(saved.get('bbox_pt',()))!=tuple(target.bbox_pt) or
                    saved.get('table_header_rows')!=target.table_header_rows):
                return None
            payload = project.rendered_pdf_bytes or project.source_document_bytes
            if payload:
                with pymupdf.open(stream=payload,filetype='pdf') as doc:
                    return printed_paired_cells(doc[target.page_no-1],target.bbox_pt,target.figure_no)
            return None
