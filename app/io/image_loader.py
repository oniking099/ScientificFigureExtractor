"""图片输入加载：Pillow 读取、EXIF 方向纠正、多帧 TIFF 拆页。

统一产出 PageImage（与 PDF 页面同构），source="image"。
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from ..core.exceptions import InputError
from ..core.logger import get_logger
from .pdf_loader import PageImage

logger = get_logger("io.image_loader")

Image.MAX_IMAGE_PIXELS = 200_000_000  # 科研扫描图可能很大；防 DecompressionBomb 但放宽


class ImageLoader:
    def __init__(self, assumed_dpi_if_missing: float = 150.0) -> None:
        self._assumed_dpi = assumed_dpi_if_missing

    def load(self, path: Path | str) -> list[PageImage]:
        path = Path(path)
        if not path.exists():
            raise InputError(f"图片不存在: {path}")
        try:
            with Image.open(path) as img:
                frames = self._frame_count(img)
                pages = [self._load_frame(img, path, i + 1) for i in range(frames)]
        except InputError:
            raise
        except Exception as exc:
            raise InputError(f"图片无法解析: {path}（{exc}）") from exc
        logger.info("图片加载完成: %s，共 %d 页/帧", path.name, len(pages))
        return pages

    @staticmethod
    def _frame_count(img: Image.Image) -> int:
        try:
            return max(1, getattr(img, "n_frames", 1))
        except Exception:
            return 1

    def _load_frame(self, img: Image.Image, path: Path, frame_no: int) -> PageImage:
        if frame_no > 1:
            img.seek(frame_no - 1)
        img.load()
        # EXIF 方向纠正（手机/扫描仪照片常见旋转）
        try:
            oriented = ImageOps.exif_transpose(img)
        except Exception:
            oriented = img
        rgb = oriented.convert("RGB")
        image = cv2.cvtColor(np.asarray(rgb), cv2.COLOR_RGB2BGR)

        dpi = self._dpi_of(img, path)
        return PageImage(
            page_number=frame_no,
            image=image,
            dpi=dpi,
            width=image.shape[1],
            height=image.shape[0],
            pdf_scale=dpi / 72.0,
            is_scanned=True,  # 图片输入没有文本层
            text_blocks=[],
            source="image",
        )

    def _dpi_of(self, img: Image.Image, path: Path) -> float:
        info_dpi = (img.info or {}).get("dpi")
        if info_dpi:
            try:
                x_dpi = float(info_dpi[0])
                if 20 <= x_dpi <= 1200:
                    return x_dpi
            except Exception:
                pass
        suffix_warn = path.suffix.lower() in (".jpg", ".jpeg")
        if suffix_warn:
            logger.debug("图片无 DPI 元数据，按 %.0f 假定: %s", self._assumed_dpi, path.name)
        return self._assumed_dpi
