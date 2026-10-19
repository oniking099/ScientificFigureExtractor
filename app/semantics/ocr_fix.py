"""【M7 #3】OCR 连读修复：位图 OCR 把上标/紧邻字符粘连成一词（实测
'PM130e03eC02' 应为 'PM1+30e O3 eCO2'）——规则识别疑似连读词 → LLM 语义
拆分 → 子词按字符宽度比例切分原 bbox 回填词流。

架构与 #2 同款：make_ocr_fix_filter 返回注入引擎的 callable；LLM 未配置/
失败 → 原样返回（零默认变化）。数值禁区：拆分只产文本词与位置，不产生
任何刻度数值。
"""

from __future__ import annotations

import re
from typing import Callable, Optional

from .semantic_layer import SemanticReport, run_semantic_task, semantic_warning

# 疑似连读判据（保守，误报宁可漏）：
# ①长度 ≥8；②同时含字母和数字；③字母↔数字切换 ≥2 处（真词几乎不会）；
# ④排除常见单位/化学词（CO2、O3 本身合法短词——长度门槛天然排除）
_SWITCH_PAT = re.compile(r"[A-Za-z](?=\d)|\d(?=[A-Za-z])")


def detect_fused_words(items: list) -> list:
    """返回疑似连读词对象列表。"""
    out = []
    for it in items:
        t = (it.text or "").strip()
        if len(t) < 8:
            continue
        if not (re.search(r"[A-Za-z]", t) and re.search(r"\d", t)):
            continue
        switches = len(_SWITCH_PAT.findall(t))
        if switches >= 2:
            out.append(it)
    return out


def _split_bbox(original, parts: list[str]) -> list:
    """原词 bbox 按子词字符长度比例横切（OCR 词横排假设）。"""
    total = sum(len(p) for p in parts) or 1
    x1, x2 = original.bbox.x1, original.bbox.x2
    width = max(x2 - x1, 1.0)
    out = []
    cursor = x1
    for p in parts:
        w = width * (len(p) / total)
        out.append((cursor, cursor + w))
        cursor += w
    return out


def make_ocr_fix_filter(llm_config: Optional[dict],
                        report: Optional[SemanticReport] = None,
                        warnings_sink: Optional[list] = None,
                        ) -> Optional[Callable[[list], list]]:
    """构造 OCR 连读修复过滤器（LLM 未配置 → None 不注入）。"""
    from .llm_resolver import LLMResolver

    try:
        resolver = LLMResolver.from_config(llm_config or {})
    except Exception:
        return None
    if not resolver.enabled:
        return None

    def _filter(items: list) -> list:
        fused = detect_fused_words(items)
        if not fused:
            return items
        by_id = {id(it): it for it in items}
        replacements: dict[int, list] = {}
        for it in fused:
            neighbors = [w.text for w in items
                         if w is not it and abs(w.bbox.y1 - it.bbox.y1) < 30][:8]
            res = run_semantic_task(
                "ocr_disambiguate",
                {"raw": it.text, "neighbors": neighbors,
                 "context": "figure tick/legend words"},
                llm_config, report)
            if not res.ok or not res.data.get("text"):
                continue
            fixed = res.data["text"].strip()
            if fixed == (it.text or "").strip() or not fixed:
                continue
            parts = [p for p in re.split(r"\s+", fixed) if p]
            if not (1 < len(parts) <= 6):
                continue  # 拆不出多词或拆太碎（异常输出）→ 放弃
            spans = _split_bbox(it, parts)
            new_words = []
            for text, (sx1, sx2) in zip(parts, spans):
                new_bbox = type(it.bbox)(
                    x1=sx1, y1=it.bbox.y1, x2=sx2, y2=it.bbox.y2)
                # 【V4 修复】items 可能是 frozen 数据类——__new__+setattr
                # 会抛 FrozenInstanceError。dataclasses.replace 是标准做法
                import dataclasses as _dc
                if _dc.is_dataclass(it):
                    w = _dc.replace(it, text=text, bbox=new_bbox)
                else:
                    cls = type(it)
                    w = cls.__new__(cls)
                    for attr in ("confidence", "source"):
                        if hasattr(it, attr):
                            setattr(w, attr, getattr(it, attr))
                    w.text = text
                    w.bbox = new_bbox
                new_words.append(w)
            replacements[id(it)] = new_words
        if not replacements:
            if warnings_sink is not None:
                warnings_sink.append({
                    "code": "OCR_FUSED_DETECTED", "level": "INFO",
                    "message": f"检测到 {len(fused)} 个疑似连读词，LLM 未拆分"
                               f"（未生效或拆分异常）——词保持原样"})
            return items
        out: list = []
        for it in items:
            if id(it) in replacements:
                out.extend(replacements[id(it)])
            else:
                out.append(it)
        return out

    return _filter
