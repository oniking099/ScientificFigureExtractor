"""Verify a continued table's printed columns before appending its rows."""
from collections import defaultdict
from copy import deepcopy
import math
import re
from statistics import median
import unicodedata

from .numeric_export import parse_measurement_value


def continuation_root(previous, target):
    """Find the unique visible root for the printed table number."""
    def number(item):
        match = re.fullmatch(r'(?:(?:table|tab|表)\.?\s*)?(S?\d+[a-z]?)', item.figure_no.strip(), re.I)
        return match[1].casefold() if match else None

    key = number(target)
    tables = {item.target_id: item for item in previous if item.kind == 'table' and item.target_id != target.target_id}
    matches = [item for item in tables.values() if key and number(item) == key]
    if not matches:
        return None, '未找到同号主表，本段作为独立表格保留。'
    roots = {}
    for item in matches:
        seen = set()
        while item.merged_into and item.target_id not in seen:
            seen.add(item.target_id)
            item = tables.get(item.merged_into)
            if item is None:
                break
        if item is None or item.merged_into or number(item) != key:
            return None, '同号续段的主表无法核实，本段作为独立表格保留。'
        roots[item.target_id] = item
    if len(roots) != 1:
        return None, '同号主表不唯一，本段作为独立表格保留。'
    root = next(iter(roots.values()))
    if not root.table_cells:
        return None, '同号主表没有可接续的单元格，本段作为独立表格保留。'
    return root, ''


def _norm(text):
    return ''.join(unicodedata.normalize('NFKC', str(text or '')).split())


def _measure(text):
    try:
        return all(parse_measurement_value(v.strip()) is not None for v in str(text).split('±'))
    except (TypeError,ValueError,OverflowError):
        return False


def _same_bands(main, cont):
    """Absolute page positions must be close relative to the adjacent column separation."""
    if set(main)!=set(cont) or not main:
        return False
    ordered = sorted(main,key=lambda c:main[c][0])
    if ordered!=sorted(cont,key=lambda c:cont[c][0]):
        return False
    for i,c in enumerate(ordered):
        center,width = main[c]
        other,other_width = cont[c]
        neighbors = [abs(main[c][0]-main[ordered[k]][0]) for k in (i-1,i+1) if 0<=k<len(ordered)]
        if not neighbors and min(width,other_width)<=0:
            return False
        tolerance = .32*min(neighbors) if neighbors else .3*min(width,other_width)
        if tolerance<=0 or abs(center-other)>tolerance:
            return False
    return True


def _bands(cells, headers):
    spans = defaultdict(list)
    for cell in cells:
        if cell['row']<headers or cell.get('row_role') not in (None,'observation'):
            continue
        source_col = cell.get('source_col',cell['col'])
        if 'source_bbox' in cell:
            bbox = cell['source_bbox']
            if not cell.get('raw_text') or len(bbox)!=4:
                continue
            turns = cell.get('source_rotation_ccw',0)
            a,b = (bbox[1],bbox[3]) if turns%180 else (bbox[0],bbox[2])
            spans[source_col].append(((a+b)/2,b-a))
        elif isinstance(cell.get('x'),(float,int)) and math.isfinite(cell['x']):
            spans[source_col].append((cell['x'],0))
    return {c:(median(v[0] for v in boxes),median(v[1] for v in boxes)) for c,boxes in spans.items()}


