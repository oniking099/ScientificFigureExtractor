"""【批2·项2/3 证据】图例 LLM 优先 + 误差类型前置判定：mock 契约单测。"""

from __future__ import annotations

from app.semantics import llm_resolver as lr
from app.semantics.semantic_layer import run_semantic_task

CFG = {"base_url": "https://x.com", "api_key": "k", "model": "m",
       "enabled": True}


def test_legend_semantics_filters_and_renames(monkeypatch):
    def _ok(self, prompt):
        return {"entries": [
            {"i": 0, "is_series": True, "clean": "PM1+30e"},
            {"i": 1, "is_series": False, "clean": ""},
            {"i": 2, "is_series": True, "clean": "eCO2"}]}

    monkeypatch.setattr(lr.LLMResolver, "_chat_json", _ok)
    res = run_semantic_task("legend_semantics", {"entries": [
        {"text": "PM130e03eC02"}, {"text": "(unit)"}, {"text": "eC02"}]}, CFG)
    assert res.ok
    e = res.data["entries"]
    assert e[0] == {"is_series": True, "clean": "PM1+30e"}
    assert e[1]["is_series"] is False
    assert e[2]["clean"] == "eCO2"


def test_legend_semantics_count_mismatch_rejected(monkeypatch):
    def _bad(self, prompt):
        return {"entries": [{"i": 0, "is_series": True}]}

    monkeypatch.setattr(lr.LLMResolver, "_chat_json", _bad)
    res = run_semantic_task("legend_semantics", {"entries": [{"text": "a"}, {"text": "b"}]}, CFG)
    assert res.ok is False and "条目数不符" in res.error


def test_legend_semantics_offline_degrades():
    res = run_semantic_task("legend_semantics", {"entries": [{"text": "a"}]}, None)
    assert res.ok is False


def test_error_form_classify_valid_forms(monkeypatch):
    def _ok(self, prompt):
        return {"form": "unconventional", "note": "星号族表达显著性"}

    monkeypatch.setattr(lr.LLMResolver, "_chat_json", _ok)
    res = run_semantic_task("error_form_classify",
                            {"visual": {"stems": 0, "stars": 17},
                             "caption": "* P<0.05"}, CFG)
    assert res.ok and res.data["form"] == "unconventional"
    assert "星号" in res.data["note"]


def test_error_form_classify_invalid_form_falls_back(monkeypatch):
    def _weird(self, prompt):
        return {"form": "zigzag!!", "note": ""}

    monkeypatch.setattr(lr.LLMResolver, "_chat_json", _weird)
    res = run_semantic_task("error_form_classify", {"visual": {}, "caption": ""}, CFG)
    assert res.ok and res.data["form"] == "stem_cap"  # 非法枚举回落默认
