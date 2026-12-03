"""Panel-scoped open bar outlines and attributable diagonal hatch paths.

An open U has two parallel sides, a connected value cap, and two aligned
baseline ends. Cohort evidence distinguishes bars from small symbols. This
recognizer is deliberately downstream of panel segmentation.
"""
from __future__ import annotations

import math
from statistics import median

import numpy as np

from .vector_markers import _to_bgr


def visible_cap_or_tie(endpoints, image, top, width):
    """Break a native tie only when one cap is visible and the other is occluded."""
    if len(endpoints) != 2 or image is None or (endpoints[0].y-top)*(endpoints[1].y-top) >= 0:
        return endpoints
    contrast = []
    for endpoint in endpoints:
        y = round(endpoint.y)
        beyond = round(endpoint.y + np.sign(endpoint.y-top)*.08*width)
        xs = [round(endpoint.x+offset*width) for offset in (-.07, .07)]
        if min(y,beyond) < 0 or max(y,beyond) >= image.shape[0] or min(xs) < 0 or max(xs) >= image.shape[1]:
            return endpoints
        differences = np.abs(image[y,xs].astype(float)-image[beyond,xs].astype(float)).max(axis=1)
        contrast.append((min(differences), max(differences)))
    for index in (0, 1):
        if contrast[index][0] >= .20*255 and contrast[1-index][1] <= .035*255:
            from dataclasses import replace
            return [replace(endpoints[index], evidence="原生茎帽相接且横帽两侧可见，对侧与填色同色")]
    return endpoints


def outlined_text_legend(drawings, target, bounds, excluded, image):
    """Read two aligned native swatches whose adjacent labels were converted to paths."""
    import re
    import string
    import cv2
    from ..workbench.printed_axis_title import _glyphs, _match

    if image is None or not target.caption:
        return []
    swatches = []
    for i, drawing in enumerate(drawings):
        rect = drawing["rect"]
        items = drawing.get("items") or ()
        if (i in excluded or len(items) != 1 or items[0][0] not in ("re", "qu")
                or not rect.height or not 1.1 < rect.width/rect.height < 5):
            continue
        x,y = target.transform.page_to_analysis(*rect.tl)
        r,b = target.transform.page_to_analysis(*rect.br)
        if not (bounds[0] <= x < r <= bounds[2] and bounds[1] <= y < b <= bounds[3]):
            continue
        swatches.append((i, drawing))
    result = []
    for i, drawing in swatches:
        rect = drawing["rect"]
        if not any(i != j and abs(other["rect"].x0-rect.x0) < .12*rect.width
                   and abs(other["rect"].width-rect.width) < .12*rect.width
                   and abs(other["rect"].height-rect.height) < .18*rect.height
                   and .9*rect.height < abs(other["rect"].y0-rect.y0) < 3*rect.height
                   for j,other in swatches):
            continue
        letters = sorted((d["rect"] for d in drawings if d.get("type") == "f"
                          and 0 < d["rect"].height <= 1.1*rect.height
                          and rect.x1 < d["rect"].x0 < rect.x1+4*rect.width
                          and rect.y0 <= (d["rect"].y0+d["rect"].y1)/2 <= rect.y1),
                         key=lambda r:r.x0)
        if not letters or letters[0].x0-rect.x1 > rect.height:
            continue
        box = type(rect)(letters[0])
        for letter in letters[1:]:
            if letter.x0-box.x1 > .4*rect.height:
                break
            box |= letter
        x,y = target.transform.page_to_analysis(*box.tl)
        r,b = target.transform.page_to_analysis(*box.br)
        patch = image[max(0,int(y)-2):int(np.ceil(b))+3, max(0,int(x)-2):int(np.ceil(r))+3]
        if not patch.size:
            continue
        glyphs = _glyphs(cv2.cvtColor(patch,cv2.COLOR_BGR2GRAY))
        if not 1 < len(glyphs) <= 12:
            continue
        chars = []
        height = max(mask.shape[0] for _,_,mask in glyphs)
        for _,gy,mask in glyphs:
            score,char = _match(mask,string.ascii_uppercase+string.digits+"-")
            if score > .24:
                break
            if char.isdigit() and mask.shape[0] < .8*height and gy > .45*height:
                char = char.translate(str.maketrans("0123456789","₀₁₂₃₄₅₆₇₈₉"))
            chars.append(char)
        if len(chars) != len(glyphs):
            continue
        name = "".join(chars)
        plain = name.translate(str.maketrans("₀₁₂₃₄₅₆₇₈₉","0123456789"))
        if not re.search(r"(?<![\w-])"+re.escape(plain)+r"(?![\w-])", target.caption):
            continue
        fill = drawing.get("fill")
        result.append(dict(rect=rect, text=name, color=_to_bgr(fill) if fill is not None
                           else (255,255,255), paths=[i]))
    if len(result) == 2 and len({row["text"] for row in result}) == len({row["color"] for row in result}) == 2:
        return result
    return []


