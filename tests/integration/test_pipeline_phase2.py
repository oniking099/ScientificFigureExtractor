"""Phase 2 端到端集成测试：文件 → 预处理 → 页面落盘 → OCR JSON。

- 原生 PDF → 文本层路径（不做图像 OCR，第二十九节）
- 扫描 PDF → 真实 PaddleOCR（模型已缓存时约 10-20s；无 paddle 则降级）
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import numpy as np
import pymupdf as fitz
import pytest

from app.core.pipeline import Pipeline
from app.core.task_manager import TaskManager, TaskState
from app.ocr.ocr_engine import get_ocr_engine, NullOCREngine

CONFIG = {
    "app": {"name": "t"},
    "compute": {"mode": "cpu"},
    "parallel": {"cpu_workers": 2},
    "logging": {"level": "INFO"},
    "tasks": {"work_root": "tasks"},
    "preprocessing": {"target_dpi": 150, "max_page_pixels": 8_000_000},
    "ocr": {"lang": "en", "det_limit_side_len": 1280},
}


def _config_manager(tmp_path):
    import yaml

    from app.core.config_manager import ConfigManager

    config_file = tmp_path / "default.yaml"
    config_file.write_text(yaml.safe_dump(CONFIG), encoding="utf-8")
    return ConfigManager(default_path=config_file)


def _wait_terminal(manager: TaskManager, task_id: str, timeout: float = 120.0) -> TaskState:
    deadline = time.time() + timeout
    while time.time() < deadline:
        task = manager.get_task(task_id)
        if task and task.state.is_terminal:
            return task.state
        time.sleep(0.05)
    raise AssertionError("任务未在超时内进入终态")


@pytest.fixture()
def manager(tmp_path):
    config = _config_manager(tmp_path)
    config_dir = tmp_path
    config.resolve_path = lambda rel: (Path(rel) if Path(rel).is_absolute() else config_dir / rel)
    mgr = TaskManager(config, pipeline_factory=lambda _m: Pipeline())
    yield mgr
    mgr.shutdown(wait=True)


def _text_pdf(tmp_path: Path) -> Path:
    doc = fitz.open()
    page = doc.new_page(width=300, height=200)
    page.insert_text((15, 25), "Figure 1. Ozone dose response")
    page.insert_text((15, 120), "0  5  10  15  20")
    path = tmp_path / "text.pdf"
    doc.save(str(path))
    doc.close()
    return path


def _scanned_pdf(tmp_path: Path) -> Path:
    """"扫描页：渲染一张含文字的图再嵌入 PDF（无文本层）。"""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (480, 300), "white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 28)
    except Exception:
        font = ImageFont.load_default()
    draw.text((30, 40), "Figure 2 Test scan 2019", fill="black", font=font)
    draw.text((30, 150), "10 20 30", fill="black", font=font)

    png = tmp_path / "scan.png"
    img.save(png)
    doc = fitz.open()
    page = doc.new_page(width=480, height=300)
    page.insert_image(fitz.Rect(0, 0, 480, 300), filename=str(png))
    path = tmp_path / "scan.pdf"
    doc.save(str(path))
    doc.close()
    return path


def test_native_pdf_uses_text_layer(manager, tmp_path):
    task = manager.submit([_text_pdf(tmp_path)])
    assert _wait_terminal(manager, task.task_id) == TaskState.COMPLETED
    finished = manager.get_task(task.task_id)
    assert finished.stats["files_ok"] == 1
    assert not finished.stats["files_failed"]

    pages_dir = task.work_dir / "pages"
    page_png = list(pages_dir.glob("page_*.png"))
    assert len(page_png) == 1
    meta = json.loads(list(pages_dir.glob("*.meta.json"))[0].read_text(encoding="utf-8"))
    assert meta["is_scanned"] is False
    assert meta["image_file"] == page_png[0].name

    ocr_file = list((task.work_dir / "ocr").glob("ocr_*.json"))[0]
    ocr = json.loads(ocr_file.read_text(encoding="utf-8"))
    assert ocr["engine"] == "pdf-text-layer"
    assert ocr["degraded"] is False
    texts = " ".join(i["text"] for i in ocr["items"])
    assert "Figure 1" in texts and "15" in texts
    assert all(i["source"] == "pdf-text" for i in ocr["items"])
    assert all(i["confidence"] == 1.0 for i in ocr["items"])


def test_task_workdir_has_manifest(manager, tmp_path):
    task = manager.submit([_text_pdf(tmp_path)])
    _wait_terminal(manager, task.task_id)
    manifest = json.loads((task.work_dir / "input" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["pipeline_version"] == "phase13"
    assert len(manifest["files"]) == 1
    assert len(manifest["files"][0]["file_hash"]) == 64


def test_scanned_pdf_with_real_or_degraded_engine(manager, tmp_path):
    """扫描页：有 paddle → 真实 OCR 识别出文字；无 paddle → 降级不失败。"""
    config = _config_manager(tmp_path)
    from app.core.compute_manager import ComputeManager

    compute = ComputeManager("cpu")
    engine = get_ocr_engine(compute, config)
    manager._pipeline = Pipeline(services={"ocr_provider": lambda: engine, "config": config})

    task = manager.submit([_scanned_pdf(tmp_path)])
    assert _wait_terminal(manager, task.task_id) == TaskState.COMPLETED

    ocr_file = list((task.work_dir / "ocr").glob("ocr_*.json"))[0]
    ocr = json.loads(ocr_file.read_text(encoding="utf-8"))
    meta = json.loads(list((task.work_dir / "pages").glob("*.meta.json"))[0].read_text(encoding="utf-8"))
    assert meta["is_scanned"] is True

    if isinstance(engine, NullOCREngine):
        assert ocr["degraded"] is True  # 降级路径：任务仍 COMPLETED
    else:
        assert ocr["engine"] == "paddleocr"
        texts = " ".join(i["text"] for i in ocr["items"])
        assert "Figure" in texts and "2019" in texts
        assert ocr["mean_confidence"] > 0.8


def test_mixed_batch_files(manager, tmp_path):
    """PDF + 图片混合提交，各自独立处理。"""
    from PIL import Image

    png = tmp_path / "plain.png"
    Image.new("RGB", (100, 80), "white").save(png, dpi=(96, 96))
    task = manager.submit([_text_pdf(tmp_path), png])
    assert _wait_terminal(manager, task.task_id) == TaskState.COMPLETED
    stats = manager.get_task(task.task_id).stats
    assert stats["files_ok"] == 2
    assert len(stats["pages"]) == 2  # PDF 1 页 + 图片 1 帧
    assert stats["pages"][1]["is_scanned"] is True
