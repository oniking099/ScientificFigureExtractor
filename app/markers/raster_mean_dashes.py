"""Measure horizontal colored symbols crossed by a separate dark error stem."""
from __future__ import annotations

import cv2
import numpy as np
import re

from ..workbench.models import DataPoint, Series
from ..workbench.vertical_error import Endpoint, adopt_candidates


def printed_dash_legend(image, items):
    """Pair the ordered words in one printed legend line to its measured swatches."""
    for item in items:
        names = re.findall(r"[A-Za-z0-9]+", item.text)
        if len(names) < 2 or len(set(names)) != len(names):
            continue
        b = item.bbox
        x0,y0 = max(0,int(b.x1-b.height)), max(0,int(b.y1))
        roi = image[y0:int(np.ceil(b.y2))+1,x0:int(np.ceil(b.x2))+1]
        if not roi.size or roi.ndim!=3:
            continue
        mask=np.uint8(roi.max(2)-roi.min(2)>70)
        samples=[]
        for x,y,w,h,count in cv2.connectedComponentsWithStats(mask)[2][1:]:
            if 2.8*h <= w <= 15*h and count >= .6*w*h:
                ink=roi[y:y+h,x:x+w][mask[y:y+h,x:x+w]!=0]
                samples.append((int(x),tuple(map(int,np.median(ink,axis=0)))))
        if len(samples)==len(names):
            return [(name,color) for name,(_,color) in zip(names,sorted(samples))]
    return []


def bind_dash_categories(engine, image, panel, legend, period, earlier):
    """A shared-grid column can name the period while legend colors name its x slots."""
    from ..workbench.models import AxisTick
    if not legend or len(period)!=1:
        return False
    x0,y0,x1,y1=map(int,panel.bbox_analysis)
    known=[p for other in earlier if other.collection.get("shared_scale_sources",{}).get("x")
           and other.collection["shared_scale_sources"]["x"].get("period")==period[0].text
           for s in other.series for p in s.points if p.extra.get("measured_dash_size")]
    if not add_mean_dashes(image[y0:y1,x0:x1],panel,[],known):
        return False
    measured=[(s,p) for s in panel.series for p in s.points]
    if len(measured)!=len(legend):
        panel.series=[]
        return False
    matches=[]
    for series,point in sorted(measured,key=lambda pair:pair[1].pixel_x):
        colors = [(np.linalg.norm(np.array(color)-series.color_bgr),name) for name,color in legend]
        best,second=sorted(colors)[:2]
        if best[0]>100 or second[0]-best[0]<10:
            panel.series=[]
            return False
        matches.append((series,point,best[1]))
    if len({name for _,_,name in matches})!=len(matches):
        panel.series=[]
        return False
    axis=panel.group("x")
    axis.ticks=[AxisTick(pixel=p.pixel_x,value=float(i),text=name,kind="category")
                for i,(_,p,name) in enumerate(matches)]
    engine.recalc.refit_axis_group(axis,force_type="category")
    panel.title=period[0].text.strip()
    for series,point,name in matches:
        series.name=name
        point.extra["printed_period"]=panel.title
    axis.calibration_evidence["printed_legend_categories"]=[
        dict(text=name,color=list(color)) for name,color in legend]
    engine._postprocess_points(panel)
    return True


def _stem_sides(dark, x, y, width, height):
    """Follow contiguous neutral ink from each side of the colored center."""
    cx = round(x + (width-1)/2)
    reach = max(1, round(.10*width))
    sides = []
    for row, direction in ((y-1,-1),(y+height,1)):
        stem_rows = []
        while 0 <= row < dark.shape[0] and len(stem_rows) < 4*width:
            strip = dark[row, cx-reach:cx+reach+1]
            if not strip.any():
                break
            stem_rows.append(row)
            row += direction
        if len(stem_rows) < max(2, .15*height):
            return None
        # A cap must be separate from the dash and wider than the shaft.
        widths = []
        for py in stem_rows:
            cols = np.flatnonzero(dark[py,x:x+width])
            if len(cols) and np.all(np.diff(cols) <= 2):
                widths.append((int(cols[-1]-cols[0]+1),py))
        cap = None
        if widths:
            tip = [(w,py) for w,py in widths if abs(py-stem_rows[-1]) <= .12*width]
            cap_width = max((w for w,_ in tip),default=0)
            if cap_width >= max(.17*width, 1.45*np.median([w for w,_ in widths])):
                cap = float(np.mean([py for w,py in tip if w >= .9*cap_width]))
        sides.append(cap)
    return sides


