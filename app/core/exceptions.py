"""统一异常体系。

所有自定义异常继承 AppError，携带可选 detail（结构化上下文），
便于日志与 GUI 呈现完整错误链。
"""

from __future__ import annotations

from typing import Any, Optional


class AppError(Exception):
    """应用异常基类。"""

    def __init__(self, message: str, *, detail: Optional[dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail or {}

    def __str__(self) -> str:  # pragma: no cover - 展示逻辑
        if self.detail:
            return f"{self.message} | detail={self.detail}"
        return self.message


class ConfigError(AppError):
    """配置缺失、非法或无法解析。"""


class ComputeError(AppError):
    """计算设备管理相关错误。"""


class GPUUnavailableError(ComputeError):
    """请求 GPU 但当前环境不可用且不允许回退。"""


class GPUOOMError(ComputeError):
    """GPU 显存不足，降 batch 重试后仍失败。"""


class InputError(AppError):
    """输入文件不存在、格式不支持或不可读。"""


class TaskError(AppError):
    """任务级错误（导致任务 FAILED）。"""


class TaskCancelledError(TaskError):
    """协作式取消信号（由 check_cancel 抛出，任务进入 CANCELLED 而非 FAILED）。"""


class PageProcessingError(TaskError):
    """单页处理失败——只影响该页，不允许中断整个任务。"""


class ExportError(AppError):
    """导出 Excel/CSV/JSON 失败。"""


class LLMError(AppError):
    """LLM 语义解析失败（可选功能，不得影响基础流程）。"""
