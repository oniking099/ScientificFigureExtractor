"""显著性标记识别（第三十二节）：*/**/***/ns 与字母标记。

标记不得识别为数据；SignificanceAnnotation 关联到点/柱/组。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from ..models.schemas import BBox

STARS = {"*": "p<0.05", "**": "p<0.01", "***": "p<0.001", "****": "p<0.0001"}
NS_PATTERN = re.compile(r"^ns$|n\.?s\.?$", re.IGNORECASE)
LETTER_MARK = re.compile(r"^[a-z]{1,3}$")


@dataclass(frozen=True)
class SignificanceAnnotation:
    kind: str                 # stars | ns | letter
    label: str                # 原始文本
    meaning: str              # p<0.05 等 / ns / 分组字母
    bbox: Optional[BBox] = None
    page: int = 1
    linked_point: tuple[float, float] | None = None   # 关联数据点像素
    linked_group: str = ""                            # 关联组/类别

    def to_dict(self) -> dict:
        return {
            "kind": self.kind, "label": self.label, "meaning": self.meaning,
            "bbox": None if self.bbox is None else [self.bbox.x1, self.bbox.y1, self.bbox.x2, self.bbox.y2],
            "page": self.page, "linked_group": self.linked_group,
        }


def classify_significance(text: str) -> Optional[SignificanceAnnotation]:
    """纯文本分类：*/**/***/ns/字母。数据混排（'1.2*'）由调用方剥离后传入。"""
    text = (text or "").strip()
    if not text:
        return None
    if set(text) == {"*"} and 1 <= len(text) <= 4:
        return SignificanceAnnotation(kind="stars", label=text, meaning=STARS[text])
    if NS_PATTERN.match(text):
        return SignificanceAnnotation(kind="ns", label=text, meaning="not significant")
    if LETTER_MARK.match(text) and text.lower() not in ("a", "i") or text.lower() in ("a", "b", "c"):
        # 单/双小写字母作分组标记（a/b/c 常见）；排除易混的独立 'a' 由上下文（柱上方）确认
        return SignificanceAnnotation(kind="letter", label=text, meaning=f"group {text}")
    return None


def strip_significance(text: str) -> tuple[str, Optional[SignificanceAnnotation]]:
    """从数据文本剥离显著性符号：'1.2***' → ('1.2', ***)。"""
    match = re.search(r"(\*{1,4}|ns|n\.s\.)\s*$", text.strip(), re.IGNORECASE)
    if not match:
        return text.strip(), None
    stripped = text[: match.start()].strip()
    annotation = classify_significance(match.group(1))
    return stripped, annotation


def extract_significance_items(items) -> list[SignificanceAnnotation]:
    """OCR/文本 items 中的显著性标记（位于柱上方的独立符号）。"""
    annotations = []
    for item in items:
        annotation = classify_significance(item.text)
        if annotation:
            annotations.append(SignificanceAnnotation(
                kind=annotation.kind, label=annotation.label, meaning=annotation.meaning,
                bbox=getattr(item, "bbox", None),
            ))
    return annotations
