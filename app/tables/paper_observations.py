"""Project confirmed source-table cells into individual paper-workbook observations."""
from collections import defaultdict
from dataclasses import dataclass, replace
import math
import re
import unicodedata

from .paper_printed_rows import box_key, printed_conditions, printed_rows

from app.io.paper_sheet import (Observation, column_family, is_leaf_header, metric_family, metric_heading,
                                metric_symbol)
from app.workbench.metric_units import parse_unit
from .edit_layout import _identifier_groups
from .numeric_export import (numeric_table_view, parse_measurement_value, pending_cell, review_hint,
                             visible_table_value)


_UNIT = re.compile(r"units?|单位", re.I)
_PARAM = re.compile(r"(?:parameters?|metrics?|measures?|variables?|traits?)(?: names?)?|"
                    r"(?:指标|参数|变量)(?:名(?:称)?)?", re.I)
_MEAN = re.compile(r"(?:mean|means|average|values?|measurement|均值|平均值|测量值)", re.I)
_ERROR = re.compile(r"(?:^|[-_\s]+)(?:error|sd|se|sem|ci|误差|标准差|标准误)\s*$", re.I)
_STATS = re.compile(r"^(?:anova\b|(?:fixed|random) effects?\b|residuals?\b|"
                    r"p[ -]?values?\b|p\s*[<=>≤≥]|[ftz][ -]?(?:tests?|statistics?|values?)\b|"
                    r"significance\b|statistics?\b|显著性|方差分析)", re.I)
_DIMENSION = re.compile(r"(?:treatments?|conditions?|cultivars?|variet(?:y|ies)|genotypes?|species|"
                        r"groups?|sites?|years?|months?|weeks?|days?|time|dates?|seasons?|stages?|"
                        r"temperatures?|concentrations?|doses?|replicates?|DAS|DAF|WAP|DAP|"
                        r"品种|处理(?:方式)?|时间|时期|地点|组别|日期|月份|采样时间)", re.I)


def _value(cell):
    if not cell:
        return None
    if cell.get("input_invalid") or cell.get("needs_review") or (
            cell.get("manual_edit") and "input_text" in cell and cell.get("text") is None):
        return visible_table_value(cell)
    return cell.get("text")


def _label(value):
    return "" if value is None else str(value).strip()


def _reading(value):
    if type(value) in (int, float):
        return (value, None) if math.isfinite(value) else None
    if not isinstance(value, str) or not value.strip():
        return None
    parts = value.split("±")
    try:
        if len(parts) <= 2:
            mean = parse_measurement_value(parts[0].strip())
            if mean is not None:
                error = parse_measurement_value(parts[1].strip()) if len(parts) > 1 else None
                return mean, error
    except (ValueError, OverflowError):
        pass
    return None


def _cell_reading(cell):
    value = _value(cell)
    if value in (None, ""):
        return None
    if cell.get("input_invalid") or cell.get("needs_review"):
        return str(value), None
    return _reading(value)


def _condition(value, hint="", schema=None):
    text = _label(value)
    if not text or _MEAN.fullmatch(text) or _ERROR.fullmatch(text):
        return None
    explicit = re.fullmatch(r"([^:=：]+?)\s*[:=：]\s*(.+)", text)
    if explicit:
        return explicit[1].strip(), explicit[2].strip()
    if hint:
        return hint, value
    for factor in schema.experiment_factors if schema else ():
        if value in factor.get("levels", ()) and factor.get("name"):
            return factor["name"], value
    if re.fullmatch(r"W(?:eek)?[ ._-]*\d+(?:\.\d+)?", text, re.I):
        return "Week", value
    offset = re.fullmatch(r"\d+(?:\.\d+)?\s+(DAS|DAF|DAP|WAP|weeks?|days?|months?|years?)", text, re.I)
    if offset:
        return offset[1], value
    return "treatment", value


