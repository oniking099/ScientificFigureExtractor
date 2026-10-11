"""OCR 引擎测试：注入 fake 引擎验证封装逻辑（不依赖真实 paddle）。"""

from __future__ import annotations

import numpy as np
import pytest

from app.core.compute_manager import ComputeManager, GPUCapabilities, GPUBackend
from app.core.exceptions import GPUOOMError
from app.models.schemas import BBox
from app.ocr.ocr_engine import NullOCREngine, PaddleOCREngine
from app.ocr.ocr_result import OCRItem


RTX = GPUCapabilities(
    available=True, backend=GPUBackend.CUDA, vendor="NVIDIA",
    model="RTX 4060", vram_gb=8.0, torch_cuda=True,
)


def _paddle_result(text="hello", conf=0.95):
    box = [[10, 20], [80, 20], [80, 44], [10, 44]]
    return [[[box, (text, conf)]]]


class _FakeInner:
    def __init__(self, behavior="ok"):
        self.behavior = behavior
        self.calls = 0

    def ocr(self, image, cls=True):
        self.calls += 1
        if self.behavior == "oom":
            raise RuntimeError("CUDA error: out of memory")
        return _paddle_result("Figure 1", 0.97)


def _make_engine(monkeypatch, behavior="ok", device_caps=RTX):
    compute = ComputeManager("auto", device_caps)
    engine = object.__new__(PaddleOCREngine)  # 跳过真实 paddle 初始化
    engine._compute = compute
    engine._lang = "en"
    engine._det_limit_side_len = 1280
    engine._engine = _FakeInner(behavior)
    engine._engine_device = "cuda"
    return engine, compute


def test_process_page_converts_paddle_output(monkeypatch):
    engine, _ = _make_engine(monkeypatch)
    image = np.zeros((100, 200, 3), dtype=np.uint8)
    result = engine.process_page(image, page_number=3)
    assert result.engine == "paddleocr"
    assert result.device == "cuda"
    assert len(result.items) == 1
    item = result.items[0]
    assert item.text == "Figure 1" and item.raw_text == "Figure 1"
    assert item.confidence == 0.97
    assert item.page == 3
    assert item.bbox == BBox(10, 20, 80, 44)
    assert item.line_id == 0 and item.block_id == 0


def test_oom_falls_back_to_cpu_engine(monkeypatch):
    engine, _ = _make_engine(monkeypatch, behavior="oom")
    reinit_calls: list[str] = []

    def fake_reinit(self):
        reinit_calls.append("cpu")
        self._engine = _FakeInner("ok")
        self._engine_device = "cpu"

    monkeypatch.setattr(PaddleOCREngine, "_reinit_on_cpu", fake_reinit)
    image = np.zeros((100, 200, 3), dtype=np.uint8)
    result = engine.process_page(image, page_number=1)
    assert reinit_calls == ["cpu"]          # 重建 CPU 引擎
    assert result.device == "cpu"
    assert len(result.items) == 1           # 重跑成功


def test_null_engine_degrades_gracefully():
    engine = NullOCREngine("未安装")
    result = engine.process_page(np.zeros((10, 10, 3), dtype=np.uint8), 1)
    assert result.degraded and result.items == []
    assert "未安装" in result.notes[0]


def test_factory_returns_null_when_paddle_missing(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "paddle":
            raise ImportError("no paddle")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    class _Cfg:
        def get(self, key, default=None):
            return default

    from app.ocr.ocr_engine import get_ocr_engine

    engine = get_ocr_engine(ComputeManager("cpu"), _Cfg())
    assert isinstance(engine, NullOCREngine)
    assert "paddle" in engine.reason
