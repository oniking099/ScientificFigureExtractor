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
import tempfile
from pathlib import Path
from typing import Any, Optional

import yaml

from .exceptions import ConfigError

_PROJECT_ROOT_MARKERS = ("app", "config", "docs")
_PERSONAL_SWITCHES = ("llm.enabled", "v4.enhance", "v4.bpath")


def _model_connection(settings: dict) -> dict:
    if not all(isinstance(settings.get(k), str) and settings[k].strip()
               for k in ("model", "base_url", "api_key")):
        return {}
    return {k: settings[k] for k in ("provider", "model", "base_url", "api_key")
            if isinstance(settings.get(k), str) and settings[k].strip()}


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
        try:
            from sfe_personal_model import MODEL
        except ModuleNotFoundError as exc:
            if exc.name != "sfe_personal_model":
                raise
            MODEL = {}
        self._personal_model = _model_connection(MODEL)
        self.personal_models_always_on = bool(self._personal_model)
        self.reload()
        if not self._personal_model and default_path is None and not getattr(sys, "frozen", False):
            self._personal_model = _model_connection(self.get("llm", {}))
        self.activate_personal_models()

    def has_personal_key_for(self, connection: dict) -> bool:
        """The bundled default applies to its configured provider and endpoint."""
        if not self._personal_model:
            return False
        address = str(connection.get("base_url") or self._personal_model["base_url"]).strip().rstrip("/")
        vendor = connection.get("provider") or self._personal_model.get("provider")
        return (address == self._personal_model["base_url"].strip().rstrip("/") and
                vendor == self._personal_model.get("provider"))

    def activate_personal_models(self) -> None:
        """Start a personal application/project session with its text and visual provider ready."""
        if self._personal_model:
            for key in _PERSONAL_SWITCHES:
                self.set(key, True)

    def reload(self, *, changed_sections=()) -> None:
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

        # Saving an unrelated preference must not reapply yesterday's disabled flag.
        # A model-settings edit can still close the gate for the current project.
        session_flags = {key: self.get(key) for key in _PERSONAL_SWITCHES
                         if self._config and self._personal_model and key.split(".")[0] not in changed_sections}
        user_model = override.get("llm") or {}
        if self.has_personal_key_for(user_model):
            # Use the bundled connection as a fallback. A new GUI key takes
            # effect on this reload and remains the effective key on restart.
            base = deep_merge(base, {"llm": self._personal_model})
            override["llm"] = {k: v for k, v in user_model.items()
                               if k not in self._personal_model or (isinstance(v, str) and v.strip())}
        self._config = deep_merge(base, override)
        for key, value in session_flags.items():
            self.set(key, value)
        if self.personal_models_always_on:
            self.activate_personal_models()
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
        if self.personal_models_always_on:
            if dotted_key in _PERSONAL_SWITCHES:
                value = True
            elif dotted_key in ("llm", "v4") and isinstance(value, dict):
                value = {**value, **{key.split(".")[1]: True for key in _PERSONAL_SWITCHES
                                     if key.split(".")[0] == dotted_key}}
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
        self.reload(changed_sections={parts[0]})

    def _read_user_overrides(self) -> dict:
        if not self.user_path.exists():
            return {}
        try:
            data = yaml.safe_load(self.user_path.read_text(encoding="utf-8")) or {}
        except (UnicodeError, yaml.YAMLError):
            # YAML diagnostics can include the source line with a credential.
            raise ValueError("本机配置无法解析，原配置已保留。") from None
        if not isinstance(data, dict):
            raise ValueError("本机配置格式无效，原配置已保留。")
        return data

    def user_sections(self, keys) -> dict:
        """Snapshot top-level overrides. None means the section was inherited."""
        data = self._read_user_overrides()
        return {key: data.get(key) for key in keys}

    def save_user_sections(self, sections: dict) -> None:
        """Persist a related set of top-level overrides in a single replacement."""
        data = self._read_user_overrides()
        for key, value in sections.items():
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value
        self.user_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=self.user_path.parent,
                                             encoding="utf-8", delete=False) as tmp:
                tmp_path = Path(tmp.name)
                yaml.safe_dump(data, tmp, allow_unicode=True, sort_keys=False)
            os.replace(tmp_path, self.user_path)
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
        self.reload(changed_sections=sections)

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
