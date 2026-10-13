"""【M7 #2】词行语义过滤：LLM 判行角色（刻度/图注/图例/正文/垃圾）→ 剔除非刻度行。

架构：引擎层零 LLM 依赖——本模块产出一个可注入引擎的 callable 过滤器；
LLM 未配置/失败 → 过滤器不改变词集（返回原列表），引擎行为与现状一致
（Bhatia 两次几何判据回滚的教训：默认路径绝不因语义层改变）。
"""

from __future__ import annotations

from typing import Callable, Optional

from .semantic_layer import SemanticReport, run_semantic_task, semantic_warning


def cluster_word_rows(items: list) -> list[list]:
    """词按 y1 聚成行（tol 与引擎行判定同口径）。"""
    rows: list[list] = []
    for it in sorted(items, key=lambda i: i.bbox.y1):
        if rows and abs(it.bbox.y1 - rows[-1][0].bbox.y1) <= \
                max(10.0, 0.35 * it.bbox.height):
            rows[-1].append(it)
        else:
            rows.append([it])
    return rows


def make_word_row_filter(llm_config: Optional[dict],
                         report: Optional[SemanticReport] = None,
                         warnings_sink: Optional[list] = None,
                         ) -> Optional[Callable[[list], list]]:
    """构造词行语义过滤器。

    返回 None = LLM 未配置（引擎不注入、行为与现状一致）。
    过滤器内部 LLM 失败 → 原样返回（不滤），失败可见写入 warnings_sink。
    """
    from .llm_resolver import LLMResolver

    try:
        resolver = LLMResolver.from_config(llm_config or {})
    except Exception:
        return None
    if not resolver.enabled:
        return None

    def _filter(items: list) -> list:
        if not items or len(items) < 4:
            return items
        rows = cluster_word_rows(items)
        payload_rows = [[(it.text or "").strip() for it in row] for row in rows]
        res = run_semantic_task("word_row_classify", {"rows": payload_rows},
                                llm_config, report)
        if not res.ok:
            if warnings_sink is not None:
                warn = semantic_warning(res)
                if warn:
                    warnings_sink.append(warn)
            return items  # 失败=原样（零风险降级）
        keep_flags = res.data["rows"]
        kept: list = []
        for row, role in zip(rows, keep_flags):
            if role in ("caption", "body_text", "junk"):
                continue  # 非刻度语义行剔除
            kept.extend(row)
        return kept

    return _filter
