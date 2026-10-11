"""AppContext：全局服务容器（配置、日志、计算设备、任务管理）。

所有模块通过 AppContext 获取服务实例，禁止自行构造全局单例。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .compute_manager import ComputeManager, ComputeMode
from .config_manager import ConfigManager, project_root
from .logger import setup_logging
from .task_manager import TaskManager


@dataclass
class AppContext:
    config: ConfigManager
    compute: ComputeManager
    task_manager: TaskManager
    log_dir: Path = field(default_factory=lambda: project_root() / "logs")

    @classmethod
    def build(
        cls,
        config_path: Optional[Path] = None,
        *,
        log_to_console: bool = True,
    ) -> "AppContext":
        config = ConfigManager(default_path=config_path)
        log_dir = config.resolve_path(config.get("logging.dir", "logs"))
        setup_logging(
            log_dir=log_dir,
            level=config.get("logging.level", "INFO"),
            console=log_to_console,
            rotate_mb=config.get("logging.rotate_mb", 10),
            keep=config.get("logging.keep", 10),
        )
        compute = ComputeManager(
            mode=config.get("compute.mode", "auto"),
            allow_fallback=config.get("compute.allow_fallback", True),
            min_vram_gb=config.get("compute.min_vram_gb", 1.5),
        )
        from .pipeline import Pipeline

        # OCR 引擎懒加载 provider：首次任务需要时才初始化（含模型下载）
        def _ocr_provider():
            from ..ocr.ocr_engine import get_ocr_engine

            return get_ocr_engine(compute, config)

        # LLM provider：每次任务取当下配置（设置对话框保存后立即生效）
        def _llm_provider():
            from ..semantics.llm_resolver import LLMResolver

            return LLMResolver.from_config({
                "enabled": config.get("llm.enabled", False),
                "base_url": config.get("llm.base_url", ""),
                "api_key": config.get("llm.api_key", ""),
                "model": config.get("llm.model", ""),
                "timeout_s": config.get("llm.timeout_s", 60),
                "max_retries": config.get("llm.max_retries", 2),
            })

        task_manager = TaskManager(
            config,
            pipeline_factory=lambda _mgr: Pipeline(
                services={
                    "ocr_provider": _ocr_provider,
                    "llm_provider": _llm_provider,
                    "config": config,
                }
            ),
        )
        return cls(config=config, compute=compute, task_manager=task_manager, log_dir=log_dir)

    def set_compute_mode(self, mode: ComputeMode | str) -> None:
        device = self.compute.set_mode(mode)
        self.config.set("compute.mode", str(mode))
        from .logger import get_logger

        get_logger("core.context").info("计算模式已更新为 %s，实际设备 %s", mode, device.backend)
