"""Read exterior tick strokes and their adjacent labels on a single bitmap plot."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import replace

import cv2
import numpy as np

from ..detection.caption_detector import TextItem
from ..models.schemas import BBox
from .tick_ocr import parse_tick


def _outward_marks(ink, spine, start, end, depth):
    """Ink must extend continuously from the axis into the label margin."""
    first, last = sorted((round(spine), round(spine + depth)))
    low, high = max(0, int(start - abs(depth))), min(ink.shape[0], int(end + abs(depth)) + 1)
    if first < 0 or last >= ink.shape[1] or low >= high:
        return []
    occupied = np.flatnonzero(ink[low:high, first:last + 1].mean(axis=1) >= .88)
    return [low + (run[0] + run[-1]) / 2
            for run in np.split(occupied, np.flatnonzero(np.diff(occupied) > 1) + 1)
            if 0 < len(run) <= abs(depth)]


def _matched(words, marks, role, font):
    pairs = []
    for item in words:
        center = item.bbox.center.x if role == 'x' else item.bbox.center.y
        nearby = [m for m in marks if abs(center - m) <= .6 * font]
        if len(nearby) == 1:
            pairs.append((item, nearby[0]))
    return [(i, m) for i, m in pairs if sum(other == m for _, other in pairs) == 1]


def measured_tick_rows(image, frame, items):
    """Accept this frame only if both local label bands have matching physical ticks."""
    y_words = [i for i in items if parse_tick(i.text) and
               frame.x1 - .14 * frame.width <= i.bbox.x2 <= frame.x1 + .008 * frame.width and
               frame.y1 - i.bbox.height <= i.bbox.center.y <= frame.y2 + i.bbox.height]
    x_words = [i for i in items if frame.x1 <= i.bbox.center.x <= frame.x2 and
               frame.y2 < i.bbox.center.y <= frame.y2 + .12 * frame.height]
    if len(x_words) < 2 or len(y_words) < 2:
        return None
    font = float(np.median([i.bbox.height for i in y_words]))
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    ink = gray < 160
    depth = max(1, round(.5 * font))
    x_marks = _outward_marks(ink.T, frame.y2, frame.x1, frame.x2, depth)
    y_marks = _outward_marks(ink, frame.x1, frame.y1, frame.y2, -depth)
    xs = _matched(x_words, x_marks, 'x', font)
    ys = _matched(y_words, y_marks, 'y', font)
    if len(xs) < 2 or len(ys) < 2:
        return None
    return xs, ys, y_marks, font


def read_missing_y_labels(image, frame, pairs, marks, font, read):
    """OCR only a printed glyph beside an unmatched tick. Never extrapolate a value."""
    measured = list(pairs)
    left = max(0, int(min(i.bbox.x1 for i, _ in pairs) - .4 * font))
    spine = min(image.shape[1] - 1, round(frame.x1))
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    pad = max(1, round(.4 * font))
    for mark in marks:
        if any(abs(mark - p) <= .6 * font for _, p in measured):
            continue
        # End the text crop at the actual white gap just before the tick stroke.
        gaps = np.flatnonzero(gray[round(mark), left:spine + 1] >= 160)
        if not len(gaps):
            continue
        right = left + int(gaps[-1]) + 1
        top = max(0, int(mark - .8 * font))
        bottom = min(image.shape[0], int(mark + .8 * font) + 1)
        rows, cols = np.nonzero(gray[top:bottom, left:right] < 160)
        if len(cols) < .04 * font ** 2 or cols.min() == 0:
            continue
        x, y = left + int(cols.min()), top + int(rows.min())
        region = image[y:top + int(rows.max()) + 1, x:left + int(cols.max()) + 1]
        bordered = cv2.copyMakeBorder(region, pad, pad, pad, pad, cv2.BORDER_CONSTANT,
                                      value=(255, 255, 255))
        enlarged = cv2.resize(bordered, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        words = read(enlarged).items
        if len(words) != 1 or words[0].confidence < .8:
            continue
        word = words[0]
        number = parse_tick(word.text)
        if not number or number[0] != 'numeric':
            continue
        box = word.bbox
        bbox = BBox(x + box.x1 / 2 - pad, y + box.y1 / 2 - pad,
                    x + box.x2 / 2 - pad, y + box.y2 / 2 - pad)
        if abs(bbox.center.y - mark) <= .6 * font:
            measured.append((TextItem(text=number[2], bbox=bbox, confidence=word.confidence,
                                      source='ocr'), mark))
    return measured


def category_spellings(pairs, page_text):
    """Resolve an OCR zero/letter ambiguity only with a unique printed page spelling."""
    words = Counter(re.findall(r'[^\W_]+', page_text))
    labels, changes = [], []
    for item, mark in pairs:
        raw = item.text
        if (raw not in words and '0' in raw and any(c.isalpha() for c in raw)
                and any(c.isdigit() and c != '0' for c in raw)):
            matches = [w for w in words if w.replace('O', '0') == raw.replace('O', '0')]
            if len(matches) == 1 and words[matches[0]] >= 2:
                changes.append(dict(ocr=raw, printed=matches[0], pixel=float(mark)))
                item = replace(item, text=matches[0])
        labels.append((item, mark))
    return labels, changes
