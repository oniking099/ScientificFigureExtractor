"""Shared raster frames and their printed scales, in analysis-image pixels."""
from dataclasses import dataclass, replace
from itertools import combinations
import re

import cv2
import numpy as np

from app.models.schemas import BBox
from .models import AxisGroup, Panel, ReviewState
from .recalc import validate_axis_group


def _number(item):
    text = item.text.strip().replace("−", "-")
    return float(text) if re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", text) else None


def _long_borders(ink, horizontal):
    height, width = ink.shape
    span = width if horizontal else height
    length = max(1, int(.58 * span) | 1)
    kernel = np.ones((1, length) if horizontal else (length, 1), np.uint8)
    mask = cv2.morphologyEx(ink, cv2.MORPH_OPEN, kernel)
    borders = []
    for x, y, w, h, _ in cv2.connectedComponentsWithStats(mask)[2][1:]:
        start, end, thickness, axis = (x, x+w-1, h, y) if horizontal else (y, y+h-1, w, x)
        if thickness <= .012 * min(height, width):
            borders.append((float(axis + (thickness-1)/2), start, end))
    return sorted(borders)


def _scale_words(items, x, top, bottom, width):
    return sorted((i for i in items if _number(i) is not None
                   and x-.14*width <= i.bbox.x2 <= x+.007*width
                   and top-.012*(bottom-top) <= i.bbox.center.y <= bottom+.012*(bottom-top)),
                  key=lambda i: i.bbox.center.y)


def _read_decimal_marks(ink, words):
    """A missed leading dot must be visible beside the digit on its baseline."""
    if not any(re.fullmatch(r"\.\d+", i.text.strip()) for i in words):
        return words
    result = []
    for item in words:
        if not re.fullmatch(r"[1-9]", item.text.strip()):
            result.append(item)
            continue
        box = item.bbox
        top = max(0, int(box.y1)-1)
        left = max(0, int(box.x1-.55*box.height))
        patch = ink[top:int(np.ceil(box.y2))+1, left:int(np.ceil(box.x2))+1]
        blobs = cv2.connectedComponentsWithStats(patch)[2][1:]
        digits = [(x,y,w,h) for x,y,w,h,_ in blobs if h >= .45*box.height and w >= .16*box.height]
        if len(digits) == 1:
            x,y,w,h = digits[0]
            dots = [(dx,dy) for dx,dy,dw,dh,area in blobs
                    if .07*h <= dw <= .33*h and .07*h <= dh <= .34*h
                    and .03*h <= x-(dx+dw) <= .45*h and abs(dy+dh-y-h) <= .18*h
                    and area >= .4*dw*dh]
            if len(dots) == 1:
                item = replace(item, text="."+item.text.strip())
        result.append(item)
    return result


def _marked_positions(ink, spine, start, end, depth, *, short_only=False):
    """Short ink strokes crossing a spine; input is transposed for an X axis."""
    start_idx = max(0, int(start))
    stop = min(ink.shape[0], int(end)+1)
    center = int(round(spine))
    reach = max(2, int(round(.011*depth)))
    mask = np.zeros(stop - start_idx, dtype=bool)
    for sign in (-1, 1):
        edge = center + sign*reach
        if 0 <= edge < ink.shape[1]:
            a, b = sorted((center, edge))
            connected = ink[start_idx:stop, a:b+1].mean(axis=1) >= .85
            far = center + sign*max(reach+1, round(.07*depth))
            if short_only and 0 <= far < ink.shape[1]:
                connected &= ink[start_idx:stop, far] == 0
            mask |= connected
    indices = np.flatnonzero(mask)
    runs = np.split(indices, np.flatnonzero(np.diff(indices) > 1)+1)
    positions = [float(start), float(end)]
    for run in runs:
        if len(run) and len(run) <= .025*(end-start):
            positions.append(float((run[0]+run[-1])/2 + start_idx))
    return sorted(positions)


