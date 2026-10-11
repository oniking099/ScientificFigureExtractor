"""图像预处理编排：resolution → denoise → deskew。

仅对需要处理的页做处理；每一步把 applied 与参数写入 ops 列表，
随页面 meta 落盘保证可追溯（第八节）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from ..core.logger import get_logger, stage_timer
from ..io.pdf_loader import PageImage
from .denoise import denoise_if_noisy
from .deskew import deskew_if_needed
from .resolution import ensure_resolution

logger = get_logger("preprocessing")


@dataclass
class PreprocessResult:
    image: np.ndarray
    ops: list[dict] = field(default_factory=list)


class ImagePreprocessor:
    def __init__(
        self,
        *,
        target_dpi: float = 200.0,
        min_dpi: float = 96.0,
        max_page_pixels: int = 40_000_000,
        denoise_enabled: bool = True,
        deskew_enabled: bool = True,
    ) -> None:
        self._target_dpi = target_dpi
        self._min_dpi = min_dpi
        self._max_pixels = max_page_pixels
        self._denoise = denoise_enabled
        self._deskew = deskew_enabled

    def process(self, page: PageImage) -> PreprocessResult:
        """顺序执行各步骤；单步失败记录后继续（预处理失败不应中断 OCR 流程）。"""
        ops: list[dict] = []
        image = page.image

        with stage_timer(logger, f"预处理 第{page.page_number}页"):
            if page.source == "image":
                image, op = ensure_resolution(
                    image, dpi=page.dpi, min_dpi=self._min_dpi,
                    target_dpi=self._target_dpi, max_pixels=self._max_pixels,
                )
                if op:
                    ops.append(op)

            if self._denoise and page.is_scanned:
                image, op = denoise_if_noisy(image)
                if op:
                    ops.append(op)

            if self._deskew and page.is_scanned:
                image, op = deskew_if_needed(image)
                if op:
                    ops.append(op)

        return PreprocessResult(image=image, ops=ops)


def ops_to_json(ops: list[dict]) -> list[dict]:
    return [dict(op) for op in ops]
