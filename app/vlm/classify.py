"""【V4 Phase 1】三级判型（V4 方案 §六）：规则 → VLM(P6) → 人工兜底。

规则先行（零成本零延迟）：AUTO 目标自带 region_detector 判型且置信高 →
直接采信；否则 VLM（P6 prompt，关思考，判型是定位类任务——Phase 0 实测
20/20）；VLM 失败/低置信（<0.7）→ source="fallback"，由 GUI 层弹人工四选
兜底（最坏=现状体验）。判型结论进问题中心留痕。
"""

from __future__ import annotations

from typing import Optional

from ..core.logger import get_logger
from ..workbench.models import ExtractionTarget
from .prompt_loader import load_prompt
from .runtime import vlm_call

logger = get_logger("vlm.classify")

FALLBACK_CONFIDENCE = 0.7     # VLM 置信低于此 → 人工兜底
RULE_AUTO_CONFIDENCE = 0.8    # AUTO 目标自带判型采信线

PROMPT_FILE = "P6-判型-目标判型.md"


def rule_classify(target: ExtractionTarget) -> Optional[dict]:
    """规则级：AUTO 目标自带判型（region_detector 产物）置信高 → 采信。"""
    if (target.selection_method == "AUTO"
            and target.kind in ("chart", "table")
            and target.auto_confidence >= RULE_AUTO_CONFIDENCE):
        return {
            "kind": target.kind,
            "chart_type": getattr(target, "chart_type", "") or "unknown",
            "is_multi_panel": False,     # 未知字段交后续切分判定
            "no_split": bool(getattr(target, "no_split", False)),
            "table_truncated": "na",
            "confidence": target.auto_confidence,
            "source": "rule",
            "evidence": [f"自动发现判型置信 {target.auto_confidence:.0%}"],
            "reason": "自动发现目标自带判型",
        }
    return None


def vlm_classify(image_png: bytes, llm_cfg: dict,
                 project_cache: Optional[dict] = None) -> Optional[dict]:
    """VLM 级（P6）。返回判型 dict（source="vlm"）；失败/低置信 → fallback 标记。"""
    xml, version = load_prompt(PROMPT_FILE)
    data = vlm_call("P6-classify", xml, version, image_png, llm_cfg,
                    project_cache=project_cache, thinking="disabled")
    if not isinstance(data, dict) or data.get("kind") not in ("chart", "table"):
        return None
    try:
        confidence = float(data.get("confidence", 0))
    except (TypeError, ValueError):
        confidence = 0.0
    result = {
        "kind": data["kind"],
        "chart_type": data.get("chart_type", "unknown"),
        "is_multi_panel": bool(data.get("is_multi_panel", False)),
        "no_split": bool(data.get("no_split", False)),
        "table_truncated": str(data.get("table_truncated", "na")),
        "confidence": confidence,
        "source": "vlm",
        "evidence": list(data.get("evidence", [])),
        "reason": data.get("reason", ""),
    }
    if confidence < FALLBACK_CONFIDENCE:
        result["source"] = "fallback"
    return result


def classify_target(target: ExtractionTarget, image_png: bytes,
                    llm_cfg: Optional[dict],
                    project_cache: Optional[dict] = None) -> dict:
    """三级判型总入口（同步——由 workbench 后台线程调用）。

    返回判型 dict（见 rule_classify 结构）。source ∈ rule | vlm | fallback；
    fallback 时 kind 保持 "chart"（保守默认），GUI 层据此弹人工兜底。
    """
    rule = rule_classify(target)
    if rule is not None:
        return rule
    if image_png and llm_cfg:
        vlm = vlm_classify(image_png, llm_cfg, project_cache)
        if vlm is not None and vlm["source"] == "vlm":
            return vlm
        if vlm is not None:   # 低置信 fallback：带上 VLM 意见供弹窗参考
            vlm["kind"] = vlm["kind"] or "chart"
            return vlm
    # 全链失败：保守 chart + 人工兜底
    return {
        "kind": "chart", "chart_type": "unknown", "is_multi_panel": False,
        "no_split": False, "table_truncated": "na", "confidence": 0.0,
        "source": "fallback", "evidence": [],
        "reason": "VLM 判型不可用（未配置/调用失败）",
    }


def apply_classification(target: ExtractionTarget, result: dict) -> None:
    """判型结果写回 target（留痕进 auto_evidence，结论可追溯）。"""
    target.kind = result["kind"]
    if result["kind"] == "chart" and result.get("chart_type") not in (
            "", "na", None):
        target.chart_type = result["chart_type"]
    if result.get("no_split"):
        target.no_split = True
    target.classified_multi_panel = result.get("is_multi_panel") is True and not target.no_split
    note = (f"[V4判型/{result['source']}] kind={result['kind']} "
            f"chart_type={result.get('chart_type')} "
            f"conf={result.get('confidence', 0):.2f} "
            f"reason={result.get('reason', '')[:60]}")
    target.auto_evidence = list(target.auto_evidence or []) + [note]
