"""Scientific table extraction from one selected rectangle in original reading order."""
from bisect import bisect_right
from collections import defaultdict
from statistics import median
import re

import cv2
import numpy as np
import pymupdf

from app.workbench.metric_units import flux_display_unit, parse_unit, split_metric_label
from .orientation import merge_vertical_tokens, native_turns, orient_box
from .source_geometry import PageGeometry, Token, bind_native, image_rows, runs, union
from .grouped_rows import printed_grouped_cells, raster_table, scanned_grouped_cells, verify_grouped_readings
from .source_reading import (check_raster_labels, mark_shape, numbered_caption, numbers,
                             read_tokens, same_reading)


_ERROR = re.compile(r'(?:(.*?)\s+)?(SE|SEM|SD|CI|error)',re.I)
_ID = re.compile(r'(?:.*\b)?(?:ID|time|year|day|date|dose|group|sample|treatment|replicate)|编号|时间|处理',re.I)
_STAT = re.compile(r'\bmeans?\s*(?:\(\s*)?±\s*(?:1\s*)?(SEM|SE|SD)\b',re.I)
_MARK = re.compile(r'(?:\*+|[†‡]+|[–—−-]|n\.?s\.?)',re.I)
_STAT_LABEL = re.compile(r'\b(?:ANOVA|significance|p[\s‐‑–-]*values?|statistics?)\b|方差分析|显著性|[pP]\s*值',re.I)
_P_HEADER = re.compile(r'(?:p|p[\s‐‑–-]*values?|Pr\s*\(>\s*[Ft]\)|[pP]\s*值)',re.I)
_STAT_LIMIT = re.compile(r'(?:[<>≤≥]=?|=)\s*([+−-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)')
_NOTE = re.compile(r'^(?:notes?\s*[:.]|level of significance\s*:|注[:：])',re.I)


def _combine(tokens):
    if len(tokens) == 1:
        return tokens[0]
    ordered = tokens
    t = Token('+'.join(v.id for v in ordered),union([v.box for v in ordered]))
    t.text = ' '.join(v.text for v in ordered)
    t.ocr = ' '.join(v.ocr for v in ordered)
    t.lines = [v.native for v in ordered if v.native]
    t.chars = [char for v in ordered for char in v.chars]
    t.uncertain = any(v.uncertain for v in ordered)
    t.evidence = [e for v in ordered for e in v.evidence]
    return t


def _review(rows,image,ocr,reviewer,issues):
    tokens = {t.id:t for row in rows for t in row}
    response = reviewer(image,[dict(id=t.id,text=t.text,bbox=list(t.box)) for t in tokens.values()],issues)
    if not isinstance(response,dict):
        return rows
    for req in response.get('rereads',[]):
        t = tokens.get(str(req.get('token_id','')))
        if t is None or not ocr:
            continue
        x,y,X,Y = req['bbox']
        a,b,c,d = t.box
        # A structure proposal cannot read a different row/column on behalf of this token.
        if not (x <= (a+c)/2 <= X and y <= (b+d)/2 <= Y and
                min(X,c)-max(x,a) >= .65*(c-a) and min(Y,d)-max(y,b) >= .65*(d-b)):
            continue
        if any(v is not t and x <= v.x <= X and y <= (v.box[1]+v.box[3])/2 <= Y
               for v in tokens.values()):
            continue
        read = ocr.read_cells(image,[[x,y,X,Y]])[0]
        t.evidence.append(dict(source='requested_crop',text=read['text']))
        if same_reading(t.text,read['text']) and read['confidence'] >= .8:
            t.uncertain = False
    cells = response.get('cells') or []
    if not cells:
        return rows
    used, arranged = set(), defaultdict(list)
    row_of = {t.id:i for i,row in enumerate(rows) for t in row}
    for cell in cells:
        ids = [str(i) for i in cell['token_ids']]
        if not ids or any(i not in tokens or i in used for i in ids):
            return rows
        group = [tokens[i] for i in ids]
        kind = cell['role']
        levels = sorted({row_of[i] for i in ids})
        # A multi-line label can contain several vertically aligned text lines.
        # Do not merge distinct measured observations across row boundaries.
        if len(levels) > 1:
            if kind not in ('header', 'unit', 'note', 'identifier') or levels[-1]-levels[0]+1 != len(levels):
                return rows
            line_boxes = [union([t.box for t in group if row_of[t.id] == level]) for level in levels]
            if max(box[0] for box in line_boxes) > min(box[2] for box in line_boxes):
                return rows
        numeric = [values for t in group if (values:=numbers(t.text))]
        if len(numeric)>1 and (any(len(v)>1 for v in numeric) or
                              not any(t.text.strip()=='±' for t in group)):
            return rows
        group.sort(key=lambda v:(row_of[v.id],v.box[0]))
        token = _combine(group)
        arranged[cell['row']].append((cell['col'],levels[0],token,dict(cell)))
        used.update(ids)
    missing = [t for i,t in tokens.items() if i not in used]
    reread_ids = {str(v['token_id']) for v in response.get('rereads',[])}
    if any(t.id not in reread_ids or t.text.strip() or
           t.box[2]-t.box[0] < 15*max(1,t.box[3]-t.box[1]) for t in missing):
        return rows
    recovered = []
    previous_y = -1
    accepted = []
    for _, group in sorted(arranged.items()):
        ordered = sorted(group,key=lambda item:item[0])
        measurement_levels = {v[1] for v in ordered if numbers(v[2].text) and
                              v[3]['role'] in ('measurement','value','error')}
        y = median((v[2].box[1]+v[2].box[3])/2 for v in ordered)
        if (len(measurement_levels)>1 or y<previous_y or
            any(left[2].x >= right[2].x for left,right in zip(ordered,ordered[1:]))):
            return rows
        previous_y = y
        accepted.extend(ordered)
        recovered.append([v[2] for v in ordered])
    for _,_,token,cell in accepted:
        token.review = cell
    if missing:
        missing_ids = {t.id for t in missing}
        recovered.extend([t for t in row if t.id in missing_ids]
                         for row in rows if any(t.id in missing_ids for t in row))
        recovered.sort(key=lambda group:min(v.box[1] for v in group))
    return recovered


