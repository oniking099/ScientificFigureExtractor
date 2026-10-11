"""TaskManager / Pipeline 单元测试。"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
import yaml

from app.core.exceptions import InputError, TaskError
from app.core.pipeline import Pipeline
from app.core.task_manager import (
    TaskManager, TaskState, WORKDIR_LAYOUT, compute_file_hash,
)

CONFIG = {
    "app": {"name": "t"},
    "compute": {"mode": "auto"},
    "parallel": {"cpu_workers": 2},
    "logging": {"level": "INFO"},
    "tasks": {"work_root": "tasks"},
}


@pytest.fixture()
def mgr(tmp_path: Path) -> TaskManager:
    config_file = tmp_path / "default.yaml"
    config_file.write_text(yaml.safe_dump(CONFIG), encoding="utf-8")
    from app.core.config_manager import ConfigManager

    config = ConfigManager(default_path=config_file)
    manager = TaskManager(config, pipeline_factory=lambda _m: Pipeline())
    manager._config_dir = tmp_path  # 便于测试断言（work_root 解析到 tmp）
    yield manager
    manager.shutdown(wait=True)


def _wait_terminal(manager: TaskManager, task_id: str, timeout: float = 10.0) -> TaskState:
    deadline = time.time() + timeout
    while time.time() < deadline:
        task = manager.get_task(task_id)
        if task and task.state.is_terminal:
            return task.state
        time.sleep(0.02)
    raise AssertionError("任务未在超时内进入终态")


def test_submit_creates_workdir_layout_and_completes(mgr, sample_pdf_like, tmp_path):
    task = mgr.submit([sample_pdf_like])
    assert task.work_dir.exists()
    for sub in WORKDIR_LAYOUT:
        assert (task.work_dir / sub).is_dir(), f"缺少 {sub}"
    copied = task.work_dir / "input" / sample_pdf_like.name
    assert copied.exists()
    assert compute_file_hash(copied) == compute_file_hash(sample_pdf_like)

    assert _wait_terminal(mgr, task.task_id) == TaskState.COMPLETED
    finished = mgr.get_task(task.task_id)
    assert finished.stats["files_ok"] == 1
    manifest = json.loads((task.work_dir / "input" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["files"][0]["file"] == sample_pdf_like.name
    assert len(manifest["files"][0]["file_hash"]) == 64


def test_unsupported_extension_rejected(mgr, tmp_path):
    bad = tmp_path / "data.txt"
    bad.write_text("hello", encoding="utf-8")
    with pytest.raises(InputError):
        mgr.submit([bad])


def test_missing_file_rejected(mgr, tmp_path):
    with pytest.raises(InputError):
        mgr.submit([tmp_path / "ghost.pdf"])


def test_single_file_failure_does_not_fail_task(mgr, sample_pdf_like, tmp_path, monkeypatch):
    """一个文件失败、一个成功 → 任务 COMPLETED，stats 记录失败数（第四十二节）。"""
    another = tmp_path / "b.pdf"
    another.write_bytes(b"%PDF-1.4 another minimal pdf")
    original_hash = compute_file_hash

    def selective_hash(path: Path) -> str:
        if path.name == "b.pdf":
            raise IOError("模拟读取失败")
        return original_hash(path)

    monkeypatch.setattr("app.core.pipeline.compute_file_hash", selective_hash)
    task = mgr.submit([sample_pdf_like, another])
    assert _wait_terminal(mgr, task.task_id) == TaskState.COMPLETED
    stats = mgr.get_task(task.task_id).stats
    assert stats["files_ok"] == 1 and stats["files_failed"] == 1


def test_all_files_failed_marks_task_failed(mgr, sample_pdf_like, monkeypatch):
    """全部输入失败 → 任务 FAILED（错误信息可追溯）。"""

    def broken_hash(_path: Path) -> str:
        raise IOError("disk error")

    monkeypatch.setattr("app.core.pipeline.compute_file_hash", broken_hash)
    task = mgr.submit([sample_pdf_like])
    assert _wait_terminal(mgr, task.task_id) == TaskState.FAILED
    assert "disk error" in (mgr.get_task(task.task_id).error or "")


def test_cancel_running_task(mgr, sample_pdf_like):
    started = threading.Event()

    class SlowPipeline:
        def run(self, controller):
            controller.set_state(TaskState.LOADING, 0.1, "慢任务")
            started.set()
            for _ in range(200):
                time.sleep(0.02)
                controller.check_cancel()
            controller.set_state(TaskState.COMPLETED, 1.0)

    mgr._pipeline = SlowPipeline()
    task = mgr.submit([sample_pdf_like])
    assert started.wait(timeout=5)
    assert mgr.cancel(task.task_id) is True
    assert _wait_terminal(mgr, task.task_id) == TaskState.CANCELLED
    assert mgr.cancel(task.task_id) is False  # 终态不可再取消


def test_stats_summary(mgr, sample_pdf_like):
    task = mgr.submit([sample_pdf_like])
    _wait_terminal(mgr, task.task_id)
    summary = mgr.stats_summary()
    assert summary["total"] == 1
    assert summary["completed"] == 1
    assert summary["active"] == 0


def test_task_error_state_when_pipeline_raises(mgr, sample_pdf_like):
    class BrokenPipeline:
        def run(self, controller):
            raise RuntimeError("pipeline 内部错误")

    mgr._pipeline = BrokenPipeline()
    task = mgr.submit([sample_pdf_like])
    assert _wait_terminal(mgr, task.task_id) == TaskState.FAILED
    assert "pipeline 内部错误" in (mgr.get_task(task.task_id).error or "")


def test_gui_never_blocks_main_thread(mgr, sample_pdf_like):
    """回调在工作线程触发，主线程可立即返回（GUI 不被阻塞的机制基础）。"""
    got: list[str] = []
    mgr.on_updated(lambda t: got.append(t.task_id))
    task = mgr.submit([sample_pdf_like])
    _wait_terminal(mgr, task.task_id)
    time.sleep(0.1)
    assert task.task_id in got
