"""【批2·项1 证据】柱结构判据单测：5 柱无标签图不被切碎 / 非柱图不误判。"""

from __future__ import annotations

import numpy as np

from app.charts.bar_structure import bar_structure_evidence


def _bar_image(n_bars=5, bw=40, bh=180, gap=15, top_color=(60, 140, 240)):
    """合成柱图（顶部留白 60，柱底对齐 y=380）。"""
    img = np.full((420, 640, 3), 255, dtype=np.uint8)
    x = 60
    for _ in range(n_bars):
        img[380 - bh:380, x:x + bw] = top_color
        x += bw + gap
    return img


def test_five_bars_detected():
    assert bar_structure_evidence(_bar_image(5)) is True


def test_three_bars_detected():
    assert bar_structure_evidence(_bar_image(3)) is True


def test_two_bars_not_enough():
    assert bar_structure_evidence(_bar_image(2)) is False


def test_legend_row_rejected():
    """顶部横排同宽色块（图例行）：底边在上半部 → 拒绝。"""
    img = np.full((420, 640, 3), 255, dtype=np.uint8)
    x = 60
    for _ in range(5):
        img[40:56, x:x + 40] = (60, 140, 240)
        x += 60
    assert bar_structure_evidence(img) is False


def test_scatter_noise_rejected():
    """随机散点（大小不一）→ 无成排结构。"""
    rng = np.random.default_rng(7)
    img = np.full((420, 640, 3), 255, dtype=np.uint8)
    for _ in range(20):
        x, y = int(rng.integers(60, 580)), int(rng.integers(120, 380))
        r = int(rng.integers(3, 12))
        cv = (60, 140, 240)
        img[y:y + r, x:x + r] = cv
    assert bar_structure_evidence(img) is False


def test_blank_rejected():
    img = np.full((420, 640, 3), 255, dtype=np.uint8)
    assert bar_structure_evidence(img) is False


def test_black_bars_bw_rejected_legend_position():
    """黑白柱（暗通道）位于下半部 → 命中。"""
    img = _bar_image(4, top_color=(30, 30, 30))
    assert bar_structure_evidence(img) is True
