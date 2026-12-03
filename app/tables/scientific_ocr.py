"""Offline OCR for tables. Coordinates refer to the caller's upright image."""
from __future__ import annotations

from math import ceil, floor
from pathlib import Path
import sys
from threading import Lock

import cv2


_instance = None
_init_lock = Lock()


def get_table_ocr():
    """Share the CPU models across table jobs; initialize only on first use."""
    global _instance
    with _init_lock:
        if _instance is None:
            _instance = _ScientificOCR()
        return _instance


def _cell_crop(image):
    """Remove surrounding white space while retaining decimal points and signs."""
    if image.size == 0:
        return None
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if int(gray.max()) - int(gray.min()) < 8:
        return None
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    x, y, w, h = cv2.boundingRect(ink)
    if not w or not h:
        return None
    # Keep some natural margin for the recognizer on tight PDF word boxes.
    pad = max(1, round(h * 0.12))
    return cv2.copyMakeBorder(image[y:y+h, x:x+w], pad, pad, pad, pad,
                              cv2.BORDER_CONSTANT, value=(255, 255, 255))


class _ScientificOCR:
    def __init__(self):
        # Source and PyInstaller use the same locally shipped model/runtime pair.
        vendor = Path(__file__).resolve().parents[2] / "config" / "table_ocr"
        path = str(vendor)
        if not getattr(sys, "frozen", False) and path not in sys.path:
            sys.path.insert(0, path)
        from rapidocr_onnxruntime import RapidOCR

        self._engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
        self._lock = Lock()

    def table_orientation(self, image):
        from .orientation import raster_turns
        with self._lock:
            return raster_turns(self._engine, self._engine.load_img(image))

    def detect(self, image):
        """Locate words on an already oriented table and return pixel xyxy boxes."""
        from .orientation import vertical_reading
        image = self._engine.load_img(image)
        with self._lock:
            entries, _ = self._engine(image, use_cls=False)
        results = []
        for quad, text, conf in entries or ():
            xs, ys = zip(*quad)
            bbox = (floor(min(xs)), floor(min(ys)), ceil(max(xs)), ceil(max(ys)))
            x,y,X,Y = bbox
            if Y-y > 2.2*max(1,X-x):
                with self._lock:
                    local = vertical_reading(self._engine, image[y:Y,x:X])
                if local is not None:
                    results.append(dict(bbox=bbox,**local))
                    continue
            results.append(dict(text=text, confidence=float(conf), bbox=bbox))
        return results

    def read_cells(self, image, boxes):
        """Read isolated single-line cells in order, retaining empty/rejected boxes."""
        from .orientation import vertical_reading
        image = self._engine.load_img(image)
        height, width = image.shape[:2]
        results, crops, indices = [], [], []
        for pos, box in enumerate(boxes):
            x0, y0, x1, y1 = box
            result = dict(text="", confidence=0.0, bbox=tuple(box))
            results.append(result)
            left, top = max(0, floor(x0)), max(0, floor(y0))
            right, bottom = min(width, ceil(x1)), min(height, ceil(y1))
            if right <= left or bottom <= top:
                continue
            crop = _cell_crop(image[top:bottom, left:right])
            if crop is not None:
                if crop.shape[0] > 2.2*crop.shape[1]:
                    with self._lock:
                        local = vertical_reading(self._engine, crop)
                    if local is not None:
                        result.update(local)
                        continue
                indices.append(pos)
                crops.append(crop)
        if crops:
            with self._lock:
                recognized, _ = self._engine.text_rec(crops)
            for pos, (text, confidence) in zip(indices, recognized, strict=True):
                if text.strip() and confidence >= self._engine.text_score:
                    results[pos].update(text=text, confidence=float(confidence))
        return results
