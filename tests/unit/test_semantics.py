"""Phase 10 语义模块测试。"""

from __future__ import annotations

from app.semantics.caption_parser import parse_caption
from app.semantics.error_type_parser import resolve_error_type
from app.semantics.llm_resolver import LLMResolver
from app.semantics.significance_parser import (
    classify_significance, extract_significance_items, strip_significance,
)
from app.semantics.unit_parser import extract_units, normalize_unit


# ---------------------------------------------------------------- 误差类型

def test_error_type_sd():
    assert resolve_error_type("Figure 2. Data are presented as mean ± SD (n=5).") == "SD"


def test_error_type_sem():
    assert resolve_error_type("Values are mean ± SEM of 8 replicates.") == "SEM"
    assert resolve_error_type("mean ± standard error") == "SEM"


def test_error_type_ci_priority():
    assert resolve_error_type("Shaded area shows 95% CI.") == "95% CI"
    assert resolve_error_type("Error bars denote confidence interval.") == "CI"


def test_error_type_range_iqr():
    assert resolve_error_type("Whiskers indicate range.") == "Range"
    assert resolve_error_type("Box spans IQR.") == "IQR"
    assert resolve_error_type("min-max values plotted.") == "Min-Max"


def test_error_type_unknown_when_no_evidence():
    assert resolve_error_type("Figure 1. Ozone effect on photosynthesis.") == "Unknown"
    assert resolve_error_type("") == "Unknown"


# ---------------------------------------------------------------- 单位

def test_units_extraction():
    text = "Stomatal conductance (mmol m⁻² s⁻¹) vs O3 concentration (ppb) at 25 °C"
    units = extract_units(text)
    assert "mmol m⁻² s⁻¹" in units
    assert "ppb" in units
    assert "°C" in units


def test_units_yield_and_percent():
    assert "t/ha" in extract_units("Yield loss (t/ha) reached 12 %")
    assert "%" in extract_units("12 % reduction")


def test_normalize_unit_micro():
    assert "μ" in normalize_unit("µmol")  # µ → μ 统一


# ---------------------------------------------------------------- caption

def test_caption_parse_full():
    info = parse_caption(
        "Figure 3. Effect of elevated O3 on gs. Data are mean ± SD; "
        "different letters indicate significant differences (p < 0.05, ANOVA)."
    )
    assert info.kind == "figure" and info.number == "3"
    assert info.error_type_hint == "SD"
    assert any("ANOVA" in note for note in info.statistics_notes)
    assert any("p < 0.05" in note for note in info.statistics_notes)


def test_caption_table_number():
    info = parse_caption("Table S1. List of species and their families.")
    assert info.kind == "table" and info.number == "S1"


# ---------------------------------------------------------------- 显著性

def test_classify_stars_and_ns():
    a = classify_significance("**")
    assert a and a.kind == "stars" and a.meaning == "p<0.01"
    b = classify_significance("ns")
    assert b and b.kind == "ns"
    c = classify_significance("12.5")
    assert c is None  # 数据不是标记


def test_strip_significance_from_value():
    value, annotation = strip_significance("1.2***")
    assert value == "1.2" and annotation.meaning == "p<0.001"
    value, annotation = strip_significance("8.4 ns")
    assert value == "8.4" and annotation.kind == "ns"
    value, annotation = strip_significance("3.3")
    assert value == "3.3" and annotation is None


# ---------------------------------------------------------------- LLM（mock + 禁用）

def test_llm_disabled_returns_none():
    resolver = LLMResolver()  # 默认 enabled=False
    assert not resolver.enabled
    assert resolver.resolve_error_type(["mean ± SD"]) is None
    assert resolver.disambiguate_ocr("1O", ["2.0", "3.0"], "axis") is None


def test_llm_mock_roundtrip(monkeypatch):
    import requests

    resolver = LLMResolver(
        base_url="http://fake.local/v1", api_key="k", model="test-llm", enabled=True,
    )

    class FakeResponse:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": '{"error_type": "SEM"}'}}]}

    class FakeSession:
        trust_env = True

        def post(self, url, **kwargs):
            captured["url"] = url
            captured["json"] = kwargs["json"]
            return FakeResponse()

    captured = {}
    monkeypatch.setattr(requests, "Session", FakeSession)
    assert resolver.resolve_error_type(["mean ± SEM"]) == "SEM"
    assert captured["url"].endswith("/chat/completions")
    # 结构化输入进入 payload（第三十三节：LLM 收结构化信息）
    assert "mean ± SEM" in captured["json"]["messages"][1]["content"]


def test_llm_failure_degrades_to_none(monkeypatch):
    import requests

    resolver = LLMResolver(
        base_url="http://fake.local/v1", model="m", enabled=True, max_retries=0,
    )

    class DownSession:
        trust_env = False

        def post(self, url, **kwargs):
            raise requests.ConnectionError("down")

    monkeypatch.setattr(requests, "Session", DownSession)
    assert resolver.resolve_error_type(["mean ± SD"]) is None  # 不抛出（降级）
