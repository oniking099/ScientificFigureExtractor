"""Read a single upright, printed axis title and its molar unit from the ink.

OCR words can help with long names. Unit prefixes, signs and powers require
glyph evidence. The PDF base fonts used as shape references ship with MuPDF.
"""
from __future__ import annotations

from difflib import SequenceMatcher
from functools import lru_cache
from io import BytesIO
import re
import string

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import pymupdf

from .paper_evidence import _trim


def _feature(image):
    ink = _trim(image)
    h, w = ink.shape
    small = cv2.resize(ink, (20, 28), interpolation=cv2.INTER_AREA).astype(np.float32) / 255
    return small, np.log(w / h)


@lru_cache(maxsize=1)
def _fonts():
    return [ImageFont.truetype(BytesIO(pymupdf.Font(name).buffer), 64)
            for name in ('helv','hebo','heit','hebi','tiro','tibo','tiit','tibi')]


@lru_cache(maxsize=256)
def _references(text, clipped):
    shapes, ratios = [], []
    for font in _fonts():
        canvas = Image.new('L', (160, 125))
        ImageDraw.Draw(canvas).text((16, 0), text, font=font, fill=255)
        ink = _trim(np.asarray(canvas))
        fractions = (.60, .70, .80) if clipped else (1.,)
        for fraction in fractions:
            v, ratio = _feature(ink[:max(1, round(ink.shape[0] * fraction))])
            shapes.append(v)
            ratios.append(ratio)
    return np.stack(shapes), np.array(ratios)


def _match(image, alternatives, *, clipped=False):
    feature, ratio = _feature(image)
    scores = []
    for char in alternatives:
        references, ratios = _references(char, clipped)
        errors = np.abs(references-feature).mean(axis=(1,2)) + .27 * np.abs(ratios-ratio)
        scores.append((float(errors.min()), char))
    return min(scores)


def _merged(glyphs):
    x0 = min(x for x,y,im in glyphs)
    y0 = min(y for x,y,im in glyphs)
    width = max(x+im.shape[1] for x,y,im in glyphs) - x0
    height = max(y+im.shape[0] for x,y,im in glyphs) - y0
    ink = np.zeros((height, width), np.uint8)
    for x,y,im in glyphs:
        area = ink[y-y0:y-y0+im.shape[0], x-x0:x-x0+im.shape[1]]
        np.maximum(area, im, out=area)
    return x0, y0, ink


def _glyphs(gray):
    level, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    _, ids, stats, _ = cv2.connectedComponentsWithStats(binary)
    ink_height = _trim(binary).shape[0] if np.any(binary) else 0
    boxes = []
    for idx, (x,y,w,h,area) in enumerate(stats[1:], 1):
        if area < max(2, ink_height**2 * .0015):
            continue
        mask = ((ids[y:y+h, x:x+w] == idx) * 255).astype(np.uint8)
        # A faint bridge between successive letters can form a single blob.
        # Split only along interior columns without a dark core on either side.
        core = ((gray[y:y+h,x:x+w] < .68*level) & (mask > 0)).any(axis=0)
        cuts = []
        if w > 1.5*h and _match(mask, 'mwMW')[0] > .25:
            gaps = np.flatnonzero(~core)
            for gap in np.split(gaps, np.where(np.diff(gaps) > 1)[0] + 1):
                if len(gap) and gap[0] > .22*h and w-gap[-1] > .22*h:
                    cuts.append(int(gap[-1])+1)
        for a,b in zip([0,*cuts],[*cuts,w]):
            piece = mask[:,a:b]
            yy,xx = np.nonzero(piece)
            if len(xx):
                boxes.append((x+a+xx.min(), y+yy.min(), _trim(piece)))
    boxes.sort(key=lambda g: g[0])
    joined = []
    for x,y,im in boxes:
        if joined:
            a,b,prev = joined[-1]
            overlap = min(x+im.shape[1], a+prev.shape[1]) - max(x,a)
            # Printed i/j, and detached islands within a single scanned glyph.
            if overlap >= .7*min(im.shape[1],prev.shape[1]):
                joined[-1] = _merged([joined[-1], (x,y,im)])
                continue
        joined.append((x,y,im))
    return joined


_SUB = str.maketrans('aeinoprstuvx0123456789', 'ₐₑᵢₙₒₚᵣₛₜᵤᵥₓ₀₁₂₃₄₅₆₇₈₉')


def _read_name(glyphs, engine, bgr, page_no, caption):
    first_y, first_height = glyphs[0][1], glyphs[0][2].shape[0]
    text = ''
    last_end = glyphs[0][0]
    for x,y,im in glyphs:
        score, char = _match(im, string.ascii_letters + string.digits)
        if x-last_end > .32*first_height:
            text += ' '
        last_end = x + im.shape[1]
        if (y >= first_y + .48*first_height and im.shape[0] < .85*first_height
                and len(glyphs) <= 8):
            char = char.lower().translate(_SUB)
        elif char in 'sSoOcC' and im.shape[0] < .85*first_height:
            char = char.lower()
        elif char in '0o' and im.shape[0] >= first_height and not text:
            char = 'O'
        if score > .33:
            return None
        text += char
    if len(glyphs) <= 5:
        return text

    # A word-level reader or the caption must independently support long names.
    # Caption candidates have the same word count and must match the printed line.
    words = re.findall(r"[A-Za-z]+(?:[-'][A-Za-z]+)*", caption or '')
    count = len(text.split())
    candidates = [' '.join(words[i:i+count]) for i in range(len(words)-count+1)]
    def similarity(candidate):
        return SequenceMatcher(None, text.casefold(), candidate.casefold()).ratio()

    if engine is not None and not any(similarity(name) >= .95 for name in candidates):
        result = engine._ocr_page(bgr, page_no)
        candidates += [' '.join(item.text for item in result.items)]
    ratings = [(similarity(candidate), candidate)
               for candidate in candidates if candidate]
    if not ratings:
        return None
    score, name = max(ratings)
    if score < .89:
        return None
    return text[0] + name[1:] if text[0].lower() == name[0].lower() else name


