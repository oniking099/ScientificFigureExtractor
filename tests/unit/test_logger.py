"""日志系统单元测试。"""

from __future__ import annotations

import logging

from app.core import logger as logger_mod
from app.core.logger import (
    LOGGER_NAME, clear_context, get_context, get_logger,
    set_context, setup_logging, stage_timer,
)


def test_context_fields_attach_to_records(tmp_path):
    setup_logging(log_dir=tmp_path, level="DEBUG", console=False)
    logger = get_logger("test")
    set_context(task_id="T1", file="a.pdf", page=3, device="cuda")

    # 直接检查 filter 注入字段
    record = logging.LogRecord(
        name=LOGGER_NAME, level=logging.INFO, pathname=__file__, lineno=1,
        msg="hello", args=(), exc_info=None,
    )
    ctx_filter = logger_mod._ContextFilter()
    assert ctx_filter.filter(record) is True
    assert record.task_id == "T1"
    assert record.file == "a.pdf"
    assert record.page == 3
    assert record.device == "cuda"

    clear_context()
    record2 = logging.LogRecord(
        name=LOGGER_NAME, level=logging.INFO, pathname=__file__, lineno=1,
        msg="hello", args=(), exc_info=None,
    )
    ctx_filter.filter(record2)
    assert record2.task_id == "-"


def test_file_output_and_rotation_config(tmp_path):
    setup_logging(log_dir=tmp_path, level="INFO", console=False, rotate_mb=1, keep=3)
    get_logger("test").info("写入文件测试")
    for handler in logging.getLogger(LOGGER_NAME).handlers:
        handler.flush()
    content = (tmp_path / "sfe.log").read_text(encoding="utf-8")
    assert "写入文件测试" in content
    assert "task=-" in content  # 未设上下文时默认占位


def test_stage_timer_logs_duration(tmp_path):
    setup_logging(log_dir=tmp_path, level="INFO", console=False)
    logger = get_logger("timer")
    with stage_timer(logger, "测试阶段"):
        pass
    for handler in logging.getLogger(LOGGER_NAME).handlers:
        handler.flush()
    content = (tmp_path / "sfe.log").read_text(encoding="utf-8")
    assert "测试阶段 开始" in content
    assert "测试阶段 完成" in content
    assert "耗时" in content


def test_stage_timer_logs_exception_and_reraises(tmp_path):
    setup_logging(log_dir=tmp_path, level="INFO", console=False)
    logger = get_logger("timer")
    try:
        with stage_timer(logger, "会失败"):
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    else:
        raise AssertionError("应原样抛出")
    for handler in logging.getLogger(LOGGER_NAME).handlers:
        handler.flush()
    content = (tmp_path / "sfe.log").read_text(encoding="utf-8")
    assert "会失败 失败" in content
    assert "Traceback" in content  # 完整堆栈（第四十节）


def test_get_context_snapshot():
    set_context(task_id="T2")
    snapshot = get_context()
    assert snapshot["task_id"] == "T2"
    snapshot["task_id"] = "mutated"  # 修改快照不影响内部状态
    assert get_context()["task_id"] == "T2"
