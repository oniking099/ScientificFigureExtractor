"""Editable projection of one selected source table."""
import re
import unicodedata
from collections import defaultdict
from copy import copy, deepcopy
from dataclasses import asdict, replace

from app.io.paper_sheet import (Observation, _column_rank, canonical_heading, is_leaf_header, metric_family,
                                metric_heading, sample_count)
from .numeric_export import pending_cell, table_decimal_headers, table_decimal_text, visible_table_value
from .paper_observations import _family, _value, available_table_metrics, table_observations


def _view(target, cells, headers=1):
    result = copy(target)
    result.table_cells = deepcopy(cells)
    result.table_header_rows = headers
    # 统一写法只改这份显示副本里指标列头的参数部分；工程里保存的表头原文不动。
    for cell in result.table_cells:
        if (cell.get("row", 0) < headers and cell.get("table_role") in ("value", "error", "standalone_error")
                and isinstance(cell.get("text"), str)):
            cell["text"] = canonical_heading(cell["text"])
    marked = [cell for cell in result.table_cells if cell.get("decimal_display")]
    if marked:
        headings = table_decimal_headers(result.table_cells, headers)
        for cell in marked:
            if (cell["row"] < headers or (visible_table_value(cell) not in (None, "")
                    and table_decimal_text(cell, headings.get(cell["col"], {})) is None)):
                cell.pop("decimal_display")
    return result


def _generated(project, target, metrics):
    from app.io.paper_sheet import observation_cells
    return observation_cells(table_observations(project, target, metrics=metrics))[0]


def selected_table_view(project, target):
    output = target.table_output or {}
    if output.get("cells") is not None:
        return _view(target, output["cells"], output.get("header_rows", 1))
    warning = ""
    try:
        cells = _generated(project, target, output.get("metrics"))
    except ValueError as exc:
        cells, warning = [], str(exc)
    if cells:
        return _view(target, cells)
    try:
        available = available_table_metrics(project, target)
    except ValueError as exc:
        available, warning = [], str(exc)
    if not warning and available:
        view = _view(target, [])
        view.table_metric_choice_needed = True
        return view
    source = sorted(target.table_cells, key=lambda c: (c["row"], c["col"]))
    evidence = []
    if source:
        evidence = [dict(row=0, col=col, text=label, table_role="identifier", row_role="header")
                    for col,label in enumerate(("原表行", "原表列", "待核原文"))]
    for cell in source:
        if cell.get("manual_edit") and cell.get("input_text", cell.get("text")) in ("", None):
            continue
        text = _value(cell)
        if text in ("", None) and not cell.get("manual_edit"):
            text = cell.get("raw_text")
        if text in ("", None):
            continue
        r = 1 + (len(evidence) - 3) // 3
        provenance = dict(source_row=cell["row"], source_col=cell["col"], source_page=target.page_no)
        for col, value in enumerate((cell["row"] + 1, cell["col"] + 1, text)):
            entry = dict(provenance, row=r, col=col, text=value, row_role="evidence")
            if col == 2:
                entry.update(needs_review=True, raw_text=text)
                for field in ("source_key", "source_bbox", "source_token_ids"):
                    if field in cell:
                        entry[field] = deepcopy(cell[field])
            evidence.append(entry)
    view = _view(target, evidence)
    view.table_source_warning = warning or ("原文指标或条件待核对" if source else "")
    return view


