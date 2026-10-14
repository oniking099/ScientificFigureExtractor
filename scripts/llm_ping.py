# -*- coding: utf-8 -*-
"""LLM 连通性测试：配置加载 → 连接测试 → 真实语义任务端到端。

安全：绝不打印 api_key（输出只含 连/断、模型名、延迟、返回内容摘要）。
用法：python scripts/llm_ping.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    from app.core.context import AppContext
    from app.semantics.llm_resolver import LLMResolver
    from app.semantics.semantic_layer import SemanticReport, run_semantic_task

    ctx = AppContext.build(log_to_console=False)
    llm_cfg = None
    try:
        llm_cfg = dict(ctx.config.get("llm") or {})
    except Exception:
        pass
    if not llm_cfg:
        print("[1] 配置加载：✗ config/user.yaml 里没有 llm 段——先按说明填写")
        return 1
    print(f"[1] 配置加载：✓ base_url={llm_cfg.get('base_url')} "
          f"model={llm_cfg.get('model')} enabled={llm_cfg.get('enabled')} "
          f"key={'已填' if llm_cfg.get('api_key') else '空！'}")

    resolver = LLMResolver.from_config(llm_cfg)
    if not resolver.enabled:
        print("[2] 开关：✗ enabled=false 或 key 为空——检查 user.yaml")
        return 1

    ok, msg = resolver.test_connection()
    if not ok:
        print(f"[2] 连接测试：✗ {msg}")
        print("    排查：①key 是否复制完整（sk- 开头）②本机代理软件是否拦截"
              " api.deepseek.com ③稍后重试")
        return 1
    print(f"[2] 连接测试：✓ {msg}")

    rep = SemanticReport()
    res = run_semantic_task(
        "ocr_disambiguate",
        {"raw": "PM130e03eC02", "neighbors": ["Amb", "EO"],
         "context": "figure legend words"},
        llm_cfg, rep)
    if not res.ok:
        print(f"[3] 语义任务端到端：✗ {res.error}")
        return 1
    print(f"[3] 语义任务端到端：✓ 真实调用成功（{res.latency_ms}ms，"
          f"模型={res.model}）")
    print(f"    连读拆分结果：'PM130e03eC02' → {res.data.get('text')!r} "
          f"(置信 {res.data.get('confidence')})")
    print("\n结论：LLM 链路全通。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