def _grid(cells, header_rows):
    """Expand explicit merged-cell membership, retaining independently edited covered cells."""
    grid = defaultdict(dict)
    for cell in cells:
        grid[cell["row"]][cell["col"]] = cell
    for cell in cells:
        if _value(cell) in (None, ""):
            continue
        r, c = cell["row"], cell["col"]
        rows = cell.get("span_rows") or range(r, r + cell.get("rowspan", 1))
        cols = cell.get("span_columns") or range(c, c + cell.get("colspan", 1))
        for rr in rows:
            for cc in cols:
                previous = grid[rr].get(cc, {})
                if not previous or (previous.get("text") in (None, "") and not previous.get("manual_edit")
                                    and "input_text" not in previous and not pending_cell(previous)):
                    grid[rr][cc] = cell
    # Some pre-span grids stored the label only at the beginning of each
    # group. A repeated complete child-header sequence proves its extent.
    for r in range(header_rows - 1):
        children = sorted(c for c, cell in grid[r+1].items() if _value(cell) not in (None, ""))
        starts = [i for i, c in enumerate(children) if c in grid[r] and grid[r][c]["col"] == c
                  and _value(grid[r][c]) not in (None, "")]
        runs = [(children[a:b], tuple(_label(_value(grid[r+1][c])) for c in children[a:b]))
                for a, b in zip(starts, starts[1:] + [len(children)])]
        for cols, signature in runs:
            if len(cols) < 2 or sum(other == signature for _, other in runs) < 2:
                continue
            for col in cols[1:]:
                cell = grid[r].get(col, {})
                if not cell or (_value(cell) in (None, "") and not cell.get("manual_edit")
                                and "input_text" not in cell and not pending_cell(cell)):
                    grid[r][col] = grid[r][cols[0]]
    return grid


@dataclass
class _Column:
    index: int
    title: str
    role: str
    pair: str
    metric: str
    family: str
    unit: str
    conditions: list


def _heading(col, grid, header_rows, schema):
    entries = []
    for r in range(header_rows):
        cell = grid[r].get(col, {})
        if cell and all(cell is not entry[1] for entry in entries):
            entries.append((r, cell))
    leaf = next((c for _, c in reversed(entries) if c.get("table_role")), {})
    role, pair = leaf.get("table_role", ""), leaf.get("pair_id", "")
    unit = metric = family = title = ""
    qualifiers = []
    for r, cell in entries:
        text = _label(_value(cell))
        if not text:
            continue
        name, printed_unit = metric_heading(text)
        if not printed_unit and name.startswith(("(", "[")) and parse_unit(name.strip("()[]")):
            name, printed_unit = "", name.strip("()[]")
        if not printed_unit and (metric or len(entries) > 1) and parse_unit(name) and not metric_family(name):
            name, printed_unit = "", name
        unit = cell.get("source_unit") or printed_unit or unit
        if not name:
            continue
        title = name
        error = _ERROR.search(name)
        if error:
            name = name[:error.start()].strip()
            if role != "standalone_error":
                role = "error"
        if name and not _MEAN.fullmatch(name):
            name = re.sub(r"[-_\s]+(?:mean|value)$", "", name, flags=re.I)
        qualifier = re.fullmatch(r"(.+?)\s*[（(\[]([^()（）\[\]]+)[)）\]]", name)
        if qualifier and metric_family(qualifier[1].strip()):
            name = qualifier[1].strip()
            suffix = qualifier[2].strip()
            condition = _condition(suffix, schema=schema)
            if condition and not metric_family(suffix) and "±" not in suffix:
                qualifiers.append(condition)
        known = metric_family(name)
        if not known and name and cell.get("manual_edit"):
            known = metric_family(metric_heading(cell.get("raw_text"))[0])
        if known:
            # 列身份按参数名称（大小写不敏感）；A/gs 族里不同名称的参数各占一列。
            metric, family = (name if cell.get("manual_edit") else metric_symbol(name)), _family(name)
        elif name and not _MEAN.fullmatch(name):
            corner = _label(_value(grid[r].get(0, {})))
            hint = corner if col and _DIMENSION.fullmatch(corner) and name != corner else ""
            condition = _condition(name, hint, schema)
            if condition and condition not in qualifiers:
                qualifiers.append(condition)
    return _Column(col, title, role, pair, metric, family, unit, qualifiers)


