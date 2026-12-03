"""Recover data baselines in tables with one parameter label spanning treatments."""
from collections import defaultdict
from dataclasses import dataclass
from statistics import median
import math
import re

import pymupdf
import numpy as np

from .orientation import native_turns, orient_box
from .source_geometry import PageGeometry, padded, union
from .source_reading import normalized, numbers


_PARAMETER = re.compile(r'parameters?|traits?|metrics?|variables?|指标|参数|变量', re.I)
_CONDITION = re.compile(r'treatments?|groups?|conditions?|cultivars?|genotypes?|处理|组别|品种', re.I)
_MEAN = re.compile(r'means?|averages?|均值|平均值', re.I)
_ERROR = re.compile(r'SD|SE|SEM|标准差|标准误', re.I)
_STATISTIC = re.compile(r'range\b.*|(?:test|[ftz])\s*statistic|p[ -]?value|'
                        r'significan(?:t|ce)|min(?:imum)?|max(?:imum)?|显著性|范围', re.I)


@dataclass
class Line:
    text: str
    box: tuple
    source: tuple
    pending: bool = False

    @property
    def x(self):
        return (self.box[0] + self.box[2]) / 2

    @property
    def y(self):
        return (self.box[1] + self.box[3]) / 2


def _printed(page, bounds, turns, *, allow_font_descent=False):
    clip = pymupdf.Rect(bounds)
    upright = pymupdf.Matrix(-90 * turns)
    lines = []
    for block in page.get_text('dict', flags=0)['blocks']:
        for line in block.get('lines', ()):
            dx, dy = line['dir']
            angle = math.atan2(dy, dx) + math.radians(page.rotation - 90 * turns)
            if math.cos(angle) < .98:
                continue
            spans = [s for s in line['spans'] if s.get('alpha', 255) and s.get('char_flags', 24) & 24]
            if not spans:
                continue
            raw = ''.join(s['text'] for s in spans).strip()
            source = pymupdf.Rect(union([s['bbox'] for s in spans])) * page.rotation_matrix
            # The last visible baseline may be inside the crop while the font's
            # bounding box descends slightly below it. Never cross a column edge.
            within = clip.contains(source)
            if allow_font_descent and clip.x0 <= source.x0 and source.x1 <= clip.x1:
                within |= (clip.y0 <= source.y0 < clip.y1 < source.y1 and
                           clip.y1 - source.y0 >= .75 * source.height)
            if raw and within:
                lines.append(Line(raw, tuple(source * upright), tuple(source)))
    return lines


def _heads(lines):
    anchors = []
    for pattern in (_PARAMETER, _CONDITION, _MEAN, _ERROR):
        matches = [line for line in lines if pattern.fullmatch(line.text)]
        if len(matches) != 1 or matches[0].pending:
            return None
        anchors.append(matches[0])
    height = median(a.box[3] - a.box[1] for a in anchors)
    center = median(a.y for a in anchors)
    if max(abs(a.y - center) for a in anchors) > height * .65:
        return None
    # Join stacked headers such as "Test / statistic" by horizontal overlap.
    headers = []
    for line in sorted((l for l in lines if abs(l.y-center) <= .8*height), key=lambda l: l.box[1]):
        matches = [i for i,h in enumerate(headers)
                   if min(h.box[2], line.box[2]) > max(h.box[0], line.box[0])]
        if len(matches) > 1:
            return None
        if matches:
            i = matches[0]
            prev = headers[i]
            headers[i] = Line(prev.text + ' ' + line.text, union([prev.box,line.box]),
                              union([prev.source,line.source]), prev.pending or line.pending)
        else:
            headers.append(line)
    headers.sort(key=lambda l:l.x)
    if not all(anchor in headers for anchor in anchors):
        return None
    if any(h not in anchors and not _STATISTIC.fullmatch(h.text) for h in headers):
        return None
    return headers, [headers.index(a) for a in anchors], height


def _cell(line, row, col, kind, value, page_no, source, pair, statistic):
    record = dict(row=row, col=col, source_row=row, source_col=col,
                  row_role='header' if row == 0 else 'statistic' if kind == 'statistic' else 'observation',
                  text=value, raw_text=line.text, source_bbox=list(line.source),
                  source_key=f'p{page_no}:' + ','.join(f'{v:.2f}' for v in line.source),
                  source_page=page_no, source_readings=[dict(source=source,text=line.text)])
    if row == 0:
        record.update(table_role=kind, source_layout_version=1)
    else:
        record['cell_role'] = kind
    if kind in ('value','error'):
        record.update(pair_id=pair,statistic_type=statistic)
    if line.pending or (value is None and line.text):
        record.update(input_invalid=True,input_text=line.text,text=None)
    return record