def _joined_side_paths(drawings, min_width, max_width):
    """Complete an L only when a separate stroke connects both missing corners."""
    sides = []
    corners = []
    for index, drawing in enumerate(drawings):
        items = drawing.get("items") or ()
        if drawing.get("type") != "s" or drawing.get("stroke_opacity", 1) <= 0:
            continue
        if len(items) not in (1, 2) or any(item[0] != "l" for item in items):
            continue
        bounds = drawing["rect"]
        if len(items) == 1 and bounds.width <= .02 * max_width and bounds.height > 0:
            sides.append((index, drawing))
        if len(items) == 2 and min_width <= bounds.width <= max_width:
            corners.append((index, drawing))
    joined = {}
    for index, drawing in corners:
        rect = drawing["rect"]
        tolerance = .02 * rect.width
        vertical = [i for i in drawing["items"] if abs(i[1].x-i[2].x) <= tolerance]
        if len(vertical) != 1 or abs(vertical[0][1].y-vertical[0][2].y) < .25*rect.width:
            continue
        missing_x = rect.x1 if abs(vertical[0][1].x-rect.x0) <= tolerance else rect.x0
        matches = [(i, other) for i, other in sides
                   if other.get("color") == drawing.get("color")
                   and max(abs(a-b) for a,b in zip(other["rect"],
                           (missing_x, rect.y0, missing_x, rect.y1))) <= tolerance]
        if len(matches) == 1:
            joined[index] = matches[0]
    return joined


def open_outline_bars(drawings, transform, bounds, *, evidence_bounds=None):
    clip = transform.clip_pt or transform.bbox_pt
    scale = transform.scale
    context = evidence_bounds or bounds
    plot_width = (context[2] - context[0]) / scale
    joined = _joined_side_paths(drawings, .01 * plot_width, .12 * plot_width)
    closed_rects = [d['rect'] for d in drawings if d.get('type') == 's'
                    and len(d.get('items') or []) == 1 and d['items'][0][0] == 're'
                    and d.get('stroke_opacity', 1) > 0]
    candidates = []
    for path_id, drawing in enumerate(drawings):
        items = drawing.get("items") or []
        rect = drawing.get("rect")
        if (drawing.get("type") != "s" or rect is None
                or drawing.get("stroke_opacity", 1) <= 0):
            continue
        width, height = rect.width, rect.height
        if not (.01 * plot_width <= width <= .12 * plot_width and height >= .25 * width):
            continue
        tol = .02 * width
        if path_id in joined:
            items = [*items, *joined[path_id][1]["items"]]
        closed = len(items) == 1 and items[0][0] == 're'
        if closed:
            # A rectangle has two horizontal ends. Choose only a baseline
            # shared with distinct, similarly wide bodies of varying height.
            peers = [r for r in closed_rects if abs(r.width-width) <= .2*width
                     and r.height >= .25*width and abs(r.x0-rect.x0) >= .7*width]
            bottom = sum(abs(r.y1-rect.y1) <= .1*width for r in peers)
            top = sum(abs(r.y0-rect.y0) <= .1*width for r in peers)
            if max(top, bottom) < 2 or top == bottom:
                continue
            left, right = (rect.tl, rect.tr) if bottom > top else (rect.bl, rect.br)
            base_l, base_r = (rect.bl, rect.br) if bottom > top else (rect.tl, rect.tr)
            items = [('l',base_l,left), ('l',left,right), ('l',right,base_r)]
        if len(items) != 3 or any(item[0] != 'l' for item in items):
            continue
        vertical = [i for i in items if abs(i[1].x - i[2].x) <= tol]
        horizontal = [i for i in items if abs(i[1].y - i[2].y) <= tol]
        if len(vertical) != 2 or len(horizontal) != 1:
            continue
        cap = horizontal[0]
        value_y = (cap[1].y + cap[2].y) / 2
        if abs(abs(cap[1].x - cap[2].x) - width) > tol:
            continue
        bases = []
        for side in vertical:
            near, far = sorted(side[1:], key=lambda p: abs(p.y - value_y))
            if (abs(near.y - value_y) > tol
                    or min(abs(near.x - p.x) for p in cap[1:]) > tol):
                break
            bases.append(far.y)
        if len(bases) != 2 or abs(bases[0] - bases[1]) > tol:
            continue
        x1, y1 = transform.page_to_analysis(rect.x0, rect.y0)
        x2, y2 = transform.page_to_analysis(rect.x1, rect.y1)
        margin = .05 * width * scale
        if (x2 <= context[0] or x1 >= context[2]
                or y2 <= context[1] or y1 >= context[3]):
            continue
        missing = [edge for edge, cut in (
            ("left", x1 < bounds[0] - margin), ("top", y1 < bounds[1] - margin),
            ("right", x2 > bounds[2] + margin), ("bottom", y2 > bounds[3] + margin)) if cut]
        bar = {
            "x": (x1 + x2) / 2, "top": y1, "bottom": y2,
            "value_y": (value_y - clip[1]) * scale,
            "baseline_y": (sum(bases) / 2 - clip[1]) * scale,
            "w_pt": width, "h_pt": height, "path_id": path_id,
            "body_bbox_pt": tuple(rect), "color_bgr": _to_bgr(drawing.get("color")),
            "legacy": False, "structural": True, "outline": "closed" if closed else "open",
            "missing_edges": missing,
            "visible": x2 > bounds[0] and x1 < bounds[2] and y2 > bounds[1] and y1 < bounds[3],
            "context_complete": (context[0] - margin <= x1 and x2 <= context[2] + margin
                                 and context[1] - margin <= y1 and y2 <= context[3] + margin),
        }
        if path_id in joined:
            bar.update(outline_paths=[joined[path_id][0]], joined_outline=True,
                       color_bgr=(255, 255, 255))
        # PDF producers may repaint a filled body with a rectangle and a U.
        # Duplicate geometry must cast one vote in the shared-baseline cohort.
        same = next((peer for peer in candidates if max(abs(a-b) for a,b in
                    zip(peer["body_bbox_pt"], bar["body_bbox_pt"])) <= tol), None)
        if same is None:
            candidates.append(bar)
        else:
            same.setdefault("outline_paths", []).extend([path_id, *bar.get("outline_paths", [])])
    accepted = []
    for seed in candidates:
        cohort = [bar for bar in candidates if abs(bar["w_pt"] - seed["w_pt"]) <= .2 * seed["w_pt"]
                  and abs(bar["baseline_y"] - seed["baseline_y"]) <= .1 * seed["w_pt"] * scale]
        centers = sorted(bar["x"] for bar in cohort)
        # A neighboring row may touch this context by just its baseline ink.
        # Ownership needs a complete peer in this panel, before ROI clipping.
        if (len(cohort) < 3 or not any(bar["context_complete"] for bar in cohort)
                or sum(bar["h_pt"] >= 2 * bar["w_pt"] for bar in cohort) < 2
                or any(b - a < .7 * seed["w_pt"] * scale for a, b in zip(centers, centers[1:]))):
            continue
        for bar in cohort:
            if bar["visible"] and bar not in accepted:
                accepted.append(bar)
    return accepted