def _partners(columns, values):
    error_cols = [f for f in columns if f.role in ("error", "standalone_error")]
    matched = {}
    for err in error_cols:
        if err.role == "standalone_error":
            continue
        if err.pair:
            owners = [f for f in values if f.pair == err.pair]
        elif err.family:
            owners = [f for f in values if (f.metric, f.conditions) == (err.metric, err.conditions)]
        elif _ERROR.fullmatch(err.title):
            owners = [f for f in values if f.index == err.index - 1]
        else:
            prefix = _ERROR.sub("", err.title).strip().casefold()
            owners = [f for f in values if prefix and f.title.casefold() == prefix]
        if len(owners) == 1:
            idx = owners[0].index
            # Ambiguous duplicate error columns cannot both describe one endpoint.
            matched[idx] = None if idx in matched else err
    return matched


def _identifier(row, field, r, groups, labels):
    cell = row.get(field.index, {})
    value = _value(cell)
    if value in (None, "") and not cell.get("manual_edit") and not pending_cell(cell):
        value = labels.get(groups.get((r, field.index)))
    return value


def _param_column(columns, grid, body):
    explicit = [f for f in columns if _PARAM.fullmatch(f.title)]
    if len(explicit) == 1:
        return explicit[0]
    stubs = [f for f in columns if f.role == "identifier" or (f.index == 0 and not f.title)]
    matched = [f for f in stubs if any(metric_family(metric_heading(
        _label(_value(grid[r].get(f.index))))[0]) for r in body)]
    return matched[0] if len(matched) == 1 else None


def _id_field(f, grid, rows):
    if _DIMENSION.fullmatch(f.title) or is_leaf_header(f.title) or _UNIT.fullmatch(f.title):
        return True
    if f.role == "identifier":
        return True
    if f.role not in ("", "custom", "unknown") or f.unit or _STATS.search(f.title) or _MEAN.fullmatch(f.title):
        return False
    data = [_value(grid[r].get(f.index)) for r in rows]
    return bool(f.title and any(v not in ("", None) for v in data)
                and all(v in ("", None) or _reading(v) is None for v in data))


def _table_rows(target):
    cells = target.table_cells
    if (not any(c.get("table_role") or c.get("manual_edit") or "input_text" in c for c in cells)
            and any(_label(c.get("text")) == "±" for c in cells)):
        target = numeric_table_view(target)
    return target.table_cells, target.table_header_rows


def _family(name):
    name = " ".join(unicodedata.normalize("NFKC", str(name)).split())
    if name.casefold().startswith("extra:"):
        return name.casefold()
    return column_family(name)


def _source(target, cell):
    if not cell:
        return ""
    if cell.get("source_key"):
        return str(cell["source_key"])
    box = cell.get("source_bbox")
    if box and len(box) == 4:
        return box_key(target.page_no, box)
    # Historical grids without page geometry cannot safely match another crop.
    return f"{target.page_no}:{target.target_id}:{cell.get('row')}:{cell.get('col')}"


def _split_dimensions(ids, grid, body):
    if len(ids) != 2:
        return {}
    parts = re.split(r"\s*[×✕]\s*", ids[0].title)
    if len(parts) != 2 or ids[1].title not in ("", ids[0].title):
        return {}
    time = next((s for s in parts if re.fullmatch(r"time|时间|时期", s, re.I)), None)
    if time is None:
        return {}
    matches = [f for f in ids if any(re.fullmatch(r"T\s*\d+|\d+\s*(?:DAS|days?|weeks?)",
               _label(_value(grid[r].get(f.index))), re.I) for r in body)]
    if len(matches) != 1:
        return {}
    return {f.index: time if f is matches[0] else next(s for s in parts if s != time) for f in ids}


