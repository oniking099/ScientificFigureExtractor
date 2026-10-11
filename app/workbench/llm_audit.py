"""LLM 依赖声明与调用审计（P11，第二十一/四十八/四十九节）。

- LLM_DEPENDENCIES：全模块依赖透明表（核心 = NO，语义 = OPTIONAL）
- audit_call：每次 LLM 调用记录 provider/model/时间/用途/输出/用途标签
- 失败仅记录 Warning，绝不影响核心流程（第四十九节）
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from ..core.logger import get_logger

logger = get_logger("workbench.llm_audit")

# 模块 → LLM 依赖声明（第二十一节）
LLM_DEPENDENCIES: dict[str, str] = {
    "PDF Loader": "NO",
    "DOCX Loader": "NO",
    "Document Viewer": "NO",
    "Manual Selection": "NO",
    "Figure Detection": "NO",
    "Panel Detection": "NO",
    "Chart Classification": "NO",
    "Axis Detection": "NO",
    "Tick Detection": "NO",
    "Tick OCR": "NO",
    "Axis Calibration": "NO",
    "Pixel→Data Mapping": "NO",
    "Marker Detection": "NO",
    "Line Detection": "NO",
    "Bar Detection": "NO",
    "Scatter Detection": "NO",
    "Boxplot Detection": "NO",
    "Errorbar Detection": "NO",
    "Legend Detection": "NO",
    "Series Association": "NO",
    "Table Detection": "NO",
    "Table Structure": "NO",
    "Table OCR": "NO",
    "Data Reconstruction": "NO",
    "Validation": "NO",
    "Debug Overlay": "NO",
    "Export": "NO",
    # —— 以下为可选增强（第十八节）——
    "Caption Semantic Parsing": "OPTIONAL",
    "Legend Semantic Parsing": "OPTIONAL",
    "Unit Semantic Parsing": "OPTIONAL",
    "Error Type Interpretation": "OPTIONAL",
    "Complex Time Label Interpretation": "OPTIONAL",
    "Ambiguous Series Association": "OPTIONAL",
    "复杂表头语义解析": "OPTIONAL",
    "OCR 歧义消解": "OPTIONAL",
}

USED_FOR_LABELS = {
    "caption": "Caption Semantic Parsing",
    "unit": "Unit Semantic Parsing",
    "error_type": "Error Type Interpretation",
    "time_label": "Complex Time Label Interpretation",
    "series": "Ambiguous Series Association",
    "ocr_fix": "OCR 歧义消解",
    "table_header": "复杂表头语义解析",
    "legend": "Legend Semantic Parsing",
}


@dataclass
class LLMUsage:
    provider: str
    model: str
    timestamp: float
    purpose: str          # used_for 标签
    input_brief: str
    output_brief: str
    success: bool
    latency_s: float


class LLMAudit:
    """调用审计器：包装 resolver 的语义入口。"""

    def __init__(self) -> None:
        self.records: list[LLMUsage] = []

    def audit(self, resolver, func_name: str, *args, used_for: str = "") -> Optional[Any]:
        """安全调用 resolver 方法：失败记录 Warning 后返回 None（不抛出）。"""
        if resolver is None or not getattr(resolver, "enabled", False):
            return None
        start = time.perf_counter()
        try:
            result = getattr(resolver, func_name)(*args)
            self._record(resolver, used_for, str(args)[:120],
                         str(result)[:120], True, time.perf_counter() - start)
            return result
        except Exception as exc:
            logger.warning("LLM 调用失败（核心流程继续）: %s", exc)
            self._record(resolver, used_for, str(args)[:120], f"ERROR: {exc}",
                         False, time.perf_counter() - start)
            return None

    def _record(self, resolver, used_for: str, input_brief: str,
                output_brief: str, success: bool, latency: float) -> None:
        self.records.append(LLMUsage(
            provider=getattr(resolver, "_base_url", "")[:60],
            model=getattr(resolver, "_model", ""),
            timestamp=time.time(),
            purpose=USED_FOR_LABELS.get(used_for, used_for),
            input_brief=input_brief, output_brief=output_brief,
            success=success, latency_s=latency,
        ))

    def summary(self) -> dict:
        return {
            "enabled_steps": sorted({r.purpose for r in self.records if r.success}),
            "total_calls": len(self.records),
            "failed_calls": sum(1 for r in self.records if not r.success),
            "records": [
                {"purpose": r.purpose, "model": r.model,
                 "time": r.timestamp, "success": r.success,
                 "latency_s": round(r.latency_s, 2)}
                for r in self.records
            ],
        }

    def status_text(self, llm_enabled: bool) -> str:
        if not llm_enabled:
            return "当前使用纯算法模式（LLM 未启用，核心流程完整）"
        steps = sorted({r.purpose for r in self.records if r.success})
        return f"LLM 语义增强已启用（已用于：{', '.join(steps) if steps else '暂无调用'}）"


CORE_MODULES = [
    "PDF Loader", "DOCX Loader", "Document Viewer", "Manual Selection",
    "Figure Detection", "Panel Detection", "Chart Classification",
    "Axis Detection", "Tick Detection", "Tick OCR", "Axis Calibration",
    "Pixel→Data Mapping", "Marker Detection", "Line Detection", "Bar Detection",
    "Scatter Detection", "Boxplot Detection", "Errorbar Detection",
    "Legend Detection", "Series Association", "Table Detection",
    "Table Structure", "Table OCR", "Data Reconstruction", "Validation",
    "Debug Overlay", "Export",
]


def core_llm_free() -> bool:
    """声明性自检：核心链路模块全部 LLM Dependency = NO（第十七节）。"""
    return all(LLM_DEPENDENCIES.get(module) == "NO" for module in CORE_MODULES)
