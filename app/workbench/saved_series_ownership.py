"""Reassociate existing point IDs only when printed styles corroborate row labels."""
from collections import Counter, defaultdict
from functools import lru_cache
import re

from .models import Series
from .point_rows import table_rows


def _generic(name):
    return bool(re.fullmatch(r"(?:Bar|Series|系列)\s*\d+", name or ""))


def _auto_names(project, target, panel):
    machine = set()
    for event in (getattr(project, "operation_history", {}) or {}).get("events", ()):
        scope = event.get("details") or {}
        if scope.get("target_id") != target.target_id or scope.get("panel_id") not in (None, panel.panel_id):
            continue
        for change in event.get("changes", ()):
            path = change.get("path", ())
            if not path or "series" not in path:
                continue
            if event.get("actor") == "human" and path[-1] == "name":
                return None
            if path[-1] != "series" or not isinstance(change.get("after"),list):
                continue
            before = {s["series_id"]:s.get("name") for s in change.get("before") or ()}
            for s in change["after"]:
                sid, name = s["series_id"], s.get("name")
                if event.get("actor") == "human" and sid in before and before[sid] != name:
                    return None
                if event.get("actor") == "algorithm":
                    machine.add((sid,name))
    return machine


def _source_styles(engine, target, panel, bars):
    bounds = panel.isolation_bbox or panel.bbox_analysis
    if bars:
        bodies = engine._vector_bar_candidates(target, bounds, evidence_bbox=panel.bbox_analysis)
        return [(b["x"], b.get("value_y", b["top"]), b["w_pt"]*target.transform.scale,
                 ("bar", b.get("pattern","plain"),tuple(b["color_bgr"]))) for b in bodies]
    from ..markers.vector_markers import extract_pdf_markers
    page = engine.document._doc[target.page_no-1]
    return [(m.center.x,m.center.y,m.bbox.width,(m.shape,m.filled))
            for m in extract_pdf_markers(page, target.transform,bounds)]


def _caption_has_label(text, label):
    text = re.sub(r"\s*([+þ])\s*", "+", text)
    return bool(re.search(r"(?<![\w+\-])"+re.escape(label)+r"(?![\w+\-])", text))


def _matches_printed_label(gray, name):
    from .printed_axis_title import _glyphs, _match
    if not re.fullmatch(r"[A-Za-z0-9+\-]{1,24}", name):
        return False
    glyphs = _glyphs(gray)
    if not glyphs or not len(glyphs) <= len(name) <= 2*len(glyphs):
        return False

    @lru_cache(None)
    def match(index, start):
        remaining = len(glyphs)-index
        if not remaining:
            return start == len(name)
        if not remaining <= len(name)-start <= 2*remaining:
            return False
        for length in (1,2):
            token = name[start:start+length]
            if len(token) == length and _match(glyphs[index][2], [token])[0] < .24 and match(index+1,start+length):
                return True
        return False
    return match(0,0)


def _legend_confirms(engine, target, expected, bars):
    """Validate the proposed style-to-name assignment against the actual printed labels."""
    import cv2
    import math
    from ..markers.vector_bars import native_bar_legend
    from ..markers.vector_markers import _to_bgr

    tr = target.transform
    page = engine.document._doc[target.page_no-1]
    drawings = page.get_drawings()
    image = engine.get_analysis_image(target)
    if image is None:
        return False
    h,w = image.shape[:2]
    if bars:
        rows = native_bar_legend(page, drawings, tr, (0,0,w,h),set())
        if rows and all(any(row["text"]==name and row["color"]==style[2] for row in rows)
                        for name,style in expected.items()):
            return True
    fills = []
    swatches = {}
    for d in drawings:
        rect = d["rect"]
        if rect.height <= 0 or rect.width <= 0:
            continue
        x,y = tr.page_to_analysis(*rect.tl)
        r,b = tr.page_to_analysis(*rect.br)
        if not (0 <= x < r <= w and 0 <= y < b <= h):
            continue
        if d.get("type") == "f":
            fills.append((x,y,r,b))
        ops = [item[0] for item in d.get("items",())]
        ratio = rect.width/rect.height
        if bars:
            if ops not in (["re"],["qu"]) or not 1.1 < ratio < 5:
                continue
            shape = "bar"
        else:
            if not .75 < ratio < 1.33 or ops not in (["re"],["qu"],["c"]*4):
                continue
            shape = "circle" if ops[0]=="c" else "square"
        box = tuple(round(a) for a in (x,y,r,b))
        style = swatches.get(box)
        if style is None or d.get("fill") is not None:
            swatches[box] = (("bar","plain",_to_bgr(d["fill"]) if d.get("fill") else (255,)*3)
                             if bars else (shape,d.get("fill") is not None))
    confirmed = set()
    for (x,y,r,b),style in swatches.items():
        if style not in expected.values():
            continue
        hh = b-y
        if not any(other!=style and abs(xx-x) < .15*hh and abs(rr-r)<.15*hh
                   and .85*hh <= bb-yy <= 1.15*hh and .9*hh < abs(yy-y) < 5*hh
                   for (xx,yy,rr,bb),other in swatches.items()):
            continue
        words = sorted((l,t,z,v) for l,t,z,v in fills if .05*hh < l-r <= 1.25*hh
                       and .65*hh <= v-t <= 1.8*hh and z-l >= hh
                       and abs(v+t-b-y) <= .7*hh)
        if not words:
            continue
        l,t,z,v = words[0]
        gray = cv2.cvtColor(image[max(0,int(t)-2):math.ceil(v)+3,max(0,int(l)-2):math.ceil(z)+3],
                            cv2.COLOR_BGR2GRAY)
        names = [name for name in expected if _matches_printed_label(gray,name)]
        if len(names)==1 and expected[names[0]]==style:
            confirmed.add(names[0])
    return confirmed == set(expected)


