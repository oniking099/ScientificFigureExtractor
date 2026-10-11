"""图题/表题检测（第三十一节）。

识别 Figure 1 / Fig. 1 / Figure 2A / Table 1 / Table S1 等锚点，
并判定图题在图上方/表题在表上方的配对方向。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from ..models.schemas import BBox, Region, RegionKind

CAPTION_PATTERN = re.compile(
    r"^\s*(?P<kind>Figure|Fig\.?|Table)\s*"
    r"(?P<num>S?\d+[A-Za-z]?)"
    r"[.:)\s]",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TextItem:
    """统一的文本元素：PDF 文本块与 OCR item 的公共视图。"""

    text: str
    bbox: BBox
    confidence: float = 1.0
    source: str = "text"
    color: Optional[tuple[int, int, int]] = None   # RGB 0-255（PDF 文本层；黑=None）

    @property
    def height(self) -> float:
        return self.bbox.height

    @property
    def center_y(self) -> float:
        return self.bbox.center.y


def to_text_items(text_blocks, ocr_items) -> list[TextItem]:
    """PageTextBlock 与 OCRItem 合并为 TextItem 列表（原生块优先，避免重复）。"""
    items: list[TextItem] = []
    if text_blocks:
        items = [
            TextItem(text=b.text, bbox=b.bbox, confidence=1.0, source="pdf-text")
            for b in text_blocks
        ]
    else:
        items = [
            TextItem(text=i.text, bbox=i.bbox, confidence=i.confidence, source="ocr")
            for i in ocr_items
        ]
    return items


def match_caption(text: str) -> tuple[str, str] | None:
    """返回 (figure|table, 编号) 或 None。"""
    hit = CAPTION_PATTERN.match(text or "")
    if not hit:
        return None
    kind = "figure" if hit.group("kind").lower().startswith("fig") else "table"
    return kind, hit.group("num")


def detect_captions(items: list[TextItem], page_number: int) -> list[Region]:
    """从文本元素中找出 caption 区域。"""
    captions: list[Region] = []
    for index, item in enumerate(items):
        hit = match_caption(item.text)
        if not hit:
            continue
        kind, num = hit
        # 同一行可能被拆成多个块：向下合并紧邻的文本块（行距 < 1.2 倍行高）
        bbox = item.bbox
        evidence = [f"正则命中 {kind} {num}"]
        following = items[index + 1:]
        for nxt in following:
            if nxt.bbox.y1 - bbox.y2 < -0.5 * bbox.height:
                continue
            if 0 <= nxt.bbox.y1 - bbox.y2 <= 1.2 * max(bbox.height, 1):
                bbox = BBox(
                    min(bbox.x1, nxt.bbox.x1), min(bbox.y1, nxt.bbox.y1),
                    max(bbox.x2, nxt.bbox.x2), max(bbox.y2, nxt.bbox.y2),
                )
            else:
                break
        captions.append(
            Region(
                kind=RegionKind.CAPTION, bbox=bbox, page=page_number,
                confidence=0.9 if item.source == "pdf-text" else 0.75,
                evidence=tuple(evidence), region_id=f"cap_{kind}{num}",
                linked_to=f"{kind}{num}",
            )
        )
    return captions