def _arrange(lines, page_no, source):
    layout = _heads(lines)
    if not layout:
        return None
    headers, (param,condition,mean,error), height = layout
    cols = defaultdict(list)
    for line in sorted(lines,key=lambda l:l.y):
        if line.y <= max(h.box[3] for h in headers):
            continue
        col = min(range(len(headers)),key=lambda c:abs(line.x-headers[c].x))
        cols[col].append(line)
    rows = cols[condition]
    metrics = cols[param]
    if len(rows) < 2 or not metrics or len(metrics) >= len(rows):
        return None
    if any(b.y-a.y < .65*height for a,b in zip(rows,rows[1:])):
        return None
    # Each measured baseline must have independent support in the repeated
    # columns. Keep unreadable readings in their physical cell for review.
    body = []
    for row in rows:
        cells = {condition:row}
        for c in (mean,error):
            close = [item for item in cols[c] if abs(item.y-row.y) < .5*height]
            if len(close) > 1:
                return None
            if close:
                cells[c] = close[0]
        if not any(c in cells for c in (mean,error)):
            return None
        body.append(cells)
    if any(not any(cells.get(c) is line for cells in body)
           for c in (mean,error) for line in cols[c]):
        return None
    # Midpoint between consecutive centered labels separates their physical groups.
    # Require that every derived group's center agrees with the printed stub.
    for c in [param] + [i for i in range(len(headers)) if i not in (param,condition,mean,error)]:
        labels = cols[c]
        if not labels:
            continue
        members = defaultdict(list)
        for r,line in enumerate(rows):
            idx = min(range(len(labels)),key=lambda i:abs(labels[i].y-line.y))
            members[idx].append(r)
        for i,label in enumerate(labels):
            subset = members[i]
            if not subset or abs(label.y-(rows[subset[0]].y+rows[subset[-1]].y)/2) > .65*height:
                return None
            for r in subset:
                body[r][c] = label
    kinds = {param:'identifier',condition:'identifier',mean:'value',error:'error'}
    result = []
    for r, cells in enumerate([dict(enumerate(headers)), *body]):
        for col,line in sorted(cells.items()):
            kind = kinds.get(col,'statistic')
            val = line.text
            if r and kind in ('value','error'):
                v = numbers(val)
                val = v[0] if v and len(v)==1 else None
            rec = _cell(line,r,col,kind,val,page_no,source,f'v{mean}',headers[error].text.upper())
            if r:
                rec['source_identifiers'] = [cells[param].text,cells[condition].text]
                rec['identifier_source_rows'] = {str(param):r,str(condition):r}
                if kind in ('value','error') and (cells[param].pending or cells[condition].pending):
                    rec.update(needs_review=True,input_text=line.text)
            result.append(rec)
    return result


def raster_table(page, bounds):
    """A covering scan may also carry hidden OCR or scattered watermark text."""
    if page is None:
        return True
    clip = pymupdf.Rect(bounds)
    for image in page.get_image_info():
        box = pymupdf.Rect(image['bbox']) * page.rotation_matrix
        if (box & clip).get_area() >= .8 * clip.get_area():
            return True
    return False


def printed_grouped_cells(page, bounds):
    if page is None:
        return None
    turns, _ = native_turns(page,bounds)
    if turns is None:
        return None
    cells = _arrange(_printed(page,bounds,turns),page.number+1,'visible_pdf_text')
    if cells and raster_table(page,bounds):
        return None
    if cells and turns:
        for cell in cells:
            cell['source_rotation_ccw'] = turns*90
    return cells


def _measurement_cells(cells):
    return [c for c in cells if c.get('cell_role') in ('value','error')]


def _compare_printed(cell, reading):
    cell['source_readings'].append(reading)
    printed = numbers(cell['raw_text'])
    alternate = numbers(str(reading.get('text') or ''))
    if printed and alternate and printed != alternate:
        cell.update(input_invalid=True, needs_review=True, text=None, input_text=cell['raw_text'])


def verify_grouped_readings(image, bounds, cells, ocr):
    """Batch independent crops in the same upright orientation as the printed text."""
    if not ocr or not cells:
        return
    turns = cells[0].get('source_rotation_ccw',0) // 90
    geometry = PageGeometry(bounds,image)
    upright = np.ascontiguousarray(np.rot90(image,turns)) if turns else image
    h,w = upright.shape[:2]
    entries = _measurement_cells(cells)
    boxes = [padded(orient_box(geometry.pixels(c['source_bbox']),geometry.w,geometry.h,turns),
                    h,w,.12) for c in entries]
    for cell, reading in zip(entries,ocr.read_cells(upright,boxes)):
        _compare_printed(cell,dict(source='ocr',text=reading.get('text',''),
                                   confidence=reading.get('confidence',0)))


