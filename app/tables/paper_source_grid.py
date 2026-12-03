"""Read a collapsed automatic table from the embedded PDF for this export only."""
from collections import Counter, defaultdict
from dataclasses import dataclass
import re
import unicodedata

import pymupdf

from app.io.paper_sheet import metric_heading
from .numeric_export import parse_measurement_value


_SUBSCRIPT = str.maketrans("0123456789+-", "₀₁₂₃₄₅₆₇₈₉₊₋")
_STAT_SECTION = re.compile(
    r"\b(?:fixed effects?|random effects?|residuals?|anova|significance|"
    r"p[ -]?values?|statistics?|notes?)\b|固定效应|随机效应|方差分析|显著性", re.I)


def _normalized(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _pristine_blocks(project, target):
    cells = target.table_cells
    if (not cells or target.extraction_mode == "manual" or target.empty_table_rows
            or target.merged_into or target.continue_table_from
            or len({c["col"] for c in cells}) != 1
            or any(c.get("row_role") != "unknown" or c.get("text") not in ("", None)
                   or c.get("manual_edit") or c.get("manual_identifiers") for c in cells)):
        return []
    blocks = [c for c in cells if "\n" in c.get("raw_text", "") and c.get("source_bbox")]
    if not blocks:
        return []
    state = None
    for event in project.operation_history.get("events", ()):
        detail = event.get("details") or {}
        if detail.get("target_id") != target.target_id:
            continue
        action = event.get("action", "")
        if action == "analysis.complete":
            original = detail.get("automatic_result") or {}
            if (original.get("page_no") == target.page_no
                    and tuple(original.get("bbox_pt") or ()) == tuple(target.bbox_pt)
                    and original.get("table_header_rows") == target.table_header_rows):
                state = original.get("table_cells")
            else:
                state = None
        if action == "table.blank.compact" and event.get("actor") == "system":
            for change in event.get("changes", ()):
                if change.get("path", [])[-1:] == ["table_cells"] and change.get("before") == state:
                    state = change.get("after")
    return blocks if state == cells else []


class _PrintedText:
    """Words establish membership. Span baselines retain printed subscripts in labels."""

    def __init__(self, page, clip):
        # A clipped DICT renumbers text blocks, while WORDS retains their page
        # IDs. Read both from one page frame and then restrict the words.
        native = page.get_textpage(flags=0)
        self.words = [w for w in native.extractWORDS() if clip.contains(pymupdf.Rect(w[:4]))]
        self.spellings = {}
        for block in native.extractDICT()["blocks"]:
            for i, line in enumerate(block.get("lines", ())):
                spans = line["spans"]
                if not spans:
                    continue
                main = max(spans, key=lambda span: span["size"])
                display = []
                for span in spans:
                    text = span["text"]
                    if (span["size"] < main["size"] and
                            span["origin"][1] - main["origin"][1] > .15 * main["size"]):
                        text = text.translate(_SUBSCRIPT)
                    display.append(text)
                raw = "".join(s["text"] for s in spans)
                self.spellings[block["number"], i] = raw, "".join(display)

    def inside(self, bounds):
        x, y, right, bottom = bounds
        return [w for w in self.words if x <= (w[0] + w[2])/2 < right
                and y <= (w[1] + w[3])/2 < bottom]

    def cell_text(self, words):
        lines = defaultdict(list)
        for w in words:
            lines[w[5], w[6]].append(w)
        parts = []
        for line, items in sorted(lines.items(), key=lambda entry: (min(w[1] for w in entry[1]),
                                                                     min(w[0] for w in entry[1]))):
            joined = " ".join(w[4] for w in sorted(items, key=lambda w: w[0]))
            raw, display = self.spellings.get(line, ("", ""))
            if "".join(raw.split()) == "".join(joined.split()):
                joined = display
            parts.append(joined.strip())
        return " ".join(parts)


@dataclass
class _Cell:
    col: int
    box: tuple
    text: str


def _verified_words(printed, saved):
    words = printed.inside(saved["source_bbox"])
    source = Counter(_normalized(w[4]) for w in words)
    expected = Counter(_normalized(w) for w in saved["raw_text"].split())
    return words if source == expected else []


def _rows(table, words, printed):
    wanted = {tuple(w[5:8]) for w in words}
    seen = set()
    rows = []
    for physical in table.rows:
        row = []
        for col, box in enumerate(physical.cells):
            if box is None:
                continue
            cell_words = printed.inside(box)
            ids = {tuple(w[5:8]) for w in cell_words}
            if not ids.intersection(wanted):
                continue
            if not ids <= wanted or ids.intersection(seen):
                return []
            seen.update(ids)
            row.append(_Cell(col, box, printed.cell_text(cell_words)))
        if row:
            rows.append(row)
    return rows if seen == wanted else []


def _section(rows, metric_family):
    """Bind each subheading by containment in its actual merged parent rectangle."""
    if len(rows) < 3:
        return None
    parents, leaves = rows[:2]
    if not any(metric_family(metric_heading(c.text)[0]) for c in parents) or len(leaves) < 2:
        return None
    axis, children = leaves[0], leaves[1:]
    fields = {}
    for child in children:
        x = (child.box[0] + child.box[2])/2
        matches = [p for p in parents if p.box[0] <= x < p.box[2]]
        if len(matches) != 1:
            return None
        fields[child.col] = (matches[0], child)
    data = []
    for row in rows[2:]:
        if _STAT_SECTION.search(" ".join(c.text for c in row)):
            break
        cells = {c.col: c for c in row}
        if axis.col not in cells:
            return None
        try:
            for col, (parent, child) in fields.items():
                if col not in cells or not metric_family(metric_heading(parent.text)[0]):
                    continue
                # A statistic in a spanning cell does not belong to one leaf.
                if (cells[col].box[0], cells[col].box[2]) != (child.box[0], child.box[2]):
                    return None
                parts = cells[col].text.split("±")
                if len(parts) > 2:
                    return None
                for part in parts:
                    parse_measurement_value(part.strip())
        except (ValueError, OverflowError):
            return None
        data.append(cells)
    return (axis, fields, data) if data else None


def _section_name(pdf, labels, schema):
    for factor in schema.experiment_factors if schema else ():
        if labels <= {str(v) for v in factor.get("levels", ())} and factor.get("name"):
            return factor["name"]
    # A centred label is not necessarily a cultivar. Require the names to be
    # identified in the paper, either individually or in a single named list.
    types = {"品种": r"cultivars?|variet(?:y|ies)|genotypes?|品种", "物种": r"species|物种"}
    evidence = defaultdict(set)
    for page in pdf:
        for block in page.get_text("blocks", flags=0):
            text = " ".join(str(block[4]).split())
            for name, expression in types.items():
                for label in labels - evidence[name]:
                    level = re.escape(label)
                    if re.search(rf"\b(?:{expression})\s+{level}\b|\b{level}\s+(?:{expression})\b", text, re.I):
                        evidence[name].add(label)
                for group in re.finditer(rf"\b(?:{expression})\s*\(([^()]*)\)", text, re.I):
                    evidence[name].update(label for label in labels if
                                          re.search(rf"\b{re.escape(label)}\b", group[1], re.I))
        if any(found == labels for found in evidence.values()):
            break
    found = [name for name, values in evidence.items() if values == labels]
    return found[0] if len(found) == 1 else "组别"


def collapsed_observations(project, target, *, include_extra=False):
    """Yield measured cells with a verified chain from the saved block to the printed grid."""
    from app.io.paper_sheet import Observation, metric_family, metric_symbol
    from .paper_observations import _family
    from .paper_printed_rows import box_key
    from app.io.paper_chart import leaf_count

    blocks = _pristine_blocks(project, target)
    if not blocks:
        return
    if not any(metric_family(metric_heading(line.strip())[0])
               for block in blocks for line in block["raw_text"].splitlines()):
        return

    def review():
        return ValueError(f"第 {target.page_no} 页 {target.figure_no or '表格'}的自动读取结果折叠在同一格内，"
                          "原表行列仍待核对。请在表格取数页复核并保存。")

    payload = project.rendered_pdf_bytes or project.source_document_bytes
    if not payload:
        raise review()
    with pymupdf.open(stream=payload, filetype="pdf") as pdf:
        if not 1 <= target.page_no <= len(pdf):
            raise review()
        page = pdf[target.page_no - 1]
        if page.rotation:
            # The legacy boxes describe a displayed page. Rotated vector grids
            # need the same coordinate frame before cell membership can be proved.
            raise review()
        clip = pymupdf.Rect(target.bbox_pt) & page.rect
        printed = _PrintedText(page, clip)
        tables = page.find_tables(clip=clip).tables
        saved = {c["row"]: c for c in target.table_cells}
        sections = []
        section_keys = []
        for block in sorted(blocks, key=lambda c: c["row"]):
            words = _verified_words(printed, block)
            if not words:
                raise review()
            candidates = [result for table in tables if (rows := _rows(table, words, printed))
                          and (result := _section(rows, metric_family))]
            if len(candidates) != 1:
                raise review()
            prior = saved.get(block["row"] - 1, {})
            label = ""
            if prior.get("source_bbox") and "\n" not in prior.get("raw_text", ""):
                label = printed.cell_text(_verified_words(printed, prior))
            if len(blocks) > 1 and not label:
                raise review()
            section_keys.append(box_key(target.page_no, prior["source_bbox"]) if label else "")
            sections.append((label, *candidates[0]))
        labels = {label for label, *_ in sections if label}
        group = _section_name(pdf, labels, target.figure_schema) if labels else ""

    # Only an identical set of child columns under the same printed parameter
    # can inherit an omitted unit. Conflicting stated units leave it unresolved.
    units = defaultdict(set)
    for _, _, fields, _ in sections:
        for parent, _ in fields.values():
            name, unit = metric_heading(parent.text)
            if unit:
                key = (_normalized(name), tuple((i, c.text) for i, (p,c) in fields.items() if p is parent))
                units[key].add(unit)
    treatment = "处理方式" if re.search(r"\btreatments?\b|处理", target.caption or "", re.I) else "行组别"
    source, n = target.figure_no or "表号待确认", leaf_count(target)
    for index, (label, axis, fields, rows) in enumerate(sections):
        for r, row in enumerate(rows):
            for col, (parent, child) in fields.items():
                name, unit = metric_heading(parent.text)
                if col not in row or not name or (not metric_family(name) and not include_extra):
                    continue
                if not unit:
                    key = (_normalized(name), tuple((i, c.text) for i, (p,c) in fields.items() if p is parent))
                    if len(units[key]) == 1:
                        unit = next(iter(units[key]))
                cell = row[col]
                if (cell.box[0], cell.box[2]) != (child.box[0], child.box[2]):
                    continue
                try:
                    values = [parse_measurement_value(part.strip()) for part in cell.text.split("±")]
                except (ValueError, OverflowError):
                    continue
                if len(values) > 2:
                    continue
                if values[0] is None:
                    continue
                conditions = [(group, label)] if label else []
                conditions += [(treatment, row[axis.col].text), (axis.text, child.text)]
                location = ", ".join(f"{coord:.2f}" for coord in cell.box)
                yield Observation(source=source, conditions=conditions, metric=metric_symbol(name),
                                  unit=unit, value=values[0], error=values[1] if len(values) == 2 else None,
                                  row_id=(target.target_id, index, r, child.text), n=n,
                                  condition_sources=tuple(([section_keys[index]] if label else []) +
                                      [box_key(target.page_no,row[axis.col].box),box_key(target.page_no,child.box)]),
                                  source_key=box_key(target.page_no, cell.box), family=_family(name),
                                  note=f"第 {target.page_no} 页 {source}\n原文单元格（PDF 点）"
                                       f" {location}\n{parent.text} / {child.text} = {cell.text}")
