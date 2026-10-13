"""【M7 #4】布局判断 Provider（用户钦点方案：LLM 判"上下共享 X/左右共享 Y"
→ 规则执行切分/继承——LLM 不碰数值，只出方向语义）。

接口：
  hint_fn = make_layout_hint(llm_config, report)   # None=LLM 未配置
  layout  = hint_fn(payload)                        # {"share_x","share_y","layout"}|None
  engine.analyze_target(target, layout_hint=hint_fn)  # 注入（默认 None 零变化）

payload 由调用方组装（子图标签分布/轴标签位置的文本描述）。
"""

from __future__ import annotations

from typing import Callable, Optional

from .semantic_layer import SemanticReport, run_semantic_task, semantic_warning


def make_layout_hint(llm_config: Optional[dict],
                     report: Optional[SemanticReport] = None,
                     warnings_sink: Optional[list] = None,
                     ) -> Optional[Callable[[dict], Optional[dict]]]:
    """构造布局判断函数；LLM 未配置返回 None（引擎不注入）。"""
    from .llm_resolver import LLMResolver

    try:
        resolver = LLMResolver.from_config(llm_config or {})
    except Exception:
        return None
    if not resolver.enabled:
        return None

    def _hint(payload: dict) -> Optional[dict]:
        res = run_semantic_task("panel_layout", payload, llm_config, report)
        if not res.ok:
            if warnings_sink is not None:
                warn = semantic_warning(res)
                if warn:
                    warnings_sink.append(warn)
            return None
        return {"share_x": bool(res.data.get("share_x")),
                "share_y": bool(res.data.get("share_y")),
                "layout": str(res.data.get("layout", "grid"))}

    return _hint


def describe_panels_for_llm(panels_meta: list[dict]) -> dict:
    """把子图元信息（标签/轴标签位置）组词成 LLM 输入——纯文本描述。"""
    lines = []
    for i, m in enumerate(panels_meta):
        lines.append(f"panel{i}: label={m.get('label', '')!r}, "
                     f"x_labels_at={'bottom' if m.get('x_labels_bottom') else 'own'}, "
                     f"y_labels_at={'left' if m.get('y_labels_left') else 'own'}")
    return {"panels": lines, "count": len(panels_meta)}
