"""诊断：真实文献 X 轴定标失败根因（用户反馈问题 2/3）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import numpy as np

from app.core.compute_manager import ComputeManager
from app.core.config_manager import ConfigManager
from app.io.document import Document
from app.ocr.ocr_engine import get_ocr_engine
from app.axes.axis_detector import AxisDetector
from app.axes.tick_detector import items_to_ticks, select_x_tick_items, select_y_tick_items
from app.detection.caption_detector import TextItem
from app.models.schemas import BBox

PAPERS = Path(r"G:\project\ACP\papers\pdfs")

engine_ocr = get_ocr_engine(ComputeManager("cpu"), ConfigManager())
detector = AxisDetector()


def diagnose_page(pdf: Path, page_no: int, bbox_pt=None):
    doc = Document(pdf)
    if bbox_pt is None:
        # 整页低分辨率找图，粗略取上半页
        bbox_pt = (40, 80, doc.page_size(page_no)[0] - 40, doc.page_size(page_no)[1] * 0.55)
    image = doc.render_crop(page_no, bbox_pt, 300)
    result = engine_ocr.process_page(image, page_no)
    items = [TextItem(text=i.text, bbox=i.bbox, confidence=i.confidence) for i in result.items]
    print(f"  OCR items={len(items)}")
    det = detector.detect(image, items, BBox(0, 0, image.shape[1], image.shape[0]))
    print(f"  plot_bbox={'None' if det.plot_bbox is None else [round(v) for v in (det.plot_bbox.x1, det.plot_bbox.y1, det.plot_bbox.x2, det.plot_bbox.y2)]}"
          f" x_axis_y={det.x_axis_y} y_axis_x={det.y_axis_x}")
    if det.plot_bbox is None:
        doc.close()
        return
    # X 刻度候选（放宽重筛看原文）
    plot = det.plot_bbox
    x_items = select_x_tick_items(items, det.x_axis_y, plot.x1, plot.x2)
    y_items = select_y_tick_items(items, det.y_axis_x, plot.y1, plot.y2)
    print(f"  x_tick_items={len(x_items)}: {[repr(i.text) for i in x_items[:14]]}")
    print(f"  y_tick_items={len(y_items)}: {[repr(i.text) for i in y_items[:8]]}")
    # 轴线下方一段内的全部短文本（看漏筛）
    below = [i for i in items if plot.x1 - 10 <= i.bbox.center.x <= plot.x2 + 10
             and det.x_axis_y - 20 <= i.bbox.y1 <= det.x_axis_y + 260]
    print(f"  轴下全部文本({len(below)}): {[repr(i.text) for i in below[:20]]}")
    doc.close()


if __name__ == "__main__":
    pdfs = sorted(PAPERS.glob("*.pdf"))
    print(f"共 {len(pdfs)} 篇；扫描前 4 篇的图密集页")
    for pdf in pdfs[:4]:
        print("=" * 70)
        print(pdf.name)
        doc = Document(pdf)
        captions = doc.figure_captions()
        doc.close()
        pages = sorted({c.page for c in captions})[:2]
        for page_no in pages:
            print(f"-- 第 {page_no} 页")
            try:
                diagnose_page(pdf, page_no)
            except Exception as exc:
                print("  ERR:", exc)