def _saved_observations(target, metric_edits=None):
    from app.io.paper_chart import leaf_count

    cells, header_rows = _table_rows(target)
    grid = _grid(cells, header_rows)
    body = sorted(r for r in grid if r >= header_rows)
    cols = sorted({c for row in grid.values() for c in row})
    fields = [_heading(c, grid, header_rows, target.figure_schema) for c in cols]
    # A paired measurement column is evidence for a selectable additional metric.
    for f in fields:
        if (not f.family and f.role == "value" and f.title and
                (_condition(f.title, schema=target.figure_schema) or ("",))[0] not in ("DAS", "DAF", "DAP", "WAP", "Week")
                and not _MEAN.fullmatch(f.title) and
                any(e.role == "error" and (e.pair == f.pair and f.pair or
                    _ERROR.sub("", e.title).strip().casefold() == f.title.casefold()) for e in fields)):
            f.family, f.metric, f.conditions = _family(f.title), f.title, []
    horizontal = [f for f in fields if f.family and f.role not in ("error", "standalone_error")]
    param = _param_column(fields, grid, body)
    # A treatment named A is still a condition when an explicit parameter
    # column already identifies the measured rows.
    if param and (_PARAM.fullmatch(param.title) or not any(metric_family(f.title) for f in horizontal)):
        horizontal = []
    elif horizontal:
        param = None
    if not horizontal and param is None:
        return
    ids = [f for f in fields if f not in horizontal and f is not param
           and f.role not in ("error", "standalone_error") and _id_field(f, grid, body)]
    # A flattened historical grid can retain the ANOVA parent's span on
    # just one child. Its neighbouring p-value columns still belong to it.
    statistic_sources = set()
    for h in cells:
        if h["row"] >= header_rows or h.get("manual_edit") or not _STATS.search(_label(h.get("text"))):
            continue
        for span in h.get("source_header_structure", ()):
            if span.get("role") == "header" and span.get("colspan", 1) > 1:
                statistic_sources.update(range(span["col"], span["col"] + span["colspan"]))
    statistic_columns = {h["col"] for h in cells if h["row"] < header_rows
                         and h.get("source_col") in statistic_sources and not h.get("manual_edit")}
    values = horizontal or [f for f in fields if f not in ids and f is not param
                            and f.role not in ("error", "standalone_error")
                            and not _STATS.search(f.title)]
    values = [f for f in values if f.index not in statistic_columns]
    errors = _partners(fields, values)
    groups, labels = _identifier_groups(cells)
    stated_n = leaf_count(target)
    column_groups = {}
    column_group_keys = {}
    inherited_keys = {}
    group_anchors = {groups.get((c["row"],c["col"])): c for c in cells
                     if c.get("source_row") is not None and c.get("source_row") ==
                     c.get("identifier_source_rows",{}).get(str(c.get("source_col"))) and
                     c.get("cell_role") == "identifier"}
    group_anchors.pop(None,None)
    split = _split_dimensions(ids, grid, body)
    inherited = {}
    for r in body:
        row = grid[r]
        identifiers = [(f, _identifier(row, f, r, groups, labels)) for f in ids]
        if any(_STATS.search(_label(v)) for _, v in identifiers):
            continue
        row_name = row_unit = row_family = ""
        if param:
            param_cell = row.get(param.index, {})
            row_name, row_unit = metric_heading(_value(param_cell))
            if metric_family(row_name):
                row_family = _family(row_name)
            if (not row_family and row_name and param_cell.get("manual_edit")
                    and metric_family(metric_heading(param_cell.get("raw_text"))[0])):
                row_family = _family(row_name)
            if (not row_family and row_name and not _DIMENSION.fullmatch(row_name)
                    and not _STATS.search(row_name) and any(_cell_reading(row.get(f.index, {})) for f in values)):
                row_family = _family(row_name)
            if not row_family:
                texts = [(f, _value(row.get(f.index))) for f in values]
                if ((not row_name or _DIMENSION.fullmatch(row_name)) and texts
                        and any(v not in ("", None) for _, v in texts)
                        and all(_reading(v) is None and (v is None or isinstance(v, str)) for _, v in texts)):
                    column_group_keys = {f.index: _source(target,row.get(f.index)) for f,_ in texts}
                    column_groups = {f.index: _condition(v, row_name, target.figure_schema)
                                     for f, v in texts if v not in (None, "")}
                continue
        conditions, condition_keys, n = [], [], stated_n
        for f, value in identifiers:
            if is_leaf_header(f.title):
                if value not in (None, "") or row.get(f.index, {}).get("manual_edit"):
                    n = value
            elif _UNIT.fullmatch(f.title):
                row_unit = _label(value)
            else:
                cell = row.get(f.index, {})
                anchor = cell if cell.get("manual_edit") else group_anchors.get(groups.get((r,f.index)),cell)
                location = _source(target,anchor)
                title = split.get(f.index, f.title or "treatment")
                if f.index in split and re.fullmatch(r"time|时间|时期", title, re.I):
                    cell = row.get(f.index, {})
                    if value not in (None, "") or cell.get("manual_edit") or "input_text" in cell or pending_cell(cell):
                        inherited[f.index] = value
                        inherited_keys[f.index] = location
                    else:
                        value = inherited.get(f.index)
                        location = inherited_keys.get(f.index,"")
                conditions.append((title, value))
                condition_keys.append(location)
        for field in values:
            entry = row.get(field.index, {})
            read = _cell_reading(entry)
            if entry.get("row_role") == "statistic":
                continue
            value, err = read or (None, None)
            error_unit = ""
            error_pending = False
            source = target.figure_no or "表号待确认"
            note = f"第 {target.page_no} 页 {source}\n原表第 {r+1} 行第 {field.index+1} 列"
            if pending_cell(entry):
                note += "\n" + review_hint(entry)
            error_cell = {}
            if field.index in errors:
                partner = errors[field.index]
                error_cell = row.get(partner.index, {}) if partner else {}
                error = _cell_reading(error_cell)
                if error and error_cell.get("row_role") != "statistic":
                    err = error[0]
                    error_unit = partner.unit
                    error_pending = bool(error_cell.get("input_invalid") or error_cell.get("needs_review"))
                    note += f"\n误差第 {r+1} 行第 {partner.index+1} 列"
                    if pending_cell(error_cell) and review_hint(error_cell) not in note:
                        note += "\n" + review_hint(error_cell)
                elif error_cell.get("manual_edit"):
                    err = None
            if value is None and err is None:
                continue
            qualifiers = list(field.conditions)
            if param and field.family:
                qualifiers.append(_condition(field.title, schema=target.figure_schema))
            header_cells = [grid[h].get(field.index,{}) for h in range(header_rows)]
            qualifier_keys = []
            for condition in qualifiers:
                matches = [c for c in header_cells if condition and _label(condition[1]) and
                           _label(condition[1]) in _label(_value(c))]
                qualifier_keys.append(_source(target,matches[-1]) if matches else "")
            group = column_groups.get(field.index)
            if group:
                qualifiers.insert(0, group)
                qualifier_keys.insert(0, column_group_keys.get(field.index,""))
            key = ((target.target_id, "列", field.index) if param and len(values) > 1 else
                   (target.target_id, "行", r, tuple(qualifiers)))
            family = row_family if param else field.family
            if metric_edits is not None and (entry.get("manual_edit") or error_cell.get("manual_edit")
                    or (param_cell.get("manual_edit") if param else any(c.get("manual_edit") for c in header_cells))):
                metric_edits.add(family)
            yield Observation(source=source, conditions=conditions + qualifiers,
                              statistic_type=entry.get('statistic_type','') if entry.get('parenthesized_layout') else '',
                              condition_sources=tuple(condition_keys + qualifier_keys),
                              metric=(row_name if param_cell.get("manual_edit") else metric_symbol(row_name))
                                     if param else field.metric,
                              family=row_family if param else field.family, unit=row_unit or field.unit,
                              value=value, error=err, error_unit=error_unit, n=n, row_id=key, note=note,
                              value_pending=bool(entry.get("input_invalid") or entry.get("needs_review")),
                              error_pending=error_pending, source_key=_source(target, entry),
                              error_source_key=_source(target, error_cell) if error_cell else "",
                              manual=bool(entry.get("manual_edit") or error_cell.get("manual_edit")
                                          or (param and param_cell.get("manual_edit"))
                                          or any(row.get(f.index, {}).get("manual_edit") for f in ids)
                                          or any(grid[h].get(field.index, {}).get("manual_edit")
                                                 for h in range(header_rows))))