def _glyph_mask(mask,box):
    x,y,X,Y = box
    ink = mask[y:Y,x:X]
    left,top,w,h = cv2.boundingRect(ink)
    if not w or not h:
        return None
    # Preserve aspect ratio: O and 0 often have quite different widths.
    resized = cv2.resize(ink[top:top+h,left:left+w],(max(1,round(32*w/h)),32),
                         interpolation=cv2.INTER_NEAREST)
    return resized


def _identity_scan(row_cells, cols, mask):
    # OCR can return letter O in an otherwise numeric identifier series.
    # The source image is retained rather than silently choosing O or zero.
    for c in cols:
        family = [row[c] for row in row_cells if c in row]
        for token in family:
            if token.native:
                continue
            match = re.fullmatch(r'(.*[A-Za-z])([Oo])',token.text)
            if match and any(re.fullmatch(re.escape(match[1])+r'\d+',s.text) for s in family):
                x,y,X,Y = token.box
                parts = runs(mask[y:Y,x:X].any(axis=0))
                suffix = _glyph_mask(mask,(x+parts[-1][0],y,x+parts[-1][1],Y))
                matches = 0
                for cells in row_cells:
                    for s in cells.values():
                        if s.uncertain or not s.text.lstrip().startswith('0.') or not numbers(s.text):
                            continue
                        a,b,c,d = s.box
                        arcs = runs(mask[b:d,a:c].any(axis=0))
                        if not arcs:
                            continue
                        zero = _glyph_mask(mask,(a+arcs[0][0],b,a+arcs[0][1],d))
                        if zero is None or suffix is None or abs(zero.shape[1]-suffix.shape[1])>2:
                            continue
                        aligned = cv2.resize(zero,(suffix.shape[1],32),interpolation=cv2.INTER_NEAREST)
                        overlap = np.logical_and(aligned,suffix).sum()/np.logical_or(aligned,suffix).sum()
                        matches += overlap>.80
                if matches>=2:
                    token.text = match[1]+'0'
                    token.evidence.append(dict(source='matching_printed_zero',matches=int(matches)))
                else:
                    token.uncertain = True


def _header_text(headings):
    raw = [line.strip() for t in headings for line in t.text.splitlines() if line.strip()]
    names,units = [],[]
    for i,line in enumerate(raw):
        # A one-letter metric (e.g. g) may itself be a unit; preserve a first
        # name when a second explicit dimensional line is present.
        if i and parse_unit(line.strip('()[]')):
            units.append(line.strip('()[]'))
        else:
            name,unit = split_metric_label(line)
            if name and name not in names:
                names.append(name)
            if unit:
                units.append(unit)
    return ' '.join(names),' '.join(dict.fromkeys(units))


