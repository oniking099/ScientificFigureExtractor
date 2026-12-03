"""Paper workbook notes tied to the embedded source and to individual observations."""
import re

from ..core.task_feedback import check_stop
from ..semantics.significance_parser import classify_significance


_COUNTS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
           "nine", "ten", "eleven", "twelve")


def _plot_replication(pdf, caption, count):
    """Require a caption count and a unique, matching methods statement about treatment plots."""
    count = int(count)
    token = str(count) + (f"|{_COUNTS[count]}" if count < len(_COUNTS) else "")
    # An explicit figure-level unit takes precedence over a paper-wide design count.
    non_plot = r"(?:leaves|leaf samples?|trees?|plants?|pots?|chambers?|individuals?|subjects?)"
    if re.search(rf"\bn\s*[=¼＝]\s*{count}\s+(?:individual\s+)?{non_plot}\b|"
                 rf"\b{non_plot}\s*[(,]?\s*n\s*[=¼＝]\s*{count}\b", caption, re.I):
        return None
    study = re.search(r"\b(?:the|at)\s+([A-Z][\w-]+(?:\s+[A-Z][\w-]+){0,3})\s+experiment\b", caption)
    if not study and not re.search(r"replicate(?:d)? plots?|plots? per treatment", caption, re.I):
        return None
    matches = []
    for i, page in enumerate(pdf):
        check_stop()
        text = " ".join(page.get_text().split())
        method = re.search(r"materials and methods|experimental design|study design|site description", text, re.I)
        if not method:
            continue
        pattern = rf"\b(?:{token})\s+(?:replicate(?:d)?\s+)?plots?\s+(?:each receiving|per treatment|for each treatment)\b"
        for hit in re.finditer(pattern, text[method.start():], re.I):
            start = method.start() + hit.start()
            end = text.find(".", start)
            sentence = text[text.rfind(".", method.start(), start) + 1:end+1 if end >= 0 else len(text)].strip()
            # If the caption names a particular experiment, bind the methods to it.
            if study and study[1].casefold() not in text[method.start():start].casefold():
                continue
            matches.append((i + 1, sentence or hit[0]))
    return matches[0] if len(matches) == 1 else None


def _bar_labels(target, page):
    """Accept an isolated glyph only over the measured body of a unique native bar."""
    import pymupdf as fitz
    transform = target.transform
    if not transform or page.rotation:
        return {}
    clip = fitz.Rect(transform.clip_pt or transform.bbox_pt) & page.rect
    if clip.is_empty:
        return {}
    words = [w for w in page.get_text("words", clip=clip)
             if classify_significance(w[4]) is not None]
    if not words:
        return {}
    bodies = {tuple(item[1]) for d in page.get_drawings() for item in d.get("items", [])
              if item[0] == "re" and item[1].width > 0 and item[1].height >= item[1].width}
    owners = {}
    for panel in target.panels:
        for series in panel.series:
            if series.series_id in target.confirmed_excluded_series_ids:
                continue
            for p in series.points:
                body = p.extra.get("bar_body_bbox_pt")
                if body:
                    px, py = transform.analysis_to_page(p.pixel_x, p.pixel_y)
                else:
                    # Manual clicks are relative to the actual raster clipped at the page edge.
                    px = clip.x0 + p.pixel_x / transform.scale
                    py = clip.y0 + p.pixel_y / transform.scale
                possible = [b for b in ([tuple(body)] if body else bodies)
                            if abs((b[0]+b[2])/2-px) <= .35*(b[2]-b[0])
                            and abs(b[1]-py) <= .4*(b[2]-b[0])]
                if len(possible) == 1:
                    owners.setdefault(possible[0], []).append(p.point_id)
    marked = {}
    for x0, y0, x1, y1, label, *_ in words:
        x = (x0+x1)/2
        options = [ids for (left, top, right, _), ids in owners.items()
                   if left < x < right and -.15*(y1-y0) <= top-y1 <= 2.5*(y1-y0)]
        if len(options) == 1 and len(options[0]) == 1:
            marked.setdefault(options[0][0], []).append(
                f"原图标记={label}\n来源=PDF 第 {target.page_no} 页，文字框 "
                f"({x0:.2f}, {y0:.2f}, {x1:.2f}, {y1:.2f}) pt")
    return {key: entries[0] for key, entries in marked.items() if len(entries) == 1}


def paper_evidence(project):
    import pymupdf as fitz
    targets = [t for t in project.targets if t.panels and t.caption and not t.merged_into]
    if not targets:
        return "", {}
    pdf = None
    payload = project.source_document_bytes
    notes, marks = [], {}
    try:
        if payload and payload.startswith(b"%PDF"):
            pdf = fitz.open(stream=payload, filetype="pdf")
        seen_captions = set()
        for target in targets:
            check_stop()
            caption = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "�", " ".join(target.caption.split()))
            if not re.search(r"\b(?:medians?|means?|SEM|SE|SD|standard errors?|standard deviations?|Tukey)\b",
                             caption.replace("þ", "+"), re.I):
                continue
            key = (target.figure_no, target.page_no, caption)
            if key not in seen_captions:
                summary = f"{target.figure_no} · 第 {target.page_no} 页图注\n{caption}"
                count = re.search(r"\bn\s*[=¼＝]\s*(\d+)\b", caption, re.I)
                if count and pdf:
                    method = _plot_replication(pdf, caption, count[1])
                    if method:
                        source = re.sub(r"[\x00-\x1f]", "�", method[1])
                        summary += f"\n重复单位：n = {count[1]} plots。第 {method[0]} 页方法原文：{source}"
                notes.append(summary)
                seen_captions.add(key)
            if (pdf and 1 <= target.page_no <= len(pdf)
                    and re.search(r"letters?|signi[fﬁ]|Tukey|p\s*[<≤]", caption, re.I)):
                marks.update(_bar_labels(target, pdf[target.page_no-1]))
    except (fitz.FileDataError, RuntimeError):
        # Source evidence is optional for export. No labels are invented on an unreadable page.
        pass
    finally:
        if pdf is not None:
            pdf.close()
    return "\n\n".join(notes), marks
