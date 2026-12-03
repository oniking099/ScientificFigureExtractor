"""Document：原文文档统一入口（重构 P2）。

- PDF：页渲染（任意 DPI）、文本搜索、按页坐标高分辨率 crop（第六节：
  框选后从原始文档重渲染，绝不使用屏幕截图）
- DOCX：docx2pdf（Word COM）→ PDF 中间渲染；无 Word 时 python-docx
  简易页面化（文本+嵌入图），视觉效果有限并明确提示

坐标约定：page 坐标 = PDF 点（72dpi 基准，原点左上）。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Optional

import numpy as np
import pymupdf as fitz

from ..core.exceptions import InputError
from ..core.logger import get_logger
from ..core.task_feedback import progress_checkpoint

logger = get_logger("io.document")

SCREEN_DPI = 96.0
DEFAULT_VIEW_DPI = 120.0
DEFAULT_ANALYSIS_DPI = 300.0
IMAGE_SUFFIXES = {'.png', '.jpg', '.jpeg', '.tif', '.tiff', '.bmp'}


@dataclass(frozen=True)
class SearchResult:
    page: int          # 1-based
    rect: tuple[float, float, float, float]   # page pt
    text: str


class Document:
    """一份原文（PDF 或转换后的 PDF）。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.original_suffix = self.path.suffix.lower()
        if self.original_suffix in IMAGE_SUFFIXES:
            self._pdf_path = None
            with fitz.open(self.path) as raster:
                self._doc = fitz.open(stream=raster.convert_to_pdf(), filetype='pdf')
        else:
            self._pdf_path = self._ensure_pdf()
            self._doc = fitz.open(str(self._pdf_path))
        self.file_hash = self._hash(self.path)
        logger.info("文档打开: %s（%d 页）", self.path.name, self.page_count)

    # ------------------------------------------------------------------ 基础

    @property
    def page_count(self) -> int:
        return self._doc.page_count

    def rendered_pdf_snapshot(self) -> Optional[bytes]:
        """Freeze the same page geometry that the workbench uses for this DOCX."""
        return self._pdf_path.read_bytes() if self.original_suffix == ".docx" else None

    def page_size(self, page_no: int) -> tuple[float, float]:
        """页面尺寸（page pt）。page_no 1-based。"""
        rect = self._doc[page_no - 1].rect
        return rect.width, rect.height

    def display_rect(self, page_no: int, rect: tuple) -> tuple:
        """Map an unrotated PDF text rectangle to the rendered page (in points)."""
        return tuple(fitz.Rect(rect) * self._doc[page_no - 1].rotation_matrix)

    def _ensure_pdf(self) -> Path:
        if self.original_suffix == ".pdf":
            return self.path
        if self.original_suffix == ".docx":
            return self._docx_to_pdf(self.path)
        raise InputError(f"不支持的文档类型: {self.original_suffix}（支持 PDF、DOCX 和表格图片）")

    @staticmethod
    def _docx_to_pdf(docx_path: Path) -> Path:
        """DOCX → PDF：优先 Word COM（视觉一致），失败用内置简易渲染。"""
        target = docx_path.with_suffix(".sfe.pdf")
        if target.exists():
            return target
        try:
            from docx2pdf import convert

            convert(str(docx_path), str(target))
            if target.exists() and target.stat().st_size > 0:
                logger.info("DOCX 经 Word 转换为 PDF: %s", target.name)
                return target
        except Exception as exc:
            logger.warning("docx2pdf 不可用（%s），使用内置渲染", exc)
        try:
            return _simple_docx_render(docx_path, target)
        except Exception as exc:
            raise InputError(f"DOCX 无法解析: {exc}") from exc

    @staticmethod
    def _hash(path: Path) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            while chunk := fh.read(1024 * 1024):
                digest.update(chunk)
        return digest.hexdigest()

    # ------------------------------------------------------------------ 渲染（三图像分离的 Source 层）

    def render_page(self, page_no: int, dpi: float) -> np.ndarray:
        """整页渲染（BGR）。显示用低 DPI，分析用高 DPI——互不影响。"""
        page = self._doc[page_no - 1]
        pixmap = page.get_pixmap(dpi=int(round(dpi)))
        return _pixmap_to_bgr(pixmap)

    def render_crop(self, page_no: int, bbox_pt: tuple[float, float, float, float],
                    dpi: float) -> np.ndarray:
        """按 page 坐标框选区域高分辨率重渲染（第六节硬性要求）。

        bbox_pt: (x1, y1, x2, y2) page pt。
        """
        page = self._doc[page_no - 1]
        clip = fitz.Rect(*bbox_pt) & page.rect
        if clip.is_empty:
            raise InputError(f"裁剪区域为空: {bbox_pt}")
        pixmap = page.get_pixmap(dpi=int(round(dpi)), clip=clip)
        image = _pixmap_to_bgr(pixmap)
        scale = dpi / 72.0
        # clip 相对 bbox 的偏移：crop 坐标 = (page 坐标 - bbox 左上) * scale
        offset = (clip.x0 * scale, clip.y0 * scale)
        self.last_crop_transform = (scale, offset, bbox_pt, page_no)
        return image

    # ------------------------------------------------------------------ 文本

    def page_text(self, page_no: int) -> str:
        return self._doc[page_no - 1].get_text()

    def search(self, query: str, *, max_hits: int = 200) -> list[SearchResult]:
        """全文搜索（图题/关键词定位）。"""
        results: list[SearchResult] = []
        if not query.strip():
            return results
        for page_index in range(self.page_count):
            progress_checkpoint()
            for rect in self._doc[page_index].search_for(query):
                results.append(SearchResult(
                    page=page_index + 1,
                    rect=(rect.x0, rect.y0, rect.x1, rect.y1),
                    text=query,
                ))
                if len(results) >= max_hits:
                    return results
        return results

    def figure_captions(self) -> list[SearchResult]:
        """定位 Figure/Table 标题（帮助用户跳页）。"""
        import re

        pattern = re.compile(r"(Figure|Fig\.?|Table)\s*S?\d+", re.IGNORECASE)
        hits: list[SearchResult] = []
        for page_index in range(self.page_count):
            for block in self._doc[page_index].get_text("blocks"):
                text = (block[4] or "").strip()
                if pattern.search(text):
                    hits.append(SearchResult(
                        page=page_index + 1,
                        rect=(block[0], block[1], block[2], block[3]),
                        text=text.split("\n")[0][:80],
                    ))
        return hits

    def close(self) -> None:
        try:
            self._doc.close()
        except Exception:
            pass


