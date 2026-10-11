"""统一日志系统。

- 根 logger 名为 "sfe"，控制台 + 滚动文件双输出
- 通过 contextvars 注入 task_id / file / page / device，多线程任务互不串扰
- stage_timer 记录各阶段耗时；log_exception 保留完整 stack trace
"""

from __future__ import annotations

import contextvars
import logging
import logging.handlers
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

LOGGER_NAME = "sfe"

_CONTEXT: contextvars.ContextVar[dict[str, Any]] = contextvars.ContextVar(
    "sfe_log_context", default={}
)

_FORMAT = (
    "%(asctime)s | %(levelname)-7s | %(name)s | task=%(task_id)s "
    "file=%(file)s page=%(page)s dev=%(device)s | %(message)s"
)


class _ContextFilter(logging.Filter):
    """把 contextvars 中的任务上下文附加到每条日志记录上。"""

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = _CONTEXT.get()
        record.task_id = ctx.get("task_id", "-")
        record.file = ctx.get("file", "-")
        record.page = ctx.get("page", "-")
        record.device = ctx.get("device", "-")
        return True


def set_context(**kwargs: Any) -> None:
    """合并更新当前线程/任务的日志上下文（task_id、file、page、device 等）。"""
    merged = dict(_CONTEXT.get())
    merged.update(kwargs)
    _CONTEXT.set(merged)


def clear_context() -> None:
    _CONTEXT.set({})


def get_context() -> dict[str, Any]:
    return dict(_CONTEXT.get())


def setup_logging(
    log_dir: Optional[Path] = None,
    level: str = "INFO",
    *,
    console: bool = True,
    rotate_mb: int = 10,
    keep: int = 10,
) -> logging.Logger:
    """初始化根 logger，幂等：重复调用会替换已有 handler。"""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False

    formatter = logging.Formatter(_FORMAT)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    if console:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        console_handler.addFilter(_ContextFilter())
        logger.addHandler(console_handler)

    if log_dir is not None:
        log_dir = Path(log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            log_dir / "sfe.log",
            maxBytes=rotate_mb * 1024 * 1024,
            backupCount=keep,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        file_handler.addFilter(_ContextFilter())
        logger.addHandler(file_handler)

    return logger


def get_logger(name: str = "") -> logging.Logger:
    """获取 sfe 下的子 logger，例如 get_logger("core.compute")。"""
    return logging.getLogger(f"{LOGGER_NAME}.{name}" if name else LOGGER_NAME)


@contextmanager
def stage_timer(logger: logging.Logger, operation: str, **context: Any) -> Iterator[None]:
    """记录阶段耗时；异常时记录完整堆栈后原样抛出。"""
    if context:
        set_context(**context)
    start = time.perf_counter()
    logger.info("%s 开始", operation)
    try:
        yield
    except Exception:
        logger.exception("%s 失败（耗时 %.3fs）", operation, time.perf_counter() - start)
        raise
    else:
        logger.info("%s 完成，耗时 %.3fs", operation, time.perf_counter() - start)


def log_exception(logger: logging.Logger, message: str, exc: BaseException) -> None:
    """记录异常及完整 stack trace（等价 logger.error(message, exc_info=exc)）。"""
    logger.error(message, exc_info=exc)
