"""Read physical table cells independently from printed PDF glyphs and crop pixels."""
import re
import unicodedata

import cv2
import numpy as np
import pymupdf

from .numeric_export import parse_measurement_value
from .source_geometry import padded, runs


def numbers(text):
    parts = text.strip().split('±')
    if len(parts) > 2 or any(not part.strip() for part in parts):
        return None
    try:
        values = tuple(parse_measurement_value(part.strip()) for part in parts)
    except (ValueError, OverflowError):
        return None
    return values if all(value is not None for value in values) else None


def normalized(text):
    text = unicodedata.normalize('NFKC', text).replace('μ','u').replace('−','-')
    return re.sub(r'\s+', '', text)


def same_reading(a,b):
    if not a or not b:
        return False
    pair = numbers(a)
    return (pair is not None and pair == numbers(b)) or normalized(a) == normalized(b)


def numbered_caption(page, bounds, figure_no, supplied):
    pattern = re.compile(r'^\s*(?:Table|Tab\.?|表)\s*(S?\d+[a-z]?)\b',re.I)
    number = pattern.match(figure_no or '')
    candidates = []
    if page is not None:
        for block in page.get_text('blocks', flags=0):
            text = str(block[4]).strip()
            found = pattern.match(text)
            if not found or (number and found[1].casefold() != number[1].casefold()):
                continue
            x0,y0,x1,y1 = pymupdf.Rect(block[:4]) * page.rotation_matrix
            if min(x1,bounds[2]) <= max(x0,bounds[0]):
                continue
            gap = max(0, bounds[1]-y1, y0-bounds[3])
            # A whole adjacent caption block may be inside the crop.
            if gap < max(4*(y1-y0), .24*page.rect.height):
                candidates.append((gap,text))
    if candidates:
        return min(candidates,key=lambda c:c[0])[1]
    supplied_number = pattern.match(supplied or '')
    if supplied_number and (not number or number[1].casefold() == supplied_number[1].casefold()):
        return supplied
    return ''


def _without_pdf_text(page, geometry):
    """Render the same crop with printed text removed, retaining all image/line art.

    A hidden text layer or an overlaid raster cannot validate conflicting OCR.
    """
    if page is None:
        return None
    try:
        with pymupdf.open() as copy:
            copy.insert_pdf(page.parent, from_page=page.number, to_page=page.number)
            copy_page = copy[0]
            clip = pymupdf.Rect(geometry.bounds)
            copy_page.add_redact_annot(clip * copy_page.derotation_matrix, fill=False)
            copy_page.apply_redactions(images=0, graphics=0, text=0)
            pix = copy_page.get_pixmap(dpi=round(geometry.sx*72),clip=clip,
                                       colorspace=pymupdf.csGRAY,alpha=False)
            residual = np.frombuffer(pix.samples,np.uint8).reshape(pix.height,pix.width)
            return cv2.resize(residual,(geometry.w,geometry.h),interpolation=cv2.INTER_NEAREST)
    except (RuntimeError,ValueError,AttributeError):
        return None


def mark_shape(mask, box):
    """Independently identify a horizontal dash or repeated star silhouettes."""
    x,y,X,Y = box
    crop = mask[y:Y,x:X]
    contours = cv2.findContours(crop,cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)[0]
    if len(contours) == 1 and X-x >= 3*(Y-y) and crop.mean() > .72:
        return '–'
    if not 1 <= len(contours) <= 5:
        return ''
    for contour in contours:
        _,_,w,h = cv2.boundingRect(contour)
        if not (.65*h <= w <= 1.4*h and min(w,h) >= 5):
            return ''
        polygon = cv2.approxPolyDP(contour,.028*cv2.arcLength(contour,True),True)
        hull = cv2.convexHull(contour,returnPoints=False)
        defects = cv2.convexityDefects(contour,hull) if len(hull) > 3 else None
        if len(polygon) < 8 or defects is None or sum(d[0][3]/256 > .10*h for d in defects) < 4:
            return ''
    return '*'*len(contours)


