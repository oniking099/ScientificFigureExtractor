"""分辨率处理：低分辨率图片放大、超大图降采样。"""

from __future__ import annotations

import cv2
import numpy as np


def ensure_resolution(
    image: np.ndarray,
    *,
    dpi: float,
    min_dpi: float,
    target_dpi: float,
    max_pixels: int,
    max_upscale: float = 3.0,
) -> tuple[np.ndarray, dict | None]:
    """返回（处理后图, 操作记录|None）。

    - dpi 元数据缺失/偏低：保守放大至 min(目标, max_upscale 倍)
    - 超过 max_pixels：等比降采样（OCR/cv 阶段之前保护内存）
    """
    height, width = image.shape[:2]
    pixels = width * height

    if pixels > max_pixels:
        factor = (max_pixels / pixels) ** 0.5
        new_size = (int(width * factor), int(height * factor))
        resized = cv2.resize(image, new_size, interpolation=cv2.INTER_AREA)
        return resized, {
            "op": "downscale", "from": [width, height], "to": list(new_size),
            "reason": f"像素超限 {pixels} > {max_pixels}",
        }

    if dpi < min_dpi:
        factor = min(target_dpi / dpi, max_upscale)
        if factor > 1.05:
            new_size = (int(width * factor), int(height * factor))
            resized = cv2.resize(image, new_size, interpolation=cv2.INTER_CUBIC)
            return resized, {
                "op": "upscale", "from": [width, height], "to": list(new_size),
                "factor": round(factor, 2), "reason": f"dpi {dpi} < {min_dpi}",
            }

    return image, None
