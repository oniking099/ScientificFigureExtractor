"""Locate visible table text before assigning scientific meaning to any column."""
from dataclasses import dataclass, field
from statistics import median

import cv2
import numpy as np
import pymupdf


def union(boxes):
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def runs(projection, gap=0):
    indices = np.flatnonzero(projection)
    return [(int(group[0]), int(group[-1]) + 1)
            for group in np.split(indices, np.flatnonzero(np.diff(indices) > gap + 1) + 1)
            if len(group)]


@dataclass
class Token:
    id: str
    box: tuple
    lines: list = field(default_factory=list)
    hidden: list = field(default_factory=list)
    chars: list = field(default_factory=list)
    ocr: str = ''
    confidence: float = 0
    text: str = ''
    uncertain: bool = False
    evidence: list = field(default_factory=list)
    review: dict = field(default_factory=dict)

    @property
    def native(self):
        return '\n'.join(self.lines)

    @property
    def x(self):
        return (self.box[0]+self.box[2])/2


def image_rows(image):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    mask = cv2.threshold(gray, 0, 1, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    height, width = mask.shape
    horizontal = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((1,max(2,round(width*.45))),np.uint8))
    vertical = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((max(2,round(height*.55)),1),np.uint8))
    mask[cv2.dilate(horizontal | vertical, np.ones((3,3),np.uint8)) != 0] = 0
    # Glyph dimensions control both the row tolerance and intra-cell spaces.
    _, _, components, _ = cv2.connectedComponentsWithStats(mask)
    glyphs = [h for _,_,w,h,area in components[1:]
              if 2 <= h <= height*.20 and w < width*.15 and area >= 4 and h > w*.5]
    if not glyphs:
        return [], [], mask
    glyph = float(median(glyphs))
    bands = runs(np.any(mask,axis=1), round(.15*glyph))
    rows = []
    rules = [int((a+b)/2) for a,b in runs(np.any(horizontal,axis=1))]
    for y0,y1 in bands:
        if y1-y0 < .55*glyph and np.any(mask[y0:y1],axis=0).sum() > .60*width:
            # Broken or sloping rules in scans can survive the horizontal opening.
            rules.append((y0+y1)//2)
            continue
        boxes = []
        for x0,x1 in runs(np.any(mask[y0:y1],axis=0), round(1.45*glyph)):
            ink_y = np.nonzero(mask[y0:y1,x0:x1])[0]
            if len(ink_y) < max(2,.09*glyph):
                continue
            boxes.append((x0,int(y0+ink_y.min()),x1,int(y0+ink_y.max()+1)))
        if boxes:
            rows.append([Token(f't{len(rows)}_{i}',b) for i,b in enumerate(boxes)])
    return rows, sorted(rules), mask


class PageGeometry:
    def __init__(self, bounds, image):
        self.bounds = bounds
        self.h, self.w = image.shape[:2]
        self.sx = self.w / (bounds[2]-bounds[0])
        self.sy = self.h / (bounds[3]-bounds[1])

    def pixels(self, box):
        x0,y0,x1,y1 = box
        a,b = self.bounds[:2]
        return ((x0-a)*self.sx,(y0-b)*self.sy,(x1-a)*self.sx,(y1-b)*self.sy)

    def points(self, box):
        a,b = self.bounds[:2]
        return [a+box[0]/self.sx,b+box[1]/self.sy,a+box[2]/self.sx,b+box[3]/self.sy]


def bind_native(page, geometry, rows):
    if page is None or not rows:
        return
    # Native PDF text is in unrotated coordinates. The crop and raster are in display coordinates.
    rotation = page.rotation_matrix
    clip = pymupdf.Rect(geometry.bounds) * page.derotation_matrix
    blocks = page.get_text('rawdict', clip=clip, flags=0)['blocks']
    tokens = [t for row in rows for t in row]
    for block in blocks:
        for line in block.get('lines', []):
            assigned, hidden = {}, {}
            for span in line['spans']:
                visible = span.get('alpha',255) and span.get('char_flags',24) & 24
                for char in span['chars']:
                    box = geometry.pixels(pymupdf.Rect(char['bbox']) * rotation)
                    x0,y0,x1,y1 = box
                    # A raised exponent belongs to the physical ink cluster it overlaps.
                    overlaps = [(max(0,min(t.box[2],x1)-max(t.box[0],x0)) *
                                 max(0,min(t.box[3],y1)-max(t.box[1],y0)),t) for t in tokens]
                    overlap,token = max(overlaps,key=lambda item:item[0])
                    if overlap <= 0:
                        continue
                    (assigned if visible else hidden).setdefault(token.id,[]).append(char['c'])
                    if visible:
                        token.chars.append((char['c'],box,span.get('font','')))
            for token in tokens:
                if token.id in assigned:
                    text = ''.join(assigned[token.id]).strip()
                    if text:
                        token.lines.append(text)
                if token.id in hidden:
                    token.hidden.append(''.join(hidden[token.id]).strip())


def padded(box, height, width, fraction=.14):
    x0,y0,x1,y1 = box
    pad = max(2,round((y1-y0)*fraction))
    return [max(0,int(x0)-pad),max(0,int(y0)-pad),min(width,int(x1)+pad),min(height,int(y1)+pad)]
