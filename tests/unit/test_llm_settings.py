"""LLM 厂商预设 / 配置持久化 / 批量重命名系列 测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.config_manager import ConfigManager
from app.review.correction_model import ReviewSession
from app.semantics.llm_providers import PROVIDERS, get_provider, provider_labels
from app.semantics.llm_resolver import LLMResolver


def test_providers_preset_complete():
    """常规厂商齐全且都带默认 base_url（custom 除外）。"""
    expected = {"openai", "deepseek", "zhipu", "dashscope", "moonshot",
                "openrouter", "siliconflow", "ollama", "custom"}
    assert set(PROVIDERS) == expected
    for key, provider in PROVIDERS.items():
        if key != "custom":
            assert provider.base_url.startswith("http"), f"{key} 缺 base_url"
        assert provider.label
    assert not PROVIDERS["ollama"].needs_key
    assert PROVIDERS["zhipu"].base_url.endswith("/v4")
    assert len(provider_labels()) == len(PROVIDERS)


def test_get_provider_fallback():
    assert get_provider("nonexistent").key == "custom"


def test_resolver_from_config_and_enabled_gate():
    disabled = LLMResolver.from_config({"enabled": False, "base_url": "https://x/v1", "model": "m"})
    assert not disabled.enabled
    enabled = LLMResolver.from_config(
        {"enabled": True, "base_url": "https://api.deepseek.com/v1",
         "api_key": "sk-test", "model": "deepseek-chat"}
    )
    assert enabled.enabled
    assert enabled.resolve_error_type(["x"]) is None  # 未联网即降级 None（不抛错）


def test_test_connection_requires_fields():
    resolver = LLMResolver.from_config({"enabled": True, "base_url": "", "model": ""})
    ok, message = resolver.test_connection()
    assert not ok and "接口地址" in message


def test_save_user_section_persists(tmp_path: Path):
    import yaml

    default = tmp_path / "default.yaml"
    default.write_text(yaml.safe_dump({
        "app": {"name": "t"}, "compute": {"mode": "auto"},
        "parallel": {"cpu_workers": 2}, "logging": {"level": "INFO"},
        "tasks": {"work_root": "tasks"},
        "llm": {"enabled": False, "base_url": "", "api_key": "", "model": ""},
    }), encoding="utf-8")
    user = tmp_path / "user.yaml"
    manager = ConfigManager(default_path=default, user_path=user)

    manager.save_user_section("llm", {
        "enabled": True, "provider": "zhipu",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "api_key": "sk-abc", "model": "glm-4-flash",
    })
    # 持久化 + 热更新（内存配置立即可读）
    assert manager.get("llm.enabled") is True
    assert manager.get("llm.model") == "glm-4-flash"
    saved = yaml.safe_load(user.read_text(encoding="utf-8"))
    assert saved["llm"]["api_key"] == "sk-abc"
    # 重启后（重新构造）依然生效
    reloaded = ConfigManager(default_path=default, user_path=user)
    assert reloaded.get("llm.base_url") == "https://open.bigmodel.cn/api/paas/v4"


def test_rename_series_batch(tmp_path: Path):
    final = tmp_path / "final" / "results.json"
    final.parent.mkdir(parents=True)
    records = [
        {"series": "Series 1", "y_value": 1.0, "confidence": 0.9},
        {"series": "Series 2", "y_value": 2.0, "confidence": 0.9},
        {"series": "Series 1", "y_value": 3.0, "confidence": 0.5},
    ]
    final.write_text(json.dumps({"records": records, "tables": []}, ensure_ascii=False), encoding="utf-8")

    session = ReviewSession.load(final)
    assert session.series_names() == ["Series 1", "Series 2"]
    changed = session.rename_series("Series 1", "Ozone AOT40", "图例黑白线，改用真实系列名")
    assert changed == 2
    assert session.records[0]["series"] == "Ozone AOT40"
    assert session.records[2]["series"] == "Ozone AOT40"
    assert session.records[1]["series"] == "Series 2"
    # 每条受影响记录都有独立留痕（original/corrected/reason）
    series_corrections = [c for c in session.corrections if c.field == "series"]
    assert len(series_corrections) == 2
    assert all(c.original_value == "Series 1" and c.corrected_value == "Ozone AOT40"
               for c in series_corrections)


@pytest.mark.parametrize("provider_key", ["openai", "deepseek", "zhipu", "dashscope",
                                          "moonshot", "openrouter", "siliconflow", "ollama"])
def test_provider_resolver_wiring(provider_key):
    """预设 → resolver 可直接构造（URL/模型齐备）。"""
    provider = PROVIDERS[provider_key]
    resolver = LLMResolver.from_config({
        "enabled": True,
        "base_url": provider.base_url,
        "api_key": "k" if provider.needs_key else "",
        "model": provider.default_models[0] if provider.default_models else "m",
    })
    if provider.default_models:
        assert resolver.enabled