def _pixmap_to_bgr(pixmap: "fitz.Pixmap") -> np.ndarray:
    import cv2

    buffer = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(
        pixmap.height, pixmap.width, pixmap.n
    )
    if pixmap.n == 4:
        buffer = buffer[:, :, :3]
    if pixmap.n == 1:
        return cv2.cvtColor(buffer, cv2.COLOR_GRAY2BGR)
    return cv2.cvtColor(buffer, cv2.COLOR_RGB2BGR)


def _simple_docx_render(docx_path: Path, target: Path) -> Path:
    """无 Word 时的 DOCX 简易页面化渲染（段落 + 嵌入图片，A4 分页）。"""
    import cv2

    from docx import Document as DocxDocument
    from docx.document import Document as _DocxBody

    doc = DocxDocument(str(docx_path))
    page_w, page_h = 595, 842  # A4 pt
    margin = 50
    line_h = 14
    pages: list[list] = [[]]  # 每页 = [("text", str) | ("image", ndarray, w, h)]
    y = margin

    def new_page():
        pages.append([])
        return margin

    def add_block(block):
        nonlocal y
        height = block[3] if block[0] == "image" else line_h
        if y + height > page_h - margin:
            y = new_page()
        pages[-1].append(block)
        y += height + 4

    for paragraph in doc.paragraphs:
        text = paragraph.text.strip()
        if text:
            add_block(("text", text))
    # 嵌入图片按文档流顺序
    for shape in doc.inline_shapes:
        try:
            image_part = shape._inline.graphic.graphicData.pic.blipFill.blip.embed
            blob = doc.part.related_parts[image_part].blob
            array = np.frombuffer(blob, dtype=np.uint8)
            image = cv2.imdecode(array, cv2.IMREAD_COLOR)
            if image is not None:
                h, w = image.shape[:2]
                scale = min(1.0, (page_w - 2 * margin) / max(w, 1))
                add_block(("image", image, int(w * scale), int(h * scale)))
        except Exception:
            continue

    out = fitz.open()
    for page_blocks in pages:
        page = out.new_page(width=page_w, height=page_h)
        y = margin
        for block in page_blocks:
            if block[0] == "text":
                page.insert_text((margin, y + 10), block[1][:110], fontsize=10)
                y += line_h + 4
            else:
                _image, w, h = block[1], block[2], block[3]
                if h > page_h - 2 * margin:
                    h = page_h - 2 * margin
                rect = fitz.Rect(margin, y, margin + w, y + h)
                try:
                    page.insert_image(rect, stream=cv2.imencode(".png", block[1])[1].tobytes())
                except Exception:
                    pass
                y += h + 4
    out.save(str(target))
    out.close()
    logger.info("DOCX 内置渲染完成: %s", target.name)
    return target
