"""【V4 Phase 1】三级判型单测（mock 网络，零外部依赖）。"""

from __future__ import annotations

import app.vlm.runtime as runtime
from app.vlm.classify import (apply_classification, classify_target,
                              rule_classify, vlm_classify)
from app.workbench.models import ExtractionTarget, SelectionMethod


def _auto_target(kind, conf):
    return ExtractionTarget(selection_method=SelectionMethod.AUTO,
                            kind=kind, auto_confidence=conf)


def _patch_vlm(monkeypatch, payload):
    calls = []

    def fake_call(prompt_name, prompt_xml, prompt_version, image_png, llm_cfg,
                  project_cache=None, meta=None, thinking="disabled",
                  max_tokens=16384):
        calls.append({"name": prompt_name, "thinking": thinking,
                      "png": image_png})
        return payload

    monkeypatch.setattr(runtime, "vlm_call", fake_call)
    import app.vlm.classify as classify_mod
    monkeypatch.setattr(classify_mod, "vlm_call", fake_call)
    return calls


def test_rule_layer_adopts_high_confidence_auto():
    target = _auto_target("table", 0.9)
    result = classify_target(target, b"", llm_cfg=None)
    assert result["source"] == "rule" and result["kind"] == "table"


def test_rule_layer_ignores_low_confidence_and_manual():
    assert rule_classify(_auto_target("table", 0.5)) is None
    manual = ExtractionTarget(selection_method=SelectionMethod.MANUAL)
    assert rule_classify(manual) is None


def test_vlm_layer_adopts_high_confidence(monkeypatch):
    _patch_vlm(monkeypatch, {
        "kind": "chart", "chart_type": "bar", "is_multi_panel": True,
        "no_split": False, "table_truncated": "na", "confidence": 0.9,
        "evidence": ["柱体结构"], "reason": "分组柱"})
    target = ExtractionTarget()
    result = classify_target(target, b"png", llm_cfg={"enabled": True})
    assert result["source"] == "vlm" and result["kind"] == "chart"
    assert result["chart_type"] == "bar" and result["is_multi_panel"] is True
    apply_classification(target, result)
    assert target.kind == "chart" and target.chart_type == "bar"
    assert any("V4判型" in e for e in target.auto_evidence)


def test_vlm_low_confidence_marks_fallback(monkeypatch):
    _patch_vlm(monkeypatch, {
        "kind": "table", "chart_type": "na", "is_multi_panel": False,
        "no_split": False, "table_truncated": "true", "confidence": 0.4,
        "evidence": [], "reason": "线框弱"})
    result = classify_target(ExtractionTarget(), b"png", llm_cfg={"enabled": True})
    assert result["source"] == "fallback" and result["kind"] == "table"


def test_vlm_failure_falls_back_to_chart(monkeypatch):
    _patch_vlm(monkeypatch, None)          # 调用失败
    result = classify_target(ExtractionTarget(), b"png", llm_cfg={"enabled": True})
    assert result["source"] == "fallback" and result["kind"] == "chart"


def test_no_llm_config_falls_back():
    result = classify_target(ExtractionTarget(), b"png", llm_cfg=None)
    assert result["source"] == "fallback" and result["kind"] == "chart"


def test_vlm_classify_thinking_disabled_for_localization(monkeypatch):
    calls = _patch_vlm(monkeypatch, {
        "kind": "chart", "confidence": 0.95})
    vlm_classify(b"png", {"enabled": True})
    assert calls[0]["thinking"] == "disabled"   # 判型=定位类（Phase 0 结论）
    assert calls[0]["name"] == "P6-classify"


def test_vlm_classify_invalid_payload(monkeypatch):
    _patch_vlm(monkeypatch, {"unexpected": 1})  # 无 kind
    assert vlm_classify(b"png", {"enabled": True}) is None