def save_selected_cells(target, cells, headers, previous=None, *, selecting=False):
    output = dict(target.table_output or {})
    previous_cells = previous.table_cells if previous is not None else output.get("cells", [])
    before = _rows(previous_cells)
    cells = deepcopy(cells)
    after = _rows(cells)
    def source_roles(grid):
        roles = defaultdict(set)
        headings = grid.get(0, {})
        for r, row in grid.items():
            if r:
                for col, cell in row.items():
                    if cell.get("source_key"):
                        roles[str(cell["source_key"])].add(headings.get(col, {}).get("table_role"))
        return roles
    if not selecting:
        def condition_titles(grid):
            return {str(h.get("text", "")) for h in grid.get(0, {}).values()
                    if h.get("table_role") == "identifier"}
        deleted_headers = set(output.get("removed_headers", [])) | (condition_titles(before) - condition_titles(after))
        if deleted_headers:
            output["removed_headers"] = sorted(deleted_headers)
    old_roles, new_roles = source_roles(before), source_roles(after)
    for cell in cells:
        key = str(cell.get("source_key", ""))
        if key and old_roles[key] - new_roles[key]:
            cell["manual_edit"] = True
    remaining = {str(c["source_key"]) for c in cells if c.get("source_key")}
    removed = dict(output.get("removed_sources", {}))
    deleted_rows = list(output.get("removed_conditions", []))
    deleted_row_keys = set(output.get("removed_row_keys", []))
    if previous_cells:
        prior = copy(target)
        prior.table_output = {"cells": previous_cells, "header_rows":
                              previous.table_header_rows if previous is not None else output.get("header_rows", 1)}
        for obs in _edited_rows(prior):
            if obs.source_key and str(obs.source_key) not in remaining:
                removed[str(obs.source_key)] = asdict(replace(obs, value=None, error=None, manual=True))
        if not selecting:
            remaining_conditions = {_conditions(row, after.get(0, {})) for n,row in after.items() if n}
            for row_no,row in before.items():
                identity = _conditions(row, before.get(0, {}))
                keys = {str(c["source_key"]) for c in row.values() if c.get("source_key")}
                if row_no and identity and identity not in remaining_conditions and not remaining.intersection(keys):
                    deleted_row_keys.update(keys)
                    record = [list(item) for item in identity]
                    if record not in deleted_rows:
                        deleted_rows.append(record)
    for key in remaining:
        removed.pop(key, None)
    output.update(cells=cells, header_rows=headers)
    if removed or "removed_sources" in output:
        output["removed_sources"] = removed
    if deleted_row_keys:
        output["removed_row_keys"] = sorted(deleted_row_keys)
    if deleted_rows:
        output["removed_conditions"] = deleted_rows
    target.table_output = output


def _rows(cells):
    rows = defaultdict(dict)
    for cell in cells:
        rows[cell["row"]][cell["col"]] = cell
    return rows


def _head_family(header):
    role = header.get("table_role")
    if role not in ("value", "error", "standalone_error"):
        return None
    # Derive the column identity from the title, so grids saved with the earlier
    # A/gs families still line up with the observations regenerated now.
    name = metric_heading(header.get("text", ""))[0]
    if role != "value":
        name = re.sub(r"[-_\s]+(?:error|sd|se|sem|ci)$", "", name, flags=re.I).strip()
    return _family(name) if name else header.get("family")


def _legacy_families(name):
    """Families written before 2026-12-01; edits hidden by an earlier selection are filed under them."""
    label = " ".join(unicodedata.normalize("NFKC", str(name)).split())
    return [key for key in (metric_family(label), "extra:" + label.casefold()) if key]


def _conditions(row, headers):
    return tuple((str(h.get("text", "")), _value(row.get(col))) for col, h in headers.items()
                 if h.get("table_role") in ("identifier", "custom") and not _sample_header(h))


def _sample_header(header):
    return header.get("is_leaf_count") or is_leaf_header(header.get("text"))


def _row_matches(live_rows, source_rows):
    keys, conditions = defaultdict(set), defaultdict(set)
    for index, row in source_rows.items():
        if index == 0:
            continue
        for cell in row.values():
            if cell.get("source_key"):
                keys[str(cell["source_key"])].add(index)
        identity = _conditions(row, source_rows[0])
        if any(v not in (None, "") for _, v in identity):
            conditions[identity].add(index)
    result = {}
    for index, row in live_rows.items():
        if index == 0:
            continue
        matched = set()
        for cell in row.values():
            matched.update(keys.get(str(cell.get("source_key")), ()))
        if not matched:
            matched = conditions.get(_conditions(row, live_rows[0]), set())
        if len(matched) == 1:
            result[index] = next(iter(matched))
    return result


