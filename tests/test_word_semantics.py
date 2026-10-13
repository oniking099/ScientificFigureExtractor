"""【M7 #2 事实证据】词行语义过滤单测：行聚类/LLM 判行剔除/失败回退零变化。"""

from __future__ import annotations

import pytest

from app.models.schemas import BBox
from app.semantics import word_filter as wf
from app.semantics.semantic_layer import SemanticReport


class _W:
    """测试词对象（duck-typing TextItem）。"""

    def __init__(self, text, x1, y1, x2, y2, h=10.0):
        self.text = text
        self.bbox = BBox(x1=x1, y1=y1, x2=x2, y2=y2)
        self.confidence = 0.9
        self.source = "pdf"


def _caption_words():
    return [_W("letter", 10, 100, 30, 110), _W("are", 32, 100, 44, 110),
            _W("not", 46, 100, 58, 110), _W("signiﬁcantly", 60, 100, 90, 110),
            _W("different", 92, 100, 120, 110), _W("at", 122, 100, 130, 110)]


def _tick_words():
    # 横排刻度行（同 y）——与句子行构成两行输入
    return [_W("0.80", 10, 200, 30, 210), _W("0.70", 40, 200, 60, 210),
            _W("0.60", 70, 200, 90, 210)]


# ---------------------------------------------------------------- 行聚类
def test_cluster_word_rows():
    rows = wf.cluster_word_rows(_caption_words() + _tick_words())
    assert len(rows) == 2  # 句子行 + 竖排刻度各自成组
    assert len(rows[0]) == 6


# ---------------------------------------------------------------- 过滤器
def test_filter_disabled_without_llm():
    assert wf.make_word_row_filter(None) is None
    assert wf.make_word_row_filter({}) is None
    assert wf.make_word_row_filter({"enabled": False, "api_key": "k"}) is None


def test_filter_llm_classifies_and_drops(monkeypatch):
    """LLM 判 caption 行 → 剔除；tick 行保留。"""
    from app.semantics import llm_resolver as lr

    def _ok(self, prompt):
        return {"rows": [{"i": 0, "role": "caption"}, {"i": 1, "role": "tick"}]}

    monkeypatch.setattr(lr.LLMResolver, "_chat_json", _ok)
    cfg = {"base_url": "https://api.example.com", "api_key": "k",
           "model": "m", "enabled": True}
    rep = SemanticReport()
    flt = wf.make_word_row_filter(cfg, report=rep)
    assert flt is not None
    words = _caption_words() + _tick_words()
    kept = flt(words)
    assert [w.text for w in kept] == ["0.80", "0.70", "0.60"]
    assert rep.summary["ok"] == 1


def test_filter_llm_failure_returns_original(monkeypatch):
    """LLM 失败 → 原样返回（零变化）+ 失败可见进 warnings_sink。"""
    from app.semantics import llm_resolver as lr

    def _boom(self, prompt):
        raise TimeoutError("超时")

    monkeypatch.setattr(lr.LLMResolver, "_chat_json", _boom)
    cfg = {"base_url": "https://api.example.com", "api_key": "k",
           "model": "m", "enabled": True}
    sink: list = []
    flt = wf.make_word_row_filter(cfg, warnings_sink=sink)
    words = _caption_words() + _tick_words()
    kept = flt(words)
    assert kept == words  # 原样（identity 同一列表）
    assert sink and sink[0]["code"] == "LLM_SEMANTIC_FAILED"
