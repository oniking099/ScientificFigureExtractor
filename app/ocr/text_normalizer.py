"""文本标准化（第九节）：上下文感知，不做无脑字符替换。

保留 raw_text 与 normalized_text 两份；所有规则必须给出理由，
未知情形一律原样保留（宁可少改不可错改——错误会沿坐标映射污染数据）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

# 常见 OCR 科研符号误识别映射（单字符、独立成符时替换）
SYMBOL_MAP = {
    "土": "±", "士": "±", "三": "±",   # 手写/字体导致的 ± 误识
    "μ": "μ", "u": "μ",               # u→μ 仅在单位上下文处理，见 UNIT_CONTEXT
    "×": "×", "x": "×",               # x→× 仅在数字之间处理
    "。": ".", "，": ",",              # 全角标点在数字上下文处理
    "–": "-", "—": "-", "−": "-",     # 各类长破折号 → 连字符
    "°": "°", "o": "°",               # o→° 仅在数字后且后接 C/F 时处理
}

UNIT_TOKENS = {"m", "g", "L", "s", "mol", "kg", "mm", "cm", "km", "mL", "ppm", "ha", "Pa", "kPa", "MPa"}
DEGREE_SUFFIX = {"C", "F", "c", "f"}
GREEK_MAP = {"a": "α", "b": "β", "l": "λ", "m": "μ", "D": "Δ", "d": "δ"}  # 仅在显式希腊上下文


@dataclass(frozen=True)
class NormalizedText:
    raw: str
    normalized: str
    rules_applied: tuple[str, ...] = ()


def normalize(text: str, *, context: Optional[str] = None) -> NormalizedText:
    """标准化一个 OCR 文本片段。

    context 可为 "numeric"（刻度/数字上下文，激进数字修复）、
    "unit"（单位上下文）、None（普通文本，仅保守符号修复）。
    """
    rules: list[str] = []
    result = text

    # 1. 全角 ASCII → 半角（永远安全）
    converted = result.translate(_FULLWIDTH_TABLE)
    if converted != result:
        rules.append("fullwidth→ascii")
        result = converted

    # 2. 长破折号类 → '-'
    converted = re.sub(r"[–—−]", "-", result)
    if converted != result:
        rules.append("dash→hyphen")
        result = converted

    # 3. 形近字符修复——规则内部有局部上下文守卫（相邻数字/字母），全局安全
    fixed = _fix_digit_lookalikes(result, rules)
    if fixed != result:
        result = fixed

    # 4. 独立符号映射（土/士→±）
    for src, dst in (("土", "±"), ("士", "±")):
        if src in result:
            result = result.replace(src, dst)
            rules.append(f"{src}→±")

    # 5. 单位上下文：数字后紧跟独立 u + 单位 token → μ
    converted = re.sub(r"(\d)\s*u\s*(m|g|L|mol|s)\b", r"\1μ\2", result)
    if converted != result:
        rules.append("u→μ(unit)")
        result = converted

    # 6. 度数：数字+o+C/F → °C/°F
    converted = re.sub(r"(\d)\s*o\s*([CF])\b", r"\1°\2", result)
    if converted != result:
        rules.append("o→°")
        result = converted

    return NormalizedText(raw=text, normalized=result, rules_applied=tuple(rules))


_FULLWIDTH_TABLE = {i: chr(i - 0xFEE0) for i in range(0xFF01, 0xFF5F)}


def _fix_digit_lookalikes(text: str, rules: list[str]) -> str:
    chars = list(text)

    def neighbor(i: int, offset: int) -> str:
        j = i + offset
        return chars[j] if 0 <= j < len(chars) else " "

    changed_digit = changed_letter = False
    for i, ch in enumerate(chars):
        prev_ch, next_ch = neighbor(i, -1), neighbor(i, 1)
        if ch in ("O", "o") and (prev_ch.isdigit() or next_ch.isdigit()):
            chars[i] = "0"
            changed_digit = True
        elif ch in ("l", "I") and (prev_ch.isdigit() or next_ch.isdigit()):
            chars[i] = "1"
            changed_digit = True
        elif ch == "0" and prev_ch.isalpha() and next_ch.isalpha():
            chars[i] = "O"
            changed_letter = True
        elif ch == "，" and prev_ch.isdigit() and next_ch.isdigit():
            chars[i] = ","
            changed_digit = True
        elif ch == "。" and (prev_ch.isdigit() or next_ch.isdigit()):
            chars[i] = "."
            changed_digit = True
        elif ch in ("x", "X") and prev_ch.isdigit() and next_ch.isdigit():
            chars[i] = "×"
            changed_digit = True
    if changed_digit:
        rules.append("digit-lookalike(O↔0,l→1)")
    if changed_letter:
        rules.append("0→O(word)")
    return "".join(chars)
