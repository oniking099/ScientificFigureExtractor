"""纠偏：扫描页倾斜检测（近水平/垂直直线角度中位数）与旋转校正。"""

from __future__ import annotations

import cv2
import numpy as np

MIN_ANGLE_DEG = 0.3   # 小于该角度不处理
MAX_ANGLE_DEG = 10.0  # 大于该角度视为内容本身倾斜/误检，不自动旋转


def estimate_skew_angle(image: np.ndarray) -> float:
    """用 Hough 直线估计页面倾斜角（度）。无可靠直线返回 0。"""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    edges = cv2.Canny(gray, 50, 150, apertureSize=3)
    lines = cv2.HoughLinesP(
        edges, rho=1, theta=np.pi / 180, threshold=120,
        minLineLength=gray.shape[1] // 8, maxLineGap=8,
    )
    if lines is None:
        return 0.0
    angles: list[float] = []
    for x1, y1, x2, y2 in lines[:, 0]:
        angle = np.degrees(np.arctan2(y2 - y1, x2 - x1))
        # 只采纳近水平线（±15°）；垂直线折算为其正交角
        if abs(angle) <= 15:
            angles.append(angle)
        elif abs(angle) >= 75:
            angles.append(angle - 90.0 if angle > 0 else angle + 90.0)
    if len(angles) < 3:
        return 0.0
    return float(np.median(angles))


def deskew_if_needed(image: np.ndarray) -> tuple[np.ndarray, dict | None]:
    angle = estimate_skew_angle(image)
    if abs(angle) < MIN_ANGLE_DEG or abs(angle) > MAX_ANGLE_DEG:
        return image, None

    height, width = image.shape[:2]
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1.0)
    rotated = cv2.warpAffine(
        image, matrix, (width, height),
        flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255),
    )
    return rotated, {
        "op": "deskew", "angle_deg": round(angle, 2),
        "reason": f"检测到倾斜 {angle:.2f}°",
    }