def _fragmented(target):
    headers = [c for c in target.table_cells if c["row"] == 0]
    return (sum(c.get("table_role") == "identifier" for c in headers) >= 3
            and sum(c.get("table_role") == "value" for c in headers) >= 4
            and not any(c.get("table_role") == "error" for c in headers)
            and not any(c.get("source_bbox") for c in headers))


def _fragmented_observations(target, printed, headers, include_extra):
    from app.io.paper_chart import leaf_count
    grid = _grid(target.table_cells, target.table_header_rows)
    fields = sorted(col for col,c in grid[0].items() if c.get("table_role") == "value")
    if not fields or len(fields) % 2:
        return []
    result = []
    represented = set()
    omitted_label = False
    for r,row in sorted(grid.items()):
        if r < target.table_header_rows:
            continue
        name = " ".join(_label(_value(row[c])) for c in sorted(row) if c < fields[0]).strip()
        matches = [pr for pr in printed if metric_heading(name)[0].casefold()==pr.label.casefold()
                   and len(pr.entries)*2 == len(fields)]
        if len(matches) != 1:
            omitted_label = True
            continue
        pr = matches[0]
        represented.add(pr.label)
        conditions = printed_conditions(headers, pr)
        if not conditions:
            continue
        keys = printed_conditions(headers,pr,sources=True)
        pairs = [(row.get(fields[2*i], {}), row.get(fields[2*i+1], {})) for i in range(len(pr.entries))]
        # Anchor legacy columns by their unedited numbers as well as the printed metric and headers.
        if any(_value(cell) != number for pair, entry in zip(pairs,pr.entries)
               for cell,number in zip(pair,entry) if not cell.get("manual_edit") and _value(cell) not in ("",None)):
            continue
        for i,((mean,err),(_,_,box)) in enumerate(zip(pairs, pr.entries)):
            value, error = _value(mean), _value(err)
            if value in (None,"") and error in (None,""):
                continue
            result.append(Observation(source=target.figure_no, conditions=conditions[i], metric=metric_symbol(pr.label),
                          family=_family(pr.label),unit=pr.unit,value=value,error=error,n=leaf_count(target),
                          condition_sources=keys[i],
                          row_id=(target.target_id,"列",fields[2*i]),source_key=box_key(target.page_no,box),
                          error_source_key=box_key(target.page_no,box),
                          manual=bool(mean.get("manual_edit") or err.get("manual_edit")),
                          note=f"第 {target.page_no} 页 {pr.label} 原文格 {box_key(target.page_no,box)}"))
    if include_extra and result and not omitted_label:
        for pr in printed:
            if pr.label in represented or metric_family(pr.label) or _STATS.search(pr.label):
                continue
            conditions = printed_conditions(headers,pr)
            if len(pr.entries)*2 != len(fields) or not conditions:
                continue
            for i,(value,error,box) in enumerate(pr.entries):
                anchor = next((o for o in result if o.conditions == conditions[i]),None)
                if anchor:
                    key = box_key(target.page_no,box)
                    result.append(replace(anchor, metric=pr.label, family=_family(pr.label), unit=pr.unit,
                                          value=value,error=error,manual=False, source_key=key,error_source_key=key,
                                          note=f"第 {target.page_no} 页 {pr.label} 原文格 {key}"))
    return result


