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
