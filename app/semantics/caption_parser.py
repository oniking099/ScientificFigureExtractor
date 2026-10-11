"""Caption 解析（第三十一节）：图号/表号、单位、误差类型、统计说明、符号定义。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

CAPTION_NO = re.compile(r"^\s*(Figure|Fig\.?|Table)\s*(S?\d+[A-Za-z]?)")


@dataclass
class CaptionInfo:
    kind: str = "figure"            # figure | table
    number: str = ""
    title: str = ""
    units: list[str] = field(default_factory=list)
    error_type_hint: Optional[str] = None
    statistics_notes: list[str] = field(default_factory=list)
    symbol_definitions: list[str] = field(default_factory=list)


def parse_caption(text: str) -> CaptionInfo:
    info = CaptionInfo()
    if not text:
        return info
    hit = CAPTION_NO.match(text)
    if hit:
        info.kind = "figure" if hit.group(1).lower().startswith("fig") else "table"
        info.number = hit.group(2)
        info.title = text[hit.end():].lstrip(".:—- ").strip()

    from .error_type_parser import detect_error_type
    from .unit_parser import extract_units

    info.error_type_hint = detect_error_type(text)
    info.units = extract_units(text)

    # 统计学说明（ANOVA / p < 0.05 / 显著性）
    for pattern in (r"[Aa][Nn][Oo][Vv][Aa]", r"p\s*[<=>]\s*0\.\d+", r"significant(?:ly)?",
                    r"[Tt]-test", r"[Ll][Ss][Dd]", r"n\s*=\s*\d+"):
        if re.search(pattern, text):
            info.statistics_notes.append(re.search(pattern, text).group(0))

    # 符号定义（"Values are ..."、"Bars indicate ..." 等）
    for match in re.finditer(r"([A-Za-z][\w\s-]{3,40}?)\s+(?:indicate|represent|show|are)\s+([^.]{3,60})\.", text):
        info.symbol_definitions.append(f"{match.group(1).strip()} = {match.group(2).strip()}")
    return info
