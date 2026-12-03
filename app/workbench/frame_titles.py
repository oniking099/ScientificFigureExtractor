"""Bind titles outside measured bitmap frames to the row or column they describe."""
from __future__ import annotations

import re

import cv2
import numpy as np

from .metric_units import caption_category_title, split_metric_label


def _vertical_lines(image, frame):
    """Find compact, vertically written lines in the margin, excluding rows of tick numbers."""
    left, top, right, bottom = map(round, frame)
    x0 = max(0, left - round(.36 * (right - left)))
    inset = max(1, round(.006 * (bottom - top)))
    y0, y1 = max(0, top + inset), min(len(image), bottom - inset)
    margin = image[y0:y1, x0:max(x0,left-inset)]
    if not margin.size:
        return
    ink = cv2.cvtColor(margin, cv2.COLOR_BGR2GRAY) < 165
    columns = np.flatnonzero(ink.any(axis=0))
    for band in np.split(columns, np.where(np.diff(columns) > max(2, round(.005*(bottom-top))))[0] + 1):
        if not len(band):
            continue
        a, b = band[0], band[-1] + 1
        occupied = np.flatnonzero(ink[:, a:b].any(axis=1))
        if (len(occupied) < 2.7*(b-a) or np.diff(occupied).max(initial=0) > 1.2*(b-a)
                or occupied[-1]-occupied[0] < 3*(b-a)):
            continue
        pad = max(2, round(.15*(b-a)))
        box = (max(0, x0+a-pad), max(0, y0+occupied[0]-pad),
               min(image.shape[1], x0+b+pad), min(y1, y0+occupied[-1]+pad+1))
        crop = image[box[1]:box[3], box[0]:box[2]]
        yield cv2.rotate(crop, cv2.ROTATE_90_CLOCKWISE), [int(v) for v in box]


def _bottom_title(items, bounds, caption):
    left, top, right, bottom = bounds
    words = sorted((i for i in items if i.text.strip() and i.bbox.y1 >= bottom
                    and i.bbox.center.y < bottom+.32*(bottom-top)
                    and left <= i.bbox.center.x <= right), key=lambda i:i.bbox.center.y)
    rows = []
    for word in words:
        if not rows or abs(word.bbox.center.y-rows[-1][0].bbox.center.y) > .65*word.bbox.height:
            rows.append([])
        rows[-1].append(word)
    if not rows:
        return None
    last = sorted(rows[-1], key=lambda i:i.bbox.x1)
    labels = [i.text.strip() for i in last]
    width = right-left
    midpoint = (last[0].bbox.x1+last[-1].bbox.x2)/2
    continuous = all(b.bbox.x1-a.bbox.x2 < 1.6*max(a.bbox.height,b.bbox.height)
                     for a,b in zip(last,last[1:]))
    # A title sits under the tick row. With just one row of category names, the
    # individual names are observations and do not form a concatenated title.
    if (len(rows) > 1 and continuous and abs(midpoint-(right+left)/2) < .22*width
            and any(re.search(r'[A-Za-z]{2,}', value) for value in labels)):
        text = ' '.join(labels)
        name, unit = split_metric_label(text)
        return name, unit, text
    category = caption_category_title(caption, labels)
    if category:
        return category, '', ' / '.join(labels)
    return None


def apply_printed_headers(engine, target, image, items, panels):
    """Called on newly recognized panels. A stored user project is never reanalysed on load."""
    from .printed_axis_title import read_printed_y

    frames = [(p, p.plot_bbox_analysis) for p in panels if p.plot_bbox_analysis]
    if not frames or not (engine._ocr_engine or engine._ocr_provider):
        return
    if len(frames) > 1 and not all(
            p.collection.get('point_region_evidence', {}).get('source') == 'shared_raster_frame'
            for p,_ in frames):
        return
    caption = target.caption or ''
    rows = sorted({round(box[1]) for _, box in frames})
    cols = sorted({round(box[0]) for _, box in frames})
    grid = {(rows.index(round(box[1])), cols.index(round(box[0]))): (panel, box)
            for panel, box in frames}
    bottom_frames = [box for (row, _), (_, box) in grid.items() if row == len(rows)-1]
    bottom_bounds = (min(b[0] for b in bottom_frames), min(b[1] for b in bottom_frames),
                     max(b[2] for b in bottom_frames), max(b[3] for b in bottom_frames))
    shared_x = _bottom_title(items, bottom_bounds, caption)
    vertical = {}
    for index, (panel, box) in grid.items():
        sources = panel.collection.get('shared_scale_sources', {})
        source = sources.get('y')
        donor = (source['row'], source['column']) if source else index
        y = panel.group('y')
        if y and y.side == 'left' and donor in grid:
            if donor not in vertical:
                found = []
                for line, region in _vertical_lines(image, grid[donor][1]):
                    reading = read_printed_y(engine, line, target.page_no, caption)
                    if reading:
                        found.append((*reading, region))
                vertical[donor] = found[0] if len(found) == 1 else None
            title = vertical[donor]
            if (title and (donor == index or not y.label or y.label == title[0])
                    and (not y.unit or y.unit == title[1])):
                y.label, y.unit, region = title
                panel.warnings.append({'code':'PRINTED_AXIS_TITLE','level':'INFO',
                                       'message':'已核对纵轴名称及单位。','axis_group_id':y.group_id,
                                       'name':y.label,'unit':y.unit,'bbox':region})
        x = panel.group('x')
        source = sources.get('x')
        donor = (source['row'], source['column']) if source else index
        if not x or donor not in grid or donor[0] != len(rows)-1:
            continue
        local = _bottom_title(items, grid[donor][1], caption)
        title = local or shared_x
        if (title and (not x.label or x.label == title[0]) and
                (not x.unit or x.unit == title[1])):
            x.label, x.unit = title[:2]
            panel.warnings.append({'code':'PRINTED_AXIS_TITLE','level':'INFO',
                                   'message':'横轴名称由底部标签行和图注核对。','axis_group_id':x.group_id,
                                   'name':x.label,'unit':x.unit,'original':title[2]})
