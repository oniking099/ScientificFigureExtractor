"""OCR 结果结构（第九节）。

每个文字对象：text、confidence、bbox(x1,y1,x2,y2)、page、rotation、
line_id、block_id，另有 raw_text 与 normalized_text 保留全过程。
JSON 可序列化/反序列化，落盘 task/ocr/page_NNN.json。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

from ..models.schemas import BBox


@dataclass(frozen=True)
class OCRItem:
    text: str                 # 标准化后文本
    raw_text: str             # OCR 原始文本
    confidence: float
    bbox: BBox
    page: int
    rotation: float = 0.0
    line_id: int = -1
    block_id: int = -1
    source: str = "ocr"       # ocr | pdf-text

    def to_dict(self) -> dict:
        data = asdict(self)
        data["bbox"] = [self.bbox.x1, self.bbox.y1, self.bbox.x2, self.bbox.y2]
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "OCRItem":
        x1, y1, x2, y2 = data["bbox"]
        payload = {k: v for k, v in data.items() if k != "bbox"}
        return cls(bbox=BBox(x1, y1, x2, y2), **payload)


@dataclass
class OCRPageResult:
    page: int
    items: list[OCRItem] = field(default_factory=list)
    engine: str = "unknown"
    device: str = "cpu"
    elapsed_s: float = 0.0
    degraded: bool = False    # 引擎不可用/降级（如 paddle 缺失用文本层替代或空结果）
    notes: list[str] = field(default_factory=list)

    @property
    def mean_confidence(self) -> float:
        return sum(i.confidence for i in self.items) / len(self.items) if self.items else 0.0

    def to_dict(self) -> dict:
        return {
            "page": self.page,
            "engine": self.engine,
            "device": self.device,
            "elapsed_s": round(self.elapsed_s, 3),
            "degraded": self.degraded,
            "mean_confidence": round(self.mean_confidence, 4),
            "notes": self.notes,
            "items": [item.to_dict() for item in self.items],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "OCRPageResult":
        result = cls(
            page=data["page"], engine=data.get("engine", "unknown"),
            device=data.get("device", "cpu"), elapsed_s=data.get("elapsed_s", 0.0),
            degraded=data.get("degraded", False), notes=data.get("notes", []),
        )
        result.items = [OCRItem.from_dict(item) for item in data.get("items", [])]
        return result

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @classmethod
    def load(cls, path: Path) -> "OCRPageResult":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def assign_line_block_ids(items: list[OCRItem]) -> list[OCRItem]:
    """无原生行/块信息的 OCR 结果按空间关系分组：

    - line_id：按 bbox 垂直重叠聚合（同一文字行）
    - block_id：相邻行 y 间距小于 1.5 倍行高聚为一段
    """
    if not items:
        return items
    ordered = sorted(items, key=lambda i: (i.bbox.y1, i.bbox.x1))

    line_ids: list[int] = []
    current_line = 0
    line_boxes: list[tuple[float, float]] = []  # (y_min, y_max) 每行累积
    for item in ordered:
        if line_boxes:
            y_min, y_max = line_boxes[-1]
            overlap = min(item.bbox.y2, y_max) - max(item.bbox.y1, y_min)
            ref_height = max(item.bbox.height, y_max - y_min, 1e-6)
            if overlap / ref_height < 0.4:  # 垂直不重叠 → 新行
                current_line += 1
                line_boxes.append((item.bbox.y1, item.bbox.y2))
            else:
                line_boxes[-1] = (min(y_min, item.bbox.y1), max(y_max, item.bbox.y2))
        else:
            line_boxes.append((item.bbox.y1, item.bbox.y2))
        line_ids.append(current_line)

    block_ids: list[int] = []
    current_block = 0
    previous: OCRItem | None = None
    for item, _line_id in zip(ordered, line_ids):
        if previous is not None:
            gap = item.bbox.y1 - previous.bbox.y2
            line_height = max(previous.bbox.height, 1e-6)
            if gap > 1.5 * line_height:  # 行距过大 → 新段落
                current_block += 1
        block_ids.append(current_block)
        previous = item

    updated: list[OCRItem] = []
    for item, line_id, block_id in zip(ordered, line_ids, block_ids):
        if item.line_id >= 0 and item.source == "pdf-text":
            updated.append(item)  # PDF 原生块信息优先
        else:
            updated.append(
                OCRItem(
                    text=item.text, raw_text=item.raw_text, confidence=item.confidence,
                    bbox=item.bbox, page=item.page, rotation=item.rotation,
                    line_id=line_id, block_id=block_id, source=item.source,
                )
            )
    return updated