def merge_bar_paths(fills, outlines):
    """A second painting of the same four boundaries describes one body."""
    for outline in outlines:
        tolerance = .035 * outline['w_pt']
        same = [bar for bar in fills if all(abs(a-b) <= tolerance for a,b in
                zip(bar['body_bbox_pt'], outline['body_bbox_pt']))]
        if len(same) != 1:
            fills.append(outline)
            continue
        body = same[0]
        body.setdefault('outline_paths', []).extend([outline['path_id'], *outline.get('outline_paths', [])])
        for key in ('missing_edges','value_y','baseline_y','outline'):
            body[key] = outline[key]
    return fills


def annotate_hatch_paths(bars, drawings):
    """Exclude only repeated, parallel, regularly spaced paths in a real body.

    Other contained symbols remain candidates for a mixed marker layer.
    Coordinates and path IDs are native PDF evidence, never raster centroids.
    """
    diagonals = []
    for path_id, drawing in enumerate(drawings):
        items = drawing.get("items") or []
        if not items or any(item[0] != 'l' for item in items):
            continue
        if drawing.get('type') == 's' and len(items) == 1:
            a,b = items[0][1:]
        elif drawing.get('type') == 'f' and len(items) >= 3:
            a,b = max((i[1:] for i in items), key=lambda seg: abs(seg[1]-seg[0]))
            length = abs(b-a)
            if not length:
                continue
            normal = [((p.x-a.x)*(b.y-a.y)-(p.y-a.y)*(b.x-a.x))/length
                      for item in items for p in item[1:]]
            if max(normal)-min(normal) > .32*length:
                continue
        else:
            continue
        dx, dy = b.x - a.x, b.y - a.y
        if not dx and not dy:
            continue
        angle = math.atan2(dy, dx) % math.pi
        rect = drawing["rect"]
        diagonals.append((path_id, rect, angle, (rect.x0+rect.x1)/2, (rect.y0+rect.y1)/2))
    for bar in bars:
        bar["hatch_paths"] = []
        bar["pattern"] = "plain"
        x1, y1, x2, y2 = bar["body_bbox_pt"]
        width = bar["w_pt"]
        tol = .05 * width
        inside = [line for line in diagonals if x1 - tol <= line[1].x0
                  and line[1].x1 <= x2 + tol and y1 - tol <= line[1].y0
                  and line[1].y1 <= y2 + tol]
        chosen = {}
        examined = []
        for seed in inside:
            if any(abs(angle-seed[2]) <= math.pi/36 for angle in examined):
                continue
            examined.append(seed[2])
            parallel = [line for line in inside if abs(line[2] - seed[2]) <= math.pi / 36]
            if abs(math.sin(seed[2])) < .2:
                # Repeated body-wide rules are a horizontal fill, isolated caps are not.
                parallel = [line for line in parallel if line[1].width >= .65*width]
                kind = 'horizontal'
            elif abs(math.cos(seed[2])) < .2:
                parallel = [line for line in parallel if line[1].height >= .65*(y2-y1)]
                kind = 'vertical'
            else:
                kind = 'diagonal-up' if seed[2] > math.pi/2 else 'diagonal-down'
            if len(parallel) < 3:
                continue
            offsets = sorted(-math.sin(seed[2]) * line[3] + math.cos(seed[2]) * line[4]
                             for line in parallel)
            # A tiled hatch can split one stripe into two adjoining polygons.
            unique_offsets = [offsets[0]]
            for offset in offsets[1:]:
                if offset-unique_offsets[-1] > .035*width:
                    unique_offsets.append(offset)
            gaps = [b-a for a,b in zip(unique_offsets,unique_offsets[1:])]
            if len(gaps) < 2:
                continue
            spacing = median(gaps)
            regular = [gap for gap in gaps if .55*spacing <= gap <= 1.55*spacing]
            if spacing <= 0 or len(regular) < .65*len(gaps):
                continue
            chosen.setdefault(kind, set()).update(line[0] for line in parallel)
        if chosen:
            bar["hatch_paths"] = sorted(set.union(*chosen.values()))
            bar["pattern"] = 'cross' if len(chosen)>1 else next(iter(chosen))


