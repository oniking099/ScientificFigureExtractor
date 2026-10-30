"""图表类型分类（第十一节）：line/bar/scatter/boxplot/composite/multipanel/unknown。

基于区域内结构证据（颜色块几何、线条、箱体、OCR 面板标签）投票，
禁止万能算法——分类结果决定走哪个解析器。
"""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from ..models.schemas import ChartType


@dataclass
class ChartTypeResult:
    chart_type: str = ChartType.UNKNOWN
    confidence: float = 0.0
    evidence: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"chart_type": self.chart_type, "confidence": round(self.confidence, 3),
                "evidence": self.evidence}


class ChartClassifier:
    def classify(self, image: np.ndarray) -> ChartTypeResult:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
        h, w = gray.shape
        evidence: list[str] = []
        from ..charts.bar_structure import outlined_bar_rectangles
        from ..models.schemas import BBox
        outlined = outlined_bar_rectangles(image, BBox(0, 0, w, h))
        if len(outlined) >= 2:
            return ChartTypeResult(ChartType.BAR, .85, [f"{len(outlined)} 个贴基线的闭合柱轮廓"])

        # 饱和色掩码（数据元素多为彩色；文字/轴为黑）。
        # 【M5】分位数门（与 bar_chart_parser 同口径）：固定 S>60 对位图低
        # 饱和科研配色漏检柱色块（Jothi 实测柱像素 S 多在 40-60，色块面积
        # 不足 → bar 证据丢失 → 误判 LINE）。背景 75 分位 + 25 余量，
        # 边界 [35, 80]：白底合成图门=35（背景无 S∈(35,60) 像素，零回归）。
        bg_s = float(np.percentile(hsv[..., 1], 75))
        sat_gate = float(min(80.0, max(35.0, bg_s + 25.0)))
        sat_mask = ((hsv[..., 1] > sat_gate) & (hsv[..., 2] > 60)).astype(np.uint8)
        dark_mask = (gray < 120).astype(np.uint8)

        # 矩形色块（bar 证据）：面积占比大的实心彩色块
        n_sat, _labels, sat_stats, _centroids = cv2.connectedComponentsWithStats(sat_mask, 8)
        big_blocks = [
            s for s in sat_stats[1:]
            if s[4] > 0.004 * h * w and s[2] > 6 and s[3] > 6
        ]
        # 箱体（boxplot 证据）：中等矩形 + 内部横线密集
        box_score = self._boxplot_score(sat_mask, dark_mask, sat_stats, n_sat, h, w)

        # bar: 大色块底部对齐
        bar_evidence = 0
        if big_blocks:
            bottoms = [s[1] + s[3] for s in big_blocks]
            if len(bottoms) >= 3:
                aligned = np.std(bottoms) < 0.04 * h + 3
                if aligned:
                    bar_evidence = 1.0
                    evidence.append(f"{len(big_blocks)} 个底部对齐实心色块")
                else:
                    bar_evidence = 0.4
                    evidence.append(f"{len(big_blocks)} 个实心色块（底部未对齐）")

        scatter_evidence = self._scatter_score(sat_mask, sat_stats, n_sat, h, w)
        if scatter_evidence > 0:
            evidence.append(f"散布的小色斑 {int(scatter_evidence * 100)}%")

        if box_score > 0.6:
            evidence.append(f"箱体结构（score={box_score:.2f}）")
            return ChartTypeResult(ChartType.BOXPLOT, min(0.9, box_score), evidence)

        # 暗色实心块（黑白印刷柱）→ bar 证据
        _n_dark, _l_dark, dark_stats, _c_dark = cv2.connectedComponentsWithStats(
            (dark_mask > 0).astype(np.uint8), 8)
        dark_blocks = [
            s for s in dark_stats[1:]
            if s[4] > 0.002 * h * w and s[2] >= 6 and s[3] >= 0.12 * h and s[2] < 0.6 * w
        ]
        if len(dark_blocks) >= 3:
            bottoms = [b[1] + b[3] for b in dark_blocks]
            if float(np.std(bottoms)) < 0.05 * h + 4:
                bar_evidence = 1.0
                evidence.append(f"{len(dark_blocks)} 个底部对齐暗色柱块")

        # bar 显著 → bar（composite 判定留给 Phase 7 的分层解析）
        if bar_evidence >= 0.9:
            return ChartTypeResult(ChartType.BAR, 0.8, evidence)
        if scatter_evidence > 0.6 and bar_evidence < 0.4:
            return ChartTypeResult(ChartType.SCATTER, 0.7, evidence)
        # 默认折线（marker + 连线是科研图主流；无强反证时）
        evidence.append("无 bar/box/scatter 强证据 → line 候选（由 marker 检测确证）")
        return ChartTypeResult(ChartType.LINE, 0.5, evidence)

    @staticmethod
    def _scatter_score(sat_mask, sat_stats, n_labels, h, w) -> float:
        """均匀散布的小色斑比例。"""
        small = [
            s for s in sat_stats[1:]
            if 6 <= s[2] <= 24 and 6 <= s[3] <= 24 and s[4] >= 30
        ]
        if len(small) < 8:
            return 0.0
        return min(1.0, len(small) / 25.0)

    @staticmethod
    def _boxplot_score(sat_mask, dark_mask, sat_stats, n_labels, h, w) -> float:
        """箱线图：宽 >> 高的矩形（箱体）+ 箱内中位线。简化：扁矩形色块计数。"""
        boxes = [
            s for s in sat_stats[1:]
            if s[2] >= 2.2 * max(s[3], 1) and s[3] >= 8 and s[4] > 0.002 * h * w
        ]
        if len(boxes) >= 2:
            widths = np.array([s[3] for s in boxes])
            aligned_h = np.std(widths) < 0.35 * (np.mean(widths) + 1e-6)
            return 0.75 if aligned_h else 0.5
        return 0.0