def _record(token, geometry, row, col, source_col, text, role, *, pending=False, box=None):
    raw = token.text if token else ''
    if token and token.uncertain:
        raw = token.native or token.ocr or raw
    if token:
        # Use actual source glyph extents when they carried the text. Blank
        # cells and raster cells use their located physical region.
        box = union([v[1] for v in token.chars]) if token.chars and token.native==token.text else token.box
    result = dict(row=row,col=col,text=text,row_role=role,source_col=source_col,
                  source_row=row,raw_text=raw,source_bbox=geometry.points(box) if box else [])
    if token:
        result['source_token_ids'] = token.id.split('+')
        result['source_readings'] = token.evidence
    if pending or (token and token.uncertain):
        result.update(input_invalid=True,input_text=raw,text=None)
    return result


def _pending_rows(rows,geometry):
    result = []
    for r,row in enumerate(rows):
        for c,t in enumerate(row):
            cell = _record(t,geometry,r,c,c,None,'unknown',pending=True)
            if r == 0:
                cell.update(table_role='unknown',source_layout_version=1)
            result.append(cell)
    return result,1


def _body_start(rows):
    candidates = []
    for i,row in enumerate(rows):
        values = [numbers(t.text) for t in row]
        if any(v and len(v)==2 for v in values) or (any(values) and len(row)>1):
            candidates.append(i)
    if not candidates:
        return None,[]
    # A numeric year in a header is not enough to claim that the body starts
    # there. The next row must present a repeated measurement position.
    for j,i in enumerate(candidates):
        row = rows[i]
        if any('±' in t.text and numbers(t.text) for t in row):
            return i,candidates[j:]
        if j+1 < len(candidates) and candidates[j+1] == i+1 and any(
                numbers(t.text) and any(numbers(s.text) and
                    min(t.box[2],s.box[2]) > max(t.box[0],s.box[0]) for s in rows[i+1])
                for t in row):
            return i,candidates[j:]
    return candidates[0],candidates


def _columns(rows,first,candidates):
    # Whole aligned readings (not individual PDF words) define the gutters.
    reference = max((rows[r] for r in candidates),
                    key=lambda row:(sum(bool(numbers(t.text) and len(numbers(t.text))==2) for t in row),
                                    len(row)))
    cuts = [(left.box[2]+right.box[0])/2 for left,right in zip(reference,reference[1:])]
    mapped = []
    for row in rows[first:]:
        slots = defaultdict(list)
        for t in row:
            slots[bisect_right(cuts,t.x)].append(t)
        mapped.append({c:_combine(items) for c,items in slots.items()})
    return reference,cuts,mapped


def _bounded_body(rows,rules,first):
    # A bottom rule followed by a prose paragraph closes the table. Intermediate
    # rules between treatments or before ANOVA do not close it.
    for k in range(first+1,len(rows)):
        prev_bottom = max(t.box[3] for t in rows[k-1])
        top = min(t.box[1] for t in rows[k])
        if not any(prev_bottom<=v<=top for v in rules):
            continue
        words = ' '.join(t.text for t in rows[k])
        long_line = max(t.box[2]-t.box[0] for t in rows[k]) > .53*(
            max(t.box[2] for t in rows[first])-min(t.box[0] for t in rows[first]))
        if (_NOTE.match(words) or ((long_line or len(words.split())>=7) and
                not any(numbers(t.text) or _MARK.fullmatch(t.text) for t in rows[k]))):
            return rows[:k], ' '.join(t.text for row in rows[k:] for t in row)
    return rows,''


def _headers(rows,first,reference,cuts,rules):
    headings = defaultdict(list)
    start_y = min(t.box[1] for t in rows[first])
    pre_rules = [y for y in rules if y<start_y]
    top = pre_rules[-2] if len(pre_rules)>=2 else -1
    header_rows = [row for row in rows[:first] if max(t.box[3] for t in row)>top]
    for k,row in enumerate(header_rows):
        # Caption sentences can span the entire table. Their content governs
        # uncertainty only when a numbered caption is spatially bound.
        if re.match(r'^\s*(?:Table|Tab\.|表)\s*S?\d+', ' '.join(t.text for t in row),re.I):
            headings.clear()
            continue
        if all((t.box[2]-t.box[0])>12*max(1,t.box[3]-t.box[1]) and not t.native for t in row):
            continue
        underlines = header_rows[k+1] if k+1<len(header_rows) else []
        for t in row:
            if t.review.get('role')=='note':
                continue
            if t.box[2]-t.box[0] > .65*(reference[-1].box[2]-reference[0].box[0]) and len(reference)>2:
                continue
            underline = next((s for s in underlines if not s.native and s.box[0]<=t.x<=s.box[2]
                              and s.box[2]-s.box[0]>12*max(1,s.box[3]-s.box[1])),None)
            if underline:
                for c,anchor in enumerate(reference):
                    if underline.box[0]<=anchor.x<=underline.box[2]:
                        headings[c].append(t)
            else:
                headings[bisect_right(cuts,t.x)].append(t)
    return headings


