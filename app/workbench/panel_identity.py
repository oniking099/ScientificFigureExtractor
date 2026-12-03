"""Match saved observations to separately bordered, lettered plots in crop pixels."""
from collections import Counter
from dataclasses import dataclass, replace
import re
import logging

from app.vlm.calibration_candidates import _frames
from app.vlm.calibration_layout import reading_bounds


@dataclass(frozen=True)
class PrintedPanel:
    label: str
    frame: tuple
    region: tuple
    species: str = ''


def _contains(box, x, y):
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


def _encloses(outer, inner):
    return _contains(outer, *inner[:2]) and _contains(outer, *inner[2:])


def _corner_label(image, frame, items):
    x,y,X,Y = map(round,frame)
    width, height = X-x, Y-y
    labels = set()
    # Parentheses distinguish actual subplot letters from bare significance marks.
    for lo,hi in [(x, x+.23*width), (X-.23*width,X)]:
        inset = max(1,round(.005*min(width,height)))
        corner = (round(lo)+inset, y+inset, round(hi)-inset, round(y+.27*height))
        found = [item.text for item in items if item.confidence >= .85
                 and _contains(corner,item.bbox.center.x,item.bbox.center.y)]
        hits = [m[1].lower() for word in found if (m:=re.fullmatch(r'\(([A-Za-z])\)',word.strip()))]
        if not hits:
            from app.tables.scientific_ocr import get_table_ocr
            reader = get_table_ocr()
            if reader is not None:
                a,b,c,d = corner
                patch = image[b:d,a:c]
                if patch.size:
                    hits = [m[1].lower() for item in reader.detect(patch)
                            if item['confidence']>=.85 and
                            (m:=re.fullmatch(r'\(([A-Za-z])\)',item['text'].strip()))]
        labels.update(hits)
    return labels.pop() if len(labels)==1 else None


def _caption_species(caption):
    name = r'([A-Z][a-z-]+\s+[a-z][a-z-]+)'
    letters = r'([a-z](?:\s*(?:,\s*(?:and\s+)?|&|and\s+)\s*[a-z])+)'
    mapping = {}
    for species, group in re.findall(r'\b'+name+r'\s*\(\s*'+letters+r'\s*\)',caption):
        for letter in re.findall(r'\b[a-z]\b',group):
            if letter in mapping and mapping[letter]!=species:
                return {}
            mapping[letter] = species
    return mapping if len(set(mapping.values()))>=2 else {}


def printed_layout(image, items=(), caption=''):
    boxes = [tuple(f['box']) for f in _frames(image)]
    if not 2 <= len(boxes) <= 26:
        return []
    for i,box in enumerate(boxes):
        if any(min(box[2],b[2])>max(box[0],b[0]) and min(box[3],b[3])>max(box[1],b[1])
               for b in boxes[:i]):
            return []
    # Sort within overlapping row bands; small top-edge offsets do not change
    # the original left-to-right reading order.
    bands = []
    for box in sorted(boxes,key=lambda b:b[1]):
        if not bands or box[1] >= min(b[3] for b in bands[-1]):
            bands.append([])
        bands[-1].append(box)
    boxes = [b for band in bands for b in sorted(band,key=lambda b:b[0])]
    layout = []
    for box in boxes:
        label = _corner_label(image,box,items)
        if not label or any(row.label==label for row in layout):
            return []
        region = reading_bounds(box,boxes,(image.shape[1],image.shape[0]))
        layout.append(PrintedPanel(label,box,tuple(region)))
    species = _caption_species(caption)
    if species and all(row.label in species for row in layout):
        # Require printed names on the figure as an independent check of the
        # caption. A second row may share the headings printed above the first.
        from app.tables.scientific_ocr import get_table_ocr
        reader = get_table_ocr()
        seen = set()
        expected = {species[row.label] for row in layout}
        for row in layout:
            x,y,X,Y = map(round,row.frame)
            patch = image[max(0,y-round(.20*(Y-y))):max(0,y-1),x:X]
            if not patch.size or reader is None:
                continue
            names = {word['text'].strip() for word in reader.detect(patch) if word['confidence']>=.85}
            present = names & set(species.values())
            if present and present!={species[row.label]}:
                return layout
            seen.update(present)
        if seen==expected:
            layout = [replace(row,species=species[row.label]) for row in layout]
    return layout


def hinted_layout(image, items, caption, multi_hint, independent=()):
    if not multi_hint and not (re.search(r'\b[a-z]\s*[,;&]\s*[a-z]\b',caption or '')
                               or any(re.fullmatch(r'\([A-Za-z]\)',i.text.strip()) for i in items)):
        return []
    try:
        layout = printed_layout(image,items,caption or '')
        for item in items:
            mark = re.fullmatch(r'\(([A-Za-z])\)',item.text.strip())
            if (mark and item.confidence >= .85 and not any(
                    row.label==mark[1].lower() and _contains(row.region,item.bbox.center.x,item.bbox.center.y)
                    for row in layout)):
                return []
        for frame in independent:
            if not any(_contains(row.frame,frame.center.x,frame.center.y) for row in layout):
                return []
        return layout
    except (ImportError,OSError,RuntimeError) as exc:
        logging.getLogger('sfe.workbench.panels').warning('未能核对印刷子图标签：%s',exc)
        return []


