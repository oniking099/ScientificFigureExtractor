"""Read-only evidence for user-entered chart conditions and error notation."""
from difflib import SequenceMatcher
import re

import pymupdf

_DOSE = re.compile(r'(?<!\d)(\d+(?:\.\d+)?)\s*(ppm|ppb)\b', re.I)
_ELEMENT = re.compile(r'([A-Z]{1,2})(\d+)')
_COUNT = re.compile(r'\b([\w-]+)\s*:\s*n\s*=\s*(\d+)\b', re.I)
_KIND = re.compile(r'(?:±|\bplus or minus)\s*(standard\s+(?:error|deviation)|S\.?[DE]\.?M?)(?![a-z])',re.I)


def _text(value):
    return ' '.join(str(value or '').replace('¼','=').split())


def _error_kind(caption):
    kinds = set()
    for token in _KIND.findall(caption):
        name = token.upper().replace('.','')
        kinds.add({'STANDARD ERROR':'SE','STANDARD DEVIATION':'SD'}.get(name,name))
    return kinds.pop() if len(kinds)==1 else ''


def chart_error_type(target, point=None, panel=None, series=None):
    prior = ''
    if point is not None:
        prior = str(point.extra.get('error_type') or '').strip()
        if point.extra.get('manual_error_type') or 'error_type' in point.extra.get('manual_fields',()):
            return prior if prior.casefold()!='unknown' else ''
    if panel and series:
        from .figure_schema import scoped_metadata_value
        scoped = scoped_metadata_value(target,panel.panel_id,series.series_id,'error_type',None)
        if scoped:
            return scoped if scoped!='Unknown' else ''
    evidence = getattr(target,'_printed_conditions',{})
    caption = evidence.get('caption') if evidence.get('saved_caption')==target.caption else target.caption
    return _error_kind(caption or '') or (prior if prior.casefold()!='unknown' else '')


def _full_caption(target, pages):
    caption = _text(target.caption)
    prefix = re.sub(r'\s+\d{3,4}$','',caption)
    if len(prefix)<35 or prefix==caption or len(caption)>180:
        return caption
    candidates = set()
    for text in pages:
        # Manuscript line numbers appear on every line, including the caption number.
        clean = re.sub(r'(?m)^\s*\d{3,4}[ \t]+','',text)
        for m in re.finditer(r'(?im)^\s*(?:fig(?:ure)?\.?|图)\s*S?\d+\b',clean):
            part = clean[m.start():]
            end = re.search(r'(?im)\n\s*(?:fig(?:ure)?\.?|table|图|表)\s*S?\d+\b',part.lstrip())
            normalized = _text(part.lstrip()[:end.start()] if end else part)
            if normalized.startswith(prefix) and len(normalized)>len(caption) and len(normalized)<3500:
                candidates.add(normalized)
    return candidates.pop() if len(candidates)==1 else caption


def prepare_printed_conditions(project):
    charts = [t for t in project.targets if t.kind!='table' and t.panels and
              getattr(t,'_printed_conditions',{}).get('saved_caption')!=t.caption]
    if not charts:
        return
    pages = []
    needs_pages = any(re.search(r'\s\d{3,4}$',t.caption or '') or any(
        _DOSE.fullmatch(str(level)) for factor in (t.figure_schema.experiment_factors if t.figure_schema else ())
        for level in factor.get('levels',())) for t in charts)
    payload = project.rendered_pdf_bytes or project.source_document_bytes
    if needs_pages and payload and b'%PDF-' in payload[:1024]:
        with pymupdf.open(stream=payload,filetype='pdf') as doc:
            pages = [p.get_text(sort=True) for p in doc]
    for t in charts:
        caption = _full_caption(t,pages)
        vocabulary = set()
        doses = set()
        for factor in t.figure_schema.experiment_factors if t.figure_schema else ():
            for level in factor.get('levels',()):
                if not isinstance(level,str):
                    continue
                match = _DOSE.fullmatch(level)
                if match:
                    pattern = rf'(?<![.\d]){re.escape(match[1])}\s*{match[2]}\b'
                    if any(re.search(pattern,p,re.I) for p in pages):
                        doses.add((match[1],match[2].lower()))
                elif len(level)>=4 and re.search(r'\b'+re.escape(level)+r'\b',caption,re.I):
                    vocabulary.add(level)
        species = re.findall(r'\b([A-Z][a-z-]+\s+[a-z][a-z-]+)\s*\(\s*[a-z]\s*,\s*[a-z]',caption)
        vocabulary.update(species)
        vocabulary.update(re.findall(r'\b(V[a-z]*max|Jmax)\b',caption))
        elements = {}
        for elem,digit in _ELEMENT.findall(caption):
            elements.setdefault(elem,set()).add(digit)
        units = re.findall(r'\bn\s*=\s*(\d+)\s+(blocks?|plots?|chambers?|plants?|seedlings?)\b', caption,re.I)
        t._printed_conditions = dict(caption=caption,saved_caption=t.caption,doses=doses,sample_units=units,
                                     vocabulary=vocabulary,counts=dict(_COUNT.findall(caption)),
                                     elements={k:v for k,v in elements.items() if len(v)>=2})


