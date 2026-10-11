"""配置管理：default.yaml 深度合并用户配置，提供点路径访问与配置指纹。

- 项目根目录按 app/<pkg>/config_manager.py 上溯两级定位，
  兼容源码运行与 PyInstaller onedir 打包（exe 所在目录）。
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import sys
from pathlib import Path
from typing import Any, Optional

import yaml

from .exceptions import ConfigError

_PROJECT_ROOT_MARKERS = ("app", "config", "docs")


def project_root() -> Path:
    """返回项目根目录（源码运行）或 EXE 所在目录（PyInstaller onedir）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def deep_merge(base: dict, override: dict) -> dict:
    """递归合并：override 覆盖 base，仅 dict 类型递归，其余整体替换。"""
    result = dict(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


class ConfigManager:
    """加载与访问配置；config_hash 用于缓存失效判断（第四十节要求）。"""

    def __init__(
        self,
        default_path: Optional[Path] = None,
        user_path: Optional[Path] = None,
    ) -> None:
        self.default_path = Path(
            default_path or project_root() / "config" / "default.yaml"
        )
        self.user_path = Path(user_path) if user_path else self.default_path.parent / "user.yaml"
        self._config: dict[str, Any] = {}
        self.reload()

    def reload(self) -> None:
        if not self.default_path.exists():
            raise ConfigError(f"默认配置不存在: {self.default_path}")
        try:
            with open(self.default_path, "r", encoding="utf-8") as fh:
                base = yaml.safe_load(fh) or {}
        except yaml.YAMLError as exc:
            raise ConfigError(f"默认配置解析失败: {exc}") from exc

        override: dict[str, Any] = {}
        if self.user_path.exists():
            try:
                with open(self.user_path, "r", encoding="utf-8") as fh:
                    override = yaml.safe_load(fh) or {}
            except yaml.YAMLError as exc:
                raise ConfigError(f"用户配置解析失败: {exc}") from exc

        self._config = deep_merge(base, override)
        self.validate()

    def validate(self) -> None:
        required = [
            "app.name",
            "compute.mode",
            "parallel.cpu_workers",
            "logging.level",
            "tasks.work_root",
        ]
        missing = [key for key in required if self.get(key) is None]
        if missing:
            raise ConfigError(f"配置缺少必需项: {missing}")
        mode = self.get("compute.mode")
        if mode not in ("auto", "cpu", "gpu"):
            raise ConfigError(f"compute.mode 非法: {mode!r}，只允许 auto/cpu/gpu")

    def get(self, dotted_key: str, default: Any = None) -> Any:
        node: Any = self._config
        for part in dotted_key.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def set(self, dotted_key: str, value: Any) -> None:
        """仅修改内存中的配置（用于运行时切换），不落盘。"""
        parts = dotted_key.split(".")
        node = self._config
        for part in parts[:-1]:
            node = node.setdefault(part, {})
            if not isinstance(node, dict):
                raise ConfigError(f"无法在标量路径上设置 {dotted_key}")
        node[parts[-1]] = value

    def save_user_section(self, dotted_key: str, value: Any) -> None:
        """把某个配置段持久化到 user.yaml 并热更新内存配置。

        GUI 设置对话框的标准保存入口（例如 LLM 的 llm: 段）。
        """
        import yaml as _yaml

        user_data: dict[str, Any] = {}
        if self.user_path.exists():
            try:
                user_data = _yaml.safe_load(self.user_path.read_text(encoding="utf-8")) or {}
            except Exception:
                user_data = {}
        node = user_data
        parts = dotted_key.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
        self.user_path.parent.mkdir(parents=True, exist_ok=True)
        self.user_path.write_text(
            _yaml.safe_dump(user_data, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        self.reload()

    @property
    def config_hash(self) -> str:
        """配置内容指纹；用于缓存 key（第四十节 config_hash）。"""
        canonical = json.dumps(self._config, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

    def cpu_workers(self) -> int:
        """解析 parallel.cpu_workers：auto → max(1, 核心数-1)。"""
        raw = self.get("parallel.cpu_workers", "auto")
        if isinstance(raw, int) and raw > 0:
            return raw
        if raw == "auto" or raw is None:
            cores = os.cpu_count() or 1
            return max(1, cores - 1)
        raise ConfigError(f"parallel.cpu_workers 非法: {raw!r}")

    def resolve_path(self, relative: str) -> Path:
        """把配置中的相对路径解析到项目根目录下。"""
        path = Path(relative)
        return path if path.is_absolute() else project_root() / path

    def platform_summary(self) -> dict[str, str]:
        return {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "machine": platform.machine(),
        }

    def as_dict(self) -> dict[str, Any]:
        return json.loads(json.dumps(self._config))  # 深拷贝快照
