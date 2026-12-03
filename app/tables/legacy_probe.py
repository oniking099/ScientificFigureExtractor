"""The chart recovery probe uses the original word/grid criteria in isolation."""
from .cell_detector import _is_numeric
from .measurement_grid import measurement_grid
from .scanned_table import restore_scanned_table


def _header_rows(cells):
    count = 1
    for row in range(1, min(max(c['row'] for c in cells), 4) + 1):
        texts = [c['text'] for c in cells if c['row'] == row and c['text']]
        if not texts or sum(_is_numeric(t) for t in texts) / len(texts) > .5:
            break
        count = row + 1
    return count


def _word_grid(words):
    rows, centers = [], []
    for word in sorted(words, key=lambda w: (w[1] + w[3]) / 2):
        y = (word[1] + word[3]) / 2
        if rows and abs(y - (rows[-1][-1][1] + rows[-1][-1][3]) / 2) <= 3.5:
            rows[-1].append(word)
        else:
            rows.append([word])
    for word in sorted(words, key=lambda w: (w[0] + w[2]) / 2):
        x = (word[0] + word[2]) / 2
        if centers and x - centers[-1] <= 10.0:
            centers[-1] = (centers[-1] + x) / 2
        else:
            centers.append(x)
    groups = {}
    for row, words_in_row in enumerate(rows):
        for word in words_in_row:
            x = (word[0] + word[2]) / 2
            col = min(range(len(centers)), key=lambda i: abs(centers[i] - x))
            groups.setdefault((row, col), []).append(word)
    return [dict(row=r, col=c, text=' '.join(w[4] for w in sorted(ws, key=lambda w:w[0])).strip(),
                 x=float(centers[c]), y=float((ws[0][1] + ws[0][3])/2))
            for (r,c),ws in sorted(groups.items())]


def probe_chart_table(engine, target):
    """Return the old table evidence for a chart lacking both axes and points."""
    doc = getattr(engine.document, '_doc', None)
    if doc is None:
        return None
    page = doc[target.page_no - 1]
    native = measurement_grid(page, target.bbox_pt)
    if native:
        return native
    x0,y0,x1,y1 = target.bbox_pt
    words = [w for w in page.get_text('words') if x0-2 <= (w[0]+w[2])/2 <= x1+2
             and y0-2 <= (w[1]+w[3])/2 <= y1+2]
    if len(words) >= 4:
        cells = _word_grid(words)
    else:
        from app.workbench.engine import _items_to_text
        image = engine.get_analysis_image(target)
        if image is None:
            return None
        items = _items_to_text(engine._ocr_page(image, target.page_no))
        words = [(i.text or '', (i.bbox.x1+i.bbox.x2)/2, (i.bbox.y1+i.bbox.y2)/2) for i in items]
        cells = restore_scanned_table(image, words) if words else []
        if len(cells) < 4:
            return None
    return cells, _header_rows(cells)