def point_conflicts(target,panel,series,point):
    evidence = getattr(target,'_printed_conditions',{})
    if not evidence or evidence.get('saved_caption')!=target.caption:
        return []
    from app.io.paper_sheet import is_leaf_header
    from .category_axis import displayed_x
    extra = point.extra
    manual = extra.get('table_values',{})
    values = {k:str(v).strip() for k,v in manual.items() if v is not None and str(v).strip()}
    x = displayed_x(panel.group('x'),point)
    if isinstance(x,str) and x and not extra.get('table_draft'):
        values.setdefault('x_value',x)
    columns = {c['id']:c.get('name','') for c in panel.point_table.get('custom_columns',())}
    columns.update(panel.point_table.get('headers',{}))
    conflicts = []
    known_words = evidence['vocabulary']
    for field,text in values.items():
        if is_leaf_header(columns.get(field,'')):
            matches = {evidence['counts'][v] for v in values.values() if v in evidence['counts']}
            if len(matches)==1 and text.isdigit():
                expected = matches.pop()
                if int(text)!=int(expected):
                    reason = next(v for v in values.values() if evidence['counts'].get(v)==expected)
                    conflicts.append((field,f'原图注 {reason}: n={expected}，当前为 {text}'))
            for count,unit in evidence['sample_units']:
                if str(count)==text:
                    conflicts.append((field,f'原图注 n={count} {unit}，请核对样本单位是否适用于 n(leaves)'))
            continue
        for num,unit in _DOSE.findall(text):
            choices = {u for v,u in evidence['doses'] if v==num}
            if len(choices)==1 and unit.lower() not in choices:
                conflicts.append((field,f'原文及图例为 {num} {next(iter(choices))}，当前为 {text}'))
        if re.fullmatch(r'(?:[A-Z]{1,2}\d+){2,}',text):
            for elem,digit in _ELEMENT.findall(text):
                alternatives = evidence['elements'].get(elem,set())
                fits = [v for v in alternatives if v.startswith(digit)]
                if digit not in alternatives and len(fits)==1:
                    conflicts.append((field,f'原图注剂量 {elem}{fits[0]}，当前为 {text}'))
        words = [text] if len(text.split())<=2 else []
        words.extend(w for w in text.split() if w.startswith('V') and w not in words)
        for word in words:
            if len(word)<4 or word.casefold() in evidence['caption'].casefold() or word in known_words:
                continue
            near = [v for v in known_words if len(v)>=4 and v[0].casefold()==word[0].casefold()
                    and SequenceMatcher(None,v.casefold(),word.casefold()).ratio()>=.72]
            if len(near)==1:
                conflicts.append((field,f'原图注拼写 {near[0]}，当前为 {word}，请核对'))
    return conflicts


def repeated_condition_header(target,panel):
    """Suggest a source description only when the paper defines the exact X-label span."""
    from .point_table import treatment_header
    from .metric_units import x_axis_heading
    headings = panel.point_table.get('headers',{})
    series = treatment_header(headings.get('series','treatment'))
    xname = headings.get('x_value') or x_axis_heading(target,panel)
    x = panel.group('x')
    if (not x or x.model_type!='category' or xname.casefold()!=series.casefold() or len(x.ticks)<2):
        return ''
    ticks = sorted((t for t in x.ticks if t.pixel is not None),key=lambda t:t.pixel)
    if len(ticks)<2 or not ticks[0].text or not ticks[-1].text:
        return ''
    pattern = (r'(?<!\w)'+re.escape(ticks[0].text)+r'\s*[–—-]\s*'+re.escape(ticks[-1].text)
               +r'\s*:\s*([^.;]{2,90})')
    match = re.search(pattern,target.caption or '',re.I)
    if not match:
        return ''
    return f'系列列和 X 列都叫 {xname}。原图注写明 {match[0]}，可在取点表核对 X 列名。'


def prepare_point_origins(project):
    """Index accepted algorithm events by immutable point ID, never by row order."""
    owners = {p.point_id:t for t in project.targets for a in t.panels for s in a.series
              for p in s.points if p.source=='auto'}
    for target in project.targets:
        target._first_detected_points = {}
    def visit(value,seq):
        if isinstance(value,list):
            for child in value:
                visit(child,seq)
        elif isinstance(value,dict):
            target = owners.get(value.get('point_id'))
            if target and 'pixel_x' in value and 'pixel_y' in value:
                target._first_detected_points.setdefault(value['point_id'],(seq,value['pixel_x'],value['pixel_y']))
            else:
                for field in ('targets','panels','series','points'):
                    if field in value:
                        visit(value[field],seq)
    for event in project.operation_history.get('events',()):
        if (event.get('actor')=='algorithm' and event['action'] in
                ('analysis.complete','analysis.panel.extract','analysis.panel.extract_range')
                and not str(event.get('details',{}).get('outcome','')).startswith('discard')):
            for change in event.get('changes',()):
                visit(change.get('after'),event['seq'])


def cell_evidence(target,panel,series,point):
    hints = dict(point_conflicts(target,panel,series,point))
    kind = chart_error_type(target,point,panel,series)
    if kind and point.error is not None:
        hints['error']=f'误差类型：{kind}'
    origin = getattr(target,'_first_detected_points',{}).get(point.point_id)
    if origin and (point.pixel_x,point.pixel_y)!=origin[1:]:
        prefix = '人工修订后' if set(point.extra.get('manual_fields',())) & {'x_value','y_value'} else '当前'
        hints['y_value'] = (f'第 {origin[0]} 步自动位置 ({origin[1]:.1f}, {origin[2]:.1f})，'
                            f'{prefix}位置 ({point.pixel_x:.1f}, {point.pixel_y:.1f})')
    return hints
