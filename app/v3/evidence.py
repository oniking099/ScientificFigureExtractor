# -*- coding: utf-8 -*-
"""【V3-M2】证据层（纲领 32-33 条）：可插拔 Evidence Provider + 融合。

首版融合（方案 §6.4 定案）：证据向量加权——每 Provider 输出支持/反对强度，
按证据特定权重加权求和 → score；缺失证据只降总分不降维；score 映射置信度。
不上学习式模型；evidence_log 全程留痕（支撑解释与失败建议——纲领 43-44 条）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

from .candidates import Candidate, Evidence, ScaleEstimate

# 证据类型默认权重（供轴候选；后续按域扩展权重表并在合成集上校准 ≤3 轮）
EVIDENCE_WEIGHTS: dict[str, float] = {
    "hough_line": 1.0,          # 长直线（轴脊）
    "tick_lines": 0.8,          # 短刻度线行/列
    "ocr_labels": 1.2,          # 数值/日期标签序列
    "label_alignment": 0.8,     # 标签对齐成行/列
    "numeric_sequence": 1.0,    # 数值单调/等差规律
    "grid_lines": 0.7,
    "plot_boundary": 0.6,
    "data_extent": 0.5,         # 数据点分布边界
    "axis_title": 0.6,
    "vector_objects": 0.9,
    "user_box": 3.0,            # 人工框选（最高优先级证据）
    "user_confirm": 5.0,
}


@dataclass
class FusionResult:
    score: float
    confidence: float
    evidence_log: list[str] = field(default_factory=list)


def fuse(cand: Candidate, weights: Optional[dict[str, float]] = None) -> FusionResult:
    """加权融合候选的全部证据 → score/confidence + 证据日志。

    规则：score = Σ(support_i × w_i) − Σ(oppose_i × w_i)，截到 [0,1]；
    confidence = score（首版线性映射，M3 起在合成集上校准曲线）。
    缺失证据类型不参与（不补零惩罚，只少贡献——降总分不降维）。
    """
    w = weights or EVIDENCE_WEIGHTS
    pos = neg = 0.0
    log: list[str] = []
    for ev in cand.evidence:
        wi = w.get(ev.provider, 0.5)
        pos += ev.support * wi
        neg += ev.oppose * wi
        log.append(f"{ev.provider}: +{ev.support * wi:.2f}/-{ev.oppose * wi:.2f} ({ev.claim})")
    score = max(0.0, min(1.0, pos - neg))
    return FusionResult(score=score, confidence=score, evidence_log=log)


# ------------------------------------------------------------------ Provider 注册

_PROVIDERS: dict[str, Callable] = {}


def provider(name: str):
    """装饰器注册 Evidence Provider（新算法=新 Provider，不改旧代码）。"""
    def deco(fn):
        _PROVIDERS[name] = fn
        return fn
    return deco


def run_provider(name: str, *args, **kwargs):
    fn = _PROVIDERS.get(name)
    if fn is None:
        return None
    return fn(*args, **kwargs)


def provider_names() -> list[str]:
    return sorted(_PROVIDERS)