def select_table_metrics(project, target, names):
    names = list(dict.fromkeys(names))
    live = selected_table_view(project, target)
    output = target.table_output or {}
    if not names:
        save_selected_cells(target, [], 1, previous=live, selecting=True)
        target.table_output["metrics"] = []
        if live.table_cells:
            target.table_output["unselected_cells"] = deepcopy(live.table_cells)
        return
    if not live.table_cells:
        if output.get("cells") is not None and output.get("metrics") != []:
            return
        generated = output.get("unselected_cells") or _generated(project, target, names)
        live = _view(target, generated)
        if not generated:
            return
    existing = _rows(live.table_cells)
    old_headers = existing.get(0, {})
    aliases = {metric_heading(h.get("text", ""))[0]: _head_family(h) for h in old_headers.values()
               if h.get("table_role") == "value"}
    chosen = list(dict.fromkeys(aliases.get(name) or _family(name) for name in names))
    # A 族在前、气孔导度族其次、其余按勾选顺序；族里不同名称的参数各占一列。
    ranks = {aliases.get(name) or _family(name): _column_rank(name) for name in reversed(names)}
    families = sorted(chosen, key=lambda family: ranks[family])
    source = _rows(_generated(project, target, list(dict.fromkeys(["A", "gs", *families]))))
    if not source and not any(h.get("family") for h in old_headers.values()):
        raise ValueError("原文指标与当前表格无法对应，已保留当前表格。")
    source_headers = source.get(0, {})
    matches = _row_matches(existing, source)
    columns = [(existing, col) for col, h in sorted(old_headers.items()) if not _head_family(h)]
    existing_titles = {str(h.get("text", "")) for h in old_headers.values()}
    removed_titles = set(output.get("removed_headers", []))
    for col,h in sorted(source_headers.items()):
        title = str(h.get("text", ""))
        if h.get("table_role") == "identifier" and title not in existing_titles | removed_titles:
            columns.append((source, col))
    for family in families:
        old = [col for col, h in sorted(old_headers.items()) if _head_family(h) == family]
        if old:
            columns.extend((existing, col) for col in old)
        else:
            columns.extend((source, col) for col, h in sorted(source_headers.items()) if _head_family(h) == family)
    hidden = deepcopy(output.get("hidden_edits", {}))
    for row in existing.values():
        for c, cell in row.items():
            family = _head_family(old_headers.get(c, {}))
            if family and family not in families and (cell.get("manual_edit") or cell.get("decimal_display")):
                role = old_headers[c].get("table_role")
                key = cell.get("source_key") if cell["row"] else "header"
                if key:
                    hidden.setdefault(family, {})[f"{role}:{key}"] = deepcopy(cell)
    old_families = {_head_family(h) for h in old_headers.values()}
    new_families = set(families) - old_families
    unmatched = set(source) - {0} - set(matches.values())
    removed = (target.table_output or {}).get("removed_conditions", [])
    deleted_keys = set((target.table_output or {}).get("removed_row_keys", []))
    original_keys = {str(c["source_key"]) for c in live.table_cells if c.get("source_key")}
    for index in sorted(unmatched):
        row = source[index]
        identity = [list(item) for item in _conditions(row, source_headers)]
        if identity in removed or any(str(c.get("source_key")) in (original_keys | deleted_keys) for c in row.values()):
            continue
        if not any(_head_family(source_headers[c]) in new_families and _value(v) not in (None, "")
                   for c,v in row.items()):
            continue
        row_no = max(existing, default=0) + 1
        existing[row_no] = {}
        matches[row_no] = index
        for old_col, header in old_headers.items():
            for c, source_h in source_headers.items():
                if (header.get("table_role"), header.get("text")) == (source_h.get("table_role"), source_h.get("text")):
                    existing[row_no][old_col] = row.get(c, {})
                    break
    cells = []
    for dest, (grid, col) in enumerate(columns):
        for row in sorted(existing):
            src_row = row if grid is existing or row == 0 else matches.get(row)
            cell = grid.get(src_row, {}).get(col, {})
            if grid is source:
                header = source_headers[col]
                identity = cell.get("source_key") if row else "header"
                if identity:
                    title = metric_heading(header.get("text", ""))[0]
                    for family in (_head_family(header), *_legacy_families(title)):
                        cell = hidden.get(family, {}).get(f"{header.get('table_role')}:{identity}", cell)
            projected = dict(cell, row=row, col=dest, text=cell.get("text"))
            if grid is source and row and row not in matches:
                projected.update(needs_review=True, observation_note="当前行与原文条件无法唯一对应。")
            cells.append(projected)
    save_selected_cells(target, cells, live.table_header_rows, previous=live, selecting=True)
    target.table_output["metrics"] = names
    target.table_output.pop("unselected_cells", None)
    if hidden:
        target.table_output["hidden_edits"] = hidden


def edited_observations(target):
    yield from _edited_rows(target)
    for record in (target.table_output or {}).get("removed_sources", {}).values():
        fields = dict(record)
        if isinstance(fields.get("row_id"), list):
            fields["row_id"] = tuple(fields["row_id"])
        yield Observation(**fields)