def read_tokens(image,page,geometry,rows,mask,ocr):
    tokens = [t for row in rows for t in row]
    boxes, owners = [], []
    for t in tokens:
        x,y,X,Y = t.box
        local = mask[y:Y,x:X]
        parts = runs(local.any(axis=1))
        # Exponents and dotted letters can create tiny detached bands; split
        # only when both lines independently have text-sized bodies.
        multiline = (len(parts) > 1 and all(b-a > .29*(Y-y) for a,b in parts))
        parts = parts if multiline else [(0,Y-y)]
        for a,b in parts:
            boxes.append([x,y+a,X,y+b] if multiline else
                         padded((x,y+a,X,y+b),geometry.h,geometry.w,.12))
            owners.append(t)
    readings = ocr.read_cells(image,boxes) if ocr else []
    for t,result in zip(owners,readings):
        text = result['text']
        t.ocr = (t.ocr+'\n'+text).strip()
        t.evidence.append(dict(source='ocr',text=text,confidence=result['confidence']))
        t.confidence = min(t.confidence or 1,result['confidence'])
    incomplete = set()
    for t in tokens:
        if not t.chars:
            continue
        x,y,X,Y = t.box
        leftover = mask[y:Y,x:X].copy()
        for _,(a,b,c,d),_ in t.chars:
            leftover[max(0,int(b)-y-1):max(0,int(np.ceil(d))-y+2),
                     max(0,int(a)-x-1):max(0,int(np.ceil(c))-x+2)] = 0
        if leftover.sum() > .06*max(1,mask[y:Y,x:X].sum()):
            incomplete.add(t.id)
    conflicts = [t for t in tokens if t.id in incomplete or not same_reading(t.native,t.ocr)]
    # Re-read with an independently detected line box. This also supplies the
    # second reading for raster-only and mixed-source cells.
    detected = ocr.detect(image) if ocr and conflicts else []
    residual = _without_pdf_text(page,geometry) if any(t.native for t in conflicts) else None
    for t in tokens:
        t.text = t.native or t.ocr
        if same_reading(t.native,t.ocr) and t.id not in incomplete:
            continue
        x,y,X,Y = t.box
        pieces = []
        for item in detected:
            a,b,c,d = item['bbox']
            if x-1 <= (a+c)/2 <= X+1 and y-1 <= (b+d)/2 <= Y+1:
                pieces.append(item)
        alternative = ' '.join(i['text'] for i in sorted(pieces,key=lambda v:(v['bbox'][1],v['bbox'][0])))
        if alternative:
            t.evidence.append(dict(source='ocr_detection',text=alternative))
        if not t.text:
            t.text = alternative
        if t.native:
            # When all visible ink is produced by native text operators the PDF
            # provides a direct reading, even for an OCR-confusable identifier.
            printed = False
            if residual is not None:
                ink = mask[y:Y,x:X].astype(bool)
                printed = bool(ink.any() and (residual[y:Y,x:X][ink] > 175).mean() > .93)
            if same_reading(t.native,alternative) and t.id not in incomplete:
                continue
            if printed and t.id not in incomplete and not any(numbers(v) and numbers(t.native) and numbers(v) != numbers(t.native)
                                   for v in (alternative,t.ocr)):
                t.evidence.append(dict(source='visible_pdf_text'))
                continue
            if (alternative and same_reading(t.ocr,alternative) and not printed
                    and (t.id not in incomplete or not same_reading(t.native,t.ocr))):
                t.text = t.ocr
            else:
                t.uncertain = True
        else:
            t.uncertain = not same_reading(t.ocr,alternative)
            hidden = ' '.join(t.hidden).strip()
            if hidden:
                t.evidence.append(dict(source='embedded_ocr',text=hidden))
                if any(normalized(hidden)==normalized(v) for v in (t.ocr,alternative)):
                    t.text,t.uncertain = hidden,False


def _glyph_runs(mask,box):
    x,y,X,Y = box
    boxes = []
    for a,b in runs(mask[y:Y,x:X].any(axis=0)):
        ink = np.nonzero(mask[y:Y,x+a:x+b])[0]
        boxes.append((x+a,int(y+ink.min()),x+b,int(y+ink.max()+1)))
    return boxes


def _is_times(mask,box):
    x,y,X,Y = box
    h,w = Y-y,X-x
    if min(h,w)<6 or abs(h-w)>.10*max(h,w):
        return False
    ys,xs = np.nonzero(mask[y:Y,x:X])
    a,b = ys/(h-1),xs/(w-1)
    delta = np.minimum(np.abs(a-b),np.abs(a+b-1))
    return np.quantile(delta,.97)<.14 and all(np.any(
        (np.abs(a-ya)<.15)&(np.abs(b-xa)<.15)) for ya,xa in ((0,0),(0,1),(1,0),(1,1)))


