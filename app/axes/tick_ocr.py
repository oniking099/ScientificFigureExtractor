"""刻度文本语义解析（第十三节）：文本 → (kind, 数值, 标准化文本)。

数值（含负数/小数/科学计数/千分位）、日期、月份、季度、Day n。
负号兼容 ASCII '-' 与 U+2212 '−'（matplotlib 刻度即后者）。
"""

from __future__ import annotations

import re
from typing import Optional

from ..ocr.text_normalizer import normalize
from ..utils.dates import parse_time

_MINUS = str.maketrans({"−": "-", "–": "-", "—": "-", "－": "-"})
_RE_NUMBER = re.compile(r"^[-+]?(\d{1,3}(,\d{3})+|\d+\.?\d*|\.\d+)([eE][-+]?\d+)?%?$")
_RE_SCIENTIFIC = re.compile(r"^[-+]?\d*\.?\d+[eE][-+]?\d+$")
_RE_RANGE = re.compile(r"^(\d+)-(\d+)$")  # "3-5" 分类名，不是 3 减 5


def normalize_minus(text: str) -> str:
    """数值文本负号归一化（Unicode '−' U+2212 / 各类破折号 / 全角 '－' → '-'）。

    PDF 文本层的负数刻度普遍用 Unicode 负号，float() 直接失败——所有数值
    解析入口先经此归一化（P5 实证，批次 1 落地）。
    """
    return (text or "").translate(_MINUS)


def parse_tick(text: str, *, model_type: str | None = None) -> Optional[tuple[str, float, str]]:
    """返回 (kind, value, normalized)；解析失败返回 None（交由 category 处理）。

    kind ∈ numeric | full-date | year | month | quarter | ordinal
    """
    # 尾部杂符（轴线/网格线被 det 卷进文本框产生的 "4.0 -"）不影响数值语义；
    # 只剥尾部——负号在数值前面，不受影响
    cleaned = (text or "").strip().translate(_MINUS)
    cleaned = cleaned.rstrip(" -|.,;:_~").strip()
    if not cleaned:
        return None

    if model_type in ("linear", "log10", "ln") and _RE_NUMBER.fullmatch(cleaned):
        return "numeric", float(cleaned.rstrip("%").replace(",", "")), cleaned
    semantic = parse_time(cleaned)
    if semantic:
        return semantic.kind, semantic.sortable, semantic.normalized

    normalized = normalize(cleaned).normalized.strip().rstrip(".")
    hit = _RE_RANGE.match(normalized)
    if hit:  # "3-5" 更像分类标签
        return None

    if _RE_NUMBER.match(normalized) or _RE_SCIENTIFIC.match(normalized):
        number = normalized.rstrip("%").replace(",", "")
        try:
            return "numeric", float(number), normalized
        except ValueError:
            return None
    return None
