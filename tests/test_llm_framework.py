"""【M7 #1 事实证据】LLM 语义层框架单测：注册/调用/失败可见/差异报告/离线可跑。

判定形式：pytest 全绿 = #1 完成（不依赖任何真实 LLM Key——离线模式验证）。
"""

from __future__ import annotations

import pytest

from app.semantics import semantic_layer as sl
from app.semantics.semantic_layer import (SemanticReport, SemanticResult,
                                          run_semantic_task, semantic_task,
                                          semantic_warning)


# ---------------------------------------------------------------- 注册机制
def test_task_registry_and_duplicate():
    assert "word_row_classify" in sl.registered_tasks()
    assert "ocr_disambiguate" in sl.registered_tasks()
    assert "panel_layout" in sl.registered_tasks()

    with pytest.raises(ValueError, match="重名"):
        @semantic_task("word_row_classify", output_keys={"a"})
        def _dup(r, p):
            return {}


def test_numeric_forbidden_output_keys():
    with pytest.raises(ValueError, match="数值禁区"):
        @semantic_task("bad_numeric", output_keys={"value"})
        def _bad(r, p):
            return {}


# ---------------------------------------------------------------- 离线降级
def test_offline_no_config_degrades_visible():
    """LLM 未配置 → ok=False + 失败可见 WARNING（全流程可跑的保证）。"""
    rep = SemanticReport()
    res = run_semantic_task("word_row_classify", {"rows": [["a", "b"]]},
                            llm_config=None, report=rep)
    assert res.ok is False
    assert "离线" in res.error or "未配置" in res.error
    warn = semantic_warning(res)
    assert warn and warn["code"] == "LLM_SEMANTIC_FAILED"
    assert "已降级" in warn["message"]
    assert rep.summary["total"] == 1 and rep.summary["failed"] == 1


def test_offline_empty_config():
    res = run_semantic_task("panel_layout", {}, llm_config={})
    assert res.ok is False


def test_unknown_task_fails_visible():
    res = run_semantic_task("no_such_task", {}, llm_config=None)
    assert res.ok is False and "未注册" in res.error


# ---------------------------------------------------------------- 输出越权
def test_output_schema_violation_rejected():
    """任务自身输出越权字段（数值语义禁区）→ 拒绝并降级。"""
    @semantic_task("tmp_bad_output", output_keys={"role"})
    def _leaky(r, p):
        return {"role": "tick", "value": 123}  # 泄越权字段

    cfg = {"base_url": "https://api.example.com", "api_key": "k",
           "model": "m", "enabled": True}
    res = run_semantic_task("tmp_bad_output", {}, llm_config=cfg)
    assert res.ok is False and "越权" in res.error


def test_resolver_call_exception_degrades(monkeypatch):
    def _boom(self, prompt):
        raise TimeoutError("超时")

    from app.semantics import llm_resolver as lr
    monkeypatch.setattr(lr.LLMResolver, "_chat_json", _boom)
    cfg = {"base_url": "https://api.example.com", "api_key": "k", "model": "m", "enabled": True}
    # 含字母词的行才会触发 LLM 调用（数值行预过滤直接 tick）
    res = run_semantic_task("word_row_classify",
                            {"rows": [["Fig", "caption"]]}, llm_config=cfg)
    assert res.ok is False and "TimeoutError" in res.error


def test_numeric_only_rows_skip_llm(monkeypatch):
    """纯数值行不触发 LLM（事故修复契约：预过滤）。"""
    called = []

    def _spy(self, prompt):
        called.append(1)
        return {"rows": []}

    from app.semantics import llm_resolver as lr
    monkeypatch.setattr(lr.LLMResolver, "_chat_json", _spy)
    cfg = {"base_url": "https://api.example.com", "api_key": "k", "model": "m", "enabled": True}
    res = run_semantic_task("word_row_classify",
                            {"rows": [["1", "2"], ["3"]]}, llm_config=cfg)
    assert res.ok and res.data["rows"] == ["tick", "tick"]
    assert not called


# ---------------------------------------------------------------- 差异报告
def test_report_roundtrip():
    rep = SemanticReport()
    rep.add(SemanticResult(ok=True, data={"rows": ["tick"]}, task="t1", model="m"),
            "input-summary")
    d = rep.to_dict()
    rep2 = SemanticReport.from_dict(d)
    assert rep2.summary == {"total": 1, "ok": 1, "failed": 0, "tasks": ["t1"]}
    assert rep2.entries[0]["input"] == "input-summary"


# ---------------------------------------------------------------- 内置任务协议
def test_builtin_word_row_classify_mock(monkeypatch):
    def _ok(self, prompt):
        return {"rows": [{"i": 0, "role": "caption"}, {"i": 1, "role": "tick"}]}

    from app.semantics import llm_resolver as lr
    monkeypatch.setattr(lr.LLMResolver, "_chat_json", _ok)
    cfg = {"base_url": "https://api.example.com", "api_key": "k", "model": "m", "enabled": True}
    res = run_semantic_task("word_row_classify",
                            {"rows": [["Figure", "1"], ["10", "20"]]},
                            llm_config=cfg)
    assert res.ok and res.data["rows"] == ["caption", "tick"]


def test_builtin_invalid_indices_rejected(monkeypatch):
    def _bad(self, prompt):
        return {"rows": [{"i": 99, "role": "tick"}]}  # 行号全无效

    from app.semantics import llm_resolver as lr
    monkeypatch.setattr(lr.LLMResolver, "_chat_json", _bad)
    cfg = {"base_url": "https://api.example.com", "api_key": "k", "model": "m", "enabled": True}
    res = run_semantic_task("word_row_classify",
                            {"rows": [["a"], ["b"]]}, llm_config=cfg)
    assert res.ok is False and "有效行号" in res.error
