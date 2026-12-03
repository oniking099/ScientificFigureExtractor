"""Recover native PDF cells when each measurement is typeset as one text line."""
import re
from statistics import median


def _labelled_measurement_grid(rows, measurement):
    """Read a run of named measures under aligned, possibly grouped headers."""
    ordered = [sorted(row) for row in rows]
    first = next((i for i, row in enumerate(ordered) if len(row) >= 3
                  and any(ch.isalpha() for ch in row[0][4]) and not measurement.match(row[0][4])
                  and all(measurement.match(v[4]) for v in row[1:])), None)
    if not first:
        return None
    count = len(ordered[first])
    end = first
    while end < len(ordered):
        row = ordered[end]
        if len(row) != count or measurement.match(row[0][4]) or not all(
                measurement.match(v[4]) for v in row[1:]):
            break
        end += 1
    if end - first < 2 or any(not re.match(
            r'^(?:level of significance|significance|notes?\b|注[：:]|[*†‡])',
            ' '.join(v[4] for v in row), re.I) for row in ordered[end:]):
        return None
    data = ordered[first:end]
    columns = list(zip(*data))
    cuts = []
    for left, right in zip(columns, columns[1:]):
        l_edge, r_edge = max(v[1] for v in left), min(v[0] for v in right)
        if l_edge >= r_edge:
            return None
        cuts.append((l_edge + r_edge) / 2)
    levels = []
    for row in reversed(ordered[:first]):
        cells = {}
        for x1, x2, _, _, text in row:
            col = sum(x1 >= cut for cut in cuts)
            if col in cells or any(x1 < cut < x2 for cut in cuts):
                break
            cells[col] = text
        else:
            if not levels and set(range(1, count)) <= cells.keys():
                levels.append(cells)
                continue
            if levels and 1 in cells and 0 not in cells:
                # A spanning parent heading starts at its first child column.
                starts = sorted(cells)
                groups = [tuple(levels[0][i] for i in range(a, b))
                          for a, b in zip(starts, starts[1:] + [count])]
                if len(set(groups)) == 1:
                    levels.append({i: cells[max(a for a in starts if a <= i)]
                                   for i in range(1, count)})
                    continue
        break
    if not levels:
        return None
    caption = ' '.join(v[4] for row in ordered[:first - len(levels)] for v in row)
    stat = re.search(r'\bmean\s*±\s*(?:1\s*)?(SEM|SE|SD)\b', caption, re.I)
    headers = [' '.join(level[i] for level in reversed(levels) if i in level)
               for i in range(count)]
    if stat:
        for i in range(1, count):
            headers[i] += f' (mean ± {stat[1].upper()})'
    cells = [dict(row=0, col=c, text=text) for c, text in enumerate(headers)]
    for r, row in enumerate(data, 1):
        for c, (x1, x2, y, _, text) in enumerate(row):
            cells.append(dict(row=r, col=c, text=text, x=(x1+x2)/2, y=y))
    return cells, 1


def measurement_grid(page, bounds):
    lines = []
    try:
        blocks = page.get_text("dict", clip=bounds, flags=0)["blocks"]
    except (AttributeError, TypeError, KeyError, ValueError):
        return None
    for block in blocks:
        for line in block.get("lines", []):
            text = "".join(s["text"] for s in line["spans"]).strip()
            if text:
                x1,y1,x2,y2 = line["bbox"]
                lines.append((x1,x2,(y1+y2)/2,y2-y1,text))
    if not lines:
        return None
    rows = []
    tolerance = .35 * median(l[3] for l in lines)
    for line in sorted(lines, key=lambda l: l[2]):
        if not rows or line[2] - rows[-1][0][2] > tolerance:
            rows.append([])
        rows[-1].append(line)
    measurement = re.compile(r"^[+−-]?\d[\d.,]*\s*±\s*\d")
    labelled = _labelled_measurement_grid(rows, measurement)
    if labelled is not None:
        return labelled
    first = next((i for i,row in enumerate(rows) if all(measurement.match(l[4]) for l in row)), None)
    if first is None or first == 0:
        return None
    data = rows[first:]
    ncols = len(data[0])
    if len(data) < 2 or any(len(r) != ncols or not all(measurement.match(l[4]) for l in r) for r in data):
        return None
    for row in rows:
        row.sort()
    columns = list(zip(*data))
    cuts = []
    for left,right in zip(columns,columns[1:]):
        end = max(l[1] for l in left)
        start = min(l[0] for l in right)
        if end >= start:
            return None
        cuts.append((end+start)/2)
    cells = []
    for r,row in enumerate(rows):
        used = set()
        for x1,x2,y,_,text in row:
            col = sum(x1 >= cut for cut in cuts)
            if col in used or any(x1 < cut < x2 for cut in cuts):
                return None
            used.add(col)
            cells.append(dict(row=r,col=col,x=(x1+x2)/2,y=y,text=text))
    return cells,first
