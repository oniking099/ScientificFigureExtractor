# -*- coding: utf-8 -*-
"""【批2·项1】柱状结构证据：与数量无关的结构判据（替换 ≥8 魔法数字）。

判据（全部相对图幅归一化，符合 V3 纲领）：
  区域内实心彩色/暗色块 ≥3 个，且
  ① 宽度同质（宽度变异系数 <0.45）
  ② 底边 y 对齐（std < 8% 图高）——柱底贴基线
  ③ 群底边位于图下半部（y > 45% 图高）——排除顶部图例色块行
  ④ 单块高 ≥8px 且宽 ≥4px（排除小噪声/星号字形）
  ⑤ 连通域至少填满其包围框的一半——排除空心轴框/稀疏折线
图例色块（顶部横排小块）不满足 ②③；折线/散点不满足宽度同质的成排结构。
"""

from __future__ import annotations

import cv2
import numpy as np


def outlined_bar_rectangles(image, plot, axis_y=None):
    """Closed body interiors separate adjacent hollow/light bars from their ink.

    Return measured rectangles only. The baseline and long rectangular sides
    exclude legend boxes, letter holes and square point markers.
    """
    x1, y1 = max(0, int(plot.x1)), max(0, int(plot.y1))
    x2, y2 = min(image.shape[1], int(np.ceil(plot.x2))), min(image.shape[0], int(np.ceil(plot.y2)))
    gray = cv2.cvtColor(image[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
    if gray.size == 0:
        return []
    background, dark = np.percentile(gray, [90, 1])
    if background - dark < 25:
        return []
    # Separate outline ink from the observed fills, not at a fixed fraction of
    # white. A fixed midpoint merges dark gray bodies with their black borders.
    foreground = gray[gray < background - .05 * (background-dark)]
    if not foreground.size:
        return []
    ink_level, _ = cv2.threshold(foreground.reshape(-1, 1), 0, 255,
                                 cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    mask = (gray <= ink_level).astype(np.uint8)
    contours, hierarchy = cv2.findContours(mask, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
    if hierarchy is None:
        return []
    h, w = gray.shape
    baseline = float(axis_y) - y1 if axis_y is not None else h
    if axis_y is None:
        rows = np.flatnonzero(mask.sum(axis=1) > .5*w)
        rows = rows[rows >= .45*h]
        if len(rows):
            baseline = float(rows[-1])
    tol = max(2, .025 * h)
    rectangles = []
    for contour, relation in zip(contours, hierarchy[0]):
        if relation[3] < 0:
            continue
        x, y, bw, bh = cv2.boundingRect(contour)
        if not (.008 * w <= bw < .6 * w and bh >= .035 * h):
            continue
        if bh < bw and bw < .06 * w:
            continue
        if abs(y + bh - baseline) > tol or cv2.contourArea(contour) < .80 * bw * bh:
            continue
        # Enclosed plot/background regions are not isolated rectangular bodies.
        # A real error stem indents the interior at the top: demanding exactly
        # four polygon vertices would discard the very bars carrying errors.
        edge = max(1, int(round(.015*bw)))
        left_support = mask[y:y+bh, max(0,x-edge):x+edge+1].any(axis=1).mean()
        right_support = mask[y:y+bh, max(0,x+bw-edge-1):min(w,x+bw+edge)].any(axis=1).mean()
        if min(left_support, right_support) < .75:
            continue
        interior = image[y1+y+max(1,bh//5):y1+y+max(2,4*bh//5),
                         x1+x+max(1,bw//5):x1+x+max(2,4*bw//5)]
        if not interior.size:
            continue
        color = tuple(int(v) for v in np.median(interior.reshape(-1, 3), axis=0))
        rectangles.append(((float(x+x1), float(y+y1), float(x+x1+bw), float(y+y1+bh)), color))
    return sorted(rectangles)


def _bar_saturation_gate(hsv_region: np.ndarray) -> float:
    """从边缘背景估计饱和门，避免宽柱占据全区分位数后抬高自己的门。"""
    if hsv_region.size == 0:
        return 35.0
    saturation = hsv_region[..., 1]
    border = max(1, int(round(0.02 * min(saturation.shape))))
    perimeter = np.concatenate((
        saturation[:border, :].ravel(), saturation[-border:, :].ravel(),
        saturation[border:-border, :border].ravel(),
        saturation[border:-border, -border:].ravel(),
    ))
    bg_s = float(np.median(perimeter))
    return float(np.clip(bg_s + 25.0, 35.0, 80.0))


def bar_fill_pattern(interior):
    """Distinguish plain paper, one diagonal, or two intersecting diagonals."""
    if min(interior.shape, default=0) < 3:
        return None
    if np.mean(interior < 160) < .05 and np.median(interior) > 210:
        return 'plain'
    dx = cv2.Sobel(interior, cv2.CV_32F, 1, 0)
    dy = cv2.Sobel(interior, cv2.CV_32F, 0, 1)
    strength = np.abs(dx) + np.abs(dy)
    diagonal = ((strength > max(20., np.ptp(interior)*.6)) &
                (np.minimum(np.abs(dx), np.abs(dy)) >= .35*np.maximum(np.abs(dx), np.abs(dy))))
    if np.mean(diagonal) < .12:
        return None
    positive = np.mean((dx*dy)[diagonal] > 0)
    if positive > .75 or positive < .25:
        return 'diagonal-up' if positive > .75 else 'diagonal-down'
    # Crosshatching forms continuous strokes. A stipple instead has repeated,
    # isolated compact ink islands distributed along the interior.
    _, ink = cv2.threshold(interior, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    _, _, stats, centers = cv2.connectedComponentsWithStats(ink)
    h, w = interior.shape
    islands = [(a, cx, cy) for (x, y, bw, bh, a), (cx,cy) in zip(stats[1:], centers[1:])
               if x > 0 and y > 0 and x+bw < w and y+bh < h
               and .5 <= bw/bh <= 2 and a >= .55*bw*bh]
    if len(islands) >= 3:
        areas, xs, ys = np.asarray(islands).T
        typical = np.median(areas)
        similar = (.5*typical <= areas) & (areas <= 1.7*typical)
        if (similar.sum() >= max(3, .75*len(areas))
                and min(np.ptp(xs[similar]), np.ptp(ys[similar])) >= 1.3*np.sqrt(typical)):
            return 'dotted'
    return 'cross'


def bar_face_style(face, color):
    """Read the hatch and the paper/fill behind it, independent of stripe coverage."""
    if min(face.shape[:2], default=0) < 3:
        return "plain", color
    gray = cv2.cvtColor(face, cv2.COLOR_BGR2GRAY)
    low, high = np.percentile(gray, [10, 90])
    # Fine compression noise on a uniformly printed gray face has Sobel
    # gradients in both directions but no separate dark hatch pigment.
    pattern = bar_fill_pattern(gray) if high-low > .18*max(1,high) else None
    if not pattern or pattern == "plain":
        return "plain", color
    light = face[gray >= np.percentile(gray, 75)]
    return pattern, tuple(map(int,np.median(light, axis=0)))


def _hatched_caps(gray, ink, width, baseline):
    """Measure horizontal bar tops with hatched interiors and two sides to baseline."""
    horizontal = cv2.morphologyEx(ink, cv2.MORPH_OPEN,
                                  np.ones((1, max(3, round(.65*width)) | 1), np.uint8))
    bars = []
    for x, y, w, h, _ in cv2.connectedComponentsWithStats(horizontal, 8)[2][1:]:
        if not .75*width <= w <= 1.3*width or h > .06*width or baseline-y < .4*width:
            continue
        top = float(y+(h-1)/2)
        margin = max(1, round(.12*w))
        sides = []
        for edge in (x, x+w-1):
            tol = max(1, round(.035*w))
            strip = ink[y+h:baseline, max(0,edge-tol):edge+tol+1]
            if not strip.size:
                break
            support = strip.mean(axis=0)
            if support.max() < .8:
                break
            near = np.flatnonzero(support >= .95*support.max())+max(0,edge-tol)
            sides.append(float(near[np.argmin(abs(near-edge))]))
        if len(sides) != 2:
            continue
        patch = gray[y+margin:baseline-margin,x+margin:x+w-margin]
        pattern = bar_fill_pattern(patch)
        if pattern in ('diagonal-up','diagonal-down','cross','dotted'):
            shade = int(np.median(patch))
            bars.append(((sides[0],top,sides[1],float(baseline)),(shade,)*3,pattern))
    return bars


def textured_bar_rectangles(image, plot, references):
    """Locate textured neighbours using measured body widths and baseline ink."""
    if not references:
        return []
    x0,y0 = max(0,int(plot.x1)),max(0,int(plot.y1))
    crop = image[y0:int(np.ceil(plot.y2)), x0:int(np.ceil(plot.x2))]
    if not crop.size:
        return []
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    level, ink = cv2.threshold(gray,0,1,cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    widths = [b[2]-b[0] for b,_ in references]
    width = float(np.median(widths))
    baseline = int(np.clip(round(np.median([b[3] for b,_ in references])-y0),0,gray.shape[0]-1))
    radius = max(1,round(.18*width))
    start,end = max(0,baseline-radius),min(gray.shape[0],baseline+radius+1)
    baseline = start+int(ink[start:end].sum(axis=1).argmax())
    # Bridge only printing gaps much shorter than one bar width.
    closed = cv2.morphologyEx(ink,cv2.MORPH_CLOSE,
                              np.ones((max(1,round(.12*width))|1,1),np.uint8))
    gaps = closed[:baseline+1] == 0
    tops = np.max(np.where(gaps,np.arange(baseline+1)[:,None]+1,0),axis=0)
    columns = np.flatnonzero(baseline-tops >= 1.2*width)
    runs = np.split(columns,np.flatnonzero(np.diff(columns)>1)+1)
    edges = [(float(np.mean(run)),int(np.median(tops[run]))) for run in runs
             if 0<len(run)<=.3*width]
    caps = _hatched_caps(gray, ink, width, baseline)
    result = [((a+x0,b+y0,c+x0,d+y0),color,pattern) for (a,b,c,d),color,pattern in caps]
    for (left,lt),(right,rt) in zip(edges,edges[1:]):
        w = right-left
        if not any(.75*v <= w <= 1.3*v for v in widths):
            continue
        x1,x2 = int(np.ceil(left)),int(np.floor(right))
        y = max(lt,rt)
        edge = max(1,round(.15*w))
        first,last = max(0,y-edge),min(baseline,y+edge+1)
        cap = ink[first:last,x1:x2+1].mean(axis=1)
        rows = np.flatnonzero(cap >= .78)
        if not len(rows):
            continue
        top = first+int(rows[0])
        interior = gray[top+edge:baseline-edge, x1+edge:x2-edge+1]
        if min(interior.shape, default=0) < 3:
            continue
        coverage = np.mean(interior<=level)
        if not .12 < coverage < .85:
            continue
        pattern = bar_fill_pattern(interior)
        if pattern not in ('diagonal-up','diagonal-down','cross','dotted'):
            continue
        if any(abs(a-left) < .1*w and abs(b-top) < .1*w for (a,b,_,_),_,_ in caps):
            continue
        color = tuple(int(v) for v in np.median(
            crop[top+edge:baseline-edge,x1+edge:x2-edge+1].reshape(-1,3),axis=0))
        # A stroke column's center lies half a pixel inside its raster cell.
        result.append(((left+x0+.5,float(top+y0),right+x0+.5,float(baseline+y0)),color,pattern))
    return result


def filled_bar_rectangles(image, plot, axis_y=None):
    """Measure solid dark bodies independently of attached thin error stems/axes."""
    x1,y1=max(0,int(plot.x1)),max(0,int(plot.y1))
    x2,y2=min(image.shape[1],int(np.ceil(plot.x2))),min(image.shape[0],int(np.ceil(plot.y2)))
    crop=image[y1:y2,x1:x2]
    if not crop.size:
        return []
    gray=cv2.cvtColor(crop,cv2.COLOR_BGR2GRAY)
    h,w=gray.shape
    background,dark=np.percentile(gray,[90,1])
    if background-dark < 25:
        return []
    foreground=gray[gray < background-.05*(background-dark)]
    level,_=cv2.threshold(foreground.reshape(-1,1),0,255,cv2.THRESH_BINARY+cv2.THRESH_OTSU)
    saturation=cv2.cvtColor(crop,cv2.COLOR_BGR2HSV)[...,1]
    mask=((gray <= min(level,130)) & (saturation <= 35)).astype(np.uint8)
    # Odd, centered kernels preserve body edges while removing thin attachments.
    kernel=np.ones((max(3,round(.008*h))|1,max(3,round(.008*w))|1),np.uint8)
    opened=cv2.morphologyEx(mask,cv2.MORPH_OPEN,kernel)
    stats=cv2.connectedComponentsWithStats(opened,8)[2][1:]
    baseline=float(axis_y)-y1 if axis_y is not None else h
    bodies=[]
    for x,y,bw,bh,area in stats:
        if not (.008*w <= bw < .6*w and bh >= .035*h and area >= .9*bw*bh):
            continue
        if (bh < bw and bw < .06*w) or abs(y+bh-baseline) > max(2,.025*h):
            continue
        # This repair separates an attached error stem from the body. Ordinary
        # rectangles stay on the existing path, including adjacent gray bars.
        stem_rows = 0
        for row in range(y-1, -1, -1):
            strip = mask[row, x:x+bw]
            if (not strip[int(.35*bw):max(int(.35*bw)+1,int(.65*bw))].any()
                    or strip.sum() > .25*bw):
                break
            stem_rows += 1
        if stem_rows < max(2, .01*h):
            continue
        interior=crop[y+bh//5:y+max(1,4*bh//5),x+bw//5:x+max(1,4*bw//5)]
        color=tuple(int(v) for v in np.median(interior.reshape(-1,3),axis=0))
        bodies.append(((float(x+x1),float(y+y1),float(x+x1+bw),float(y+y1+bh)),color))
    return sorted(bodies)


def bar_structure_evidence(image: np.ndarray) -> bool:
    """图像内是否存在柱状结构（矢量/位图通吃——纯像素判据）。"""
    if image is None or image.size == 0:
        return False
    h, w = image.shape[:2]
    if h < 60 or w < 80:
        return False
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    s = hsv[..., 1]
    gate = _bar_saturation_gate(hsv)
    sat_mask = ((s > gate) & (hsv[..., 2] > 50)).astype(np.uint8)
    # 暗色通道（黑白柱）
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    dark_mask = (gray < 130).astype(np.uint8)

    def _check(mask: np.ndarray) -> bool:
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE,
                                cv2.getStructuringElement(cv2.MORPH_RECT, (2, 2)))
        n, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        blocks = [stats[i] for i in range(1, n)
                  if stats[i][4] > 0.0005 * h * w
                  and stats[i][2] >= 4 and stats[i][3] >= 8
                  and stats[i][4] >= 0.5 * stats[i][2] * stats[i][3]
                  and stats[i][1] + stats[i][3] >= 0.45 * h
                  and stats[i][2] < 0.5 * w]          # 宽块（背景带）排除
        if len(blocks) < 3:
            return False
        widths = np.array([b[2] for b in blocks], dtype=float)
        bottoms = np.array([b[1] + b[3] for b in blocks], dtype=float)
        if float(np.std(widths) / max(np.mean(widths), 1e-9)) > 0.45:
            return False                                # 宽度不同质
        if float(np.std(bottoms)) > 0.08 * h:
            return False                                # 底边不对齐
        if float(np.median(bottoms)) < 0.45 * h:
            return False                                # 群在上半部=图例行
        return True

    return _check(sat_mask) or _check(dark_mask)


def outlined_bar_roof(image, bbox):
    """Locate the upper paper-to-ink boundary on both printed shoulders.

    Only refine a lower-half estimate on a narrow, uniform rim that is
    darker than both the paper above it and the uniform fill below it.
    """
    left, top, right, base = bbox
    width = right - left
    if width < 8 or base-top < width*.6:
        return top
    radius = max(3, round(.18*width))
    y0, y1 = max(0, round(top)-radius), min(image.shape[0], round(top)+radius+1)
    if y1-y0 < 2*radius+1:
        return top
    positions = []
    middles = []
    for lo, hi in ((.09,.23), (.77,.91)):
        x0, x1 = max(0, round(left+lo*width)), min(image.shape[1], round(left+hi*width))
        if x1-x0 < 2:
            return top
        pixels = image[y0:y1, x0:x1]
        gray = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
        profile = np.median(gray, axis=1)
        ends = max(2, round(radius*.35))
        paper, fill = np.median(profile[:ends]), np.median(profile[-ends:])
        darkest = np.min(profile)
        if min(paper-darkest, fill-darkest) < .22*max(paper, fill):
            return top
        level = (darkest+min(paper,fill))/2
        band = np.flatnonzero(profile < level)
        if (len(band) < 3 or np.any(np.diff(band) != 1) or band[0] < ends
                or band[-1] >= len(profile)-ends or len(band) > .16*width):
            return top
        # The upper edge of the dark roof excludes the antialias halo.
        # Interpolate the first nearly opaque ink between pixel centres.
        level = .15*paper + .85*darkest
        before = int(np.flatnonzero(profile <= level)[0])
        if before == 0 or profile[before-1] <= profile[before]:
            return top
        edge = y0+before-1 + (profile[before-1]-level)/(profile[before-1]-profile[before])
        positions.append(edge)
        middles.append(y0+(band[0]+band[-1])/2)
    if abs(positions[0]-positions[1]) > max(.8, .018*width):
        return top
    if top < np.mean(middles):
        return top
    roof = float(np.mean(positions))
    return roof if top-roof > max(1., .015*width) else top


def solid_bar_step_top(image, bbox):
    """Measure an unoutlined solid fill at half contrast on both shoulders.

    Return the existing top for outlined, textured or ambiguous bodies. The
    coordinates belong to the image supplied to the body detector.
    """
    left, original_top, right, base = bbox
    width = right - left
    height = base - original_top
    if image is None or image.ndim != 3 or image.shape[2] != 3 or min(width, height) < 4:
        return original_top

    # The outer columns of each shoulder exclude the side stroke; the inner
    # limit leaves the error stem and its caps out of the fill measurement.
    radius = max(3, int(np.ceil(0.28 * width)))
    start = max(0, int(np.floor(original_top)) - radius)
    stop = min(image.shape[0], int(np.ceil(original_top)) + radius + 1, int(base))
    if stop - start < 5:
        return original_top
    interior_top = max(stop - 1, int(original_top + 0.30 * height))
    interior_end = min(image.shape[0], int(original_top + 0.75 * height))
    if interior_end <= interior_top:
        return original_top
    shoulder_positions = []
    for lower, upper in ((0.14, 0.34), (0.66, 0.86)):
        x0 = max(0, int(np.ceil(left + lower * width)))
        x1 = min(image.shape[1], int(np.floor(left + upper * width)) + 1)
        if x1 - x0 < 2:
            return original_top
        body = image[interior_top:interior_end, x0:x1].reshape(-1, 3)
        fill = np.median(body, axis=0)
        rows = np.median(image[start:stop, x0:x1], axis=1)
        paper = np.median(rows[:max(2, radius // 2)], axis=0)
        direction = fill - paper
        contrast = np.linalg.norm(direction)
        if contrast < 12:
            return original_top
        # A hatch may average to a flat shade. Inspect raw pixels over the
        # body depth before modelling a single, uniform fill.
        spread = np.percentile(np.linalg.norm(body - fill, axis=1), 90)
        if spread > max(3, 0.07 * contrast):
            return original_top
        # Projection works for both dark and coloured fills on any paper.
        profile = ((rows - paper) @ direction) / (contrast * contrast)
        # A differently coloured outline can project onto the fill endpoint.
        # A genuine antialiased step stays on the paper-to-fill colour line.
        residual = (rows - paper) - profile[:, None] * direction
        if np.linalg.norm(residual, axis=1).max() > max(3, 0.08 * contrast):
            return original_top
        if np.max(profile) > 1.10 or np.min(profile) < -0.10:
            return original_top
        if abs(np.median(profile[-max(2, radius // 2):]) - 1) > 0.10:
            return original_top
        crossings = np.flatnonzero((profile[:-1] < 0.5) & (profile[1:] >= 0.5))
        if len(crossings) != 1 or np.any(np.diff(profile) < -0.10):
            return original_top
        i = int(crossings[0])
        shoulder_positions.append(start + i + (0.5 - profile[i]) / (profile[i + 1] - profile[i]))

    if abs(shoulder_positions[0] - shoulder_positions[1]) > max(0.75, 0.035 * width):
        return original_top
    return float(np.mean(shoulder_positions))
