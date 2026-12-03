"""Validate model-proposed topology against the submitted source rectangles."""
import json
import math
from html import escape

import cv2

from app.vlm.prompt_loader import load_prompt
from app.vlm.runtime import vlm_call


_ROLES = {'header', 'unit', 'identifier', 'measurement', 'value', 'error',
          'statistic', 'note', 'unknown'}
_FIELDS = {'token_ids', 'row', 'col', 'rowspan', 'colspan', 'role', 'header_ids'}


def _rect(values, width, height):
    if not isinstance(values, (list, tuple)) or len(values) != 4:
        raise ValueError('缺少原框')
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in values):
        raise ValueError('原框坐标无效')
    x0, y0, x1, y1 = values
    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
        raise ValueError('原框超出选区')
    return list(values)


def _ids(values, source):
    if not isinstance(values, list) or any(type(v) not in (str, int) for v in values):
        raise ValueError('框编号无效')
    ids = [str(v) for v in values]
    if len(ids) != len(set(ids)) or any(key not in source for key in ids):
        raise ValueError('原文无此唯一编号')
    return ids


def _span(cell, start, length):
    first, count = cell.get(start), cell.get(length, 1)
    if type(first) is not int or type(count) is not int or first < 0 or count < 1:
        raise ValueError('单元格位置无效')
    return first, first + count


def _overlap(a, b):
    return max(a[0], b[0]) < min(a[1], b[1])


def ruling_ids(image, tokens):
    """A thin continuous printed rule carries no characters to assign to a cell."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    rules = set()
    for token in tokens:
        if token.get('text', '').strip():
            continue
        x0, y0, x1, y1 = map(round, token['bbox'])
        crop = gray[y0:y1, x0:x1]
        if crop.size and crop.shape[1] >= 12*crop.shape[0] and (crop < 180).mean() >= .75:
            rules.add(str(token['id']))
    return rules


def _validate(data, source, width, height, *, ruling_tokens=()):
    if not isinstance(data, dict) or set(data) - {'cells', 'rereads'}:
        return None
    cells, rereads, owners, geometry = [], [], {}, []
    for raw in data.get('cells', []):
        if not isinstance(raw, dict) or set(raw) - _FIELDS or raw.get('role') not in _ROLES:
            return None
        ids = _ids(raw.get('token_ids'), source)
        if not ids or any(key in owners for key in ids):
            return None
        rows, cols = _span(raw, 'row', 'rowspan'), _span(raw, 'col', 'colspan')
        if max(rows[1], cols[1]) > len(source):
            return None
        boxes = [source[key] for key in ids]
        x = (min(b[0] for b in boxes), max(b[2] for b in boxes))
        y = (min(b[1] for b in boxes), max(b[3] for b in boxes))
        if len(ids) > 1 and any(other not in ids and x[0] < (b[0]+b[2])/2 < x[1]
                                and y[0] < (b[1]+b[3])/2 < y[1] for other,b in source.items()):
            return None
        for other_rows, other_cols, ox, oy in geometry:
            if _overlap(rows, other_rows):
                if (_overlap(cols, other_cols) or (cols[1] <= other_cols[0] and x[0] >= ox[1])
                        or (other_cols[1] <= cols[0] and ox[0] >= x[1])):
                    return None
            if _overlap(cols, other_cols) and (
                    (rows[1] <= other_rows[0] and y[0] >= oy[1])
                    or (other_rows[1] <= rows[0] and oy[0] >= y[1])):
                return None
        geometry.append((rows, cols, x, y))
        cell = dict(row=rows[0], col=cols[0], rowspan=rows[1]-rows[0], colspan=cols[1]-cols[0],
                    role=raw['role'], token_ids=ids, header_ids=_ids(raw.get('header_ids', []), source))
        cells.append(cell)
        owners.update((key, cell) for key in ids)
    for cell in cells:
        for key in cell['header_ids']:
            if key not in owners:
                return None
            parent = owners[key]
            if parent is cell or parent['role'] not in ('header', 'unit', 'identifier'):
                return None
            above = parent['row'] < cell['row'] and _overlap(
                _span(cell, 'col', 'colspan'), _span(parent, 'col', 'colspan'))
            beside = parent['col'] < cell['col'] and _overlap(
                _span(cell, 'row', 'rowspan'), _span(parent, 'row', 'rowspan'))
            if not (above or beside):
                return None
    requested = set()
    for raw in data.get('rereads', []):
        if not isinstance(raw, dict) or set(raw) != {'token_id', 'bbox'}:
            return None
        key, = _ids([raw['token_id']], source)
        box = _rect(raw['bbox'], width, height)
        centers = {other for other, (x0, y0, x1, y1) in source.items()
                   if box[0] <= (x0+x1)/2 <= box[2] and box[1] <= (y0+y1)/2 <= box[3]}
        if centers != {key} or key in requested:
            return None
        requested.add(key)
        rereads.append(dict(token_id=key, bbox=box))
    if cells and not (source.keys() - owners.keys()) <= (set(ruling_tokens) & requested):
        return None
    return dict(cells=cells, rereads=rereads) if cells or rereads else None


def prepare_review(image, tokens, issues):
    """Freeze the coordinate frame, numbered image and source ID lookup together."""
    height, width = image.shape[:2]
    marked = image.copy()
    index, source = [], {}
    for number, token in enumerate(tokens, 1):
        key = str(token['id'])
        if not key or key in source:
            return None
        bbox = _rect(list(token['bbox']), width, height)
        source[key] = bbox
        index.append(dict(mark=number, id=key, bbox=bbox, text=token['text']))
        x0, y0, x1, y1 = map(round, bbox)
        cv2.rectangle(marked, (x0, y0), (x1, y1), (200, 100, 0), 1)
        cv2.putText(marked, str(number), (x0, max(9, y0-2)), cv2.FONT_HERSHEY_SIMPLEX,
                    .35, (160, 55, 0), 1, cv2.LINE_AA)
    ok, png = cv2.imencode('.png', marked)
    if not ok:
        return None
    template, version = load_prompt('表格结构复核.md')
    evidence = dict(width=width, height=height, issues=issues, tokens=index)
    prompt = template.replace('{table_evidence}', escape(json.dumps(evidence, ensure_ascii=False)))
    return prompt, version, png.tobytes(), source


def review_structure(image, tokens, issues, llm_cfg):
    """Return verified IDs and spans. The calling extractor reads the source pixels."""
    if not llm_cfg or not llm_cfg.get('enabled', True) or not tokens:
        return None
    prepared = prepare_review(image, tokens, issues)
    if prepared is None:
        return None
    prompt, version, png, source = prepared
    answer = vlm_call('TableStructure-review', prompt, version, png, llm_cfg,
                      project_cache=None, thinking='disabled')
    try:
        return _validate(answer, source, image.shape[1], image.shape[0], ruling_tokens=ruling_ids(image, tokens))
    except (TypeError, KeyError, ValueError):
        return None