def saved_matches(target, layout):
    matches = {}
    for panel in target.panels:
        points = [p for series in panel.series for p in series.points]
        if len({(p.pixel_x,p.pixel_y) for p in points})<2:
            continue
        owners = [row for row in layout if all(_contains(row.frame,p.pixel_x,p.pixel_y) for p in points)
                  and _ticks_agree(panel,row.frame)]
        if len(owners)==1:
            matches[panel.panel_id] = owners[0]
    counts = Counter(row.label for row in matches.values())
    return {key:row for key,row in matches.items() if counts[row.label]==1}


def needs_open_review(project, target):
    """Cheap gate before reading the embedded crop on normal project open."""
    from .history import undone_event_ids
    if target.kind!='chart' or target.no_split or len(target.panels)<2:
        return False
    automatic = [p for p in target.panels if not p.collection.get('previous_panel_id')
                 and p.collection.get('point_region_evidence',{}).get('source')!='manual'
                 and any(s.points for s in p.series)]
    if len(automatic)<2:
        return False
    duplicated = len({p.label for p in automatic}) < len(automatic)
    outside = any(not _contains(p.bbox_analysis,q.pixel_x,q.pixel_y)
                  for p in automatic for s in p.series for q in s.points)
    if not (duplicated or outside):
        return False
    undone = undone_event_ids(project.operation_history)
    return not any(e['event_id'] in undone and e['action']=='panel.ownership.repair'
                   and e['details'].get('target_id')==target.target_id
                   for e in project.operation_history.get('events',()))


def _ticks_agree(panel, frame):
    # Tick centers reported by OCR may be slightly outside the inked spine.
    for role, lo, hi in [('x',frame[0],frame[2]), ('y',frame[1],frame[3])]:
        axis = panel.group(role)
        ticks = {t.pixel for t in axis.ticks if t.pixel is not None} if axis else set()
        margin = .025 * (hi-lo)
        if len(ticks)<2 or not all(lo-margin<=v<=hi+margin for v in ticks):
            return False
    return True


def geometry_changes(panel, row, layout, original):
    if (panel.collection.get('previous_panel_id') or
            panel.collection.get('point_region_evidence',{}).get('source')=='manual'):
        return {}
    if any(list(getattr(panel,k) or ()) != list(original.get(k) or ())
           for k in ('bbox_analysis','plot_bbox_analysis','isolation_bbox')):
        return {}
    # A wide crop containing a neighbour's complete frame is also a mismatch.
    changes = {}
    if [p for p in layout if _encloses(panel.bbox_analysis,p.frame)] != [row]:
        changes['bbox_analysis'] = row.region
    for field in ('plot_bbox_analysis', 'isolation_bbox'):
        box = getattr(panel,field)
        if box is None:
            # An unset extraction ROI follows the plot frame; retain that intent.
            continue
        if (any(not _contains(box,p.pixel_x,p.pixel_y) for s in panel.series for p in s.points)
                or any(p is not row and _encloses(box,p.frame) for p in layout)
                or not _contains(box,(row.frame[0]+row.frame[2])/2,(row.frame[1]+row.frame[3])/2)):
            changes[field] = row.frame
    return changes


def saved_changes(project,target,layout):
    from .panel_reframe import defer_open_repair
    originals = {}
    protected_regions = set()
    renamed = set()
    for event in project.operation_history.get('events', ()):
        details = event.get('details') or {}
        if details.get('target_id')!=target.target_id:
            continue
        if event['action']=='analysis.complete':
            originals = {p['panel_id']:p for p in (details.get('automatic_result') or {}).get('panels',())}
        if event['actor']=='human' and event['action']=='crop.bounds.edit':
            protected_regions.add(details.get('panel_id'))
        if event['actor']=='human' and event['action']=='panel.label.edit':
            renamed.add(details.get('panel_id'))
    matches = saved_matches(target,layout)
    changes = {}
    for panel in target.panels:
        key = panel.panel_id
        if (key not in matches or key not in originals or key in protected_regions
                or defer_open_repair(project, target, panel)):
            continue
        row, original = matches[key], originals[key]
        patch = geometry_changes(panel,row,layout,original)
        if key not in renamed and panel.label==original['label'] and panel.label!=row.label:
            patch['label'] = row.label
        if row.species and panel.title==original['title'] and panel.title!=row.species:
            patch['title'] = row.species
        if patch:
            changes[key] = patch
    factor_update = None
    schema = target.figure_schema
    if (schema and schema.sources.get('experiment_factors')=='rule'
            and not schema.sources.get('semantic_capture') and len(matches)==len(target.panels)
            and not any(defer_open_repair(project, target, p) for p in target.panels)):
        names = {p.panel_id:matches[p.panel_id].species for p in target.panels}
        if all(names.values()) and all(changes.get(p.panel_id,{}).get('title',p.title)==names[p.panel_id]
                                       for p in target.panels):
            for factor in schema.experiment_factors:
                if (factor.get('value_source')=='panel_title' and not factor.get('series_id_map')
                        and not factor.get('panel_id_map')):
                    replacement = dict(factor,levels=list(dict.fromkeys(names.values())),panel_id_map=names)
                    replacement.pop('panel_map',None)
                    factor_update = factor,replacement
                    break
    return changes, factor_update