def _horizontal_words(items, left, right, baseline, height):
    words = [i for i in items if left <= i.bbox.center.x <= right
             and baseline <= i.bbox.center.y <= baseline+.12*height
             and i.bbox.width > 0 and i.text.strip()]
    if not words:
        return []
    nearest = min(words, key=lambda i: i.bbox.y1)
    return sorted((i for i in words if abs(i.bbox.center.y-nearest.bbox.center.y)
                   <= .65*max(i.bbox.height,nearest.bbox.height)), key=lambda i:i.bbox.center.x)


def _numeric_consensus(observations, span):
    """Exclude conflicting OCR literals only with a unique majority fit in pixel space."""
    if len(observations) < 3:
        return observations
    candidates = set()
    for (a, ap), (b, bp) in combinations(observations, 2):
        av, bv = _number(a), _number(b)
        if av == bv or abs(ap-bp) < .12*span:
            continue
        indices = tuple(i for i, (item, pixel) in enumerate(observations)
                        if abs(pixel - ap - (_number(item)-av)*(bp-ap)/(bv-av)) <= .014*span)
        candidates.add(indices)
    if not candidates:
        return []
    largest = max(map(len, candidates))
    best = [c for c in candidates if len(c) == largest]
    if len(best) != 1 or largest < 3 or largest * 2 <= len(observations):
        return []
    return [observations[i] for i in best[0]]


def _axis(engine, panel, role, words, marks, span):
    direction = "bottom" if role == "x" else "left"
    observed = []
    for item in words:
        center = item.bbox.center.x if role == "x" else item.bbox.center.y
        anchor = min(marks, key=lambda v: abs(v-center), default=center)
        observed.append((item, anchor if abs(anchor-center) <= .012*span else center))
    if observed and all(_number(i) is not None for i, _ in observed):
        supported = _numeric_consensus(observed, span)
        if len(supported) < len(observed):
            panel.warnings.append(dict(code="SHARED_GRID_TICK_CONFLICT", level="WARNING",
                message=f"{role.upper()} 轴存在与其余刻度冲突的文字，请核对原图。",
                rejected=[dict(text=i.text, pixel=p) for i,p in observed if (i,p) not in supported]))
        observed = supported
    anchors = {(i.bbox.x1,i.bbox.y1,i.bbox.x2,i.bbox.y2): p for i,p in observed}
    group = engine._build_axis_group(role, direction, [i for i,_ in observed], panel, pixel_anchors=anchors)
    if group is not None and validate_axis_group(group)[0]:
        return group
    panel.warnings.append(dict(code="SHARED_GRID_SCALE_PENDING", level="WARNING",
        message=f"已确定独立子图范围，{role.upper()} 轴缺少一致的刻度，请对照原图定标。"))
    return AxisGroup(role=role, side=direction, model_type="unknown", review_state=ReviewState.FORCED_REVIEW)