def _additional_rows(target, saved, printed):
    """Bind deleted metric rows only through verified, surviving physical columns."""
    labels = {_family(_label(value)) for c in target.table_cells if c["col"] == 0
              for value in (_value(c), c.get("raw_text")) if value not in ("", None)}
    cells = {_source(target,c):c for c in target.table_cells if c.get("cell_role")=="value" and c.get("source_bbox")}
    for pr in printed:
        family = _family(pr.label)
        if family in labels or metric_family(pr.label) or _STATS.search(pr.label):
            continue
        for value,error,box in pr.entries:
            center = (box[0]+box[2])/2
            anchors = [o for o in saved if o.source_key in cells and
                       cells[o.source_key]["source_bbox"][0] <= center <= cells[o.source_key]["source_bbox"][2]]
            if not anchors or len({(o.row_id,tuple(o.conditions)) for o in anchors}) != 1:
                continue
            anchor = anchors[0]
            yield replace(anchor, metric=pr.label,family=family,unit=pr.unit,error_unit=pr.unit,
                          value=value,error=error,manual=False,value_pending=False,error_pending=False,
                          source_key=box_key(target.page_no,box), error_source_key=box_key(target.page_no,box),
                          note=f"第 {target.page_no} 页 {pr.label} 原文格 {box_key(target.page_no,box)}")