def _reuse_grouped_readings(cells, saved_cells):
    """Old per-line recognitions are in reading order within a single original box."""
    entries = _measurement_cells(cells)
    verified = set()
    for saved in saved_cells:
        stored = [r for r in saved.get('source_readings',()) if r.get('source') == 'ocr']
        if not stored or not saved.get('source_bbox'):
            continue
        rect = pymupdf.Rect(saved['source_bbox'])
        group = []
        for cell in entries:
            a,b,c,d = cell['source_bbox']
            if rect.contains(pymupdf.Point((a+c)/2,(b+d)/2)):
                group.append(cell)
        group.sort(key=lambda cell:cell['row'])
        originals = saved.get('raw_text','').splitlines()
        if (len(group) != len(stored) or len({c['col'] for c in group}) != 1
                or [normalized(c['raw_text']) for c in group] != [normalized(s) for s in originals]):
            continue
        for cell,reading in zip(group,stored):
            _compare_printed(cell,dict(reading,source='saved_ocr',source_row=saved['row'],
                                       source_col=saved['col']))
            verified.add(cell['source_key'])
    return [c for c in entries if c['source_key'] not in verified]


def scanned_grouped_cells(image, geometry, ocr, page_no):
    if not ocr:
        return None
    detected = ocr.detect(image)
    lines = [Line(item['text'].strip(),tuple(item['bbox']),tuple(geometry.points(item['bbox'])),
                  item.get('confidence',0) < .85) for item in detected if item.get('text','').strip()]
    if not _heads(lines):
        return None
    reads = ocr.read_cells(image,[line.box for line in lines])
    for i,line in enumerate(lines):
        line.pending |= (i >= len(reads) or normalized(reads[i]['text']) != normalized(line.text)
                         or reads[i].get('confidence',0) < .85)
    return _arrange(lines,page_no,'ocr_detection')


def recover_grouped_cells(project, target):
    """Reread only an unchanged, verifiably automatic multi-line table snapshot."""
    cells = target.table_cells
    if (target.kind != 'table' or target.extraction_mode == 'manual' or target.empty_table_rows
            or target.merged_into or target.continue_table_from or not cells
            or not any('\n' in c.get('raw_text','') for c in cells)
            or any(c.get('manual_edit') or c.get('manual_identifiers') for c in cells)):
        return None
    state = None
    for event in project.operation_history.get('events',()):
        details = event.get('details') or {}
        if details.get('target_id') != target.target_id:
            continue
        if event.get('action') == 'analysis.complete':
            state = details.get('automatic_result') or {}
    # Compare the effective source grid after undo/redo. Output-only edits also
    # have table.* history entries, but never change these source cells. A live
    # clear or deletion differs from the original snapshot and stays in force.
    if (not state or state.get('table_cells') != cells or state.get('page_no') != target.page_no
            or state.get('table_header_rows') != target.table_header_rows
            or tuple(state.get('bbox_pt') or ()) != tuple(target.bbox_pt)):
        return None
    payload = project.rendered_pdf_bytes or project.source_document_bytes
    if not payload:
        return None
    try:
        with pymupdf.open(stream=payload,filetype='pdf') as pdf:
            page = pdf[target.page_no-1]
            bounds = pymupdf.Rect(target.bbox_pt) & page.rect
            printed = printed_grouped_cells(page,bounds)
            if printed:
                missing = _reuse_grouped_readings(printed,cells)
                if missing:
                    from app.io.document import _pixmap_to_bgr
                    from .scientific_ocr import get_table_ocr

                    image = _pixmap_to_bgr(page.get_pixmap(clip=bounds,dpi=round(target.analysis_dpi)))
                    verify_grouped_readings(image,bounds,missing,get_table_ocr())
                return printed
            if bounds.is_empty:
                return None
            headings = [str(c.get('raw_text') or '').strip() for c in cells
                        if c['row'] < target.table_header_rows]
            if not all(any(pattern.fullmatch(h) for h in headings)
                       for pattern in (_PARAMETER,_CONDITION,_MEAN,_ERROR)):
                return None
            if not raster_table(page,bounds):
                return None
            from app.io.document import _pixmap_to_bgr
            from .scientific_ocr import get_table_ocr
            from .source_extraction import extract_source_table

            image = _pixmap_to_bgr(page.get_pixmap(clip=bounds,dpi=round(target.analysis_dpi)))
            reread, _ = extract_source_table(image,page,tuple(bounds),ocr=get_table_ocr())
            return reread if reread and all('source_key' in c for c in reread) else None
    except (ValueError,RuntimeError,IndexError):
        return None
