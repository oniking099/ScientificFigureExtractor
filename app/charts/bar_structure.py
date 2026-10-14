# -*- coding: utf-8 -*-
"""【批2·项1】柱状结构证据：与数量无关的结构判据（替换 ≥8 魔法数字）。

判据（全部相对图幅归一化，符合 V3 纲领）：
  区域内实心彩色/暗色块 ≥3 个，且
  ① 宽度同质（宽度变异系数 <0.45）
  ② 底边 y 对齐（std < 8% 图高）——柱底贴基线
  ③ 群底边位于图下半部（y > 45% 图高）——排除顶部图例色块行
  ④ 单块高 ≥8px 且宽 ≥4px（排除小噪声/星号字形）
图例色块（顶部横排小块）不满足 ②③；折线/散点不满足宽度同质的成排结构。
"""

from __future__ import annotations

import cv2
import numpy as np


def bar_structure_evidence(image: np.ndarray) -> bool:
    """图像内是否存在柱状结构（矢量/位图通吃——纯像素判据）。"""
    if image is None or image.size == 0:
        return False
    h, w = image.shape[:2]
    if h < 60 or w < 80:
        return False
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    s = hsv[..., 1]
    # 分位数饱和门（与 BarChartParser 同口径：背景 75 分位 + 25，[35,80]）
    bg_s = float(np.percentile(s, 75))
    gate = float(np.clip(bg_s + 25.0, 35.0, 80.0))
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