def _kept_families(project, target):
    from app.workbench.history import undone_event_ids

    history = project.operation_history
    undone = undone_event_ids(history)
    for event in reversed(history.get("events", ())):
        if event.get("event_id") in undone or (event.get("details") or {}).get("target_id") != target.target_id:
            continue
        if event.get("action") in ("analysis.complete", "table.reread"):
            break
        if event.get("action") == "table.columns.keep" and event.get("actor") == "human":
            changes = event.get("changes", ())
            cells = next((c.get("after") for c in changes if c.get("path",[])[-1:] == ["table_cells"]), None)
            if isinstance(cells,list):
                header = next((c.get("after") for c in changes if c.get("path",[])[-1:] == ["table_header_rows"]),
                              target.table_header_rows)
                snapshot = replace(target,table_cells=cells,table_header_rows=header)
                return {o.family for o in _saved_observations(snapshot) if o.family.startswith("extra:")}
            break
    return set()


def _all_observations(project, target, *, include_printed, default_families=None):
    if target.kind != "table" or target.merged_into or not target.table_cells:
        return
    from .grouped_rows import recover_grouped_cells
    from .parenthesized import recover_paired_cells
    repaired = recover_paired_cells(project,target) or recover_grouped_cells(project,target)
    if repaired:
        target = replace(target, table_cells=repaired, table_header_rows=1)
    if (all(c.get("row_role") == "unknown" and not c.get("manual_edit")
            and c.get("text") in ("", None) for c in target.table_cells)
            and len({c["col"] for c in target.table_cells}) == 1):
        from .paper_source_grid import collapsed_observations
        yield from collapsed_observations(project, target, include_extra=include_printed)
        return
    if _fragmented(target):
        printed, headers = printed_rows(project,target)
        recovered = _fragmented_observations(target,printed,headers,include_printed)
        if recovered:
            yield from recovered
            return
    if default_families is not None:
        default_families.update(_kept_families(project,target))
    saved = list(_saved_observations(target, default_families))
    yield from saved
    if include_printed and any(o.row_id[1]=="列" for o in saved):
        printed, _ = printed_rows(project,target)
        yield from _additional_rows(target,saved,printed)


def table_observations(project, target, *, metrics=None):
    selected = None if metrics is None else {_family(name) for name in metrics}
    defaults = set()
    # 气体交换指标默认导出；其余指标须在「选择保留指标」里勾选（表格内一律不区分大小写）。
    printed = bool(selected and any(not metric_family(name) for name in metrics))
    for obs in _all_observations(project, target, include_printed=printed,
                                 default_families=defaults if selected is None else None):
        family = obs.family or _family(obs.metric)
        keep = family in selected if selected is not None else family in defaults or bool(metric_family(obs.metric))
        if keep:
            yield obs


def available_table_metrics(project, target):
    labels = {}
    for obs in _all_observations(project,target,include_printed=True):
        family = obs.family or _family(obs.metric)
        labels.setdefault(family, obs.metric if family.startswith("extra:") else family)
    return list(labels.values())