def _review_headers(rows,body,headings,reference):
    # Project a reviewed header hierarchy only when the model's source columns
    # agree with the repeated physical columns occupied by those body tokens.
    indexed = {i:t for row in rows for t in row for i in t.id.split('+')}
    by_col = defaultdict(list)
    for row in body:
        for c,t in row.items():
            if t.review and t.review['role'] in ('value','error','measurement','identifier'):
                by_col[c].append(t)
    indices = {}
    for c,group in by_col.items():
        values = {v.review['col'] for v in group}
        if len(values)==1:
            indices[c] = values.pop()
    if sorted(indices,key=indices.get)!=sorted(indices) or len(set(indices.values()))!=len(indices):
        return {}
    for c,column in indices.items():
        paths = {tuple(str(h) for h in t.review.get('header_ids',[])
                       if str(h) in indexed and indexed[str(h)].review.get('role') in ('header','unit'))
                 for t in by_col[c] if t.review.get('header_ids')}
        if len(paths)!=1:
            continue
        path = paths.pop()
        if not path:
            continue
        assigned = []
        for i in path:
            h = indexed.get(i)
            if not h or h.review.get('role') not in ('header','unit'):
                break
            r = h.review
            if not r['col']<=column<r['col']+r['colspan'] or h.box[1]>=min(t.box[1] for t in by_col[c]):
                break
            # Spanning headers may be left-aligned, but an unrelated label in
            # a different source group cannot be applied to this metric.
            children = [reference[j] for j,k in indices.items() if r['col']<=k<r['col']+r['colspan']]
            lo = min(t.box[0] for t in children)
            hi = max(t.box[2] for t in children)
            if h.box[2]<lo or h.box[0]>hi:
                break
            if h not in assigned:
                assigned.append(h)
        else:
            headings[c] = sorted(assigned,key=lambda t:(t.review['row'],t.box[1]))
    return indices


def _exclude_caption_tail(page, bounds, geometry, rows, figure_no):
    number = re.fullmatch(r'(?:Table|表)\s*(S?\d+[a-z]?)',figure_no or '',re.I)
    if page is None or not number:
        return rows
    clip = pymupdf.Rect(bounds)
    tails = []
    for block in page.get_text('dict',flags=0)['blocks']:
        lines = block.get('lines',())
        if not lines:
            continue
        first = ''.join(s['text'] for s in lines[0]['spans'])
        heading = re.match(r'^\s*(?:T\s*A\s*B\s*L\s*E|表)\s*(S?\d+[a-z]?)\b',first,re.I)
        if not heading or heading[1].casefold()!=number[1].casefold():
            continue
        for line in lines:
            box = pymupdf.Rect(line['bbox'])*page.rotation_matrix
            if box.y0+.5*box.height < clip.y0 < box.y1 and box.intersects(clip):
                tails.append(box)
    if not tails:
        return rows
    def is_fragment(token):
        rect = pymupdf.Rect(geometry.points(token.box))
        return any((rect & tail).get_area() >= .7*rect.get_area() for tail in tails)
    cleaned = [[t for t in row if not is_fragment(t)] for row in rows]
    return [row for row in cleaned if row]


