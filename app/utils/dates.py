"""时间语义解析（第十四节）。

支持：1999-03 / 1999/03 / Mar-1999 / Mar 1999 / March 1999 / 1999 /
Jan..Dec（含缩写）/ Q1..Q4 / Day 1 / Week 2。
返回统一结构 SemanticTime(kind, value, normalized)：
- full-date → datetime
- year → datetime(年,1,1)
- month → 月序号 1..12（无年份时）
- quarter → 1..4
- ordinal（Day/Week n）→ n
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import timezone
from typing import Optional

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9, "oct": 10,
    "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
    # 两字母缩写（科研图表常见：Ja Fe Mr Ap Ma Ju Jl Au Se O N/D 变体）
    "ja": 1, "fe": 2, "mr": 3, "ap": 4, "ma": 5, "jl": 7, "au": 8,
    "se": 9, "oc": 10, "no": 11, "de": 12,
}

# 单字母月份序列（按 1-12 月顺序的首字母模板；J/M/A/J/S/O/N/D 有重复字母，
# 必须结合前后序列推断，不能单看一个字母）
MONTH_LETTER_TEMPLATE = "JFMAMJJASOND"

_RE_YM = re.compile(r"^(\d{4})[-/.](\d{1,2})$")
_RE_YMD = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$")
_RE_MY = re.compile(r"^([A-Za-z]{3,9})[-\s]+(\d{4})$")
_RE_YEAR = re.compile(r"^(\d{4})$")
_RE_QUARTER = re.compile(r"^Q([1-4])$", re.IGNORECASE)
_RE_ORDINAL = re.compile(r"^(?:Day|Week|Month)\s*([0-9]+)$", re.IGNORECASE)


def date_seconds(value: datetime) -> float:
    """Keep existing local timestamps, including on platforms with limited date ranges."""
    try:
        return value.timestamp()
    except (OSError, OverflowError, ValueError):
        return (value - datetime(1970, 1, 1)).total_seconds() + timezone


def date_from_seconds(seconds: float) -> datetime:
    try:
        return datetime.fromtimestamp(seconds)
    except (OSError, OverflowError, ValueError):
        return datetime(1970, 1, 1) + timedelta(seconds=seconds - timezone)


@dataclass(frozen=True)
class SemanticTime:
    kind: str        # full-date | year | month | quarter | ordinal
    value: object    # datetime | int
    normalized: str

    @property
    def sortable(self) -> float:
        """全部可排序的数值表达（datetime → timestamp）。"""
        if isinstance(self.value, datetime):
            return date_seconds(self.value)
        return float(self.value)


def parse_time(text: str) -> Optional[SemanticTime]:
    text = (text or "").strip().rstrip(".")
    if not text:
        return None

    hit = _RE_YMD.match(text)
    if hit:
        year, month, day = int(hit.group(1)), int(hit.group(2)), int(hit.group(3))
        if 1 <= month <= 12 and 1 <= day <= 31 and 1500 <= year <= 2200:
            return SemanticTime("full-date", datetime(year, month, day), f"{year:04d}-{month:02d}-{day:02d}")

    hit = _RE_YM.match(text)
    if hit:
        year, month = int(hit.group(1)), int(hit.group(2))
        if 1 <= month <= 12 and 1500 <= year <= 2200:
            return SemanticTime("full-date", datetime(year, month, 1), f"{year:04d}-{month:02d}")

    hit = _RE_MY.match(text)
    if hit:
        month = MONTHS.get(hit.group(1).lower())
        year = int(hit.group(2))
        if month and 1500 <= year <= 2200:
            return SemanticTime("full-date", datetime(year, month, 1), f"{year:04d}-{month:02d}")

    hit = _RE_YEAR.match(text)
    if hit:
        year = int(hit.group(1))
        if 1500 <= year <= 2200:  # 避免把 100、202（数值刻度）当年份
            return SemanticTime("year", datetime(year, 1, 1), f"{year:04d}")

    if text.lower() in MONTHS:
        month = MONTHS[text.lower()]
        return SemanticTime("month", month, f"{month:02d}")

    hit = _RE_QUARTER.match(text)
    if hit:
        return SemanticTime("quarter", int(hit.group(1)), f"Q{hit.group(1)}")

    hit = _RE_ORDINAL.match(text)
    if hit:
        return SemanticTime("ordinal", int(hit.group(1)), text.title())

    return None


def combine_year_month(year: SemanticTime, month: SemanticTime) -> Optional[SemanticTime]:
    """多级时间轴：年份层 + 月份层 → 完整日期。"""
    if year.kind != "year" or month.kind != "month":
        return None
    return SemanticTime("full-date", datetime(year.value.year, month.value, 1),
                        f"{year.value.year:04d}-{month.value:02d}")


def infer_single_letter_months(labels: list[str]) -> list[int | None]:
    """单字母月份序列推断：J F M A M J J A S O N D。

    用回溯选择"使整串匹配最长"的模板位置路径，消解 J/M/A 的字母歧义
    （如 JAS OND → Jul Aug Sep Oct Nov Dec，而非 Jan Apr Sep…）。
    返回每项月序号（1-12），无法匹配为 None。
    """
    template = MONTH_LETTER_TEMPLATE

    def best_from(index: int, min_pos: int, prev_month: int = 0) -> tuple[int, float, list[int]]:
        """最优 (匹配长度, 间隔代价, 月序列表)。

        间隔代价 = 相邻月差之和：等长时偏好连续月份序列（JAS→Jul/Aug/Sep
        而非 Jan/Apr/Sep）。
        """
        if index >= len(labels):
            return 0, 0.0, []
        letter = labels[index].upper()
        best: tuple[int, float, list[int]] = (0, float("inf"), [])
        for pos in range(min_pos, 12):
            if template[pos] != letter:
                continue
            length, gap, tail = best_from(index + 1, pos + 1, pos + 1)
            candidate_gap = gap + (pos + 1 - prev_month if prev_month else 0)
            key = (1 + length, -candidate_gap)   # 长度优先，其次间隔小
            best_key = (best[0], -best[1])
            if key > best_key:
                best = (1 + length, candidate_gap, [pos + 1] + tail)
        return best

    results: list[int | None] = []
    index = 0
    while index < len(labels):
        length, _gap, months = best_from(index, 0)
        if length == 0:
            results.append(None)
            index += 1
        else:
            results.extend(months)
            index += length
    return results
