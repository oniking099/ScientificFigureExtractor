# -*- coding: utf-8 -*-
"""【V3-M3】控制点定标引擎（纲领 6-8 条）：控制点集合 → 多模型竞争 → 轴模型。

六模型竞争：linear / log10 / ln / datetime / category / broken（占位，M4+）。
评分（首版，M4 起在合成集校准）：R² 为主 + 单调性硬门 + 刻度间距一致性；
top-1/top-2 分差 <0.05 → LOW_CONFIDENCE（进人工，不强行选择——纲领 6 条）。
输出兼容旧链 AxisModel（GUI/recalc 零改动消费）。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

import numpy as np

from .candidates import ControlPoint, SourceTier


def _is_numeric_label(label: str) -> bool:
    try:
        float(str(label).replace("−", "-").replace(",", ""))
        return True
    except Exception:
        return False


@dataclass
class AxisCandidateResult:
    model_name: str            # linear / log10 / ln / datetime / category
    score: float               # 综合分 [0,1]
    r2: float
    rmse: float                # 值域归一化 RMSE
    monotonic: bool
    a: float = 0.0
    b: float = 0.0
    transform: str = "linear"  # pixel→value 前的值变换
    why: list[str] = field(default_factory=list)


def _fit_linear(pixels, values):
    """最小二乘 value = a*pixel + b（可逆变换后适用）。"""
    A = np.vstack([pixels, np.ones_like(pixels)]).T
    coef, res, _, _ = np.linalg.lstsq(A, values, rcond=None)
    a, b = float(coef[0]), float(coef[1])
    pred = a * pixels + b
    return a, b, pred


def _r2_rmse(values, pred, span):
    ss_res = float(np.sum((values - pred) ** 2))
    ss_tot = float(np.sum((values - values.mean()) ** 2))
    r2 = 1.0 - ss_res / max(ss_tot, 1e-9)
    rmse = math.sqrt(ss_res / len(values)) / max(span, 1e-9)
    return r2, rmse


def _transform_values(values, transform):
    if transform == "log10":
        v = np.log10(values)
        return v if np.all(np.isfinite(v)) else None
    if transform == "ln":
        v = np.log(values)
        return v if np.all(np.isfinite(v)) else None
    return np.asarray(values, dtype=float)


def fit_axis(points: list[ControlPoint], role: str = "y") -> tuple[Optional[object], list[AxisCandidateResult]]:
    """控制点 → 六模型竞争 → (旧链 AxisModel 兼容对象, 全部候选评分)。

    points 须 ≥2 且值不全相等；datetime 的 ControlPoint.value 存时间戳序数。
    分差 <0.05 → 最高分者 confidence 打 0.55 标 LOW_CONFIDENCE（进人工）。
    """
    from ..axes.axis_model import AxisModel, AxisType   # 旧链复用（GUI 零改动）

    if len(points) < 2:
        return None, []
    px = np.array([p.pixel for p in points], dtype=float)
    raw = np.array([p.value for p in points], dtype=float)
    if float(np.ptp(raw)) <= 0:
        return None, []

    candidates: list[AxisCandidateResult] = []
    # datetime 只在值是时间戳序数（控制点 model_hint 声明）时参与——普通
    # 数值轴上 timestamp 变换与 linear 数学等价，并列 1.0 会永远打平；
    # 且声明 hint 时 linear 不再参与（用户已声明时间轴语义）
    dt_hint = any(p.model_hint == "datetime" for p in points)
    # 【log 轴】10^n 连读归一序列声明 log10 语义——两控制点下 log 与
    # linear 数学等价永远打平（log(10)=1、log(1)=0 亦完美线性），无 hint
    # 时 linear 抢分、GT 对数数据换算全错；声明后 linear/ln 不参与
    log_hint = any(p.model_hint == "log10" for p in points)
    for name in (("datetime",) if dt_hint else
                 ("log10",) if log_hint else
                 ("linear", "log10", "ln", "datetime")):
        if name == "datetime" and not dt_hint:
            continue
        transform = {"linear": "linear", "log10": "log10", "ln": "ln",
                     "datetime": "timestamp"}[name]
        vals = _transform_values(raw, transform)
        if vals is None:
            continue
        if len(set(np.round(vals, 9))) < 2:
            continue
        a, b, pred = _fit_linear(px, vals)
        r2, rmse = _r2_rmse(vals, pred, float(np.ptp(vals)))
        mono = bool(np.all(np.diff(np.sort(px)) * np.diff([v for _, v in sorted(zip(px, vals))]) > 0)
                    if len(px) > 2 else True)
        score = max(0.0, min(1.0, 0.85 * max(0.0, r2) + 0.15 * max(0.0, 1.0 - 6.0 * rmse)))
        why = [f"R²={r2:.3f}", f"归一化RMSE={rmse:.4f}", f"单调={'是' if mono else '否'}"]
        if not mono:
            score *= 0.3
            why.append("非单调 → 降权")
        candidates.append(AxisCandidateResult(
            model_name=name, score=score, r2=r2, rmse=rmse, monotonic=mono,
            a=a, b=b, transform=transform, why=why))

    # category：值=等差序号（标签序）——仅在标签非纯数值（类别词/日期串）
    # 时参与，数值标签的类别拟合与 linear 等价且 R² 常虚高抢分
    labels = [p.label for p in points]
    if labels and any(labels) and not all(_is_numeric_label(l) for l in labels):
        idx = np.arange(len(points), dtype=float)
        try:
            order = np.argsort(px)
            a, b, pred = _fit_linear(px[order], idx)
            r2, rmse = _r2_rmse(idx, pred, float(np.ptp(idx)))
            candidates.append(AxisCandidateResult(
                model_name="category", score=max(0.0, min(1.0, 0.7 * r2)),
                r2=r2, rmse=rmse, monotonic=True, a=a, b=b, transform="index",
                why=[f"类别序号拟合 R²={r2:.3f}（标签序={labels[:3]}…）"]))
        except Exception:
            pass

    if not candidates:
        return None, []
    candidates.sort(key=lambda c: -c.score)
    best = candidates[0]
    low_conf = len(candidates) > 1 and (best.score - candidates[1].score) < 0.05

    model = AxisModel(axis=role)
    model.axis_type = {"linear": AxisType.LINEAR, "log10": AxisType.LOG10,
                       "ln": AxisType.LN, "datetime": AxisType.DATETIME,
                       "category": AxisType.CATEGORY}[best.model_name]
    model.transform = best.transform
    model.a, model.b = best.a, best.b
    from ..axes.axis_model import FitError

    model.fit_error = FitError(
        r2=best.r2, rmse=best.rmse, normalized_rmse=best.rmse,
        monotonic=best.monotonic)
    model.confidence = 0.55 if low_conf else best.score
    model.ticks = [
        __import__("app.axes.axis_model", fromlist=["Tick"]).Tick(
            raw_text=p.label, text=p.label, pixel=p.pixel, value=p.value,
            kind=("category" if best.model_name == "category" else
                  "pow10" if best.model_name == "log10" and p.model_hint == "log10"
                  else "numeric"),
            confidence=1.0 if p.source >= SourceTier.USER_CONFIRMED else 0.8)
        for p in sorted(points, key=lambda q: q.pixel)
    ]
    if low_conf:
        model.fit_error = FitError(
            r2=best.r2, rmse=max(best.rmse, 0.05), normalized_rmse=max(best.rmse, 0.05),
            monotonic=best.monotonic)
    return model, candidates
