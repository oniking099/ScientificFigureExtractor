"""PDF 矢量 marker 提取（确定性精确路径）。

现代出版 PDF 的图表是矢量绘制：数据 marker = 填充+描边的小闭合路径。
仅在文档为 PDF 且面板区域含足够矢量小形状时启用；否则回退 CV 路径。

【回退裁定 2026-10-06】V1/V2 A/B 实测（Alonso Fig2）：V2 曾放行全部
纯填充路径并按"碎片聚类"重建 marker——事实判断错误：图内数百个 0.4-1.6pt
同色碎片的主体是**误差棒端帽的渲染碎片**而非 marker 组成部分，聚类产生
线间/拐点假点（用户实测"线条之间被取到、顺序混乱"）。本版回到 V1 的
"宁漏勿乱"严格判据，仅增量放行 ▲■ 的**主形状**（真主形状 2.0-2.4pt，
帽碎片 0.4-1.6pt 天然出局），碎片池彻底删除。
"""

from __future__ import annotations

from typing import Optional

from ..models.schemas import BBox, Point
from ..workbench.models import CropTransform
from .marker_detector import MarkerCandidate

# marker 尺寸范围（page pt）：典型 2-4pt，宽容 1.2-8pt
_SIZE_MIN, _SIZE_MAX = 1.2, 8.0
# ▲■ 纯填充主形状的严格尺寸带（真主形状 2.0-2.4pt；帽碎片 0.4-1.6pt）
_STRICT_SHAPE_MIN, _STRICT_SHAPE_MAX = 1.8, 3.0


