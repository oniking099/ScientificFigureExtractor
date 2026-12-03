"""E4 图号身份登记表：文档级 caption 普查 → 框选目标空间匹配。

图号（Fig. 2 / Table 1）绝不数检测出的图——期刊名/装饰内容会被当图致顺序错
（用户警告 + Alonso 活证据：全文只有 Fig1-4，"第 5 页 2×2 图"是 Fig. 2）。
唯一来源是文献自己写的 caption：
1. 打开文档全文扫描：正则候选 → 字号门控（caption 字号恒小于正文——Alonso
   实测 caption 7.5pt vs 正文 9.5pt，决定性判别，可滤"Table 5)." 行首正文引用）
   → 序号单调性校验（Fig 1..N / Table 1..M 各自递增；重复号保留排版最像者）
2. 框选目标 → 空间匹配（图：caption 在图下方最近；表：在上方最近，同栏）
3. 匹配不上 → 空身份（GUI 下拉让用户选，绝不猜）

扫描件无文本层 → 登记表为空 → 全部"图号未确认"（方案允许，人工兜底）。
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

from ..core.logger import get_logger
from ..core.task_feedback import progress_checkpoint

logger = get_logger("workbench.captions")

CAPTION_HEAD = re.compile(
    r"^\s*(?P<kind>Fig(?:ure)?|Tab(?:le)?)\.?\s*(?P<num>S?\d+[A-Za-z]?)\b[.:)\s]?")

_KIND_MAP = {"fig": "figure", "figure": "figure", "tab": "table", "table": "table"}
_KIND_LABEL = {"figure": "Fig. ", "table": "Table "}


def number_identity(kind, number):
    number = number.strip()
    if not re.fullmatch(r'S?\d+[a-z]?', number, re.I):
        return ''
    if number[:1].lower() == 's':
        number = 'S' + number[1:]
    return ('Table ' if kind == 'table' else 'Fig. ') + number


def display_identity(target):
    kind = getattr(target, 'kind', 'chart')
    label = '表' if kind == 'table' else '图'
    raw = (getattr(target, 'figure_no', '') or '').strip()
    if not raw:
        return f'{label}（待补号）'
    match = re.fullmatch(r'(Fig(?:ure)?|Tab(?:le)?|图|表)\.?\s*(S?\d+[a-z]?)', raw, re.I)
    if match:
        table = match[1].casefold() in ('tab', 'table', '表')
        if table != (kind == 'table'):
            return f'{label}（待核对编号，原 {raw}）'
        return f'{label} {match[2]}'
    return f'{label} {raw}'


def assign_identity(target, number, entry=None, *, source='human'):
    identity = number_identity(target.kind, number)
    if not identity:
        raise ValueError('请输入原文编号，例如 3、S1 或 2a。')
    target.figure_no = identity
    target.caption = entry.text if entry is not None else ''
    if target.figure_schema is not None:
        target.figure_schema.figure_no = identity
        target.figure_schema.sources['figure_no'] = source


def recover_table_identities(project):
    """Repair only the unchanged auto-assigned identity from an old chart-first crop."""
    from pathlib import Path
    from types import SimpleNamespace
    import hashlib
    import pymupdf
    from .history import transaction

    automatic = {}
    human = set()
    for event in project.operation_history.get('events', ()):
        details = event.get('details') or {}
        key = details.get('target_id')
        if event['action'] == 'analysis.complete':
            automatic[key] = details.get('automatic_result') or {}
        elif event['action'] == 'target.identity.edit' and event.get('actor') == 'human':
            human.add(key)
    candidates = []
    for target in project.targets:
        if target.kind != 'table' or target.target_id in human:
            continue
        old = automatic.get(target.target_id, {})
        if (not re.match(r'^Fig(?:ure)?\.?\s*\w', target.figure_no, re.I)
                or old.get('figure_no') != target.figure_no or old.get('caption') != target.caption
                or old.get('page_no') != target.page_no or tuple(old.get('bbox_pt', ())) != tuple(target.bbox_pt)):
            continue
        schema = target.figure_schema
        if schema and (schema.figure_no != target.figure_no or schema.sources.get('figure_no') not in (None,'caption')):
            continue
        candidates.append(target)
    if not candidates:
        return
    payload = project.rendered_pdf_bytes or project.source_document_bytes
    if not payload and project.document_hash and Path(project.document_path).is_file():
        data = Path(project.document_path).read_bytes()
        if hashlib.sha256(data).hexdigest() == project.document_hash:
            payload = data
    if not payload or b'%PDF-' not in payload[:1024]:
        return
    with pymupdf.open(stream=payload, filetype='pdf') as pdf:
        registry = CaptionRegistry.scan(SimpleNamespace(_doc=pdf))
    for target in candidates:
        matches = [entry for entry in registry.entries if entry.kind == 'table' and entry.page_no == target.page_no
                   and CaptionRegistry([entry]).match(target.page_no, target.bbox_pt, 'table')]
        if len(matches) == 1:
            with transaction(project, 'target.identity.recover', 'system', {'target_id': target.target_id}):
                assign_identity(target, matches[0].number, matches[0], source='caption')


@dataclass
class CaptionEntry:
    figure_no: str                      # "Fig. 2" / "Table 1"（登记身份）
    kind: str                           # figure | table
    number: str                         # "2" / "S1"
    page_no: int                        # 1-based
    bbox_pt: tuple[float, float, float, float]   # caption block（page pt）
    text: str                           # caption 全文
    font_size: float
    confidence: float = 1.0

    def to_dict(self) -> dict:
        return {"figure_no": self.figure_no, "kind": self.kind, "number": self.number,
                "page_no": self.page_no, "bbox_pt": list(self.bbox_pt),
                "text": self.text, "font_size": self.font_size,
                "confidence": self.confidence}


def _h_overlap(a: tuple, b: tuple) -> float:
    """水平重叠占 a 宽的比例（同栏判定）。"""
    overlap = min(a[2], b[2]) - max(a[0], b[0])
    return max(overlap, 0.0) / max(a[2] - a[0], 1e-6)


class CaptionRegistry:
    """全文档 caption 登记表（打开文档时扫描一次，缓存在 engine）。"""

    def __init__(self, entries: list[CaptionEntry]) -> None:
        self.entries = entries

    # ------------------------------------------------------------------ 普查

    @classmethod
    def scan(cls, document) -> "CaptionRegistry":
        doc = getattr(document, "_doc", None)
        if doc is None:
            return cls([])
        candidates: list[CaptionEntry] = []
        body_sizes: list[float] = []
        for page_index in range(doc.page_count):
            progress_checkpoint()
            page = doc[page_index]
            try:
                data = page.get_text("dict")
            except Exception:
                continue
            for block in data.get("blocks", []):
                if block.get("type") != 0:
                    continue
                lines = block.get("lines", [])
                if not lines:
                    continue
                block_text = re.sub(r"\s+", " ", " ".join(
                    "".join(s.get("text", "") for s in line.get("spans", [])).strip()
                    for line in lines)).strip()
                for line_index, line in enumerate(lines):
                    spans = line.get("spans", [])
                    if not spans:
                        continue
                    sizes = [s.get("size", 0) for s in spans]
                    line_text = "".join(s.get("text", "") for s in spans).strip()
                    body_sizes.append(max(sizes) if sizes else 0)
                    hit = CAPTION_HEAD.match(line_text)
                    if not hit:
                        continue
                    # 【行级扫描】caption 头可能与图例行（"*"）/上文合并进同一
                    # block（Alonso Fig. 2 实测）——正文取候选行起到 block 末
                    tail = re.sub(r"\s+", " ", " ".join(
                        "".join(s.get("text", "") for s in l.get("spans", [])).strip()
                        for l in lines[line_index:])).strip()
                    x0, y0, x1, y1 = line["bbox"]
                    candidates.append(CaptionEntry(
                        figure_no="", kind=_KIND_MAP[hit.group("kind").lower()],
                        number=hit.group("num"), page_no=page_index + 1,
                        bbox_pt=(x0, y0, x1, y1), text=tail or block_text,
                        font_size=max(sizes) if sizes else 0.0))
        if not candidates:
            return cls([])
        # 字号门控：正文主字号 = 全文档块字号众数；caption 候选字号须 < 90%
        main_size = Counter(round(s, 1) for s in body_sizes if s > 0).most_common(1)
        main_size = main_size[0][0] if main_size else 0.0
        gated = [c for c in candidates if main_size <= 0 or c.font_size < 0.9 * main_size]
        if not gated:
            # 例外：全文档字号一致（少数排版）→ 退回全部候选（低置信）
            gated = list(candidates)
            for c in gated:
                c.confidence = 0.6
        # 序号单调性 + 去重：按 kind 分组；重复号保留字号最小者（排版最像 caption）；
        # 跳号（缺号）不剔除、降置信
        by_number: dict[tuple[str, str], CaptionEntry] = {}
        for c in sorted(gated, key=lambda e: (e.kind, e.number)):
            key = (c.kind, c.number)
            kept = by_number.get(key)
            if kept is None or c.font_size < kept.font_size:
                c.confidence = min(c.confidence, 0.8 if kept is not None else c.confidence)
                by_number[key] = c
        entries = list(by_number.values())
        # 编号连续性校验（纯数字序号）
        for kind in ("figure", "table"):
            nums = sorted(int(e.number) for e in entries
                          if e.kind == kind and e.number.isdigit())
            missing = [n for n in range(1, max(nums) + 1) if n not in nums] if nums else []
            if missing:
                for e in entries:
                    if e.kind == kind:
                        e.confidence = min(e.confidence, 0.75)
        for e in entries:
            e.figure_no = f"{_KIND_LABEL[e.kind]}{e.number}"
        entries.sort(key=lambda e: (e.kind, e.page_no))
        logger.info("caption 登记表: %d 条（Fig %d / Table %d）",
                    len(entries),
                    sum(1 for e in entries if e.kind == "figure"),
                    sum(1 for e in entries if e.kind == "table"))
        return cls(entries)

    # ------------------------------------------------------------------ 匹配

    def match(self, page_no: int, bbox_pt: tuple, kind: str = "chart",
              *, max_gap: float = 260.0, max_overlap: float = 160.0) -> Optional[CaptionEntry]:
        """框选目标 ↔ 登记表空间匹配。

        图（chart）：caption 在图下方最近（出版惯例）；表（table）：在上方最近。
        同页 + 水平同栏（重叠 ≥30% caption 宽）+ 垂直距离约束。用户框选常把
        紧邻的 caption 一并框入（gap 为负）——允许深入框内 max_overlap，
        取绝对距离最近者。
        """
        want = "table" if kind == "table" else "figure"
        best: Optional[CaptionEntry] = None
        best_abs = None
        for entry in self.entries:
            if entry.page_no != page_no or entry.kind != want:
                continue
            if _h_overlap(entry.bbox_pt, bbox_pt) < 0.3:
                continue
            if want == "figure":
                gap = entry.bbox_pt[1] - bbox_pt[3]      # caption 顶 - 图底
            else:
                gap = bbox_pt[1] - entry.bbox_pt[3]      # 表顶 - caption 底
            if -max_overlap <= gap < max_gap:
                if best_abs is None or abs(gap) < best_abs:
                    best, best_abs = entry, abs(gap)
        if best is not None:
            return best
        # 跨栏排版兜底：图横跨两栏而 caption 缩在单栏（Alonso Fig. 2 实测：
        # 图框 x240-560、caption x54-221）——同页同 kind 唯一候选时放宽水平
        same_page = [e for e in self.entries if e.page_no == page_no and e.kind == want]
        if len(same_page) == 1:
            entry = same_page[0]
            if want == "figure":
                gap = entry.bbox_pt[1] - bbox_pt[3]
            else:
                gap = bbox_pt[1] - entry.bbox_pt[3]
            if -max_overlap <= gap < max_gap:
                entry.confidence = min(entry.confidence, 0.85)
                return entry
        return None

    def candidates_for_page(self, page_no: int) -> list[CaptionEntry]:
        """该页可选身份（GUI「图号未确认」下拉）。"""
        return [e for e in self.entries if e.page_no == page_no]