def _extract_upright_table(image,page,bounds,*,ocr,reviewer,caption,figure_no,force_review,vertical_boxes):
    geometry = PageGeometry(bounds,image)
    rows,rules,mask = image_rows(image)
    if getattr(ocr,'detect',None) and raster_table(page,bounds):
        grouped = scanned_grouped_cells(image,geometry,ocr,page.number+1 if page is not None else 1)
        if grouped:
            return grouped,1
    if vertical_boxes:
        rows = merge_vertical_tokens(rows,vertical_boxes)
    if not rows:
        return [],1
    bind_native(page,geometry,rows)
    read_tokens(image,page,geometry,rows,mask,ocr)
    rows = _exclude_caption_tail(page,bounds,geometry,rows,figure_no)
    check_raster_labels(image,mask,[t for row in rows for t in row],ocr)
    first,candidates = _body_start(rows)
    issues = [f'{t.id} 核对原文与单元格归属' for row in rows for t in row if t.uncertain]
    if first is None:
        issues.append('无法从重复行确认测量列')
    elif reviewer:
        bounded,_ = _bounded_body(rows,rules,first)
        observed = [i for i in candidates if i<len(bounded)]
        anchors,cuts,mapped = _columns(bounded,first,observed)
        upper = _headers(bounded,first,anchors,cuts,rules)
        for c in range(len(anchors)):
            if not upper[c] and any(c in mapped[i-first] and numbers(mapped[i-first][c].text)
                                    for i in observed):
                issues.append(f'第{c+1}个原始列的表头未找到')
        if any(len(t.id.split('+'))>1 and not numbers(t.text) and '±' in t.text
               for row in mapped for t in row.values()):
            issues.append('相邻测量框的归属有歧义')
    if reviewer and (issues or force_review):
        rows = _review(rows,image,ocr,reviewer,issues or ['核对来源结构'])
        first,candidates = _body_start(rows)
    if first is None:
        return _pending_rows(rows,geometry)
    rows, footnote = _bounded_body(rows,rules,first)
    candidates = [i for i in candidates if i<len(rows)]
    reference,cuts,body = _columns(rows,first,candidates)
    headings = _headers(rows,first,reference,cuts,rules)
    reviewed_cols = _review_headers(rows,body,headings,reference)
    count = len(reference)
    labels = [_header_text(headings[c]) for c in range(count)]
    data = [body[i-first] for i in candidates]
    numeric_cols = {c for c in range(count) if not _ID.fullmatch(labels[c][0])
                    and sum(bool(numbers(row[c].text)) for row in data if c in row)
                    >= max(1,len(data)*.45)}
    for c in reviewed_cols:
        votes = {r[c].review.get('role') for r in data if c in r}
        if votes=={'identifier'} and not any(len(numbers(r[c].text) or ())==2 for r in data if c in r):
            # A numeric identifier needs an actual identifier heading.
            if c not in numeric_cols or _ID.fullmatch(labels[c][0]):
                numeric_cols.discard(c)
    if not numeric_cols:
        return _pending_rows(rows,geometry)
    ids = sorted(set(range(count))-numeric_cols)
    _identity_scan(data,ids,mask)
    # A single source heading over adjacent identifier columns is a real span.
    leading = list(range(min(numeric_cols)))
    named = [c for c in leading if headings[c]]
    id_span = 1
    if len(leading)>1 and len(named)==1:
        t = headings[named[0]][0]
        if any(t.box[0]<cut<t.box[2] for cut in cuts[:len(leading)-1]):
            id_span = len(leading)
            if named[0] != 0:
                headings[0],headings[named[0]] = headings[named[0]],[]
                labels[0],labels[named[0]] = labels[named[0]],('','')
    bound_caption = numbered_caption(page,bounds,figure_no,caption)
    types = {v.upper() for v in _STAT.findall(bound_caption+' '+footnote)}
    caption_type = types.pop() if len(types)==1 else ''
    output, structure = [],[]
    source = 0
    while source<count:
        name,unit = labels[source]
        group = headings[source]
        heading = _combine(group) if group else None
        col = len(output)
        statistic = ''
        if source in ids:
            columns = [(source,'identifier',re.sub(r'\s*×\s*','×',name))]
        else:
            inline = any(len(numbers(row[source].text) or ())==2 for row in data if source in row)
            nxt = source+1
            paired = _ERROR.fullmatch(labels[nxt][0]) if nxt<count and nxt in numeric_cols and not inline else None
            if paired and paired[1] and paired[1].casefold()!=name.casefold():
                paired = None
            statistic = paired[2].upper() if paired else caption_type if inline else ''
            title = name+(f'({flux_display_unit(unit) or unit})' if unit else '')
            columns = [(source,'value',title)]
            if inline or paired:
                columns.append((source if inline else nxt,'error',name+'-error'))
        for j,(sc,role,title) in enumerate(columns):
            h = heading if sc == source else _combine(headings[sc])
            shared_heading = _combine(headings[0]) if id_span>1 and 0<sc<id_span and not h else None
            record = _record(h,geometry,0,col+j,sc,title,'header',
                             pending=not title and role!='identifier',
                             box=shared_heading.box if shared_heading else None)
            record.update(table_role=role,source_layout_version=1,source_unit=labels[sc][1] or unit)
            if not any(headings.values()):
                record['source_header_absent'] = True
            if h and any(t.review for t in headings[sc]):
                record['source_header_structure'] = [
                    {k:t.review[k] for k in ('row','col','rowspan','colspan','role')}
                    for t in headings[sc] if t.review]
            if col+j == 0 and id_span>1:
                record['colspan'] = id_span
            if role in ('value','error'):
                record['pair_id'] = f'v{col}'
                if statistic:
                    record['statistic_type'] = statistic
            output.append(record)
        structure.append((col,columns))
        source = columns[-1][0]+1
    previous_ids = {}
    identifier_rows = {}
    stat_block = False
    observed_ids = set()
    stat_cols = {c for c in numeric_cols if _P_HEADER.fullmatch(labels[c][0].strip())}
    for r,row in enumerate(body,1):
        physical = rows[first+r-1]
        y0,y1 = min(t.box[1] for t in physical),max(t.box[3] for t in physical)
        observations = [row[c] for c in sorted(numeric_cols) if c in row]
        marks = {t.id:mark_shape(mask,t.box) for t in observations}
        stat_name = ' '.join(row[c].text for c in ids if c in row)
        stat_label = bool(_STAT_LABEL.search(stat_name) or _P_HEADER.fullmatch(stat_name.strip()))
        symbols_only = bool(observations) and all(_MARK.fullmatch(t.text) or marks[t.id] for t in observations)
        has_mark = any('*' in (marks[t.id] or t.text) or re.fullmatch(r'n\.?s\.?',t.text,re.I)
                       for t in observations)
        if any(_NOTE.match(t.text) for t in physical):
            continue
        divider = r>1 and any(max(t.box[3] for t in rows[first+r-2]) <= line < y0 for line in rules)
        identity = tuple(row[c].text if c in row else '' for c in ids)
        paired_measure = any(len(numbers(t.text) or ()) == 2 for t in observations)
        restarted = (paired_measure or (divider and identity in observed_ids) or
                     re.fullmatch(r'(?:measurements?|observations?|测量值|观测值)',stat_name.strip(),re.I))
        statistic_row = stat_label or (stat_block and not restarted) or (symbols_only and has_mark)
        reviewed_stats = any(t.review.get('role')=='statistic' for t in observations)
        if reviewed_stats and not statistic_row and not paired_measure and not stat_cols:
            # An unsupported structure proposal must not turn scalar measurements
            # into probabilities, or pass them through a measurement conversion.
            for t in observations:
                t.uncertain = True
        if stat_block and divider and not stat_label and not restarted and not symbols_only:
            for t in observations:
                t.uncertain = True
        if not statistic_row and any(identity):
            observed_ids.add(identity)
        if divider or stat_block != statistic_row:
            previous_ids.clear()
            identifier_rows.clear()
        stat_block = statistic_row
        for c in ids:
            if c in row:
                previous_ids[c] = row[c]
                identifier_rows[str(c)] = r
        bindings = [previous_ids[c].text if c in previous_ids else '' for c in ids]
        pending_ids = [c for c,t in previous_ids.items() if t.uncertain]
        for col,columns in structure:
            source = columns[0][0]
            for j,(sc,kind,title) in enumerate(columns):
                token = row.get(sc)
                blank_box = (cuts[sc-1] if sc else 0,y0,
                             cuts[sc] if sc<len(cuts) else geometry.w,y1)
                pending = False
                is_statistic = statistic_row or sc in stat_cols
                role = 'statistic' if is_statistic else 'observation'
                if kind=='identifier':
                    value = re.sub(r'\s*×\s*','×',token.text) if token else None
                elif is_statistic:
                    value = None
                    if j and sc==source:
                        token = None
                    if token:
                        reading = numbers(token.text)
                        limit = _STAT_LIMIT.fullmatch(token.text.strip())
                        if reading and len(reading)==1:
                            value = reading[0]
                        elif limit:
                            value = token.text
                        elif _MARK.fullmatch(token.text):
                            value = token.text
                        elif marks.get(token.id):
                            value = marks[token.id]
                        pending = value is None
                        if (sc in stat_cols or _P_HEADER.fullmatch(stat_name.strip())) and (
                                reading and len(reading)==1 or limit):
                            p = reading[0] if reading else float(limit[1].replace('−','-'))
                            pending = not 0 <= p <= 1
                        if marks.get(token.id) and marks[token.id]==value:
                            token.uncertain = False
                            token.evidence.append(dict(source='statistic_glyph_shape',text=value))
                            token.text = value
                else:
                    values = numbers(token.text) if token else None
                    index = j if sc==source else 0
                    value = values[index] if values and index<len(values) else None
                    pending = token is not None and value is None
                record = _record(token,geometry,r,col+j,sc,value,role,pending=pending,box=blank_box)
                record['cell_role'] = kind
                if token and token.review:
                    record['source_review_role'] = token.review['role']
                    record['source_header_ids'] = token.review['header_ids']
                record['source_identifiers'] = list(bindings)
                record['identifier_source_rows'] = dict(identifier_rows)
                if pending_ids and kind!='identifier':
                    record['pending_identifier_cols'] = pending_ids
                if kind != 'identifier':
                    record['pair_id'] = f'v{col}'
                if is_statistic and not j and len(columns)>1 and columns[1][0]==source:
                    record['colspan'] = len(columns)
                output.append(record)
    return output,1


