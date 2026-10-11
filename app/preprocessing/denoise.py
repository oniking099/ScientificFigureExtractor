"""去噪：仅对检测到脉冲噪声（扫描噪点）的页面处理。

检测器：与中值滤波结果的平均差。干净图差≈0（中值保边）；
椒盐/颗粒噪声差值大。中值滤波同时是处理手段，检测与修复一致。
"""

from __future__ import annotations

import cv2
import numpy as np

# 与中值滤波结果的平均差超过该值视为含噪
NOISY_MEAN_DIFF = 2.5


def noise_level(image: np.ndarray) -> float:
    """图像与 3×3 中值滤波结果的平均绝对差（0-255 量表）。"""
    if image.ndim == 2:
        image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    median = cv2.medianBlur(image, 3)
    return float(np.mean(cv2.absdiff(image, median)))


def denoise_if_noisy(image: np.ndarray) -> tuple[np.ndarray, dict | None]:
    level = noise_level(image)
    if level <= NOISY_MEAN_DIFF:
        return image, None
    denoised = cv2.medianBlur(image, 3)
    return denoised, {
        "op": "denoise", "method": "median3",
        "mean_diff": round(level, 2), "reason": f"中值差 {level:.2f} > {NOISY_MEAN_DIFF}",
    }
