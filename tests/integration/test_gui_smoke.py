"""GUI 离屏 smoke 测试：主窗口可构建、任务可在后台完成、界面不被阻塞。"""

from __future__ import annotations

import os

import pytest

pytest.importorskip("PySide6")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core.context import AppContext  # noqa: E402


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication([])
    yield app


def test_main_window_builds_and_task_completes(qapp, tmp_path, sample_pdf_like):
    from app.gui.main_window import MainWindow

    config_file = tmp_path / "default.yaml"
    import yaml

    config_file.write_text(yaml.safe_dump({
        "app": {"name": "t"},
        "compute": {"mode": "auto"},
        "parallel": {"cpu_workers": 2},
        "logging": {"level": "INFO", "dir": str(tmp_path / "logs")},
        "tasks": {"work_root": str(tmp_path / "tasks")},
    }), encoding="utf-8")

    context = AppContext.build(config_path=config_file)
    window = MainWindow(context)
    window.show()

    task = context.task_manager.submit([sample_pdf_like])

    import time

    deadline = time.time() + 10
    while time.time() < deadline and not task.state.is_terminal:
        qapp.processEvents()
        time.sleep(0.02)
    assert task.state.value == "COMPLETED"

    # 设备面板已填充
    assert window.device_labels["计算设备"].text() in ("CPU", "CUDA", "DIRECTML", "PADDLE-CUDA")

    # 任务表已显示该任务
    assert window._find_row(task.task_id) is not None

    context.task_manager.shutdown(wait=True)
    window.close()
