"""表格 OCR（第二十八节）：整表识别一次 + 按中心落格（避免逐格调用慢）。"""

from __future__ import annotations

from typing import Optional

from ..core.logger import get_logger
from ..ocr.ocr_result import OCRItem

logger = get_logger("tables.ocr")


class TableOCR:
    def __init__(self, engine=None) -> None:
        self._engine = engine

    def ocr_region(self, image) -> list:
        """对表格区域整图 OCR；引擎不可用返回 []（调用方可用原生文本兜底）。"""
        if self._engine is None:
            return []
        try:
            result = self._engine.process_page(image, page_number=1)
            return [] if result.degraded else result.items
        except Exception:
            logger.exception("表格 OCR 失败")
            return []
