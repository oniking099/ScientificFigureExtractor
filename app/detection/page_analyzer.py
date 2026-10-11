"""PageAnalyzer：页面区域分析入口（第四十七节接口契约）。

PageAnalyzer.analyze(page, ocr_result) → PageAnalysisResult
"""

from __future__ import annotations

from ..io.pdf_loader import PageImage
from ..models.schemas import PageAnalysisResult
from ..ocr.ocr_result import OCRPageResult
from .caption_detector import to_text_items
from .region_detector import RegionDetector


class PageAnalyzer:
    def __init__(self) -> None:
        self._detector = RegionDetector()

    def analyze(self, page: PageImage, ocr_result: OCRPageResult | None = None) -> PageAnalysisResult:
        items = to_text_items(
            page.text_blocks, ocr_result.items if ocr_result else []
        )
        regions = self._detector.detect(
            items,
            page_number=page.page_number,
            page_width=page.width,
            page_height=page.height,
            graphics=page.graphics,
            images=page.images,
        )
        return PageAnalysisResult(page=page.page_number, regions=tuple(regions))