def _canonical(main, cont, mh, ch):
    mhdr = sorted((c for c in main if c['row']==0),key=lambda v:v['col'])
    chdr = sorted((c for c in cont if c['row']==0),key=lambda v:v['col'])
    if (mh!=1 or ch!=1 or len(mhdr)!=len(chdr) or not mhdr
            or any(c.get('source_col') is None or c.get('table_role') not in ('value','error','identifier')
                   for c in mhdr+chdr)):
        raise ValueError('列数不一致或来源列身份不完整')
    absent = all(c.get('source_header_absent') is True for c in chdr)
    if any(c.get('input_invalid') or c.get('source_header_absent') for c in mhdr):
        raise ValueError('主段尚无已核实表头')
    if any(c.get('orientation_uncertain') for c in cont):
        raise ValueError('续段方向待核')
    if absent:
        if any(c.get('manual_edit') or ('input_text' in c and not c.get('input_invalid'))
               or c.get('display_title') for c in mhdr+chdr):
            raise ValueError('人工改名后，缺表头的续段无法确认指标')
        a,b = _bands(main,mh),_bands(cont,ch)
        if (set(a)!={c['source_col'] for c in mhdr} or not _same_bands(a,b)
                or {c.get('source_rotation_ccw',0) for c in mhdr}!={c.get('source_rotation_ccw',0) for c in chdr}):
            raise ValueError('缺表头的续段无法逐列核对原文列带')
    elif any(c.get('input_invalid') for c in chdr):
        raise ValueError('续段表头待核，无法唯一配对')

    def groups(headers):
        mapped = defaultdict(list)
        for h in headers:
            mapped[h['source_col']].append(h)
        return mapped

    main_groups,cont_groups = groups(mhdr),groups(chdr)
    if main_groups.keys()!=cont_groups.keys():
        raise ValueError('原始列数不一致')
    mapping = {}
    for sc,old in main_groups.items():
        new = cont_groups[sc]
        if len(old)!=len(new):
            raise ValueError('原表值列与误差列数量不一致')
        for target in old:
            role = target['table_role']
            matches = [h for h in new if h['table_role']==role]
            # Explicit SE/SD columns without their repeated heading appear as
            # plain scalars. Only a separate, position-proven physical column
            # may inherit this role; an inline mean/error pair cannot.
            if not matches and absent and len(new)==len(old)==1 and role=='error' and new[0]['table_role']=='value':
                matches = new
            if len(matches)!=1 or matches[0]['col'] in mapping:
                raise ValueError('主值、误差或标识列不能唯一对应')
            h = matches[0]
            if not absent:
                if (_norm(target.get('raw_text'))!=_norm(h.get('raw_text')) or
                    _norm(target.get('source_unit'))!=_norm(h.get('source_unit')) or
                    target.get('colspan',1)!=h.get('colspan',1) or
                    (_norm(target.get('text'))!=_norm(h.get('text')) and
                     not (target.get('manual_edit') and target.get('raw_text') and not h.get('manual_edit')))):
                    raise ValueError('两段的印刷表头、单位或跨度不一致')
            if target.get('statistic_type') and h.get('statistic_type') and target['statistic_type']!=h['statistic_type']:
                raise ValueError('两段表格的误差类型不一致')
            mapping[h['col']] = target
    return mapping,1,'续段无重复表头，按原文列带继承主段表头' if absent else '续段重复表头已核对并去重'


def _legacy(main,cont,mh,ch):
    cols = sorted({c['col'] for c in main})
    if cols!=sorted({c['col'] for c in cont}):
        raise ValueError('列数不一致')
    def signature(cells,count):
        index = {(c['row'],c['col']):_norm(c.get('text')) for c in cells}
        return [[index.get((r,c),'') for c in cols] for r in range(count)]
    repeated = (mh==ch and bool(mh) and signature(main,mh)==signature(cont,ch))
    if repeated:
        keys = list(zip(*signature(main,mh)))
        if len(set(keys))!=len(keys) and not _same_bands(_bands(main,mh),_bands(cont,ch)):
            raise ValueError('重复列名缺少可区分的原文列带')
    if not repeated:
        if not _same_bands(_bands(main,mh),_bands(cont,0)):
            raise ValueError('续段列位置偏移或缺少列带')
        # Headers with a different meaning must never become the first data row.
        numerical = [c for c in cols if any(_measure(v['text']) for v in main if v['col']==c and v['row']>=mh)]
        first = {c['col']:c for c in cont if c['row']==0}
        if not numerical or not all(c in first and _measure(first[c]['text']) for c in numerical):
            raise ValueError('续段首行与主段表头或观测类型不一致')
    return ({c:{'col':c} for c in cols},ch if repeated else 0,
            '续段重复表头已核对并去重' if repeated else '续段无重复表头，按原文列带续接')


def merge_table_targets(main_cells,main_header_rows,cont_cells,cont_header_rows):
    """Return a merged copy, or raise before changing either input when alignment is ambiguous."""
    if not main_cells:
        return cont_cells,['主段为空，续段独立保留']
    if not cont_cells:
        return main_cells,['续段为空']
    typed = [any(c.get('table_role') or c.get('source_layout_version') for c in cells)
             for cells in (main_cells,cont_cells)]
    if typed[0]!=typed[1]:
        raise ValueError('两段的列身份记录不兼容')
    layout = _canonical if typed[0] else _legacy
    mapping,drop,note = layout(main_cells,cont_cells,main_header_rows,cont_header_rows)
    last = max(c['row'] for c in main_cells)
    shift = max(c.get('source_row',c['row']) for c in main_cells)+1-drop
    out = list(main_cells)
    for old in cont_cells:
        if old['row']<drop:
            continue
        if old['col'] not in mapping:
            raise ValueError('续段正文包含未归属的列')
        header = mapping[old['col']]
        cell = deepcopy(old)
        cell.update(row=last+1+old['row']-drop,col=header['col'])
        if typed[0]:
            cell['cell_role'] = header['table_role']
            if 'pair_id' in header:
                cell['pair_id'] = header['pair_id']
            original = cell.get('source_row',old['row'])
            cell.setdefault('source_segment_row',original)
            cell['source_row'] = original+shift
            if 'identifier_source_rows' in cell:
                cell.setdefault('source_segment_identifier_rows',dict(cell['identifier_source_rows']))
                cell['identifier_source_rows'] = {k:v+shift for k,v in cell['identifier_source_rows'].items()}
            for item in cell.get('manual_identifiers',{}).values():
                item['source_row'] += shift
        out.append(cell)
    return out,[note]