@dataclass
class SharedBitmapGrid:
    xs: list
    ys: list
    ink: np.ndarray
    scale_rows: list
    verified: bool

    def independently_marked_frames(self):
        """Repeated short ticks on the internal horizontal AND vertical axes."""
        if len(self.xs) < 3:
            return []
        def internal(ink, axis, start, end, depth):
            return [v for v in _marked_positions(ink, axis, start, end, depth, short_only=True)
                    if start+.04*(end-start) < v < end-.04*(end-start)]
        rows = list(zip(self.ys, self.ys[1:]))
        cols = list(zip(self.xs, self.xs[1:]))
        if any(len(internal(self.ink.T, bottom, left, right, bottom-top)) < 3
               for top,bottom in rows[:-1] for left,right in cols):
            return []
        if any(len(internal(self.ink, left, top, bottom, right-left)) < 2
               for top,bottom in rows for left,right in cols[1:]):
            return []
        return [(left, top, right, bottom) for top,bottom in rows for left,right in cols]

    def analyze(self, engine, target, image, items):
        from app.axes.axis_detector import AxisDetectionResult
        from app.detection.caption_detector import TextItem
        from ..markers.raster_mean_dashes import bind_dash_categories, printed_dash_legend
        panels = []
        h, w = self.ink.shape
        dash_legend = printed_dash_legend(image,items)
        for row, (top, bottom) in enumerate(zip(self.ys, self.ys[1:])):
            for col, (left,right) in enumerate(zip(self.xs, self.xs[1:])):
                region = (0 if col==0 else int(left), 0 if row==0 else int(top),
                          w if col==len(self.xs)-2 else int(np.ceil(right)),
                          h if row==len(self.ys)-2 else int(np.ceil(bottom)))
                frame = (left, top, right, bottom)
                panel = Panel(label=chr(ord("a")+len(panels)), bbox_analysis=region,
                              plot_bbox_analysis=frame, isolation_bbox=frame)
                panel.collection["point_region_evidence"] = dict(source="shared_raster_frame", bbox=list(frame))
                panel.warnings.append(dict(code="INDEPENDENT_XY_FRAME", level="INFO",
                    message="由连续边框及重复刻度确认独立子图。"))
                y_col = 0
                ywords = self.scale_rows[row]
                if col:
                    local = _scale_words(items, left, top, bottom, right-left)
                    if len(local) >= 2 and local[-1].bbox.center.y-local[0].bbox.center.y > .2*(bottom-top):
                        y_col = col
                        ywords = _read_decimal_marks(self.ink, local)
                ymarks = _marked_positions(self.ink, self.xs[y_col], top, bottom, right-left)
                if y_col != col:
                    local_marks = _marked_positions(self.ink, left, top, bottom, right-left)
                    internal = [m for m in local_marks if top+.04*(bottom-top) < m < bottom-.04*(bottom-top)]
                    if len(internal) >= 2 and sum(any(abs(m-y) < .012*(bottom-top) for y in ymarks)
                                                   for m in internal) < 2:
                        ywords = []
                # An independently printed right scale must not be silently
                # assigned to the left-axis series. Hold until ownership is known.
                far_right = [i for i in items if _number(i) is not None and right <= i.bbox.x1 < right+.09*(right-left)
                             and top+.025*(bottom-top) < i.bbox.center.y < bottom-.025*(bottom-top)]
                if (len(far_right) >= 2 and max(i.bbox.center.y for i in far_right)
                        - min(i.bbox.center.y for i in far_right) > .2*(bottom-top)):
                    ywords = []
                y = _axis(engine, panel, "y", ywords, ymarks, bottom-top)
                x_row = len(self.ys)-2
                xwords = _horizontal_words(items, left, right, self.ys[-1], bottom-top)
                if row != x_row:
                    local = _horizontal_words(items, left, right, bottom, bottom-top)
                    if len(local) >= 2 and local[-1].bbox.center.x-local[0].bbox.center.x > .25*(right-left):
                        x_row, xwords = row, local
                xmarks = _marked_positions(self.ink.T, self.ys[x_row+1], left, right, bottom-top)
                x = _axis(engine, panel, "x", xwords, xmarks, right-left)
                panel.axis_groups = [x, y]
                panel.collection["shared_scale_sources"] = {
                    "x": {"row": x_row, "column": col} if x.model_params else None,
                    "y": {"row": row, "column": y_col} if y.model_params else None}
                if (not validate_axis_group(x)[0] and validate_axis_group(y)[0] and
                        bind_dash_categories(engine,image,panel,dash_legend,xwords,panels)):
                    panel.warnings=[warn for warn in panel.warnings if warn.get("code")!="SHARED_GRID_SCALE_PENDING"]
                    labels=[i for i in items if self.xs[0]-.40*(right-left)<i.bbox.center.x<self.xs[0]
                            and top<i.bbox.center.y<bottom and i.bbox.height>2*i.bbox.width
                            and re.fullmatch(r"[A-Za-z][A-Za-z0-9₂ ,\-]+",i.text.strip())]
                    if len(labels)==1:
                        title=labels[0].text.strip()
                        y.calibration_evidence["rotated_row_title"]=title
                        if "," in title:
                            # A subscript may be read as punctuation in rotated
                            # bitmap type. Require the figure's printed caption.
                            hits=re.findall(re.escape(title).replace(",",r"[0-9₂]"),
                                            target.caption or "",flags=re.I)
                            title=hits[0] if len(set(hits))==1 else ""
                        y.label=title
                    phrase=xwords[0].text.strip()
                    match=re.fullmatch(r"(\d+)([A-Za-z]+)",phrase)
                    if match:
                        hits=re.findall(r"\b"+re.escape(match[1])+r"\s+"+re.escape(match[2])+r"\b",
                                        target.caption or "",flags=re.I)
                        if len(set(hits))==1:
                            panel.title=hits[0]
                            for series in panel.series:
                                for p in series.points:
                                    p.extra["printed_period"]=panel.title
                    panel.collection["shared_scale_sources"]["x"] = dict(row=x_row,column=col,
                        period=xwords[0].text,source="legend_and_measured_dashes")
                    panels.append(panel)
                    continue
                if validate_axis_group(x)[0] and validate_axis_group(y)[0]:
                    x0, y0, x1, y1 = region
                    local_items = [TextItem(i.text, BBox(i.bbox.x1-x0, i.bbox.y1-y0,
                        i.bbox.x2-x0,i.bbox.y2-y0), i.confidence, i.source)
                        for i in items if BBox(*region).contains(i.bbox.center)]
                    detection = AxisDetectionResult(plot_bbox=BBox(left-x0,top-y0,right-x0,bottom-y0),
                        x_axis_y=bottom-y0,y_axis_x=left-x0,confidence=1.0)
                    engine._parse_panel_points(image[y0:y1,x0:x1], panel, target, local_items, detection)
                panels.append(panel)
        return panels