def reconcile_saved_series(engine, target, panel, project, legend_cache):
    originals = [s for s in panel.series if s.points]
    if not originals or not getattr(engine.document, "_doc", None):
        return 0
    if panel.point_table.get("draft_rows") or target.confirmed_excluded_series_ids:
        return 0
    if any(f.get("series_id_map",{}).get(panel.panel_id) for f in
           getattr(target.figure_schema,"experiment_factors",())):
        return 0
    # A display column can represent a different factor (e.g. age). Require
    # the actual editable Series column and an explicitly assigned treatment.
    if panel.point_table.get("headers",{}).get("series","系列") not in ("系列", "Series"):
        return 0
    labels = {}
    inconsistent = False
    manual = set()
    for s in originals:
        local = set()
        for p in s.points:
            row_label = p.extra.get("table_values",{}).get("series",None)
            label = row_label if row_label is not None else s.name
            if not label or _generic(label) or not _caption_has_label(target.caption or "",label):
                return 0
            if row_label and "series" in p.extra.get("manual_fields",()):
                manual.add(p.point_id)
            labels[p.point_id] = label
            local.add(label)
        inconsistent |= len(local)>1
    if not inconsistent or not manual or len({s.axis_group_id for s in originals}) != 1:
        return 0
    machine = _auto_names(project,target,panel)
    if machine is None or any(not _generic(s.name) and (s.series_id,s.name) not in machine
                              and s.name not in set(labels.values()) for s in originals):
        return 0
    bars = all(s.marker_shape == "bar" for s in originals)
    if not bars and not all(p.extra.get("vector") for s in originals for p in s.points):
        return 0
    styles = _source_styles(engine,target,panel,bars)
    style_labels = defaultdict(set)
    point_style = {}
    used = set()
    by_label = defaultdict(list)
    for s in originals:
        for p in s.points:
            matches = [(idx,style) for idx,(x,y,w,style) in enumerate(styles)
                       if abs(x-p.pixel_x) <= .34*w and abs(y-p.pixel_y) <= .30*w]
            if len(matches) != 1 or matches[0][0] in used:
                return 0
            idx,style = matches[0]
            used.add(idx)
            label = labels[p.point_id]
            by_label[label].append((s,p))
            style_labels[style].add(label)
            point_style[label] = style
    if (len(style_labels)!=len(by_label) or any(len(v)!=1 for v in style_labels.values())
            or any(len(pairs)<2 for pairs in by_label.values())):
        return 0
    cache_key = frozenset(point_style.items())
    if cache_key not in legend_cache:
        legend_cache[cache_key] = _legend_confirms(engine,target,point_style,bars)
    if not legend_cache[cache_key]:
        return 0
    # If some labels were inherited from the machine's series name, no new
    # ownership is inferred for those rows without their original named owner.
    if any(p.point_id not in manual and s.name != label
           for label,pairs in by_label.items() for s,p in pairs):
        return 0

    # Keep exact named owners first. Reuse other IDs where the most saved
    # observations agree. Create only the missing treatment containers.
    owners = {s.name:s for s in originals if s.name in by_label}
    if len(owners) != sum(s.name in by_label for s in originals):
        return 0
    taken = {s.series_id for s in owners.values()}
    votes = [(count,label,sid) for label,pairs in by_label.items()
             for sid,count in Counter(s.series_id for s,p in pairs).items()]
    by_id = {s.series_id:s for s in originals}
    for _,label,sid in sorted(votes, key=lambda v:-v[0]):
        if label not in owners and sid not in taken:
            owners[label] = by_id[sid]
            taken.add(sid)
    order = [p.point_id for _,p in table_rows(panel)]
    old = [(s.series_id,len(s.points)) for s in originals]
    count = 0
    for label,pairs in by_label.items():
        style = point_style[label]
        if label not in owners:
            owners[label] = Series(axis_group_id=pairs[0][0].axis_group_id)
            panel.series.append(owners[label])
        owner = owners[label]
        count += sum(s is not owner or owner.name != label for s,p in pairs)
        owner.name = label
        owner.marker_shape = style[0]
        if bars:
            owner.color_bgr = style[2]
        owner.points = [p for _,p in pairs]
    for s in originals:
        if s.series_id not in {s.series_id for s in owners.values()}:
            s.points = []
    if order != [p.point_id for _,p in table_rows(panel)]:
        panel.point_table["row_order"] = order
    panel.warnings.append(dict(code="SAVED_SERIES_OWNERSHIP",level="INFO",
        message="已按原图实测对象及工程处理标签纠正底层系列归属，保留原有点、误差和表格行序。",
        original_groups=old, observed_groups={label:len(s.points) for label,s in owners.items()}))
    return count