def _edited_rows(target):
    output = target.table_output or {}
    cells = output.get("cells")
    if not cells:
        return
    rows = _rows(cells)
    headers = rows.get(0, {})
    for row_no, row in sorted(rows.items()):
        if row_no < output.get("header_rows", 1):
            continue
        conditions = list(_conditions(row, headers))
        condition_cells = [(row.get(col, {}), h) for col, h in headers.items()
                           if h.get("table_role") in ("identifier", "custom") and not _sample_header(h)]
        condition_sources = tuple(tuple(cell.get("condition_sources", ())) for cell, _ in condition_cells)
        condition_decimals = tuple(_uses_decimals(cell, h) for cell, h in condition_cells)
        if any(c.get("row_role") == "evidence" for c in row.values()):
            conditions.insert(0, ("页码", target.page_no))
            condition_sources = ((), *condition_sources)
            condition_decimals = (False, *condition_decimals)
        samples = [(row.get(col, {}), h) for col, h in headers.items() if _sample_header(h)]
        n = sample_count(_value(cell) for cell, _ in samples)
        n_decimal = any(_value(cell) == n and _uses_decimals(cell, h) for cell, h in samples)
        emitted = False
        for col, h in headers.items():
            role, pair = h.get("table_role"), h.get("pair_id")
            if role == "value":
                value = row.get(col, {})
                error_header = next((other for other in headers.values() if pair and
                                     other.get("pair_id")==pair and other.get("table_role")=="error"), {})
                error = row.get(error_header.get('col'), {})
            elif role in ("error", "standalone_error") and not any(
                    pair and other.get("pair_id") == pair and other.get("table_role") == "value"
                    for other in headers.values()):
                value, error = {}, row.get(col, {})
                error_header = h
            else:
                continue
            key = value.get("source_key") or error.get("source_key", "")
            has_measurement = _value(value) not in (None, "") or _value(error) not in (None, "")
            if not has_measurement and not (key and (value.get("manual_edit") or error.get("manual_edit"))):
                continue
            label, unit = metric_heading(h.get("text", ""))
            if role != "value":
                label = label.removesuffix("-error")
            manual = any(c.get("manual_edit") for c in [value, error, h] + [
                row.get(k, {}) for k, header in headers.items() if header.get("table_role") in ("identifier", "custom")])
            emitted |= has_measurement
            yield Observation(source=target.figure_no, conditions=conditions, metric=label, unit=value.get(
                "display_unit", value.get("source_unit") or unit or h.get("source_unit", "")),
                error_unit=error.get("source_unit") or unit or h.get("source_unit", ""),
                statistic_type=error.get("statistic_type") or error_header.get("statistic_type",""),
                value=_value(value), error=_value(error), n=n, row_id=(target.target_id, "edited", row_no),
                note=value.get("observation_note", "") or error.get("observation_note", ""),
                family=_head_family(h), value_pending=bool(pending_cell(value)), error_pending=bool(pending_cell(error)),
                manual=manual, source_key=key, condition_sources=condition_sources,
                error_source_key=error.get("error_source_key") or value.get("error_source_key", ""),
                value_decimal=_uses_decimals(value, h), error_decimal=_uses_decimals(error, error_header),
                condition_decimals=condition_decimals, n_decimal=n_decimal)

        if not emitted and (n not in (None, "") or any(v not in (None, "") for _,v in conditions)):
            yield Observation(source=target.figure_no, conditions=conditions, metric="", unit="", value=None,
                              n=n, manual=True, keep_row=True, row_id=(target.target_id, "edited", row_no),
                              condition_decimals=condition_decimals, n_decimal=n_decimal)


def _uses_decimals(cell, header):
    return bool(cell.get("decimal_display") and table_decimal_text(cell, header) is not None)


def export_table_observations(project, target):
    if (target.table_output or {}).get("cells") is not None:
        yield from edited_observations(target)
        return
    try:
        observations = list(table_observations(project, target))
    except ValueError:
        observations = []
    if observations:
        yield from observations
        return
    view = selected_table_view(project, target)
    if getattr(view, "table_source_warning", False):
        view.table_output = {"cells": view.table_cells, "header_rows": view.table_header_rows}
        yield from _edited_rows(view)
