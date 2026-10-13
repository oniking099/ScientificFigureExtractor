"""【M7 #3 事实证据】OCR 连读修复单测：疑似词检测 / LLM 拆分回填 / 失败回退。"""

from __future__ import annotations

from app.models.schemas import BBox
from app.semantics import ocr_fix as of


class _W:
    def __init__(self, text, x1=10, y1=100, x2=None, y2=110):
        self.text = text
        self.bbox = BBox(x1=x1, y1=y1,
                         x2=x2 if x2 is not None else x1 + 8 * len(text), y2=y2)
        self.confidence = 0.9
        self.source = "ocr"


# ---------------------------------------------------------------- 检测
def test_detect_fused_words():
    fused = of.detect_fused_words([
        _W("PM130e03eC02"),      # 实测连读（Jothi）
        _W("0.80"),              # 纯数值
        _W("conductance"),       # 纯字母
        _W("CO2"),               # 合法短词
        _W("ECO2"),              # 4 字符合法
        _W("2020-2021"),         # 日期跨度（数字-数字，无字母）
    ])
    assert [w.text for w in fused] == ["PM130e03eC02"]


def test_detect_requires_two_switches():
    # 只有 1 处字母→数字切换（'abcdef12'）不判连读
    assert of.detect_fused_words([_W("abcdef12")]) == []


# ---------------------------------------------------------------- 拆分
def test_split_bbox_proportional():
    w = _W("xxxxxx", x1=0, x2=60)
    spans = of._split_bbox(w, ["xx", "xxxx"])
    assert abs(spans[0][0] - 0) < 1e-6
    assert abs(spans[0][1] - 20) < 1e-6
    assert abs(spans[1][1] - 60) < 1e-6


def test_filter_disabled_without_llm():
    assert of.make_ocr_fix_filter(None) is None
    assert of.make_ocr_fix_filter({"enabled": False}) is None


def test_filter_splits_and_backfills(monkeypatch):
    from app.semantics import llm_resolver as lr

    def _ok(self, prompt):
        return {"text": "PM1+30e O3 eCO2", "confidence": 0.9}

    monkeypatch.setattr(lr.LLMResolver, "_chat_json", _ok)
    cfg = {"base_url": "https://x.com", "api_key": "k", "model": "m",
           "enabled": True}
    flt = of.make_ocr_fix_filter(cfg)
    words = [_W("PM130e03eC02", x1=10, x2=26), _W("0.80")]
    kept = flt(words)
    assert [w.text for w in kept] == ["PM1+30e", "O3", "eCO2", "0.80"]
    # bbox 覆盖原词 span
    assert abs(kept[0].bbox.x1 - 10) < 1e-6
    assert abs(kept[-2].bbox.x2 - 26) < 1e-6


def test_filter_llm_failure_keeps_original(monkeypatch):
    from app.semantics import llm_resolver as lr

    def _boom(self, prompt):
        raise TimeoutError("t")

    monkeypatch.setattr(lr.LLMResolver, "_chat_json", _boom)
    cfg = {"base_url": "https://x.com", "api_key": "k", "model": "m",
           "enabled": True}
    sink: list = []
    flt = of.make_ocr_fix_filter(cfg, warnings_sink=sink)
    words = [_W("PM130e03eC02")]
    kept = flt(words)
    assert kept == words
    assert sink and sink[0]["code"] == "OCR_FUSED_DETECTED"


def test_filter_rejects_absurd_split(monkeypatch):
    """LLM 拆出 1 词（没拆）或 >6 词（异常）→ 放弃保持原样。"""
    from app.semantics import llm_resolver as lr

    def _one(self, prompt):
        return {"text": "PM130e03eC02", "confidence": 0.1}

    monkeypatch.setattr(lr.LLMResolver, "_chat_json", _one)
    cfg = {"base_url": "https://x.com", "api_key": "k", "model": "m",
           "enabled": True}
    flt = of.make_ocr_fix_filter(cfg)
    words = [_W("PM130e03eC02")]
    assert flt(words) == words