def native_bar_legend(page, drawings, transform, bounds, body_paths):
    """Read a column of named swatches. Keep labels and paths tied to the same row."""
    from .vector_bar_geometry import filled_bar_rectangle
    words = page.get_text('words')
    rows = {}
    for index, drawing in enumerate(drawings):
        items = drawing.get('items') or []
        if index in body_paths:
            continue
        ring = False
        if len(items) == 1 and items[0][0] == 're':
            rect = drawing['rect']
        else:
            if drawing.get('type') != 'f':
                continue
            rect,ring = filled_bar_rectangle(drawing)
            if rect is None:
                continue
        if rect.height <= 0 or not .6 <= rect.width/rect.height <= 6:
            continue
        x,y = transform.page_to_analysis((rect.x0+rect.x1)/2, (rect.y0+rect.y1)/2)
        if not (bounds[0] <= x <= bounds[2] and bounds[1] <= y <= bounds[3]):
            continue
        nearby = [w for w in words if 0 <= w[0]-rect.x1 <= 1.5*(w[3]-w[1])
                  and .35*(w[3]-w[1]) <= rect.height <= 1.5*(w[3]-w[1])
                  and abs((w[1]+w[3]-rect.y0-rect.y1)/2) <= .45*(w[3]-w[1])]
        if not nearby:
            continue
        start = min(nearby, key=lambda w:w[0])
        text = [start]
        for word in sorted((w for w in words if w[5:7] == start[5:7] and w[0]>start[0]), key=lambda w:w[0]):
            if word[0]-text[-1][2] > start[3]-start[1]:
                break
            text.append(word)
        key = (start[5],start[6],start[7])
        row = rows.setdefault(key, dict(rect=rect, text=' '.join(w[4] for w in text),
                                        color=(255,255,255) if ring else _to_bgr(drawing.get('color')), paths=[]))
        if not ring and drawing.get('fill') is not None:
            row['color'] = _to_bgr(drawing['fill'])
        row['paths'].append(index)
    return [row for row in rows.values() if any(
        other is not row and other['text'] != row['text'] and
        ((abs(other['rect'].x0-row['rect'].x0) < .15*row['rect'].width and
          .65*row['rect'].height <= abs(other['rect'].y0-row['rect'].y0) <= 5*row['rect'].height)
         or (abs(other['rect'].y0-row['rect'].y0) < .2*row['rect'].height and
             1.5*row['rect'].width < abs(other['rect'].x0-row['rect'].x0) <= 12*row['rect'].width))
        for other in rows.values())]
