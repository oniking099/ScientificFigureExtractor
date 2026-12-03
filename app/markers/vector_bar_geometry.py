"""Identify the physical rectangle painted by a PDF fill operation."""
from __future__ import annotations
import re


def apply_stacked_bar_labels(page, transform, panels):
    """Bind native rotated titles and one printed legend to aligned stacked plots."""
    if len(panels)<2 or any(not p.isolation_bbox for p in panels):
        return
    boxes=[p.isolation_bbox for p in panels]
    widths=[b[2]-b[0] for b in boxes]
    if (max(b[0] for b in boxes)-min(b[0] for b in boxes)>.04*min(widths)
            or any(a[3]>b[1] for a,b in zip(boxes,boxes[1:]))):
        return
    native_lines=[]
    for block in page.get_text('dict',flags=0)['blocks']:
        for line in block.get('lines',[]):
            r=line['bbox']
            x,y=transform.page_to_analysis((r[0]+r[2])/2,(r[1]+r[3])/2)
            native_lines.append((x,y,line['dir'],''.join(s['text'] for s in line['spans']).strip()))
    legends=[]
    for panel,box in zip(panels,boxes):
        width=box[2]-box[0]
        left=[(direction,text) for x,y,direction,text in native_lines if
              box[0]-.35*width <= x < box[0] and box[1] < y < box[3]]
        titles=[text for direction,text in left if abs(direction[1])>.95 and re.search(r'[A-Za-z]',text)]
        group=panel.group('y')
        if len(titles)==1 and group is not None:
            text=titles[0]
            unit=re.fullmatch(r'(.+?)\s*\(([^()]+)\)',text)
            group.label,group.unit=(unit[1].strip(),unit[2].strip()) if unit else (text,'')
            group.calibration_evidence['printed_title']=text
        tags=[re.fullmatch(r'\(([A-Za-z])\)',text) for direction,text in left if abs(direction[0])>.95]
        tags=[m[1] for m in tags if m]
        if len(tags)==1:
            panel.label=tags[0]
            panel.title=group.label if group else ''
        if any(w.get('code')=='VECTOR_BAR_LEGEND' for w in panel.warnings):
            names={(s.color_bgr,s.points[0].extra.get('bar_pattern')):s.name for s in panel.series
                   if s.color_bgr and s.points and not s.name.startswith('Bar ')}
            if len(names)==len(panel.series):
                legends.append(names)
    if not legends or any(legend!=legends[0] for legend in legends):
        return
    for panel in panels:
        keys=[(s.color_bgr,s.points[0].extra.get('bar_pattern')) for s in panel.series if s.points]
        if set(keys)==set(legends[0]) and len(keys)==len(panel.series):
            for series,key in zip(panel.series,keys):
                if series.name.startswith('Bar '):
                    series.name=legends[0][key]


def filled_bar_bodies(drawings):
    for path_id,drawing in enumerate(drawings):
        if "f" not in drawing.get("type",""):
            continue
        items=drawing.get("items") or []
        if len(items)>1 and all(i[0]=="re" for i in items):
            # Batch paint of complete disjoint bars. A stack of caps and its
            # overlapping central stem cannot satisfy these conditions.
            boxes=sorted((i[1] for i in items),key=lambda r:r.x0)
            base=boxes[0]
            if (base.width>0 and all(a.x1<=b.x0 for a,b in zip(boxes,boxes[1:]))
                    and all(.8*base.width<=r.width<=1.2*base.width
                            and r.height>=.25*r.width and abs(r.y1-base.y1)<.08*r.width for r in boxes)):
                for box in boxes:
                    yield path_id,drawing,box,False
            continue
        rect,ring=filled_bar_rectangle(drawing)
        if rect is not None:
            yield path_id,drawing,rect,ring


def filled_bar_rectangle(drawing):
    """Return (body rect, outline-only). A compound path's box is not a body."""
    items = drawing.get("items") or []
    rects = [item for item in items if item[0] in ("re", "qu")]
    if len(rects) == 1:
        # A publisher may batch an unrelated open line and the first filled
        # rectangle. A single line encloses no area under the PDF fill rule.
        if len(items) == 1 or (len(items) == 2 and any(i[0] == "l" for i in items)):
            item = rects[0]
            return (item[1] if item[0] == "re" else item[1].rect), False
    if rects or len(items) < 8 or any(i[0] not in ("c", "l") for i in items):
        return None, False
    outer = drawing["rect"]
    tol = .01 * min(outer.width, outer.height)
    contours = [[]]
    for item in items:
        if contours[-1] and abs(contours[-1][-1][-1]-item[1]) > tol:
            contours.append([])
        contours[-1].append(item)
    if len(contours) != 2:
        return None, False
    edges = []
    signed_areas = []
    for contour in contours:
        segments = [(q[1], q[-1]) for q in contour]
        segments.append((segments[-1][1], segments[0][0]))  # implicit close of a filled subpath
        signed_areas.append(sum(a.x*b.y-b.x*a.y for a,b in segments))
        horizontal = sorted((a.y+b.y)/2 for a,b in segments
                            if abs(a.y-b.y) <= tol and abs(a.x-b.x) >= .70*outer.width)
        vertical = sorted((a.x+b.x)/2 for a,b in segments
                          if abs(a.x-b.x) <= tol and abs(a.y-b.y) >= .70*outer.height)
        if len(horizontal) != 2 or len(vertical) != 2:
            return None, False
        edges.append((vertical[0], horizontal[0], vertical[1], horizontal[1]))
    if not drawing.get("even_odd") and signed_areas[0]*signed_areas[1] >= 0:
        return None, False
    outside, inside = sorted(edges, key=lambda e: e[0])
    inset = [inside[0]-outside[0], inside[1]-outside[1],
             outside[2]-inside[2], outside[3]-inside[3]]
    if min(inset) <= 0 or max(inset) > .15*min(outer.width, outer.height):
        return None, False
    return type(outer)([(a+b)/2 for a,b in zip(outside,inside)]), True