def add_mean_dashes(crop, panel, items, known=()):
    """Merge a measured layer and remove only attributable duplicates/frames."""
    if crop.ndim != 3 or not panel.group("y") or not panel.group("x"):
        return False
    sx,sy = map(int,panel.bbox_analysis[:2])
    region = panel.isolation_bbox or panel.bbox_analysis
    x0,y0 = max(0,round(region[0])-sx), max(0,round(region[1])-sy)
    x1,y1 = min(crop.shape[1],round(region[2])-sx), min(crop.shape[0],round(region[3])-sy)
    area = crop[y0:y1,x0:x1]
    if not area.size:
        return False
    chroma = area.max(axis=2)-area.min(axis=2)
    mask = np.uint8(chroma > 70)
    if not mask.any():
        return False
    dark = (area.max(axis=2) < 155) & (chroma < 60)
    shapes = cv2.connectedComponentsWithStats(mask)[2][1:]
    dashes = []
    for x,y,w,h,count in shapes:
        if not (3*h <= w <= 15*h and w <= .12*area.shape[1] and count >= .6*w*h):
            continue
        sides = _stem_sides(dark,x,y,w,h)
        color = tuple(map(int,np.median(area[y:y+h,x:x+w][mask[y:y+h,x:x+w] != 0],axis=0)))
        cx,cy = x+(w-1)/2+sx+x0, y+(h-1)/2+sy+y0
        if sides is None:
            if not any(abs(p.pixel_x-cx)<=.35*w and .7*w<=p.extra["measured_dash_size"][0]<=1.4*w
                       and max(abs(a-b) for a,b in zip(color,p.extra["marker_color"]))<50 for p in known):
                continue
            sides = []
        caps = [Endpoint(cx,py+sy+y0,"raster",.85,"同一短横中心的竖茎连接横向端帽")
                for py in sides if py is not None]
        dashes.append((cx,cy,w,h,color,caps))
    if len(dashes) < 2:
        return False
    # A second, independently supported symbol at another x confirms this
    # measured shape family. No assumption about the number of treatments.
    dashes = [d for d in dashes if any(abs(d[0]-p[0]) > d[2] and
              .7*d[2] <= p[2] <= 1.4*d[2] and .65*d[3] <= p[3] <= 1.55*d[3] for p in dashes)]
    if not dashes:
        return False
    frame = panel.plot_bbox_analysis or region
    left, right = (round(v-sx-x0) for v in (frame[0],frame[2]))
    spine_band = max(1,round(.10*np.median([d[2] for d in dashes])))
    def vertical_spine(col):
        band = dark[:,max(0,col-spine_band):min(dark.shape[1],col+spine_band+1)]
        return band.size and np.max(band.mean(axis=0)) > .75
    left_spine, right_spine = vertical_spine(left), vertical_spine(right)
    _,components,stats,_ = cv2.connectedComponentsWithStats(dark.astype("uint8"))

    def printed_annotation(px,py,width):
        # Only examine neutral ink next to the measured symbol's stem. A
        # letter's off-center counter or concave asymmetric outline differs
        # from an independent circle, square, diamond or filled triangle.
        u,v = round(px-sx-x0), round(py-sy-y0)
        radius = max(1,round(.14*width))
        ids = np.unique(components[max(0,v-radius):v+radius+1,max(0,u-radius):u+radius+1])
        for index in ids[ids != 0]:
            l,t,w,h,_ = stats[index]
            if not (.20*width <= w <= 1.5*width and .2*width <= h <= 1.5*width):
                continue
            mask = np.uint8(components[t:t+h,l:l+w] == index)
            contours,tree = cv2.findContours(mask,cv2.RETR_CCOMP,cv2.CHAIN_APPROX_SIMPLE)
            for contour,links in zip(contours,tree[0]):
                if links[3] >= 0 and cv2.contourArea(contour) > .06*w*h:
                    a,b,c,d = cv2.boundingRect(contour)
                    if abs(b+d/2-h/2) > .12*h or abs(a+c/2-w/2) > .12*w:
                        return True
                elif links[3] < 0 and links[2] < 0:
                    solidity = cv2.contourArea(contour)/max(1,cv2.contourArea(cv2.convexHull(contour)))
                    if solidity < .7 and np.count_nonzero(mask != mask[:,::-1]) > .45*mask.sum():
                        return True
        return False

    def duplicate_or_frame(p):
        if (left_spine and p.pixel_x < frame[0]) or (right_spine and p.pixel_x > frame[2]):
            return True
        if any(abs(p.pixel_x-x) <= .55*w and abs(p.pixel_y-y) <= .6*h for x,y,w,h,_,_ in dashes):
            return True
        for x,y,w,h,_,_ in dashes:
            if abs(p.pixel_x-x) <= .60*w and h < abs(p.pixel_y-y) <= 3*w:
                if printed_annotation(p.pixel_x,p.pixel_y,w):
                    return True
        box = p.extra.get("bar_bbox")
        if box:
            height = frame[3]-frame[1]
            covers_frame = box[1] <= frame[1]+.015*height and box[3] >= frame[3]-.015*height
            if covers_frame and sum(box[0] < x < box[2] and box[1] < y < box[3]
                                    for x,y,*_ in dashes) >= 2:
                return True
        # Recognized text at an automatically proposed center, e.g. an axis digit.
        return any(i.text.strip() and i.bbox.x1 <= p.pixel_x-sx <= i.bbox.x2
                   and i.bbox.y1 <= p.pixel_y-sy <= i.bbox.y2 for i in items)

    for series in panel.series:
        series.points = [p for p in series.points if not duplicate_or_frame(p)]
    panel.series = [s for s in panel.series if s.points]
    layer = []
    group = panel.group("y","left") or panel.group("y")
    for x,y,width,height,color,caps in sorted(dashes,key=lambda d:d[0]):
        series = next((s for s in layer if max(abs(a-b) for a,b in zip(s.color_bgr,color)) <= 45),None)
        if series is None:
            series = Series(name=f"系列 {len(panel.series)+len(layer)+1}", marker_shape="dash",
                            color_bgr=color,axis_group_id=group.group_id)
            layer.append(series)
        point = DataPoint(pixel_x=x,pixel_y=y,confidence=.9,source="auto",
                          extra=dict(marker_shape="dash",marker_color=list(color),
                                     measured_dash_size=[int(width),int(height)]))
        if len(caps) == 2:
            adopt_candidates(point,caps)
        else:
            point.extra["error_review_reason"] = "短横中心已定位，端帽证据不完整，请在原图选端。"
        series.points.append(point)
    panel.series.extend(layer)
    if not any(p.extra.get("layer") == "bar" for s in panel.series for p in s.points):
        panel.collection.pop("raster_bar_chart",None)
    return True
