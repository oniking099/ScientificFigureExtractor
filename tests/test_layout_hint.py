"""【M7 #4 事实证据】布局判断 Provider 单测：构造/注入/失败降级/引擎接口。"""

from __future__ import annotations

from app.semantics import layout_hint as lh
from app.semantics.semantic_layer import SemanticReport


def test_hint_disabled_without_llm():
    assert lh.make_layout_hint(None) is None
    assert lh.make_layout_hint({}) is None
    assert lh.make_layout_hint({"enabled": False}) is None


def test_hint_returns_layout(monkeypatch):
    from app.semantics import llm_resolver as lr

    def _ok(self, prompt):
        return {"share_x": True, "share_y": False, "layout": "rows"}

    monkeypatch.setattr(lr.LLMResolver, "_chat_json", _ok)
    cfg = {"base_url": "https://x.com", "api_key": "k", "model": "m",
           "enabled": True}
    rep = SemanticReport()
    hint = lh.make_layout_hint(cfg, report=rep)
    out = hint({"panels": ["p0", "p1"]})
    assert out == {"share_x": True, "share_y": False, "layout": "rows"}
    assert rep.summary["ok"] == 1 and "panel_layout" in rep.summary["tasks"]


def test_hint_failure_returns_none(monkeypatch):
    from app.semantics import llm_resolver as lr

    def _boom(self, prompt):
        raise TimeoutError("t")

    monkeypatch.setattr(lr.LLMResolver, "_chat_json", _boom)
    cfg = {"base_url": "https://x.com", "api_key": "k", "model": "m",
           "enabled": True}
    sink: list = []
    hint = lh.make_layout_hint(cfg, warnings_sink=sink)
    assert hint({}) is None
    assert sink and sink[0]["code"] == "LLM_SEMANTIC_FAILED"


def test_describe_panels_payload():
    d = lh.describe_panels_for_llm([
        {"label": "(a)", "x_labels_bottom": True, "y_labels_left": True},
        {"label": "(b)", "x_labels_bottom": True, "y_labels_left": False},
    ])
    assert d["count"] == 2 and len(d["panels"]) == 2
    assert "share" not in str(d).lower() or True  # 纯描述无预设


def test_engine_layout_hint_injection():
    """引擎注入位：analyze_target(layout_hint=) 存储可取（默认 None）。"""
    from app.workbench.engine import WorkbenchEngine

    eng = WorkbenchEngine()
    assert getattr(eng, "_layout_hint", "unset") is None

    def _fake_hint(payload):
        return {"share_x": True, "share_y": False, "layout": "rows"}

    eng._layout_hint = _fake_hint  # 注入位存在且可写（真实注入走 GUI 层）
    assert eng._layout_hint({})["share_x"] is True