def review_scatter_candidates(crop, panel, items):
    """Do not publish a frame stroke or printed annotation as an observed marker."""
    x0, y0 = map(int, panel.bbox_analysis[:2])
    left, top, right, bottom = panel.plot_bbox_analysis
    width, height = right-left, bottom-top
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    _, ink = cv2.threshold(gray, 0, 1, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(ink)
    radius = max(1, round(.006*min(width,height)))
    rejected = []
    taken = {s.name.casefold() for s in panel.series}
    rejected_labels = []
    for series in panel.series:
        if (any("marker_shape" in p.extra for p in series.points) and
                re.match(r"^\s*(?:sig[.\s]|p\s*[<=>]|n\.?s\.?$|\*+$)", series.name, re.I)):
            rejected_labels.append(series.name)
            index = 1
            while f"series {index}" in taken:
                index += 1
            series.name = f"Series {index}"
            taken.add(series.name.casefold())
        kept = []
        for point in series.points:
            if "marker_shape" not in point.extra:
                kept.append(point)
                continue
            x, y = point.pixel_x, point.pixel_y
            cx, cy = round(x-x0), round(y-y0)
            reason = ""
            if not (left <= x <= right and top <= y <= bottom):
                reason = "outside_frame"
            elif any(len(i.text.strip()) > 1 and i.bbox.x1 <= cx <= i.bbox.x2
                     and i.bbox.y1 <= cy <= i.bbox.y2 for i in items):
                reason = "printed_text"
            elif (min(x-left, right-x) < .06*width or min(y-top, bottom-y) < .07*height):
                near = labels[max(0,cy-radius):cy+radius+1, max(0,cx-radius):cx+radius+1]
                components = [stats[j] for j in np.unique(near) if j]
                if any(w > .55*width or h > .55*height for _,_,w,h,_ in components):
                    reason = "connected_to_frame"
            if reason:
                rejected.append(dict(pixel=[x,y], reason=reason))
            else:
                point.review_state = ReviewState.FORCED_REVIEW
                kept.append(point)
        series.points = kept
    panel.series = [s for s in panel.series if s.points]
    panel.warnings = [w for w in panel.warnings if w.get("code") != "SHARED_GRID_SCATTER_REVIEW"]
    if rejected or panel.series:
        panel.warnings.append(dict(code="SHARED_GRID_SCATTER_REVIEW", level="WARNING",
            message=f"有 {len(rejected)} 个位置落在轴框、图外或印刷文字处，已保留候选记录。"
                    "其余散点的符号、系列和误差请按原图逐点核对。", candidates=rejected,
            excluded_statistical_labels=rejected_labels))
    return bool(panel.series)


def shared_bitmap_grid(image, items):
    """Intersect full-length axes and verify that the outer scale restarts on each row."""
    h, w = image.shape[:2]
    if min(h,w) < 20:
        return None
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    _, ink = cv2.threshold(gray, 0, 1, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    horizontals, verticals = _long_borders(ink, True), _long_borders(ink, False)
    if len(horizontals) < 3 or len(verticals) < 2:
        return None
    xs, ys = [x for x,_,_ in verticals], [y for y,_,_ in horizontals]
    if (min(np.diff(xs)) < .10*w or min(np.diff(ys)) < .09*h
            or any(a > xs[0]+.025*w or b < xs[-1]-.025*w for _,a,b in horizontals)
            or any(a > ys[0]+.025*h or b < ys[-1]-.025*h for _,a,b in verticals)):
        return None
    scales = [_read_decimal_marks(ink, _scale_words(items, xs[0], top, bottom, xs[1]-xs[0]))
              for top,bottom in zip(ys,ys[1:])]
    fits = []
    for words, top, bottom in zip(scales,ys,ys[1:]):
        supported = _numeric_consensus([(i, i.bbox.center.y) for i in words], bottom-top)
        if len(supported) < 2:
            break
        (start,sp), (end,ep) = supported[0], supported[-1]
        if ep-sp < .25*(bottom-top) or _number(start)==_number(end):
            break
        slope = (_number(end)-_number(start))/(ep-sp)
        fits.append((slope, _number(start)+slope*(top-sp), _number(end)+slope*(bottom-ep)))
    # On an ordinary grid the scale continues across the horizontal rules.
    # Independent rows have a reset in the opposite direction to the scale.
    verified = len(fits) == len(scales) and all(
        a*c > 0 and (b-next_top)*a > 0 and abs(b-next_top) > .10*min(abs(a),abs(c))*min(np.diff(ys))
        for (a,_,b),(c,next_top,_) in zip(fits,fits[1:]))
    return SharedBitmapGrid(xs, ys, ink, scales, verified)


def pending_layout(target, width, height):
    panel = Panel(label="待分图", bbox_analysis=(0,0,width,height))
    panel.collection["needs_region"] = True
    panel.collection["unresolved_multi_panel"] = True
    panel.warnings.append(dict(code="MULTI_PANEL_LAYOUT_PENDING", level="WARNING",
        message="识别到多个坐标系，子图边界尚未核实。请框选单个子图，或重新识别整图布局。"))
    target.panels = [panel]
    target.selected_panel_ids = [panel.panel_id]
    return target


def verify_smart_raster_layout(image, scope, panels):
    """Reject model units that merge independently observed raster coordinate systems."""
    grid = shared_bitmap_grid(image, [])
    if grid is None:
        return
    owners = set()
    for frame in grid.independently_marked_frames():
        if any(frame[k] < scope[k] or frame[k+2] > scope[k+2] for k in (0,1)):
            continue
        x,y = (frame[0]+frame[2])/2, (frame[1]+frame[3])/2
        matched = [p.panel_id for p in panels if p.bbox_analysis[0] <= x <= p.bbox_analysis[2]
                   and p.bbox_analysis[1] <= y <= p.bbox_analysis[3]]
        if len(matched) != 1 or matched[0] in owners:
            raise ValueError("原图共边网格内有各自带刻线的独立子图，布局结果合并或漏列了坐标系。")
        owners.add(matched[0])
