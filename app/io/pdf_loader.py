"""PDF 加载：页级拆分、按目标 DPI 渲染、文本层提取（第二十九节：优先 PDF 原生结构）。

坐标统一：所有 bbox 均为"渲染像素坐标"。PyMuPDF 的 PDF 点坐标（72dpi 基准）
乘 scale = dpi / 72 转换后存储，page_meta 记录 scale 供回溯。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
import pymupdf as fitz  # PyMuPDF（新命名空间；fitz 旧名已弃用）

from ..core.exceptions import InputError
from ..core.logger import get_logger
from ..core.task_feedback import progress_checkpoint
from ..models.schemas import BBox

logger = get_logger("io.pdf_loader")

# 每页可提取字符数低于该值视为扫描页（无可用文本层）
SCANNED_TEXT_THRESHOLD = 32


@dataclass(frozen=True)
class PageTextBlock:
    """PDF 原生文本块（像素坐标）。"""

    bbox: BBox
    text: str
    block_no: int
    line_no: int


@dataclass
class PageImage:
    """一页的渲染图（BGR uint8）+ 原生文本层。"""

    page_number: int  # 1-based
    image: np.ndarray  # BGR
    dpi: float
    width: int
    height: int
    pdf_scale: float  # pdf_point * scale = pixel
    is_scanned: bool
    text_blocks: list[PageTextBlock] = field(default_factory=list)
    source: str = "pdf"  # pdf | image
    graphics: list[BBox] = field(default_factory=list)  # 矢量绘图元素 bbox
    images: list[BBox] = field(default_factory=list)    # 内嵌栅格图 bbox

    @property
    def text(self) -> str:
        return "\n".join(block.text for block in self.text_blocks)


class PDFLoader:
    def __init__(self, target_dpi: float = 200, max_page_pixels: int = 40_000_000) -> None:
        self._target_dpi = float(target_dpi)
        self._max_page_pixels = int(max_page_pixels)

    def load(self, path: Path | str) -> list[PageImage]:
        path = Path(path)
        if not path.exists():
            raise InputError(f"PDF 不存在: {path}")
        pages: list[PageImage] = []
        with fitz.open(path) as doc:
            if doc.page_count == 0:
                raise InputError(f"PDF 没有任何页面: {path}")
            for index, page in enumerate(doc):
                progress_checkpoint()
                pages.append(self._load_page(page, index + 1))
        logger.info("PDF 加载完成: %s，共 %d 页", path.name, len(pages))
        return pages

    def _load_page(self, page: "fitz.Page", page_number: int) -> PageImage:
        dpi = self._target_dpi
        # 超大页面自动降 dpi，防止单页像素爆炸
        rect = page.rect
        while (rect.width * dpi / 72) * (rect.height * dpi / 72) > self._max_page_pixels:
            dpi *= 0.8
        scale = dpi / 72

        # 行级文本提取（"dict" 模式）：同一行的多列表格文字不能合并成块，
        # 否则列对齐证据丢失（无边框表检测依赖列锚点）
        text_lines = self._extract_text_lines(page, scale)
        char_count = sum(len(t.text) for t in text_lines)
        text_blocks = text_lines

        pixmap = page.get_pixmap(dpi=int(round(dpi)))
        buffer = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(
            pixmap.height, pixmap.width, pixmap.n
        )
        if pixmap.n == 4:
            buffer = buffer[:, :, :3]
        if pixmap.n == 1:
            image = cv2.cvtColor(buffer, cv2.COLOR_GRAY2BGR)
        else:
            image = cv2.cvtColor(buffer, cv2.COLOR_RGB2BGR)

        is_scanned = char_count < SCANNED_TEXT_THRESHOLD
        if is_scanned:
            logger.debug("第 %d 页无有效文本层，标记为扫描页", page_number)

        graphics = self._extract_graphics(page, scale)
        images = self._extract_images(page, scale)
        return PageImage(
            page_number=page_number,
            image=image,
            dpi=dpi,
            width=pixmap.width,
            height=pixmap.height,
            pdf_scale=scale,
            is_scanned=is_scanned,
            text_blocks=text_blocks,
            graphics=graphics,
            images=images,
        )

    @staticmethod
    def _extract_text_lines(page: "fitz.Page", scale: float) -> list[PageTextBlock]:
        """按行提取文本：block_no/line_no 来自 PDF 结构，bbox 换算为像素。"""
        lines: list[PageTextBlock] = []
        try:
            raw = page.get_text("dict")
        except Exception:
            return lines
        for block in raw.get("blocks", []):
            if block.get("type") != 0:
                continue
            block_no = int(block.get("number", 0))
            for line_no, line in enumerate(block.get("lines", [])):
                text = "".join(
                    span.get("text", "") for span in line.get("spans", [])
                ).strip()
                if not text:
                    continue
                x0, y0, x1, y1 = line.get("bbox", (0, 0, 0, 0))
                lines.append(
                    PageTextBlock(
                        bbox=BBox(x0 * scale, y0 * scale, x1 * scale, y1 * scale),
                        text=text, block_no=block_no, line_no=line_no,
                    )
                )
        return lines

    @staticmethod
    def _extract_graphics(page: "fitz.Page", scale: float) -> list[BBox]:
        """矢量绘图元素 bbox（线条/矩形/曲线），图表区域检测的强证据。

        纯水平/垂直线的一个维度为 0——合法线条，按线宽膨胀该维度。
        """
        boxes: list[BBox] = []
        try:
            drawings = page.get_drawings()
        except Exception:
            return boxes
        for item in drawings:
            rect = item.get("rect")
            if rect is None or rect.is_infinite:
                continue
            # 注意：零宽/零高的 Rect 在 PyMuPDF 中 is_empty=True，但那正是纯线条，
            # 不能据此跳过——只在两个维度都退化（点）时跳过
            if rect.width <= 0 and rect.height <= 0:
                continue
            stroke = float(item.get("width") or 1.0) * scale
            x1, y1 = rect.x0 * scale, rect.y0 * scale
            x2, y2 = rect.x1 * scale, rect.y1 * scale
            if x2 - x1 < stroke:  # 竖线：宽度膨胀到线宽
                pad = max(stroke, 1.5)
                x1, x2 = (x1 + x2) / 2 - pad / 2, (x1 + x2) / 2 + pad / 2
            if y2 - y1 < stroke:  # 横线
                pad = max(stroke, 1.5)
                y1, y2 = (y1 + y2) / 2 - pad / 2, (y1 + y2) / 2 + pad / 2
            if (x2 - x1) < 2 or (y2 - y1) < 2:
                continue
            boxes.append(BBox(x1, y1, x2, y2))
        return boxes

    @staticmethod
    def _extract_images(page: "fitz.Page", scale: float) -> list[BBox]:
        """内嵌栅格图 bbox。"""
        boxes: list[BBox] = []
        try:
            infos = page.get_image_info()
        except Exception:
            return boxes
        for info in infos:
            bbox = info.get("bbox")
            if not bbox or len(bbox) != 4:
                continue
            x0, y0, x1, y1 = bbox
            if (x1 - x0) * scale < 4 or (y1 - y0) * scale < 4:
                continue
            boxes.append(BBox(x0 * scale, y0 * scale, x1 * scale, y1 * scale))
        return boxes


def page_image_to_meta(page: PageImage, *, extra: Optional[dict] = None) -> dict:
    """页面元信息 JSON（不含图像数据，写入 task/pages/）。"""
    meta = {
        "page": page.page_number,
        "width": page.width,
        "height": page.height,
        "dpi": round(page.dpi, 1),
        "pdf_scale": round(page.pdf_scale, 4),
        "is_scanned": page.is_scanned,
        "source": page.source,
        "text_block_count": len(page.text_blocks),
        "text_blocks": [
            {
                "bbox": [b.bbox.x1, b.bbox.y1, b.bbox.x2, b.bbox.y2],
                "text": b.text,
                "block_no": b.block_no,
                "line_no": b.line_no,
            }
            for b in page.text_blocks
        ],
    }
    if extra:
        meta.update(extra)
    return meta
