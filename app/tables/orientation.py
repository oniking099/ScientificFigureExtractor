"""Reading direction and reversible right-angle transforms for table crops."""
from collections import Counter
from math import atan2, pi

import cv2
import numpy as np
import pymupdf


def orient_box(box, width, height, turns):
    """Rotate an edge-coordinate rectangle CCW; pixel centers need no offset."""
    x, y, X, Y = box
    return ((x,y,X,Y), (y,width-X,Y,width-x),
            (width-X,height-Y,width-x,height-y), (height-Y,x,height-y,X))[turns % 4]


def native_turns(page, bounds):
    if page is None:
        return None, []
    rect = pymupdf.Rect(bounds)
    blocks = page.get_text("dict", clip=rect*page.derotation_matrix, flags=0)["blocks"]
    votes, vertical = Counter(), []
    for block in blocks:
        for line in block.get("lines", ()):
            printed = "".join(s["text"] for s in line["spans"]
                              if s.get("alpha",255) and s.get("char_flags",24) & 24)
            if len(printed.strip()) < 2:
                continue
            dx, dy = line.get("dir",(1,0))
            angle = atan2(dy,dx)*2/pi + page.rotation/90
            k = round(angle)
            if abs(angle-k) > .13:
                continue
            votes[k % 4] += 1
            vertical.append((k % 4, tuple(pymupdf.Rect(line["bbox"])*page.rotation_matrix)))
    if not votes:
        return None, []
    k, count = votes.most_common(1)[0]
    if count < 3 or count < sum(votes.values())*.75:
        return None, []
    return k, [box for direction,box in vertical if (direction-k) % 2]


def raster_turns(engine, image):
    """One detection pass, then an orientation vote over at most 12 long words."""
    boxes, _ = engine(image, use_rec=False, use_cls=False)
    groups = [[], []]
    for quad in boxes or ():
        xy = np.array(quad)
        x,y = np.floor(xy.min(axis=0)).astype(int)
        X,Y = np.ceil(xy.max(axis=0)).astype(int)
        w,h = X-x,Y-y
        if min(w,h) > 0 and max(w,h) >= 2*min(w,h):
            groups[int(h>w)].append((int(x),int(y),int(X),int(Y)))
    axis = int(len(groups[1]) > len(groups[0]))
    lines = groups[axis]
    if len(lines) < 3 or len(lines) < .70*sum(map(len,groups)):
        return None, []
    def aspect(box):
        w,h = box[2]-box[0],box[3]-box[1]
        return max(w,h)/min(w,h)
    crops = [np.ascontiguousarray(np.rot90(image[y:Y,x:X],axis)) for x,y,X,Y
             in sorted(lines,key=aspect,reverse=True)[:12]]
    _, labels, _ = engine.text_cls(crops)
    votes = Counter(label for label,prob in labels if prob >= .85)
    if not votes:
        return None, []
    label,count = votes.most_common(1)[0]
    if count < max(3,.6*len(crops)) or count < .8*sum(votes.values()):
        return None, []
    return (axis + (2 if label == "180" else 0)) % 4, groups[1-axis]


def vertical_reading(engine, crop):
    """Return a direction only for vertical multi-glyph crops with two supporting readings."""
    h,w = crop.shape[:2]
    if h < 2.2*w:
        return None
    gray = cv2.cvtColor(crop,cv2.COLOR_BGR2GRAY)
    binary = cv2.threshold(gray,0,255,cv2.THRESH_BINARY_INV|cv2.THRESH_OTSU)[1]
    x,y,w,h = cv2.boundingRect(binary)
    if not w or h < 2.2*w:
        return None
    # A previous word crop may be padded according to its length. Evaluate
    # glyphs relative to their actual short side before the orientation vote.
    pad = max(1,round(.12*w))
    crop = cv2.copyMakeBorder(crop[y:y+h,x:x+w],pad,pad,pad,pad,
                              cv2.BORDER_CONSTANT,value=(255,255,255))
    binary = binary[y:y+h,x:x+w]
    _,_,stats,_ = cv2.connectedComponentsWithStats(binary)
    bodies = [s for s in stats[1:] if s[4] >= .025*w*w and s[3] >= .15*w]
    if len(bodies)<2 or max(s[1] for s in bodies)-min(s[1] for s in bodies)<.8*w:
        return None
    candidates = [np.ascontiguousarray(np.rot90(crop,k)) for k in (1,3)]
    _, labels, _ = engine.text_cls(candidates)
    readings, _ = engine.text_rec(candidates)
    for i,(text,score) in enumerate(readings):
        if (len(text.strip()) >= 2 and score >= .85 and labels[i][0]=="0" and
                labels[i][1] >= .90 and (labels[1-i][0]=="180" or
                score >= readings[1-i][1]+.14)):
            return dict(text=text,confidence=float(score),quarter_turns=(1,3)[i])
    return dict(text="",confidence=0.0,orientation_uncertain=True)


def merge_vertical_tokens(rows, boxes):
    """Reunite glyph bands of a detected vertical word in the same source region."""
    from .source_geometry import Token
    for box in boxes:
        x,y,X,Y = box
        if Y-y < 2*(X-x):
            continue
        source = [(row,t) for row in rows for t in row if
                  x <= t.x <= X and y <= (t.box[1]+t.box[3])/2 <= Y and
                  min(t.box[2],X)-max(t.box[0],x) >= .75*(t.box[2]-t.box[0])]
        if len(source)<2:
            continue
        center = (y+Y)/2
        owner = min(source,key=lambda item:abs((item[1].box[1]+item[1].box[3])/2-center))[0]
        for row,t in source:
            row.remove(t)
        token = Token(source[0][1].id,tuple(int(v) for v in box))
        owner.append(token)
        owner.sort(key=lambda t:t.x)
    return [row for row in rows if row]