def check_raster_labels(image,mask,tokens,ocr):
    """Check typographic information systematically omitted by line recognizers."""
    if not ocr:
        return
    for t in tokens:
        if t.native or '±' in t.text:
            continue
        glyphs = _glyph_runs(mask,t.box)
        if not glyphs:
            continue
        x,y,X,Y = t.box
        if (re.fullmatch(r'\(.*\)',t.text) and t.uncertain and len(glyphs)>=4):
            small = glyphs[1:-1]
            height = Y-y
            upper = [v for v in small if v[3]<y+.57*height]
            lower = [v for v in small if v[1]>y+.43*height]
            # Check two lowered/raised groups as well as an actual pixel read.
            # Extra groups, as in per mille, fail this topology.
            if (upper and lower and max(v[2] for v in upper)<min(v[0] for v in lower)
                    and len(small)<=4):
                patch = image[y:Y,x:X]
                closed = cv2.morphologyEx(patch,cv2.MORPH_CLOSE,np.ones((2,2),np.uint8))
                alternate = ocr.read_cells(closed,[[0,0,X-x,Y-y]])[0]
                t.evidence.append(dict(source='unit_crop',text=alternate['text']))
                if alternate['text']=='(%)':
                    t.text,t.uncertain = '(%)',False
        # A math times sign has two equal diagonal strokes. Letter x alone is
        # insufficient evidence, especially in an identifier.
        crosses = [b for b in glyphs if _is_times(mask,b)]
        if len(crosses)==1 and re.search(r'(?<=\d)\s*[xX]$|\s+[xX]\s+',t.text):
            t.text = re.sub(r'(?<=\d)\s*[xX]$|\s+[xX]\s+','×',t.text)
            t.evidence.append(dict(source='diagonal_cross',bbox=list(crosses[0])))
        # Check a physically detached, lowered suffix independently of its base.
        if len(glyphs)<2 or not re.search(r'[a-z]',t.text,re.I):
            continue
        a,b,c,d = glyphs[-1]
        h = Y-y
        for aa,bb,cc,dd in reversed(glyphs[:-1]):
            # Scanned subscripts often break into two narrow ink fragments.
            if a-cc>.12*h or bb<y+.45*h or dd-bb>.6*h:
                break
            a,b,d = aa,min(bb,b),max(dd,d)
        if not (d-b < .6*h and b > y+.49*h and d > y+.87*h and
                any(v[3]-v[1]>.58*h for v in glyphs[:-1])):
            continue
        # A trailing decimal point or comma is not a subscript.
        if c-a < .14*h or d-b<.25*h:
            continue
        gaps = [i for i in range(1,len(glyphs)) if glyphs[i][0]-glyphs[i-1][2] > .32*h]
        start = glyphs[gaps[-1]][0] if gaps else x
        if start>=a:
            continue
        patch = image[y:Y,start:X]
        boxes = [[0,0,a-start,Y-y],[a-start,b-y,c-start,d-y]]
        base,suffix = ocr.read_cells(patch,boxes)
        enlarged = cv2.resize(patch,None,fx=2,fy=2,interpolation=cv2.INTER_CUBIC)
        repeat = ocr.read_cells(enlarged,[[2*i for i in box] for box in boxes])
        t.evidence.append(dict(source='base_and_subscript',text=base['text']+' '+suffix['text'],
                               repeat=[r['text'] for r in repeat]))
        if (not base['text'] or not re.fullmatch(r'\d+',suffix['text']) or
                suffix['confidence']<.65 or repeat[1]['text']!=suffix['text'] or
                repeat[0]['text']!=base['text']):
            t.uncertain = True
            continue
        base_text = base['text']
        alternatives = [e['text'] for e in t.evidence if e['source']=='ocr_detection']
        # A round capital O and a narrow printed zero are commonly conflated in
        # isolation. Retain O only when both whole-label readings contain O and
        # the isolated character is at least as wide as its letter body.
        bx,by,bX,bY = cv2.boundingRect(mask[y:Y,start:a])
        if (base_text=='0' and bX>=bY and re.search(r'O[a-z0-9₀-₉]?$',t.text) and
                any(re.search(r'O[a-z0-9₀-₉]?$',v) for v in alternatives)):
            base_text = 'O'
        found = re.search(re.escape(base_text)+r'[a-z0-9₀-₉]?$',t.text,re.I)
        if not found:
            t.uncertain = True
            continue
        # Resolve the leading label independently; a corrected suffix is not
        # permission to clear a separate conflict in the prefix.
        prefix = t.text[:found.start()]
        corroborated = any(normalized(v).casefold().startswith(normalized(prefix).casefold())
                           for v in alternatives)
        t.text = prefix+base_text+suffix['text'].translate(str.maketrans('0123456789','₀₁₂₃₄₅₆₇₈₉'))
        t.uncertain = not corroborated
