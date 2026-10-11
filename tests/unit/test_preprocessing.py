"""预处理模块测试：分辨率/去噪/纠偏。"""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from app.preprocessing.denoise import denoise_if_noisy, noise_level
from app.preprocessing.deskew import deskew_if_needed, estimate_skew_angle
from app.preprocessing.resolution import ensure_resolution


def _sharp_image(width=800, height=600):
    img = np.full((height, width, 3), 255, dtype=np.uint8)
    cv2.rectangle(img, (100, 100), (400, 300), (0, 0, 0), -1)
    cv2.line(img, (50, 500), (750, 520), (0, 0, 0), 3)
    return img


# ---------------------------------------------------------------- 分辨率

def test_low_dpi_upscaled():
    img = np.full((200, 300, 3), 255, dtype=np.uint8)
    out, op = ensure_resolution(img, dpi=72, min_dpi=96, target_dpi=200, max_pixels=10_000_000)
    assert op and op["op"] == "upscale"
    assert out.shape[1] > 300
    assert op["factor"] <= 3.0  # max_upscale 上限


def test_huge_pixels_downscaled():
    img = np.full((4000, 4000, 3), 255, dtype=np.uint8)
    out, op = ensure_resolution(img, dpi=300, min_dpi=96, target_dpi=300, max_pixels=4_000_000)
    assert op and op["op"] == "downscale"
    assert out.shape[0] * out.shape[1] <= 4_000_000


def test_normal_image_untouched():
    img = np.full((800, 600, 3), 255, dtype=np.uint8)
    out, op = ensure_resolution(img, dpi=200, min_dpi=96, target_dpi=200, max_pixels=40_000_000)
    assert op is None and out is img


# ---------------------------------------------------------------- 去噪

def test_sharp_image_not_denoised():
    img = _sharp_image()
    assert noise_level(img) < 2.5  # 干晰图与中值滤波几乎无差
    out, op = denoise_if_noisy(img)
    assert op is None and out is img


def test_salt_pepper_denoised():
    rng = np.random.default_rng(42)
    img = _sharp_image()
    noisy = img.copy()
    mask = rng.random(img.shape[:2])
    noisy[mask < 0.15] = 0      # 椒
    noisy[mask > 0.85] = 255    # 盐
    assert noise_level(noisy) > 5.0
    out, op = denoise_if_noisy(noisy)
    assert op is not None and op["op"] == "denoise"
    assert noise_level(out) < noise_level(noisy)  # 噪声显著下降


# ---------------------------------------------------------------- 纠偏

def test_upright_image_not_rotated():
    img = _sharp_image()
    out, op = deskew_if_needed(img)
    assert op is None
    assert abs(estimate_skew_angle(img)) < 0.3


def test_skewed_image_corrected():
    img = _sharp_image(width=1000, height=800)
    angle = 3.0
    h, w = img.shape[:2]
    matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    skewed = cv2.warpAffine(img, matrix, (w, h), borderValue=(255, 255, 255))
    detected = estimate_skew_angle(skewed)
    # 检测幅值≈倾斜角（方向符号与旋转矩阵相反）
    assert abs(detected) == pytest.approx(angle, abs=0.8)

    corrected, op = deskew_if_needed(skewed)
    assert op is not None and op["op"] == "deskew"
    assert abs(op["angle_deg"]) == pytest.approx(angle, abs=0.8)
    assert abs(estimate_skew_angle(corrected)) < 0.8  # 纠回


def test_extreme_skew_left_alone():
    """>10° 视为内容本身倾斜，不自动旋转（防误纠）。"""
    img = _sharp_image(width=1000, height=800)
    h, w = img.shape[:2]
    matrix = cv2.getRotationMatrix2D((w / 2, h / 2), 25, 1.0)
    rotated = cv2.warpAffine(img, matrix, (w, h), borderValue=(255, 255, 255))
    _, op = deskew_if_needed(rotated)
    assert op is None
