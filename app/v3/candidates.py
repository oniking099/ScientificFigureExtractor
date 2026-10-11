# -*- coding: utf-8 -*-
"""【V3-M2】统一候选层（纲领 31 条）：九类检测结果的统一数据结构。

所有检测域（轴/刻度/panel/marker/线/误差棒/柱/系列/表格）产出 Candidate，
候选永不被物理删除（REJECTED 保留备查——纲领 30 条）；人工操作永远优先
（优先级链 Manual > UserConfirmed > HighAuto > LowAuto > LLM——纲领 38 条）。
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class CandStatus(str, Enum):
    CANDIDATE = "CANDIDATE"            # 自动生成，未裁决
    SELECTED = "SELECTED"              # 自动裁决胜出
    REJECTED = "REJECTED"              # 落选（保留备查，不删除）
    CONFIRMED = "CONFIRMED"            # 用户确认
    MANUAL_CORRECTED = "MANUAL_CORRECTED"   # 用户修改（人工值优先级最高）


class SourceTier(str, Enum):
    """优先级链（数值越大优先级越高；融合/覆盖时高者胜，LLM 永不覆盖人工）。"""
    LLM = 1
    LOW_AUTO = 2
    HIGH_AUTO = 3
    USER_CONFIRMED = 4
    MANUAL = 5


CANDIDATE_KINDS = ("axis", "tick", "panel", "marker", "line",
                   "errorbar", "bar", "series", "table")


@dataclass
class Evidence:
    """单条证据（纲领 32 条）：谁、支持什么、支持/反对强度、为什么。"""
    provider: str                 # 'hough_line' / 'ocr_labels' / 'vector_objects' / 'user_box' ...
    claim: str                    # 人话描述（解释信息——纲领 43 条）
    support: float = 0.0          # [0,1] 支持强度
    oppose: float = 0.0           # [0,1] 反对强度
    detail: dict = field(default_factory=dict)   # 证据原始数据（可追溯）


@dataclass
class Candidate:
    kind: str                                      # CANDIDATE_KINDS 之一
    geometry: dict = field(default_factory=dict)   # {bbox / points / line ...}
    features: dict = field(default_factory=dict)   # 归一化特征（纲领 13-14 条）
    score: float = 0.0                             # 融合后总分 [0,1]
    confidence: float = 0.0                        # 映射后置信度 [0,1]
    source: SourceTier = SourceTier.LOW_AUTO
    status: CandStatus = CandStatus.CANDIDATE
    evidence: list[Evidence] = field(default_factory=list)
    data: dict = field(default_factory=dict)       # 域特定载荷（轴模型/系列点…）
    candidate_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: float = field(default_factory=time.time)

    def add(self, ev: Evidence) -> None:
        self.evidence.append(ev)

    @property
    def top_rival_gap(self) -> Optional[float]:
        """同域竞争中与次优的分差（外部由 RankingPolicy 填入 features）。"""
        return self.features.get("top_rival_gap")

    def why(self) -> list[str]:
        """解释信息：证据加减明细（人话）。"""
        out = []
        for ev in self.evidence:
            verb = "支持" if ev.support >= ev.oppose else "反对"
            strength = max(ev.support, ev.oppose)
            out.append(f"[{ev.provider}] {verb}({strength:.2f}) {ev.claim}")
        return out


@dataclass
class ControlPoint:
    """定标控制点（纲领 7-8 条）：定标=控制点集合，而非一条轴线。

    人工修改的就是控制点（pixel/value），改后全点经模型自动重算。
    """
    pixel: float                                  # panel analysis 坐标
    value: float
    source: SourceTier = SourceTier.HIGH_AUTO
    label: str = ""                               # 刻度原文（'10' / 'M' / 'C1'）
    model_hint: str = ""                          # linear/log/…（可选）
    evidence: list[Evidence] = field(default_factory=list)
    control_id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])

    def to_dict(self) -> dict:
        return {"pixel": self.pixel, "value": self.value,
                "source": self.source.name, "label": self.label}


@dataclass
class ScaleEstimate:
    """局部尺度估计（纲领 14 条）：一切阈值的归一化参考。

    估计失败的项为 None——相关证据降权，不硬猜（方案 §6.5）。
    """
    text_height: Optional[float] = None       # OCR 词高直方图众数（px）
    line_width: Optional[float] = None        # stroke width 中位数（px）
    marker_size: Optional[float] = None       # 小闭合形状尺寸中位数（px）
    panel_width: Optional[float] = None
    panel_height: Optional[float] = None
    dpi: Optional[float] = None

    def rel(self, value: float, base: Optional[float]) -> Optional[float]:
        """值相对参考尺度的归一化比值；参考缺失返回 None（调用方降权）。"""
        if base is None or base <= 0:
            return None
        return value / base
