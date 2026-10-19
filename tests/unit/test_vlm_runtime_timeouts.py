"""【V4 批次1】runtime 任务级超时分派（V4 方案 §5.5）。

Phase 0 实测结论：P5 verify 必须开思考且读超时 180s——统一 30s 会让 autofix
判别系统性超时。本文件锁死 PROMPT_TASK 显式映射 + timeout 穿透。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.vlm import runtime  # noqa: E402


def test_task_of_explicit_prefix_mapping():
    # 实际 prompt 名（autofix.py:62/101、classify.py:49、propose.py:156/279）
    assert runtime.task_of("P5-verify") == "verify"
    assert runtime.task_of("P2-relocate") == "propose"
    assert runtime.task_of("P2-propose") == "propose"
    assert runtime.task_of("P2b-propose") == "propose"
    assert runtime.task_of("P1-axis-ticks") == "axis_ticks"
    assert runtime.task_of("P6-classify") == "classify"


def test_task_of_unknown_falls_to_default():
    assert runtime.task_of("P9-anything") == "default"
    assert runtime.task_of("nope") == "default"


def test_verify_gets_180s_others_30s():
    assert runtime.TASK_TIMEOUTS["verify"] == 180
    for task in ("classify", "propose", "axis_ticks", "default"):
        assert runtime.TASK_TIMEOUTS[task] == 30


def test_build_resolver_task_timeout_passthrough():
    resolver = runtime.build_resolver(
        {}, timeout_s=runtime.TASK_TIMEOUTS[runtime.task_of("P5-verify")])
    assert resolver._timeout == 180
    resolver2 = runtime.build_resolver(
        {}, timeout_s=runtime.TASK_TIMEOUTS[runtime.task_of("P6-classify")])
    assert resolver2._timeout == 30


def test_build_resolver_default_when_no_task():
    resolver = runtime.build_resolver({"timeout_s": 5})
    assert resolver._timeout == 30     # 无任务类型 → default 30（不低于安全下限）


def test_vlm_call_uses_task_level_timeout(monkeypatch):
    """vlm_call 必须按 prompt 名取任务级超时（P5 → 180s）。"""
    seen = {}

    class _DisabledResolver:          # enabled=False → vlm_call 早退（build_resolver
        enabled = False               # 在 try 保护之外，不能用抛异常假件）

    def _fake_build_resolver(llm_cfg, timeout_s=None):
        seen["timeout_s"] = timeout_s
        return _DisabledResolver()

    monkeypatch.setattr(runtime, "build_resolver", _fake_build_resolver)
    result = runtime.vlm_call("P5-verify", "<xml/>", "v1", b"png",
                              {"enabled": True}, None)
    assert result is None
    assert seen["timeout_s"] == 180
