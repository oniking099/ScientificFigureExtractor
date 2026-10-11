"""OCR 引擎封装。

- PaddleOCREngine：真实引擎；设备由 ComputeManager 统一下发；GPU OOM 时
  释放缓存重试，仍失败自动重建 CPU 引擎重跑（第三节要求）
- NullOCREngine：paddle 未安装/初始化失败时的降级引擎——返回空结果并标记
  degraded；原生 PDF 仍走文本层，基础流程不中断
- 引擎单实例复用，多任务共享，禁止为每次调用新建模型（第四节）
"""

from __future__ import annotations

import time
from typing import Any, Optional

from ..core.compute_manager import ComputeManager, GPUOOMError
from ..core.logger import get_logger
from .ocr_result import OCRItem, OCRPageResult, assign_line_block_ids
from .text_normalizer import normalize
from ..models.schemas import BBox

logger = get_logger("ocr.engine")


class BaseOCREngine:
    name = "base"

    def process_page(self, image, page_number: int) -> OCRPageResult:
        raise NotImplementedError


class NullOCREngine(BaseOCREngine):
    """降级引擎：paddle 不可用。原生 PDF 页仍可由 pipeline 用文本层替代。"""

    name = "null"

    def __init__(self, reason: str) -> None:
        self.reason = reason
        logger.warning("OCR 引擎不可用，进入降级模式: %s", reason)

    def process_page(self, image, page_number: int) -> OCRPageResult:
        return OCRPageResult(
            page=page_number, engine=self.name, degraded=True,
            notes=[f"OCR 引擎不可用: {self.reason}"],
        )


def _ensure_nvidia_dlls() -> None:
    """把 pip 安装的 NVIDIA CUDA 运行库目录加入 DLL 搜索路径。

    paddlepaddle-gpu 依赖 cudnn/cublas 等 DLL；pip 包 nvidia-*-cu11 的
    DLL 在 site-packages/nvidia/*/bin。paddle 的 dynamic_loader 只认
    PATH（add_dll_directory 无效），因此前置注入 PATH。
    """
    import os
    import sys
    from pathlib import Path

    if sys.platform != "win32":
        return
    try:
        import site

        dll_dirs: list[str] = []
        for base in site.getsitepackages():
            nvidia_root = Path(base) / "nvidia"
            if not nvidia_root.exists():
                continue
            for component in nvidia_root.iterdir():
                for sub in ("bin", "lib"):
                    dll_dir = component / sub
                    if dll_dir.exists():
                        dll_dirs.append(str(dll_dir))
        if dll_dirs:
            os.environ["PATH"] = os.pathsep.join(dll_dirs) + os.pathsep + os.environ.get("PATH", "")
    except Exception:
        pass


class PaddleOCREngine(BaseOCREngine):
    name = "paddleocr"

    def __init__(self, compute: ComputeManager, *, lang: str = "en",
                 det_limit_side_len: int = 1280) -> None:
        self._compute = compute
        self._lang = lang
        self._det_limit_side_len = det_limit_side_len
        self._engine: Any = None
        self._engine_device: Optional[str] = None
        self._infer_lock = __import__("threading").Lock()  # 单实例：跨线程调用串行化（第四节）
        self._init_engine()

    # ------------------------------------------------------------------ 初始化

    def _init_engine(self) -> None:
        from pathlib import Path

        _ensure_nvidia_dlls()
        import paddle  # 延迟到明确需要时

        device = self._compute.get_device()
        paddle_device = device.paddle_device if device.is_gpu else "cpu"
        try:
            paddle.set_device(paddle_device)
        except Exception:
            logger.warning("paddle.set_device(%s) 失败，使用默认设备", paddle_device)
        from paddleocr import PaddleOCR

        kwargs: dict[str, Any] = {
            "use_angle_cls": True,
            "lang": self._lang,
            "det_limit_side_len": self._det_limit_side_len,
            "show_log": False,
        }
        try:
            self._engine = PaddleOCR(**kwargs)
        except TypeError:
            kwargs.pop("show_log", None)
            self._engine = PaddleOCR(**kwargs)
        self._engine_device = paddle_device
        logger.info("PaddleOCR 引擎就绪: device=%s lang=%s", paddle_device, self._lang)

    def _reinit_on_cpu(self) -> None:
        logger.warning("GPU OCR 失败，重建 PaddleOCR 引擎为 CPU 模式")
        self._engine = None
        import paddle

        paddle.set_device("cpu")
        from paddleocr import PaddleOCR

        kwargs: dict[str, Any] = {
            "use_angle_cls": True,
            "lang": self._lang,
            "det_limit_side_len": self._det_limit_side_len,
            "show_log": False,
        }
        try:
            self._engine = PaddleOCR(**kwargs)
        except TypeError:
            kwargs.pop("show_log", None)
            self._engine = PaddleOCR(**kwargs)
        self._engine_device = "cpu"

    # ------------------------------------------------------------------ 识别

    def _run_ocr(self, image) -> Optional[list]:
        """执行一次识别；OOM 时释放缓存重试一次（batch 维度 Phase 14 接入）。"""
        def _do(_batch_hint: int):
            return self._engine.ocr(image, cls=True)

        try:
            return self._compute.with_oom_recovery(_do, batch_size=1)
        except GPUOOMError:
            self._reinit_on_cpu()
            return self._engine.ocr(image, cls=True)

    def process_page(self, image, page_number: int) -> OCRPageResult:
        import threading

        lock = getattr(self, "_infer_lock", None) or threading.Lock()
        self._infer_lock = lock
        with lock:
            if self._engine is None:
                self._init_engine()
            start = time.perf_counter()
            device = self._compute.get_device()

            raw = self._run_ocr(image)
            page_entries = (raw or [None])[0] if raw else None
            items: list[OCRItem] = []
            # PaddleOCR 2.x 返回 [page][ [box(4点), (text, conf)], ... ]
            for entry in page_entries or []:
                box, (text, confidence) = entry[0], entry[1]
                xs = [pt[0] for pt in box]
                ys = [pt[1] for pt in box]
                normalized = normalize(str(text))
                items.append(
                    OCRItem(
                        text=normalized.normalized,
                        raw_text=normalized.raw,
                        confidence=float(confidence),
                        bbox=BBox(min(xs), min(ys), max(xs), max(ys)),
                        page=page_number,
                        rotation=0.0,
                    )
                )
            items = assign_line_block_ids(items)
            return OCRPageResult(
                page=page_number, items=items, engine=self.name,
                device=self._engine_device or device.backend,
                elapsed_s=time.perf_counter() - start,
            )


def get_ocr_engine(compute: ComputeManager, config) -> BaseOCREngine:
    """工厂：paddle 可用 → 真引擎；否则 NullOCREngine（降级不抛错）。"""
    try:
        import paddle  # noqa: F401
        import paddleocr  # noqa: F401
    except Exception as exc:
        return NullOCREngine(f"paddlepaddle/paddleocr 未安装或初始化失败: {exc}")
    try:
        return PaddleOCREngine(
            compute,
            lang=config.get("ocr.lang", "en"),
            det_limit_side_len=int(config.get("ocr.det_limit_side_len", 1280)),
        )
    except Exception as exc:
        logger.exception("PaddleOCR 初始化失败，使用降级引擎")
        return NullOCREngine(f"PaddleOCR 初始化失败: {exc}")
