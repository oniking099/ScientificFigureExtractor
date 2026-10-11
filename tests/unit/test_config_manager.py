"""ConfigManager 单元测试。"""

from __future__ import annotations

import pytest
import yaml

from app.core.config_manager import ConfigManager, deep_merge
from app.core.exceptions import ConfigError


@pytest.fixture()
def default_config_path() -> str:
    from pathlib import Path

    return str(Path(__file__).resolve().parents[2] / "config" / "default.yaml")


def test_load_default_and_dotted_get(default_config_path, tmp_path):
    # 隔离用户配置（本机 user.yaml 可能已启用 LLM 等真实状态）
    mgr = ConfigManager(default_path=default_config_path, user_path=tmp_path / "none.yaml")
    assert mgr.get("app.name") == "ScientificFigureExtractor"
    assert mgr.get("compute.mode") in ("auto", "cpu", "gpu")
    assert mgr.get("llm.enabled") is False
    assert mgr.get("not.exists", "fallback") == "fallback"


def test_user_override_deep_merge(default_config_path, tmp_path):
    user = tmp_path / "user.yaml"
    user.write_text(yaml.safe_dump({"compute": {"mode": "gpu"}, "llm": {"model": "gpt-x"}}), encoding="utf-8")
    mgr = ConfigManager(default_path=default_config_path, user_path=user)
    assert mgr.get("compute.mode") == "gpu"
    assert mgr.get("compute.allow_fallback") is True  # 未覆盖项保留默认
    assert mgr.get("llm.model") == "gpt-x"
    assert mgr.get("llm.enabled") is False


def test_config_hash_stable_and_sensitive(default_config_path, tmp_path):
    a = ConfigManager(default_path=default_config_path)
    b = ConfigManager(default_path=default_config_path)
    assert a.config_hash == b.config_hash

    user = tmp_path / "user.yaml"
    user.write_text(yaml.safe_dump({"compute": {"mode": "cpu"}}), encoding="utf-8")
    c = ConfigManager(default_path=default_config_path, user_path=user)
    assert c.config_hash != a.config_hash


def test_invalid_mode_rejected(default_config_path, tmp_path):
    user = tmp_path / "user.yaml"
    user.write_text(yaml.safe_dump({"compute": {"mode": "quantum"}}), encoding="utf-8")
    with pytest.raises(ConfigError):
        ConfigManager(default_path=default_config_path, user_path=user)


def test_cpu_workers_auto_and_fixed(default_config_path):
    mgr = ConfigManager(default_path=default_config_path)
    workers = mgr.cpu_workers()
    import os

    assert workers == max(1, (os.cpu_count() or 1) - 1)

    mgr.set("parallel.cpu_workers", 4)
    assert mgr.cpu_workers() == 4
    assert mgr.get("parallel.cpu_workers") == 4


def test_deep_merge_semantics():
    base = {"a": {"b": 1, "c": 2}, "d": [1, 2]}
    override = {"a": {"b": 9}, "d": [3]}
    merged = deep_merge(base, override)
    assert merged == {"a": {"b": 9, "c": 2}, "d": [3]}  # list 整体替换
    assert base["a"]["b"] == 1  # 不修改原 dict
