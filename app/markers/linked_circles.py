"""Measure printed circular symbols on a connecting line in calibrated X strips."""
from __future__ import annotations

import math

import cv2
import numpy as np

from ..models.schemas import BBox, Point
from .marker_detector import MarkerCandidate


_ANGLES = np.arange(40) * (2 * np.pi / 40)
_COS, _SIN = np.cos(_ANGLES), np.sin(_ANGLES)
EVIDENCE = "linked-raster-circle"


def _mask(image):
    # Min-channel intensity retains thin saturated lines as well as black ink.
    intensity = image.min(axis=2) if image.ndim == 3 else image
    split = cv2.threshold(intensity, 0, 1, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[0]
    # Thin antialiased arcs can be lighter than Otsu's split, even when the
    # adjacent printed line is black. Keep their contrast against the paper.
    paper = float(np.percentile(intensity, 90))
    return (intensity < split + .55*(paper-split)).astype(np.uint8)


def _circle_samples(image, ink, low, high):
    """Keep full disk or interior-of-ring observations, before eroding any ink."""
    h, w = ink.shape
    distance = cv2.distanceTransform(ink, cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
    kernel = np.ones((3, 3), np.uint8)
    peaks = ((distance >= low) & (distance <= high) &
             (distance == cv2.dilate(distance, kernel))).astype(np.uint8)
    seeds = []
    for x, y, bw, bh, _ in cv2.connectedComponentsWithStats(peaks)[2][1:]:
        # The central maximum can span several pixels on an even-sized raster.
        patch = distance[y:y+bh, x:x+bw]
        radius = float(patch.max())
        if max(bw, bh) > max(2., .5*radius):
            continue
        ys, xs = np.nonzero(patch >= radius-.2)
        seeds.append((x+xs.mean(), y+ys.mean(), radius, True))

    # Closing one sampling pixel can seal a resampling gap. The circle must
    # still have a round rim in the unmodified source and an observed data line.
    sealed = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, kernel)
    _, labels, stats, centers = cv2.connectedComponentsWithStats(1-sealed)
    interiors = []
    for index, ((x, y, bw, bh, area), (cx, cy)) in enumerate(zip(stats[1:], centers[1:]),1):
        if x and y and x+bw < w and y+bh < h and 2 <= area <= 4*high**2:
            interiors.append(index)
        radius = math.sqrt(area / np.pi)
        if (x == 0 or y == 0 or x+bw >= w or y+bh >= h or not low <= radius <= high
                or not .78 <= bw / bh <= 1.29 or not .59 <= area / (bw*bh) <= .92):
            continue
        seeds.append((cx, cy, radius, False))
    # A printed cap or stem can divide one white center into several enclosed
    # areas. Join only nearby bounded white components, use their outer extent
    # as a center proposal, then validate the rim against unmodified pixels.
    if len(interiors) >= 2:
        bounded = np.isin(labels, interiors).astype(np.uint8)
        reach = max(1,round(.12*high))
        expanded = cv2.dilate(bounded, np.ones((2*reach+1,2*reach+1),np.uint8))
        _, groups, gstats, _ = cv2.connectedComponentsWithStats(expanded)
        for group, (x,y,bw,bh,_) in enumerate(gstats[1:],1):
            if max(bw,bh) > 2.8*high:
                continue
            original = labels[y:y+bh,x:x+bw]
            parts = np.unique(original[(groups[y:y+bh,x:x+bw] == group) &
                                       bounded[y:y+bh,x:x+bw].astype(bool)])
            if len(parts) < 2:
                continue
            sy,sx = np.nonzero(np.isin(original,parts))
            sw,sh = np.ptp(sx)+1,np.ptp(sy)+1
            size = (sw+sh)/4
            if (low <= size <= high and .78 <= sw/sh <= 1.29
                    and len(sx) >= .40*sw*sh):
                seeds.append((x+(sx.min()+sx.max())/2, y+(sy.min()+sy.max())/2, size, False))

    result = []
    for x, y, radius, filled in seeds:
        if min(x, y, w-1-x, h-1-y) < 1.45*radius:
            continue
        # Measure the actual outer radius in all directions. A rectangle,
        # character counter, rim fragment or cap cannot supply a circular
        # transition to paper through most angular sectors.
        dr = np.arange(0., 1.7*radius+.5, .5)
        xx = np.clip(np.rint(x+dr[:, None]*_COS).astype(int), 0, w-1)
        yy = np.clip(np.rint(y+dr[:, None]*_SIN).astype(int), 0, h-1)
        rays = ink[yy, xx].astype(bool)
        if filled:
            if rays[dr < .7*radius].mean() < .93:
                continue
            rim = dr[np.argmax(~rays, axis=0)]
            rim[rays.all(axis=0)] = dr[-1]
        else:
            core = dr < .70*radius
            # Weight annuli by area: a tiny central printing speck is one
            # observation, not forty separate dark angular samples.
            if np.average(rays[core].mean(axis=1), weights=np.maximum(.25,dr[core])) > .53:
                continue
            band = (dr >= .68*radius) & (dr <= 1.35*radius)
            if rays[band].any(axis=0).mean() < .87:
                continue
            first = np.argmax(rays[band], axis=0) + np.flatnonzero(band)[0]
            outer = (~rays) & (np.arange(len(dr))[:, None] > first)
            rim = dr[np.argmax(outer, axis=0)]
            rim[~outer.any(axis=0)] = dr[-1]
        measured = float(np.median(rim))
        if (np.abs(rim-measured) <= max(.8, .14*measured)).mean() < .75:
            continue
        rr = np.hypot(xx-x, yy-y)
        colored = rays & (rr >= (.1 if filled else .70)*radius) & (rr <= measured)
        if not colored.any():
            continue
        samples = image[yy[colored], xx[colored]]
        if samples.ndim == 1:
            samples = np.repeat(samples[:, None], 3, axis=1)
        color = tuple(int(v) for v in np.percentile(samples, 20, axis=0))
        result.append(MarkerCandidate(
            BBox(x-measured, y-measured, x+measured, y+measured), Point(float(x), float(y)),
            np.pi*measured**2, color, "circle", filled, .9, (EVIDENCE,)))
    return result


def _has_connector(ink, a, b):
    ax, ay = a.center.x, a.center.y
    dx, dy = b.center.x-ax, b.center.y-ay
    length = math.hypot(dx, dy)
    r1, r2 = a.bbox.width/2, b.bbox.width/2
    if dx <= 2.8*max(r1,r2) or not .75 <= r1/r2 <= 1.33:
        return False
    unit_x, unit_y = dx/length, dy/length
    steps = np.arange(r1+1, length-r2)
    if len(steps) < max(r1,r2):
        return False
    h, w = ink.shape
    def along(offsets):
        xs = np.rint(ax + steps[:, None]*unit_x - offsets*unit_y).astype(int)
        ys = np.rint(ay + steps[:, None]*unit_y + offsets*unit_x).astype(int)
        return ink[np.clip(ys,0,h-1), np.clip(xs,0,w-1)].any(axis=1)
    tolerance = max(1, round(.13*min(r1,r2)))
    stroke = along(np.arange(-tolerance,tolerance+1))
    # Intermittent dashes are legitimate. Ink must follow the chord through
    # its beginning, middle and end, with blank paper alongside the line.
    side = max(tolerance+2, .45*min(r1,r2))
    isolated = stroke & ~along(np.array([-side])) & ~along(np.array([side]))
    return all(part.mean() >= .17 for part in np.array_split(isolated, 4))


def linked_circles(image, plot, xs, items):
    """Recover symbols only when another like symbol shares a printed data line."""
    gaps = np.diff(sorted(set(xs)))
    if not len(gaps):
        return []
    gap = float(np.median(gaps))
    high = min(.23*gap, .07*plot.height)
    low = max(2., .004*plot.height)
    if high <= low:
        return []
    left, right = max(0, math.floor(plot.x1)), min(image.shape[1], math.ceil(plot.x2))
    top, bottom = max(0, math.floor(plot.y1)), min(image.shape[0], math.ceil(plot.y2))
    if left >= right or top >= bottom:
        return []
    ink = _mask(image)
    all_samples = []
    # Overlap the strips by a symbol diameter so neither a tick-offset symbol
    # nor a symbol between labeled ticks is severed at an internal boundary.
    for start in range(left, right, max(1, round(gap))):
        end = min(right, start+max(1,round(gap)))
        x0, x1 = max(left, math.floor(start-2*high)), min(right, math.ceil(end+2*high))
        samples = _circle_samples(image[top:bottom,x0:x1], ink[top:bottom,x0:x1], low, high)
        for sample in samples:
            x, y = sample.center.x+x0, sample.center.y+top
            if not start <= x < end:
                continue
            r = sample.bbox.width/2
            all_samples.append(MarkerCandidate(BBox(x-r,y-r,x+r,y+r), Point(x,y),
                                               sample.area, sample.color_bgr, "circle",
                                               sample.filled, sample.score, sample.reasons))
    seen = set()
    ordered = sorted(all_samples,key=lambda m:m.center.x)
    in_text = [any(item.bbox.contains(m.center) for item in items) for m in ordered]
    for i, a in enumerate(ordered):
        for j in range(i+1, len(ordered)):
            b = ordered[j]
            if b.center.x-a.center.x > 2*gap:
                break
            # OCR may read a ring or a crossed disk as a single character.
            # Two glyphs in words cannot validate one another as chart points.
            if (not (in_text[i] and in_text[j]) and a.filled == b.filled
                    and max(abs(u-v) for u,v in zip(a.color_bgr,b.color_bgr)) < 40
                    and _has_connector(ink,a,b)):
                seen.update((i,j))
    verified = [ordered[i] for i in sorted(seen)]
    return [m for m in verified if not any(
        m.bbox.width < .55*larger.bbox.width and
        math.hypot(m.center.x-larger.center.x, m.center.y-larger.center.y) < .62*larger.bbox.width
        for larger in verified)]


def paired_legend(image, items, markers):
    """Find an aligned pair of labeled horizontal line samples of both fills."""
    if {m.filled for m in markers} != {True,False}:
        return []
    radius = float(np.median([m.bbox.width/2 for m in markers]))
    ink = _mask(image)
    h,w = ink.shape
    found = []
    for item in items:
        name, box = item.text.strip(), item.bbox
        if not name or not any(c.isalpha() for c in name) or len(name) > 32:
            continue
        cy = box.center.y
        y0,y1 = max(0, int(cy-2.4*radius)), min(h,math.ceil(cy+2.4*radius))
        x0,x1 = max(0,int(box.x1-6*radius)), min(w,math.ceil(box.x2))
        if x1-x0 < 4*radius or y1 <= y0:
            continue
        squares = _circle_samples(image[y0:y1,x0:x1],ink[y0:y1,x0:x1],.60*radius,1.35*radius)
        for sample in squares:
            x,y = sample.center.x+x0, sample.center.y+y0
            size = sample.bbox.width/2
            if not (.77*radius <= size <= 1.24*radius and abs(y-cy) <= .55*box.height
                    and x+2.4*size < box.x2 and x-3*size >= 0 and x+3*size < w):
                continue
            # A legend's line runs horizontally on both sides of the sample.
            row = round(y)
            band = max(1,round(.15*size))
            on_line = ink[row-band:row+band+1].any(axis=0)
            away = max(band+2,round(.55*size))
            isolated = on_line & ~ink[row-away].astype(bool) & ~ink[row+away].astype(bool)
            arms = [isolated[round(x-3*size):round(x-1.2*size)],
                    isolated[round(x+1.2*size):round(x+3*size)]]
            if all(len(part) and part.mean() > .2 for part in arms):
                found.append((name, Point(x,y), sample.filled, sample.color_bgr, size))
    pairs = []
    for i,a in enumerate(found):
        for b in found[i+1:]:
            if (a[0] != b[0] and a[2] != b[2] and abs(a[1].x-b[1].x) < .65*radius
                    and 2*radius < abs(a[1].y-b[1].y) < 8*radius):
                pairs.append((a,b))
    labels = {tuple(sorted((entry[2],entry[0]) for entry in pair)) for pair in pairs}
    return [row for pair in pairs for row in pair] if len(labels) == 1 else []


def _column_caps(ink, plot, column):
    """Find horizontal cap middles once, independent of which point owns them."""
    col = round(float(np.median([m.center.x for m in column])))
    radius = float(np.median([m.bbox.width/2 for m in column]))
    half = math.ceil(1.7*radius)
    left, right = max(0,col-half), min(ink.shape[1],col+half+1)
    mid = col-left
    top, bottom = max(0,math.ceil(plot.y1)), min(len(ink),math.ceil(plot.y2))
    rows = []
    for row in range(top, bottom):
        hits = ink[row,left:right]
        if not hits[mid]:
            continue
        white = np.flatnonzero(hits == 0)
        ls, rs = white[white < mid], white[white > mid]
        if not ls.size or not rs.size:
            continue
        wl, wr = mid-int(ls[-1])-1, int(rs[0])-mid-1
        side = min(wl,wr)
        if side < .49*radius or side < .58*max(wl,wr):
            continue
        for marker in column:
            r = marker.bbox.width/2
            dy = abs(row-marker.center.y)
            silhouette = math.sqrt(max(0.,max(0.,r-1.)**2-dy**2))
            if dy >= r or side > silhouette+.14*r:
                continue
            # A horizontal line across the white CENTER of a ring is
            # independently visible on both sides of the central stem.
            if not marker.filled and dy < .50*r and side >= .72*r:
                probe = max(1,round(.30*r))
                hx = max(1,round(.42*r))
                if (top <= row-probe and row+probe < bottom and
                    not ink[np.ix_([row-probe,row+probe],[col-hx,col+hx])].any()):
                    continue
            break
        else:
            rows.append(row)
    return [float(np.mean(band)) for band in np.split(rows, np.flatnonzero(np.diff(rows)>1)+1)
            if 0 < len(band) <= max(3.,.43*radius)]


def _reachable(ink, marker, other_marks, end):
    cy = marker.center.y
    r = marker.bbox.width/2
    direction = 1 if end > cy else -1
    ys = np.arange(round(cy), round(end)+direction, direction)
    if abs(end-cy) < .58*r or not len(ys):
        return False
    # A close pair of touching symbols can share/obscure the stem. Distant
    # symbols stop the search at their center, keeping unrelated bars apart.
    for other in other_marks:
        span = direction*(other.center.y-cy)
        if span > 2.7*r and (end-cy)*direction > span+.22*r:
            return False
    col = round(marker.center.x)
    half = max(1,round(.13*r))
    connected = ink[ys, max(0,col-half):col+half+1].any(axis=1)
    for other in [marker, *other_marks]:
        connected |= np.abs(ys-other.center.y) <= other.bbox.width/2
    gaps = np.flatnonzero(~connected)
    return not any(len(run) > max(1,.16*r)
                   for run in np.split(gaps,np.flatnonzero(np.diff(gaps)>1)+1))


def circle_error_caps(image, plot, markers):
    """Resolve overlapping error bars using observed caps and stem connectivity."""
    from ..errorbars.errorbar_detector import ErrorbarPixels
    ink = _mask(image)
    columns = []
    for marker in sorted(markers,key=lambda m:m.center.x):
        if not columns or marker.center.x-columns[-1][0].center.x > .17*marker.bbox.width:
            columns.append([])
        columns[-1].append(marker)
    results = {}
    for column in columns:
        observed = _column_caps(ink,plot,column)
        reachable, paired, owners = {}, {}, {}
        for marker in column:
            cy = marker.center.y
            others = [m for m in column if m is not marker]
            possible = [e for e in observed if _reachable(ink,marker,others,e)]
            above, below = [e for e in possible if e < cy], [e for e in possible if e > cy]
            reachable[marker] = (above,below)
            # Symmetry can distinguish two interleaved PRINTED cap pairs. It
            # never supplies a missing side. Where both pairs claim one cap,
            # its ownership remains unresolved for both symbols.
            r = marker.bbox.width/2
            pairs = sorted((abs((cy-a)-(b-cy)),a,b) for a in above for b in below
                           if abs((cy-a)-(b-cy)) <= max(.38*r,.09*(b-a)/2))
            if pairs and (len(pairs) == 1 or pairs[1][0]-pairs[0][0] > .22*r):
                _, upper, lower = pairs[0]
                paired[marker] = (upper,lower)
                for end in (upper,lower):
                    owners.setdefault(end,[]).append(marker)
        for marker,(above,below) in reachable.items():
            chosen = []
            for side, possible in enumerate((above,below)):
                if marker in paired:
                    end = paired[marker][side]
                    end = end if len(owners[end]) == 1 else None
                else:
                    unclaimed = [v for v in possible if v not in owners]
                    end = unclaimed[0] if len(unclaimed) == 1 else None
                    if end is not None and any(end in bounds for m, sides in reachable.items()
                                               if m is not marker and m not in paired for bounds in sides):
                        end = None
                chosen.append(end)
            up, down = chosen
            if up is None and down is None:
                continue
            support = [(.95 if abs(v-marker.center.y) > .60*marker.bbox.height else .85)
                       if v is not None else 0. for v in chosen]
            results[marker] = ErrorbarPixels(marker.center,up,down,False,True,max(support),*support)
    return results