def extract_source_table(image,page,bounds,*,ocr,reviewer=None,caption='',figure_no='',force_review=False):
    """Choose one reading orientation and map every result back to the source crop."""
    from .parenthesized import printed_paired_cells, verify_paired_readings
    paired = printed_paired_cells(page,bounds,figure_no)
    if paired:
        verify_paired_readings(image,bounds,paired,ocr)
        return paired,1
    grouped = printed_grouped_cells(page,bounds)
    if grouped:
        verify_grouped_readings(image,bounds,grouped,ocr)
        return grouped,1
    height,width = image.shape[:2]
    geometry = PageGeometry(bounds,image)
    turns,word_boxes = native_turns(page,bounds)
    vertical = [geometry.pixels(b) for b in word_boxes]
    if turns is None:
        estimate = getattr(ocr,'table_orientation',None)
        turns,vertical = estimate(image) if estimate else (0,[])
    pending = turns is None
    turns = turns or 0
    upright = np.ascontiguousarray(np.rot90(image,turns)) if turns else image
    H,W = upright.shape[:2]
    vertical = [orient_box(b,width,height,turns) for b in vertical]
    vertical = [(max(0,x),max(0,y),min(W,X),min(H,Y)) for x,y,X,Y in vertical]
    opts = dict(ocr=ocr,reviewer=reviewer,caption=caption,figure_no=figure_no,
                force_review=force_review,vertical_boxes=vertical)
    if turns and page is not None:
        # Preserve the embedded PDF glyphs, layer visibility and existing page rotation.
        with pymupdf.open() as copy:
            copy.insert_pdf(page.parent,from_page=page.number,to_page=page.number)
            oriented_page = copy[0]
            clip = pymupdf.Rect(bounds)*page.derotation_matrix
            oriented_page.set_rotation((page.rotation-90*turns)%360)
            oriented_bounds = tuple(clip*oriented_page.rotation_matrix)
            cells,headers = _extract_upright_table(upright,oriented_page,oriented_bounds,**opts)
    else:
        oriented_bounds = (0,0,W,H) if turns else bounds
        cells,headers = _extract_upright_table(upright,page,oriented_bounds,**opts)
    if turns:
        corrected = PageGeometry(oriented_bounds,upright)
        for cell in cells:
            if cell.get('source_bbox'):
                box = corrected.pixels(cell['source_bbox'])
                cell['source_bbox'] = geometry.points(orient_box(box,W,H,-turns))
            cell['source_rotation_ccw'] = turns*90
    if pending:
        for cell in cells:
            if cell.get('text') is not None or cell.get('raw_text'):
                cell.setdefault('input_text',cell.get('raw_text') or str(cell['text']))
                cell.update(input_invalid=True,text=None,orientation_uncertain=True)
    if page is not None:
        for cell in cells:
            cell['source_page'] = page.number+1
            if 'source_key' in cell and cell.get('source_bbox'):
                cell['source_key'] = f'p{page.number+1}:' + ','.join(f'{v:.2f}' for v in cell['source_bbox'])
    return cells,headers