def extract_pdf_markers(pdf_page, transform: CropTransform,
                        panel_px: Optional[tuple] = None, *,
                        excluded_paths=()) -> list[MarkerCandidate]:
    """提取 page 上落在目标区域内的矢量 marker，转 analysis 像素坐标。

    pdf_page: fitz page 对象；transform: pt→px 变换；
    panel_px: 面板 bbox（analysis px），给出则只保留中心在其中的 marker。

    判据（V1 口径 + ▲■ 主形状增量）：
    - 'fs'/'s' 型（带描边）：曲线=●、3 线=▲、re/4 线近方形=■（V1 同款）；
    - 'f' 纯填充：**只认曲线型●**（V1 原判据）+ **▲(3 线闭合)/■(re) 的
      主形状**（尺寸须落 1.8-3.0pt 严格带——小于此带的是帽/渲染碎片，
      一律不收；碎片池已删除，无聚类）；
    - 误差棒帽（宽扁 f 矩形 aspect>1.7）、竖长条（aspect<0.6）、星号
      字形（≥8 条线）由 shape 分类的 unknown 兜底剔除。"""
    candidates: list[MarkerCandidate] = []
    try:
        drawings = pdf_page.get_drawings()
    except Exception:
        return []
    clip = transform.clip_pt or transform.bbox_pt
    scale = transform.scale
    search = (clip[0]-2,clip[1]-2,clip[2]+2,clip[3]+2) if panel_px is None else (
        clip[0]+panel_px[0]/scale-_SIZE_MAX, clip[1]+panel_px[1]/scale-_SIZE_MAX,
        clip[0]+panel_px[2]/scale+_SIZE_MAX, clip[1]+panel_px[3]/scale+_SIZE_MAX)
    excluded_paths = set(excluded_paths)
    # In outlined type a publisher can fill a complete word and stroke each
    # contour separately. Even a geometrically perfect triangle (the hole in
    # 'A') is text when its edges belong to the same printed word.
    glyph_contours = []
    printed_words = []
    for d in drawings:
        items = d.get("items") or []
        rect = d.get("rect")
        if ("f" not in d.get("type", "") or rect is None or len(items) <= 8
                or rect.x1 < search[0] or rect.y1 < search[1]
                or rect.x0 > search[2] or rect.y0 > search[3]
                or _classify_vector_shape(d, rect.width, rect.height) != "unknown"):
            continue
        glyph_contours.append((rect, [i[1] for i in items if i[0] in ("l","c")]))
        if any(i[0] == "c" for i in items):
            printed_words.append(rect)
    previous_paint = None
    label_neighbors = []
    for path_id, d in enumerate(drawings):
        if path_id in excluded_paths:
            continue
        dtype = d.get("type", "")
        items = d.get("items") or []
        has_rect = any(i[0] in ("re", "qu") for i in items)
        has_curve = any(i[0] == "c" for i in items)
        rect = d.get("rect")
        if rect is None or rect.width <= 0 or rect.height <= 0:
            continue
        if rect.x1 < search[0] or rect.y1 < search[1] or rect.x0 > search[2] or rect.y0 > search[3]:
            continue
        w_pt, h_pt = rect.width, rect.height
        if w_pt > _SIZE_MAX or h_pt > _SIZE_MAX:
            continue
        shape = _classify_vector_shape(d, w_pt, h_pt)
        if shape == "unknown":
            continue
        if dtype == "s" and all(i[0] in ("l","c") for i in items):
            tolerance = .015*min(w_pt,h_pt)
            if any(outer.x0-tolerance <= rect.x0 and outer.y0-tolerance <= rect.y0
                   and outer.x1+tolerance >= rect.x1 and outer.y1+tolerance >= rect.y1
                   and sum(any(abs(i[1]-v) < tolerance for v in vertices) for i in items)
                       >= .7*len(items) for outer,vertices in glyph_contours):
                continue
        if "s" not in dtype:
            # 纯填充（f 型）：V1 口径只认曲线●；▲■ 主形状须过严格尺寸带
            if has_curve and not has_rect:
                pass                                  # ● fill-only（V1 同款）
            elif shape in ("triangle", "square") \
                    and _STRICT_SHAPE_MIN <= w_pt <= _STRICT_SHAPE_MAX \
                    and _STRICT_SHAPE_MIN <= h_pt <= _STRICT_SHAPE_MAX:
                pass                                  # ▲■ fill-only 主形状
            else:
                continue                              # 帽碎片/线碎片/其他——不收
        else:
            # 带描边（fs/s）：V1 尺寸门（1.2-8pt，方形下限 1.5 挡碎块）
            size_lo = 1.5 if shape in ("square", "diamond") else _SIZE_MIN
            if not (size_lo <= w_pt <= _SIZE_MAX and size_lo <= h_pt <= _SIZE_MAX):
                continue
        # 中心须在目标区域内（留 2pt 容差）
        cx_pt, cy_pt = (rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2
        if not (clip[0] - 2 <= cx_pt <= clip[2] + 2 and clip[1] - 2 <= cy_pt <= clip[3] + 2):
            continue
        px = (cx_pt - clip[0]) * scale
        py = (cy_pt - clip[1]) * scale
        if panel_px is not None:
            margin = .05 * min(w_pt, h_pt) * scale
            if not (panel_px[0] - margin <= px <= panel_px[2] + margin
                    and panel_px[1] - margin <= py <= panel_px[3] + margin):
                continue
        # A separate fill/stroke pair paints one symbol. Preserve genuinely
        # coincident measurements drawn as two independent symbols.
        prior = drawings[path_id-1] if path_id else {}
        same_fill = (dtype == "s" and prior.get("type") == "f"
                     and max(abs(a-b) for a,b in zip(prior["rect"],rect)) <= .01*min(w_pt,h_pt)
                     and _classify_vector_shape(prior,w_pt,h_pt) == shape)
        if same_fill and previous_paint == path_id-1:
            continue
        fill = prior.get("fill") if same_fill else d.get("fill")
        filled = fill is not None and min(fill) < .95
        color = _to_bgr(fill if filled else (d.get("color") or fill))
        w_px, h_px = w_pt * scale, h_pt * scale
        candidates.append(MarkerCandidate(
            bbox=BBox(px - w_px / 2, py - h_px / 2, px + w_px / 2, py + h_px / 2),
            center=Point(px, py),
            area=float(w_px * h_px),
            color_bgr=color,
            shape=shape,
            filled=filled,
            score=0.9,
            reasons=("vector-pdf",),
        ))
        previous_paint = path_id
        if any(0 <= word.x0 - rect.x1 <= w_pt and word.width >= 1.7*w_pt
               and word.y0 <= cy_pt <= word.y1 and .55*h_pt <= word.height <= 1.8*h_pt
               for word in printed_words):
            label_neighbors.append(candidates[-1])
    # A column of aligned symbols immediately followed by outlined words
    # identifies a legend, including when it falls inside a broad manual ROI.
    legend_ids = {id(m) for m in label_neighbors if any(
        abs(m.center.x-other.center.x) < .35*m.bbox.width
        and m.bbox.height < abs(m.center.y-other.center.y) < 6*m.bbox.height
        for other in label_neighbors)}
    return [m for m in candidates if id(m) not in legend_ids]


def _classify_vector_shape(d, w_pt: float, h_pt: float) -> str:
    """按路径指令分类形状：re/4线近方形 → square；3线 → triangle；曲线 → circle；
    单线段 → dash（短划线数据符号，Chaudhary 型——尺寸过滤已保证其在
    marker 量级，且不走 CV 腐蚀路径）。
    re/qu 的宽高比门：0.6-1.7 = 方形符号；更宽 = 误差棒帽/短划
    （unknown 排除）；更窄 = 误差棒茎/竖条（unknown 排除）。"""
    items = d.get("items") or []
    lines = [i for i in items if i[0] == "l"]
    curves = [i for i in items if i[0] == "c"]
    rects = [i for i in items if i[0] == "re"]
    quads = [i for i in items if i[0] == "qu"]
    aspect = w_pt / max(h_pt, 1e-6)
    if len(items) == 1 and (rects or quads):
        return "square" if 0.6 <= aspect <= 1.7 else "unknown"
    if curves:
        tol = .03*min(w_pt,h_pt)
        if (not .6 <= aspect <= 1.7 or w_pt <= 0 or h_pt <= 0
                or any(q[0] != "c" and (q[0] != "l" or abs(q[1]-q[2]) > tol) for q in items)):
            return "unknown"
        # The curve must trace one closed ellipse. Test the actual cubic
        # midpoints as well as its vertices, so font loops do not pass simply
        # because their bounding box is approximately square.
        r = d["rect"]
        cx, cy = (r.x0+r.x1)/2, (r.y0+r.y1)/2
        for index, (_, a, b, c, end) in enumerate(curves):
            if abs(end-curves[(index+1) % len(curves)][1]) > tol:
                return "unknown"
            mid = (a+b*3+c*3+end)/8
            for p in (a, mid):
                norm = ((p.x-cx)/(w_pt/2))**2 + ((p.y-cy)/(h_pt/2))**2
                if not .85 <= norm <= 1.15:
                    return "unknown"
        return "circle"
    if len(lines) == 1 and len(items) == 1:
        return "dash"
    if 2 <= len(lines) <= 4 and len(lines) == len(items):
        tol = .04*min(w_pt,h_pt)
        if (abs(lines[-1][-1]-lines[0][1]) > tol and
                (d.get("closePath") or d.get("fill") is not None)):
            lines.append(("l",lines[-1][-1],lines[0][1]))
        if len(lines) not in (3,4):
            return "unknown"
        if any(abs(line[-1] - lines[(i+1) % len(lines)][1]) > .04*min(w_pt,h_pt)
               for i,line in enumerate(lines)):
            return "unknown"
        # A thin diagonal hatch strip can have a nearly square bounding box.
        # Its actual polygon area is small; the box alone is not a symbol.
        vertices = [line[1] for line in lines]
        area = abs(sum(a.x * b.y - b.x * a.y
                       for a, b in zip(vertices, vertices[1:] + vertices[:1]))) / 2
        if area < .25 * w_pt * h_pt:
            return "unknown"
        if len(lines) == 3:
            return "triangle"
        return "square" if 0.6 <= aspect <= 1.7 else "unknown"
    return "unknown"


def _to_bgr(color) -> tuple[int, int, int]:
    """fitz 颜色（0-1 浮点 RGB 或灰度）→ BGR uint8。"""
    if not color:
        return (32, 32, 32)
    try:
        vals = list(color)
        if len(vals) == 1:
            g = int(max(0, min(1, vals[0])) * 255)
            return (g, g, g)
        if len(vals) >= 3:
            r, g, b = (int(max(0, min(1, v)) * 255) for v in vals[:3])
            return (b, g, r)
    except Exception:
        pass
    return (32, 32, 32)
