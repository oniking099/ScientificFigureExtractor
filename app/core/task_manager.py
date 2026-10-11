"""任务管理：状态机、工作目录、后台执行、取消与错误恢复。

- 14 种任务状态（第四十一节）
- 每个任务独立工作目录 task/{input,pages,ocr,...,logs}（第八节）
- 所有耗时工作在 ThreadPoolExecutor 中执行，GUI 主线程绝不阻塞（第四节）
- 单文件/单页失败不导致任务失败（第四十二节），只有全部输入失败才 FAILED
"""

from __future__ import annotations

import hashlib
import shutil
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, Iterable, Optional, Sequence

from .config_manager import ConfigManager
from .exceptions import InputError, TaskCancelledError
from .logger import get_logger, set_context

logger = get_logger("core.task")

SUPPORTED_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp"}

WORKDIR_LAYOUT = (
    "input", "pages", "ocr", "regions", "axes", "charts", "tables",
    "reconstructed", "debug", "final", "logs",
)


class TaskState(str, Enum):
    WAITING = "WAITING"
    LOADING = "LOADING"
    PREPROCESSING = "PREPROCESSING"
    OCR = "OCR"
    DETECTING = "DETECTING"
    CLASSIFYING = "CLASSIFYING"
    CALIBRATING = "CALIBRATING"
    PARSING = "PARSING"
    RECONSTRUCTING = "RECONSTRUCTING"
    VALIDATING = "VALIDATING"
    REVIEW = "REVIEW"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

    @property
    def is_terminal(self) -> bool:
        return self in (TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED)


@dataclass
class Task:
    task_id: str
    input_files: list[Path]
    work_dir: Path
    state: TaskState = TaskState.WAITING
    progress: float = 0.0
    detail: str = ""
    error: Optional[str] = None
    stats: dict = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)

    @property
    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()


class TaskController:
    """Pipeline 操作任务的句柄——避免 Pipeline 反向依赖 TaskManager。"""

    def __init__(self, task: Task, notify: Callable[[Task], None]) -> None:
        self._task = task
        self._notify = notify

    @property
    def task(self) -> Task:
        return self._task

    def set_state(self, state: TaskState, progress: float | None = None, detail: str = "") -> None:
        task = self._task
        task.state = state
        if progress is not None:
            task.progress = max(0.0, min(1.0, progress))
        if detail:
            task.detail = detail
        task.updated_at = time.time()
        self._notify(task)

    def check_cancel(self) -> None:
        """在阶段边界调用；已取消则抛出 TaskCancelledError 中断 pipeline。"""
        if self._task.is_cancelled:
            raise TaskCancelledError(f"任务已取消: {self._task.task_id}")


def compute_file_hash(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """文件 SHA-256（缓存 key 的一部分，第三十九节 file_hash）。"""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


class TaskManager:
    """任务队列与后台执行器；线程安全。"""

    def __init__(self, config: ConfigManager, pipeline_factory: Callable[["TaskManager"], object], max_workers: Optional[int] = None) -> None:
        self._config = config
        self._pipeline = pipeline_factory(self)
        workers = max_workers or config.cpu_workers()
        self._executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="sfe-task")
        self._tasks: dict[str, Task] = {}
        self._futures: dict[str, Future] = {}
        self._lock = threading.RLock()
        self._listeners: list[Callable[[Task], None]] = []
        logger.info("TaskManager 初始化：worker=%d", workers)

    # ------------------------------------------------------------------ 提交与执行

    def submit(self, files: Sequence[Path | str]) -> Task:
        """创建任务（复制输入到工作目录）并提交后台执行；立即返回。"""
        paths = [Path(f) for f in files]
        if not paths:
            raise InputError("提交任务至少需要一个输入文件")
        for path in paths:
            if not path.exists():
                raise InputError(f"输入文件不存在: {path}")
            if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
                raise InputError(f"不支持的文件类型 {path.suffix!r}: {path}")

        work_root = self._config.resolve_path(self._config.get("tasks.work_root", "tasks"))
        task_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
        work_dir = work_root / task_id
        for sub in WORKDIR_LAYOUT:
            (work_dir / sub).mkdir(parents=True, exist_ok=True)

        copied: list[Path] = []
        for path in paths:
            dest = work_dir / "input" / path.name
            shutil.copy2(path, dest)
            copied.append(dest)

        task = Task(task_id=task_id, input_files=copied, work_dir=work_dir)
        with self._lock:
            self._tasks[task_id] = task
            future = self._executor.submit(self._run, task)
            self._futures[task_id] = future
        logger.info("任务已提交 %s：文件 %d 个", task_id, len(copied))
        self._emit(task)
        return task

    def _run(self, task: Task) -> None:
        set_context(task_id=task.task_id, device="-")
        logger.info("任务开始执行: %s", task.task_id)
        try:
            controller = TaskController(task, self._emit)
            self._pipeline.run(controller)
            with self._lock:
                if task.state not in (TaskState.CANCELLED, TaskState.FAILED):
                    task.state = TaskState.COMPLETED
                    task.progress = 1.0
                    task.updated_at = time.time()
            logger.info("任务完成: %s stats=%s", task.task_id, task.stats)
        except TaskCancelledError as exc:
            task.state = TaskState.CANCELLED
            task.error = str(exc)
            task.updated_at = time.time()
            logger.warning("任务取消: %s (%s)", task.task_id, exc)
        except Exception as exc:
            task.state = TaskState.FAILED
            task.error = str(exc)
            task.updated_at = time.time()
            logger.exception("任务失败: %s", task.task_id)
        finally:
            self._emit(task)
            set_context(task_id="-")

    # ------------------------------------------------------------------ 查询与控制

    def on_updated(self, callback: Callable[[Task], None]) -> None:
        """注册任务变更回调（在工作线程中触发；GUI 层用 Qt signal 转主线程）。"""
        with self._lock:
            self._listeners.append(callback)

    def _emit(self, task: Task) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for callback in listeners:
            try:
                callback(task)
            except Exception:
                logger.exception("任务更新回调执行失败")

    def get_task(self, task_id: str) -> Optional[Task]:
        with self._lock:
            return self._tasks.get(task_id)

    def all_tasks(self) -> list[Task]:
        with self._lock:
            return list(self._tasks.values())

    def cancel(self, task_id: str) -> bool:
        with self._lock:
            task = self._tasks.get(task_id)
        if task is None or task.state.is_terminal:
            return False
        task.cancel_event.set()
        task.state = TaskState.CANCELLED
        task.updated_at = time.time()
        logger.info("请求取消任务: %s", task_id)
        self._emit(task)
        return True

    def stats_summary(self) -> dict[str, int]:
        """成功 / 失败 / 低置信度 / 待审核数量（第四十二节）。"""
        with self._lock:
            tasks = list(self._tasks.values())
        summary = {"total": len(tasks), "completed": 0, "failed": 0, "cancelled": 0, "active": 0, "review": 0}
        for task in tasks:
            if task.state == TaskState.COMPLETED:
                summary["completed"] += 1
                summary["review"] += int(task.stats.get("low_confidence", 0))
            elif task.state == TaskState.FAILED:
                summary["failed"] += 1
            elif task.state == TaskState.CANCELLED:
                summary["cancelled"] += 1
            elif not task.state.is_terminal:
                summary["active"] += 1
        return summary

    def shutdown(self, wait: bool = False) -> None:
        logger.info("TaskManager 关闭（wait=%s）", wait)
        self._executor.shutdown(wait=wait, cancel_futures=True)