def _exponent(glyphs):
    """Read a raised sign and numeral independently, including faintly joined ink."""
    if len(glyphs) > 2:
        return None
    sign = ''
    digit = glyphs[-1][2]
    if len(glyphs) == 2:
        mark = glyphs[0][2]
        sign = '-' if mark.shape[1] >= 1.6 * mark.shape[0] else '+'
        if _match(mark, sign)[0] > .28:
            return None
    else:
        # A joined minus forms a short, mid-height bar before the numeral.
        h,w = digit.shape
        columns = np.flatnonzero((digit > 0).sum(axis=0) > .24*h)
        cut = int(columns[0]) if len(columns) else 0
        if cut >= .22*h and cut < .6*w:
            bar = digit[:,:cut] > 0
            ys = np.flatnonzero(bar.any(axis=1))
            if (len(ys) <= .25*h and .2*h < ys.mean() < .8*h and
                    bar.any(axis=0).all() and bar.sum(axis=1).max() >= .75*cut):
                sign = '-'
                digit = _trim(digit[:,cut:])
    matches = sorted(_match(digit, char) for char in string.digits)
    if matches[0][0] > .38 or matches[1][0]-matches[0][0] < .04:
        return None
    return sign + matches[0][1]


def _micro_length(glyphs):
    # A serif mu may have two disconnected strokes. Compare the candidate
    # against common descenders before accepting a prefix with a 10⁻⁶ multiplier.
    for count in range(1, min(2, len(glyphs)) + 1):
        _, _, candidate = _merged(glyphs[:count])
        score, char = _match(candidate, 'µ')
        rival, _ = _match(candidate, 'pqgyu')
        if score <= .24 and rival - score >= .06:
            return count
    return 0


def _read_unit(glyphs, opening):
    _, bracket_y, bracket = opening
    em = bracket.shape[0]
    baseline = bracket_y + .80*em
    ink_bottom = max(y+im.shape[0] for _,y,im in glyphs)
    tokens = []
    i = 0
    while i < len(glyphs):
        x,y,im = glyphs[i]
        h,w = im.shape
        center = y + h*.5
        if center < bracket_y + em*.18 and h < .8*em:
            start = i
            while i < len(glyphs):
                _,yy,other = glyphs[i]
                if yy+other.shape[0]*.5 >= bracket_y+em*.18 or other.shape[0] >= .8*em:
                    break
                i += 1
            value = _exponent(glyphs[start:i])
            if value is None:
                return None
            tokens.append('^'+value)
            continue
        if y >= baseline - .28*em and h < .8*em:
            score, value = _match(im, string.digits)
            if y+h == ink_bottom and h < .48*em:
                score, value = min((score, value), _match(im, string.digits, clipped=True))
            if score > .32:
                return None
            tokens.append('_'+value)
            i += 1
            continue
        # A mu descends below neighboring lowercase letters. Serif mu may have
        # two disconnected strokes even after thresholding a high resolution PDF.
        if y+h > baseline+.10*em and y > bracket_y:
            size = _micro_length(glyphs[i:i+2])
            if size:
                tokens.append('µ')
                i += size
                continue

        score, value = _match(im, 'pfnumMkloCOHs10()')
        if score > .32:
            return None
        if value in 'Oo0':
            value = 'o' if h < .72*em else 'O'
        tokens.append(value)
        i += 1
    # Parse all consumed ink; an unread sign/digit may never be supplied by an
    # expected dimension. Keep gas identity and explicit scale in source units.
    raw = ''.join(tokens)
    number = re.match(r'1O(\^[+-]?\d)', raw)
    terms = ['10'+number[1]] if number else []
    if number:
        raw = raw[number.end():]
    amount = re.match(r'(?:[pfnµumMk]?mol)', raw)
    if not amount:
        return None
    terms.append(amount[0])
    raw = raw[amount.end():]
    gas = re.match(r'(?:\((CO_2|H_2O|O_3)\)|(CO_2|H_2O|O_3))', raw)
    if gas:
        terms.append((gas[1] or gas[2]).replace('_',''))
        raw = raw[gas.end():]
    while raw:
        term = re.match(r'(mol|m|s)\^([+-]?\d)', raw)
        if not term:
            return None
        terms.append(term[1]+term[2])
        raw = raw[term.end():]
    return ' '.join(terms)


def read_printed_y(engine, upright_bgr, page_no, caption) -> tuple[str,str] | None:
    """Return a printed title and its explicitly transcribed source molar unit."""
    if upright_bgr is None or not upright_bgr.size:
        return None
    gray = cv2.cvtColor(upright_bgr, cv2.COLOR_BGR2GRAY) if upright_bgr.ndim == 3 else upright_bgr
    glyphs = _glyphs(gray)
    if len(glyphs) < 5:
        return None
    last = glyphs[-1][2]
    score, closing = _match(last, ')]')
    if score > .31:
        return None
    opening = '(' if closing == ')' else '['
    for pos in range(1, len(glyphs)-3):
        x,y,im = glyphs[pos]
        if abs(im.shape[0]-last.shape[0]) > .22*last.shape[0] or _match(im, opening)[0] > .27:
            continue
        unit = _read_unit(glyphs[pos+1:-1], glyphs[pos])
        if unit:
            title = _read_name(glyphs[:pos], engine, upright_bgr[:,:x], page_no, caption)
            if title:
                return title, unit
    return None
