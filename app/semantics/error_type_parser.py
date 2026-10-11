"""误差类型识别（第二十一节）：只认语义证据，无依据必须 Unknown。"""

from __future__ import annotations

import re
from typing import Optional

# 顺序即优先级（更具体的在前）
ERROR_RULES: list[tuple[str, re.Pattern]] = [
    ("95% CI", re.compile(r"95\s*%?\s*(?:CI|confidence interval)", re.IGNORECASE)),
    ("CI", re.compile(r"\bC\.?I\.?\b|confidence interval", re.IGNORECASE)),
    ("SEM", re.compile(r"\bSEM\b|standard\s+error", re.IGNORECASE)),
    ("SE", re.compile(r"\bS\.?E\.?\b(?![A-Za-z])|standard\s+deviation\s+of\s+the\s+mean", re.IGNORECASE)),
    ("SD", re.compile(r"\bS\.?D\.?\b(?![A-Za-z])|standard\s+deviation", re.IGNORECASE)),
    ("IQR", re.compile(r"\bIQR\b|inter[-\s]?quartile", re.IGNORECASE)),
    ("Range", re.compile(r"\brange\b", re.IGNORECASE)),
    ("Min-Max", re.compile(r"min[-\s]*(?:to\s*)?max|min/max", re.IGNORECASE)),
]

ERROR_TYPES = ("SD", "SE", "SEM", "CI", "95% CI", "Range", "IQR", "Min-Max", "Unknown")


def detect_error_type(*texts: str) -> Optional[str]:
    """从 caption/footnote/正文片段判断误差类型；无证据返回 None（上层置 Unknown）。"""
    joined = " ".join(t for t in texts if t)
    if not joined.strip():
        return None
    for name, pattern in ERROR_RULES:
        if pattern.search(joined):
            return name
    return None


def resolve_error_type(*texts: str) -> str:
    """带默认值版本：无证据 → 'Unknown'（第二十一节：不许猜测）。"""
    return detect_error_type(*texts) or "Unknown"
