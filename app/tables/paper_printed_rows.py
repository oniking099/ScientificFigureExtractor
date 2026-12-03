"""Printed mean/error rows with column positions recovered from the embedded PDF."""
from dataclasses import dataclass
import re

import pymupdf

from app.io.paper_sheet import metric_heading


@dataclass
class PrintedRow:
    label: str
    unit: str
    y: float
    entries: list


def box_key(page, box):
    return f"p{page}:" + ",".join(f"{v:.2f}" for v in box)


def printed_rows(project, target):
    payload = project.rendered_pdf_bytes or project.source_document_bytes
    if not payload:
        return [], []
    with pymupdf.open(stream=payload, filetype="pdf") as pdf:
        page = pdf[target.page_no - 1]
        words = page.get_text("words", clip=pymupdf.Rect(target.bbox_pt))
    anchors = [w for w in words if w[4] == "±"]
    rows = []
    headers = []
    while anchors:
        first = min(anchors, key=lambda w: w[1])
        tolerance = .45 * (first[3] - first[1])
        line = sorted((w for w in words if abs(w[3] - first[3]) <= tolerance), key=lambda w: w[0])
        anchors = [w for w in anchors if w not in line]
        entries = []
        start = None
        for i, w in enumerate(line[1:-1], 1):
            if w[4] != "±":
                continue
            left, right = line[i-1], line[i+1]
            number = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)"
            error = re.fullmatch(f"({number})[a-z*]*", right[4], re.I)
            if not error or not re.fullmatch(number, left[4]):
                continue
            if start is None:
                start = i - 1
            box = (left[0], min(left[1],right[1]), right[2], max(left[3],right[3]))
            entries.append((float(left[4]), float(error[1]), box))
        if not entries or not start:
            continue
        label, unit = metric_heading(" ".join(w[4] for w in line[:start]))
        if label and len(label) <= 90:
            rows.append(PrintedRow(label, unit, first[1], entries))
    if rows:
        header_words = [w for w in words if w[3] <= rows[0].y]
        by_line = {}
        for w in header_words:
            by_line.setdefault((w[5],w[6]), []).append(w)
        for items in by_line.values():
            items.sort(key=lambda w:w[0])
            box = (min(w[0] for w in items), min(w[1] for w in items),
                   max(w[2] for w in items), max(w[3] for w in items))
            headers.append((items[0][0],items[0][1]," ".join(w[4] for w in items),box_key(target.page_no,box)))
    return rows, headers


def printed_conditions(headers, row, *, sources=False):
    """A full leaf sequence and a repeating group width establish column membership."""
    xs = [b[0] for _,_,b in row.entries]
    if len(xs) < 2:
        return []
    gap = min(b-a for a,b in zip(xs,xs[1:]))
    levels = []
    for y in sorted({round(h[1]) for h in headers}, reverse=True):
        fields = sorted((x,key if sources else text) for x,top,text,key in headers if round(top)==y and x >= xs[0]-gap*.25)
        indices = [min(range(len(xs)), key=lambda i: abs(xs[i]-x)) for x,_ in fields]
        if not fields or any(abs(xs[i]-x)>gap*.25 for i,(x,_) in zip(indices,fields)):
            continue
        if not levels and indices == list(range(len(xs))):
            levels.append([text for _,text in fields])
        elif levels and len(fields)>1 and indices[0]==0:
            ends = indices[1:] + [len(xs)]
            if len(set(b-a for a,b in zip(indices,ends)))==1 and ends[0]>1:
                levels.append([text for (_,text),a,b in zip(fields,indices,ends) for _ in range(b-a)])
                break
    if sources:
        return list(zip(levels[1], levels[0])) if len(levels)==2 else []
    return [[("组别", levels[1][i]), ("treatment", levels[0][i])] for i in range(len(xs))] if len(levels)==2 else []
