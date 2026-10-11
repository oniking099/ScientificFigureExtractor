# -*- coding: utf-8 -*-
"""【V3-M2】局部尺度估计（纲领 14 条，方案 §6.5 定法）。

text_height = OCR/PDF 词高直方图众数（置信 ≥0.8 的词）
line_width  = 矢量 stroke width 中位数（无矢量则 Canny 边缘宽度中位数）
marker_size = 小闭合形状（矢量 re/qu/curve 1.2-8pt 归一后）尺寸中位数

估计失败 → None（相关证据降权，不硬猜）。所有输出为 panel 局部像素。
"""
from __future__ import annotations

from collections import Counter
from typing import Optional

import numpy as np

from .candidates import ScaleEstimate


def estimate_scale(image: np.ndarray, panel_items=None,
                   vector_page=None, transform=None,
                   panel_px: Optional[tuple] = None) -> ScaleEstimate:
    est = ScaleEstimate()
    h, w = image.shape[:2]
    est.panel_width, est.panel_height = float(w), float(h)

    # 1) text_height：词高众数（PDF 文本层词优先，OCR 词兜底）
    heights = []
    for it in (panel_items or []):
        conf = getattr(it, "confidence", 1.0) or 1.0
        if conf < 0.8:
            continue
        hh = it.bbox.y2 - it.bbox.y1
        if 2.0 < hh < 0.2 * h:
            heights.append(round(hh, 0))       # 直方图桶=1px
    if heights:
        est.text_height = float(Counter(heights).most_common(1)[0][0])

    # 2) line_width：矢量 stroke width 中位数；无矢量 → Canny 边缘宽度
    if vector_page is not None and transform is not None:
        sw = []
        try:
            clip = transform.clip_pt or transform.bbox_pt
            for d in vector_page.get_drawings():
                r = d.get("rect")
                if not r:
                    continue
                cx, cy = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
                px = (cx - clip[0]) * transform.scale
                py = (cy - clip[1]) * transform.scale
                if panel_px and not (panel_px[0] <= px <= panel_px[2]
                                     and panel_px[1] <= py <= panel_px[3]):
                    continue
                width = d.get("width") or 0
                if width:
                    sw.append(width * transform.scale)
            if sw:
                est.line_width = float(np.median(sw))
        except Exception:
            pass
    if est.line_width is None:
        try:
            import cv2
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
            edges = cv2.Canny(gray, 50, 150)
            ys, xs = np.nonzero(edges)
            if len(xs) > 20:
                runs = []
                for y0 in range(0, edges.shape[0], 8):
                    row = np.nonzero(edges[y0])[0]
                    if len(row) < 2:
                        continue
                    gaps = np.diff(row)
                    runs.extend(gaps[gaps < 12].tolist())
                if runs:
                    est.line_width = float(np.median(runs)) * 2
        except Exception:
            pass

    # 3) marker_size：小闭合形状尺寸中位数（同 extract_pdf_markers 判据口径）
    if vector_page is not None and transform is not None:
        sizes = []
        try:
            clip = transform.clip_pt or transform.bbox_pt
            for d in vector_page.get_drawings():
                r = d.get("rect")
                if not r or r.width <= 0 or r.height <= 0:
                    continue
                w_pt, h_pt = r.width, r.height
                if not (1.2 <= w_pt <= 8.0 and 1.2 <= h_pt <= 8.0):
                    continue
                cx, cy = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
                px = (cx - clip[0]) * transform.scale
                py = (cy - clip[1]) * transform.scale
                if panel_px and not (panel_px[0] - 4 <= px <= panel_px[2] + 4
                                     and panel_px[1] - 4 <= py <= panel_px[3] + 4):
                    continue
                items = d.get("items") or []
                if any(i[0] in ("re", "qu", "c") for i in items):
                    sizes.append(max(w_pt, h_pt) * transform.scale)
            if len(sizes) >= 3:
                est.marker_size = float(np.median(sizes))
        except Exception:
            pass
    return est
