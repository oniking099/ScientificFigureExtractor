"""Build a numeric workbook view from the saved, editable source cells."""
from copy import copy
import math
import re

from app.workbench.decimal_display import decimal_text, numeric_condition_text
from app.workbench.metric_units import parse_unit, split_metric_label, table_metric, table_metric_title


_NUMBER = r"[+−-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+−-]?\d+)?"
_POWER = re.compile(r"^([+−-]?(?:\d+(?:\.\d*)?|\.\d+))\s*[×·]\s*10(?:\s*\^\s*([+−-]?\d+)|([⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)|([+−-]\d+))")
_TEN_POWER = re.compile(r"^10(?:\^([+−-]?\d+)|([⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))")
_EXPONENT = str.maketrans("⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹", "+-0123456789")
_LETTER = r"(?:[A-Ha-h]{1,4}|[A-Za-z]|[α-ωΑ-Ω]{1,3}|[ᵃᵇᶜᵈᵉᶠᵍʰᵢʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ]+)"
_ANNOTATION = rf"(?:{_LETTER}(?:[ ,]+{_LETTER})*)?\s*[*⁎†‡]*"
_SCALAR = re.compile(rf"({_NUMBER})\s*{_ANNOTATION}")
_MARKS_ONLY = re.compile(_ANNOTATION)
_MISSING = {"", "-", "−", "–", "—", "ND", "N/D", "NA", "N/A", "NAN", "NOT DETECTED"}
_ERROR = re.compile(r"(?:(.+?)[-_\s]+)?(error|sd|se|sem|ci)", re.I)
_IDENTIFIER = re.compile(r"(?:(?:sample|group|treatment)\s+)?(?:id|sample|group|treatment|time|year|date|day|dose|replicate)|编号|处理|年份|时间", re.I)
_INLINE_STAT = re.compile(r"\s*\(?\s*(?:mean\s*)?±\s*(sd|se|sem|ci|error)\s*\)?$", re.I)


def _match_number(text):
    power = _POWER.match(text)
    if power:
        exponent = (power[2] or power[3] or power[4]).translate(_EXPONENT)
        text = power[1] + "e" + exponent + text[power.end():]
    elif power := _TEN_POWER.match(text):
        text = "1e" + (power[1] or power[2]).translate(_EXPONENT) + text[power.end():]
    return _SCALAR.fullmatch(text)


def parse_measurement_value(text):
    if text.upper() in _MISSING:
        return None
    match = _match_number(text)
    if not match:
        raise ValueError(text)
    value = float(match[1].replace("−", "-"))
    if not math.isfinite(value):
        raise ValueError(text)
    return value


def _numeric(text):
    return bool(_match_number(text)) or text.upper() in _MISSING


def _pair_spans(row, headers=()):
    """Each explicit ± connects its own mean and error, even across PDF word columns."""
    for col, text in row.items():
        if text.count("±") != 1:
            continue
        left, right = (s.strip() for s in text.split("±"))
        start = col if left else col - 1
        left = left or row.get(start, "")
        if not _match_number(left):
            continue
        end = col
        if not right and row.get(col + 1) and _numeric(row[col + 1]):
            left_name, _ = _heading(headers, start, col)
            right_name, _ = _heading(headers, col + 1, col + 1)
            if not (left_name and right_name and not _ERROR.fullmatch(right_name)):
                end, right = col + 1, row[col + 1]
        if _numeric(right):
            yield start, end


def _heading(headers, start, end):
    names, units = [], []
    for row in headers:
        line = " ".join(row[c] for c in range(start, end+1) if row.get(c))
        if not line:
            continue
        name, unit = ("", line) if parse_unit(line.strip("()[]")) else split_metric_label(line)
        if name and name not in names:
            names.append(name)
        if unit and unit not in units:
            units.append(unit.strip("()[]"))
    return " ".join(names), " ".join(units)


def numeric_table_view(target):
    """Fold split measurement tokens; preserve identifiers, source edits and table order."""
    if (not target.table_cells or target.table_header_rows == 0
            or any(c.get("table_role") or "input_text" in c for c in target.table_cells)):
        return target
    rows = [{} for _ in range(max(c["row"] for c in target.table_cells) + 1)]
    for cell in target.table_cells:
        value = cell["text"]
        rows[cell["row"]][cell["col"]] = str(value).strip() if value is not None else ""
    spans = [list(_pair_spans(row)) for row in rows]
    first = min(target.table_header_rows, next((i for i, s in enumerate(spans) if s), len(rows)))
    # Old word grids can classify leading data as headers when identifiers
    # outnumber numeric fields. Require the same body columns in consecutive
    # rows; numeric year subheaders alone do not establish a body row.
    for i in range(1, min(first, len(rows) - 1)):
        numeric_cols = {c for c, v in rows[i].items() if _match_number(v)}
        next_cols = {c for c, v in rows[i + 1].items() if _match_number(v)}
        has_label = any(v and not _numeric(v) and not parse_unit(v) for v in rows[i].values())
        if numeric_cols and numeric_cols == next_cols and has_label:
            first = i
            break
    headers, body = rows[:first], rows[first:]
    # A crop may include the trailing words of a caption above the table.
    # A sentence with an unmatched closing parenthesis cannot be the start
    # of a column label when actual header rows follow it.
    while len(headers) > 1:
        line = " ".join(headers[0][c] for c in sorted(headers[0]))
        if not (line.endswith((".", "。")) and line.count(")") > line.count("(")):
            break
        headers = headers[1:]
    active = sorted({c for row in body for c, value in row.items() if value})
    if not active:
        return target
    ends = {}
    for row in body:
        for start, end in _pair_spans(row, headers):
            ends[start] = max(ends.get(start, start), end)
    out = []

    def add_column(title, values, role, **metadata):
        c = len(out)
        heading = dict(row=0, col=c, text=title, table_role=role, **metadata)
        out.append([heading, *(dict(row=r, col=c, text=v) for r, v in enumerate(values, 1))])

    consumed = -1
    identifiers = []
    for col in active:
        if col <= consumed:
            continue
        end = ends.get(col, col)
        name, unit = _heading(headers, col, end)
        values = [row.get(col, "") for row in body]
        is_number = col in ends or (all(_numeric(v) for v in values) and not _IDENTIFIER.fullmatch(name))
        if not is_number:
            unclear = next((i for i, v in enumerate(values) if "±" in v), None)
            if unclear is not None:
                raise ValueError(f"{target.figure_no or '表格'} 第 {first + unclear + 1} 行"
                                 f"无法分辨测量值与误差：{values[unclear]}")
            identifiers.append((len(out), col))
            add_column(re.sub(r"\s*×\s*", "×", name), values, "identifier")
            continue
        # A detached superscript often occupies an otherwise headerless word column.
        data_end = end
        marks = [row[end + 1] for row in body if row.get(end + 1)]
        next_name, _ = _heading(headers, end + 1, end + 1)
        if marks and all(_MARKS_ONLY.fullmatch(v) for v in marks) and (
                not next_name or next_name.casefold() in {"significance","sig.","显著性"}):
            end += 1
            if not next_name:
                name, unit = _heading(headers, col, end)
        consumed = end
        name = name or f"列{col+1}"
        # A bare or explicitly named error column already pairs with its value.
        next_name, next_unit = _heading(headers, end + 1, end + 1)
        next_error = _ERROR.fullmatch(next_name)
        inline_stat = _INLINE_STAT.search(name)
        value_name = (name[:inline_stat.start()].strip() or "Mean") if inline_stat else name
        value_name = re.sub(r"\s+(?:mean|value)$", "", value_name, flags=re.I)
        error_only = col not in ends and _ERROR.fullmatch(name) and not inline_stat
        paired = col not in ends and next_error and (
            not next_error[1] or next_error[1].casefold() == value_name.casefold())
        means, errors = [], []
        for i, row in enumerate(body):
            text = " ".join(row[c] for c in range(col, data_end + 1) if row.get(c))
            left, sep, right = text.partition("±")
            try:
                means.append(parse_measurement_value(left.strip()))
                error = row.get(end+1, "") if paired and not sep else right
                errors.append(parse_measurement_value(error.strip()))
            except ValueError as exc:
                raise ValueError(f"{target.figure_no or '表格'} 第 {first+i+1} 行 {name} 无法分辨数值：{text}") from exc
        suffix = f" ({unit})" if unit else ""
        pair_id = f"v{len(out)}"
        add_column(value_name + suffix, means, "standalone_error" if error_only else "value",
                   pair_id=pair_id, source_unit=unit)
        if not error_only:
            error_unit = (next_unit if paired else "") or unit
            kind = (next_error[2] if paired else inline_stat[1] if inline_stat else "error").lower()
            add_column(value_name + "-" + kind + (f" ({error_unit})" if error_unit else ""), errors, "error",
                       pair_id=pair_id, source_unit=error_unit, statistic_type=kind)
        if paired:
            consumed += 1

    # A centred heading can span several identifier columns (e.g. a crossed treatment).
    if identifiers:
        id_columns = {c for _, c in identifiers}
        first_measure = next((c for c in active if c not in id_columns), 0)
        leading = [(i, c) for i, c in identifiers if c < first_measure]
        if leading and all(not out[i][0]["text"] for i, _ in leading):
            heading, _ = _heading(headers, 0, first_measure - 1)
            if heading:
                out[leading[0][0]][0]["text"] = re.sub(r"\s*×\s*", "×", heading)
    view = copy(target)
    view.table_header_rows = 1
    view.table_cells = [cell for col in out for cell in col]
    return view


def repair_selected_pairs(target, reference, initial_cells=None):
    """Prove the original columns against the PDF, then project only surviving fields."""
    def headings(cells):
        return sorted((c for c in cells if c['row'] == 0), key=lambda c: c['col'])

    original = target.table_cells if initial_cells is None else initial_cells
    initial, current, fresh = map(headings, (original, target.table_cells, reference.table_cells))
    baseline = {(c['row'], c['col']): c['text'] for c in original}
    source = {(c['row'], c['col']): c['text'] for c in reference.table_cells}
    live = {(c['row'], c['col']): c for c in target.table_cells}
    if any(c.get('source_pair_reviewed') for c in current):
        raise ValueError('现有配对已按原文核对，已保留当前表格。')
    id_fields = [c for c in initial if c.get('table_role') == 'identifier']
    original_values = [c for c in initial if c.get('table_role') == 'value']
    roles = [c.get('table_role') for c in fresh]
    if (not id_fields or not original_values or len(original_values) % 2 or
            roles != ['identifier'] + ['value','error'] * (len(original_values)//2)):
        raise ValueError('原始列数与原文不一致，无法唯一配对。')
    def stable_id(header):
        return header.get('pair_id', f"v{header['col']}")
    source_fields = {stable_id(c): i for i,c in enumerate(original_values,1)}
    if len(source_fields) != len(original_values):
        raise ValueError('初始列身份重复，已保留人工表。')
    initial_positions = {c['col']:c for c in initial}
    for header in current:
        if header.get('table_role') not in ('value','error') or header.get('pair_id'):
            continue
        # With no old pair ID, column position alone does not prove ownership
        # after a layout edit. Require the unique original heading in that position.
        same = [c for c in initial if c.get('table_role') == header.get('table_role')
                and c['text'] == header['text']]
        if len(same) != 1 or same[0]['col'] != header['col']:
            raise ValueError('列身份缺失且表头或位置已改变，无法唯一配对。')
    current_values = {stable_id(c): c for c in current if c.get('table_role') == 'value'}
    if (len(current_values) != sum(c.get('table_role')=='value' for c in current)
            or not current_values.keys() <= source_fields.keys()):
        raise ValueError('现有测量列缺少唯一的原始身份，已保留人工表。')
    rows = sorted({c['row'] for c in target.table_cells if c['row'] > 0})
    by_label = {}
    for r in sorted({r for r,c in source if r > 0}):
        label = str(source.get((r,0), '')).strip()
        if not label or label in by_label:
            raise ValueError('原表行名不唯一，已保留人工表。')
        by_label[label] = r

    def joined(values):
        return ' '.join(str(v).strip() for v in values if v not in ('',None))

    def body(row, header):
        return live.get((row, header['col']), {}).get('text')

    # Clearing and removing a whole row changes its displayed index. Prove the
    # surviving row against the saved layout before reading its printed values.
    identifiers = [c for c in current if c.get('table_role') == 'identifier']
    source_ids = {}
    for h in identifiers:
        candidates = [old for old in id_fields if old.get('text') == h.get('text')]
        if len(candidates) == 1:
            source_ids[h['col']] = candidates[0]['col']
    original_rows = {r for r, _ in baseline if r > 0}
    checked = set()
    verified_rows = set()
    for r in rows:
        if not any(body(r,c) not in ('',None) for c in current if c.get('table_role') != 'custom'):
            continue
        labels, values = {}, {}
        for h in (*identifiers, *current_values.values()):
            entry = live.get((r, h['col']), {})
            if entry.get('manual_edit') or 'input_text' in entry or entry.get('text') in ('',None):
                continue
            if h['col'] in source_ids:
                labels[source_ids[h['col']]] = entry['text']
            elif h.get('table_role') == 'value':
                old = original_values[source_fields[stable_id(h)] - 1]
                values[old['col']] = entry['text']
        matches = [old for old in original_rows if all(baseline.get((old,c)) == v for c,v in labels.items())]
        if not labels or len(matches) != 1:
            matches = [old for old in matches if values and all(baseline.get((old,c)) == v for c,v in values.items())]
        if len(matches) != 1:
            raise ValueError(f'第 {r+1} 行缺少唯一的原始行依据，已保留人工表。')
        old_row = matches[0]
        label = joined(baseline.get((old_row,c['col'])) for c in id_fields)
        match = by_label.get(label)
        if match is None or match in checked or any(
                baseline.get((old_row,c['col'])) != source.get((match,i))
                for i,c in enumerate(original_values,1)):
            raise ValueError(f'第 {r+1} 行的原始数值或行身份与原文不符，已保留人工表。')
        checked.add(match)
        verified_rows.add(old_row)
    if not checked:
        raise ValueError('没有可与原文核对的现存测量行。')

    # The old export created an empty error next to each misclassified numeric field.
    # A populated placeholder has an independent user decision. Verify it before folding.
    titles = {}
    custom_ids = set()
    for c in current:
        if c.get('table_role') != 'error':
            continue
        old_id = c.get('pair_id')
        if old_id is None:
            previous = initial_positions.get(c['col']-1)
            if previous and previous.get('table_role') == 'value':
                old_id = stable_id(previous)
        i = source_fields.get(old_id)
        if i is None:
            raise ValueError('旧误差列不能绑定到唯一的测量列，已保留人工表。')
        peer = (current_values.get(stable_id(original_values[i]))
                if i and i % 2 and i < len(original_values) else None)
        if any(live.get((r, c['col']), {}).get('input_invalid') for r in rows):
            raise ValueError(f'第 {c["col"]+1} 列仍有待修原文，请先核对。')
        if any(body(r,c) not in ('',None) and (not peer or body(r,c) != body(r,peer)) for r in rows):
            raise ValueError(f'第 {c["col"]+1} 列已有独立误差，与原文配对不一致，已保留人工表。')
        if any(live.get((r, c['col']), {}).get('input_text') not in ('',None) for r in rows):
            custom_ids.add(c['col'])
        if c.get('display_title'):
            if peer:
                titles[stable_id(peer)] = c['display_title']
            else:
                custom_ids.add(c['col'])

    retained_ids = [c['col'] for c in id_fields if c['col'] in source_ids.values()
                    or any(baseline.get((r, c['col'])) not in ('', None) for r in verified_rows)]
    combined = bool(identifiers) and (
        [source_ids.get(c['col']) for c in identifiers] == retained_ids
        and identifiers[-1]['col']-identifiers[0]['col']+1 == len(identifiers)
        and not any('input_text' in live.get((r,c['col']), {}) for c in identifiers for r in (0, *rows)))
    cells = []
    col = 0
    for c in current:
        role = c.get('table_role')
        if role == 'error' and c['col'] not in custom_ids:
            continue
        if role == 'identifier' and combined and c is not identifiers[0]:
            continue
        header = dict(c)
        if role == 'value':
            key = stable_id(c)
            i = source_fields[key]
            baseline_header = original_values[i-1]
            pair = stable_id(original_values[i-1 if i%2 else i-2])
            header = dict(fresh[i], pair_id=pair, source_pair_reviewed=True)
            renamed = c['text'] != baseline_header['text']
            if renamed:
                header['text'] = c['text']
            if header['table_role'] == 'error':
                if pair not in current_values:
                    header['table_role'] = 'standalone_error'
                if renamed and key in titles and titles[key] != c['text']:
                    raise ValueError('同一误差有两个不同的人工列名，请先核对。')
                if renamed or key in titles:
                    header['display_title'] = titles.get(key,c['text'])
        elif role == 'identifier' and combined:
            header = dict(fresh[0])
        elif role == 'error':
            header = dict(c, table_role='custom', text=c.get('display_title') or c['text'])
            header.pop('pair_id',None)
        cells.append(dict(header, row=0, col=col))
        for r in rows:
            entry = dict(live.get((r,c['col']), {'row':r,'text':None}), col=col)
            if role == 'identifier' and combined:
                entry['text'] = joined(body(r,h) for h in identifiers) or None
            cells.append(entry)
        col += 1
    result = copy(target)
    result.table_cells = cells
    result.table_header_rows = 1
    return result


def table_display_value(cell):
    role = cell.get("table_role")
    if role in ("value", "error", "standalone_error"):
        if role != "value" and cell.get("display_title"):
            return cell["display_title"]  # A legacy manually entered column label.
        metric = table_metric(cell)
        if not metric["name"]:
            return None
        if role == "standalone_error" and re.fullmatch(r"error|sd|se|sem|ci", metric["name"], re.I):
            return metric["name"]
        if metric["error_kind"]:
            return metric["name"] + "-error"
        return table_metric_title(metric["name"], metric["unit"])
    value = cell["text"]
    return None if value == "" else value


def visible_table_value(cell):
    """The typed value behind the editor, including the text of an uncertain reading."""
    if cell.get("input_invalid") or cell.get("needs_review"):
        for key in ("input_text", "raw_text", "text"):
            if cell.get(key) is not None:
                return cell[key] if cell[key] != "" else None
        return None
    if "input_text" in cell and not cell.get("table_role") and not isinstance(cell.get("text"), (int, float)):
        return cell["input_text"] if cell["input_text"] != "" else None
    return table_display_value(cell)


def table_number_spelling(text, unit):
    """The unit appended to a mixed-unit cell also travels through the clipboard."""
    if unit and text.endswith(" " + unit):
        number = text[:-(len(unit) + 1)]
        if decimal_text(number) is not None:
            return number
    return text


def table_decimal_headers(cells, header_rows):
    headings = (cell for cell in cells if cell["row"] < header_rows
                and (cell.get("table_role") or cell.get("text") not in (None, "")))
    return {cell["col"]: cell for cell in sorted(headings, key=lambda cell: cell["row"])}


def table_decimal_text(cell, header=None):
    if (cell.get("number_mask") or cell.get("input_invalid") or pending_cell(cell)
            or cell.get("row_role") in ("header", "evidence", "unknown")):
        return None
    value = visible_table_value(cell)
    literal = cell.get("input_text")
    if isinstance(literal, str) and decimal_text(table_number_spelling(literal, cell.get("excel_unit"))) is None:
        return None
    if header is not None:
        role = header.get("table_role") or cell.get("cell_role")
        if role == "unknown":
            return None
        if role not in ("value", "error", "standalone_error", "statistic"):
            # Manually named data columns may be stored as identifiers too.
            # Use the same numeric spelling and label checks as the point grid.
            return numeric_condition_text(value, header.get("text", ""))
    return decimal_text(value)


def visible_table_text(cell):
    value = visible_table_value(cell)
    if cell.get("decimal_display") and (rounded := table_decimal_text(cell)) is not None:
        return f'{rounded} {cell["excel_unit"]}' if cell.get("excel_unit") else rounded
    if isinstance(value, (int, float)) and "input_text" in cell:
        spelling = cell["input_text"]
        if re.fullmatch(_NUMBER, spelling.strip()):
            return spelling
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, (int, float)) and cell.get("number_mask") and not cell.get("manual_edit"):
        return str(value).zfill(len(cell["number_mask"]))
    if isinstance(value, (int, float)) and cell.get("excel_unit"):
        return f'{value} {cell["excel_unit"]}'
    return "" if value is None else str(value)


def rename_measurement_header(cells, header, title):
    """A pair's source quantity follows either heading, independently of physical order."""
    name, stated_unit = split_metric_label(title.strip())
    role = header["table_role"]
    if role != "value":
        name = re.sub(r"[-_\s]+(?:error|sd|se|sem|ci)$", "", name, flags=re.I).strip()
    pair_id = header.get("pair_id")
    pair = [c for c in cells if c is header or
            (pair_id and c.get("pair_id") == pair_id and c.get("table_role") in ("value", "error"))]
    for cell in pair:
        old_unit = table_metric(cell)["unit"]
        unit = stated_unit or old_unit
        cell.update(source_unit=unit, manual_edit=True)
        cell["text"] = (table_metric_title(name, unit) if cell["table_role"] == "value"
                        else (name + "-error" if name else ""))
        cell.pop("display_title", None)
        if cell is header or not pending_cell(cell):
            cell.pop("input_text", None)
            cell.pop("input_invalid", None)
            cell.pop("needs_review", None)
    return pair


class TableReviewRequired(ValueError):
    def __init__(self, target, cell):
        self.row, self.col = cell["row"], cell["col"]
        source = review_hint(cell)
        super().__init__(f"第 {target.page_no} 页 {target.figure_no or '表格'}，"
                         f"第 {self.row + 1} 行第 {self.col + 1} 列待核对。{source}")


def numeric_workbook_value(target, cell):
    """Never export an unflagged legacy text or nonfinite number as a verified measurement."""
    value = cell.get("text")
    if value is None:
        return None
    if isinstance(value, str):
        try:
            return parse_measurement_value(value.strip())
        except ValueError as exc:
            raise TableReviewRequired(target, cell) from exc
    if type(value) not in (int, float) or not math.isfinite(value):
        raise TableReviewRequired(target, cell)
    return value


def pending_cell(cell):
    manual_text = cell.get("manual_edit") and "input_text" in cell
    return bool((cell.get("input_invalid") and not manual_text)
                or cell.get("needs_review") or cell.get("pending_identifier_cols"))


def review_hint(cell):
    pending = cell.get("pending_identifier_cols", [])
    if pending:
        parents = cell.get("identifier_source_rows", {})
        places = [f"第{parents[str(col)]+1}行第{col+1}列" if str(col) in parents else f"第{col+1}列"
                  for col in pending]
        return ("请核对原表标识（" + "、".join(places) + "）。"
                "请在表格页修改标识。已删列可撤回；重开后可在同一页重新框选原表核对。")
    source = cell.get("input_text", cell.get("raw_text", cell.get("text", "")))
    return f"识别结果待核，Excel 将保留当前显示内容。原文：{source}"


def bind_manual_identifier(cells, header, identifier, value):
    """Resolve only observations bound to the edited printed label (or the one edited blank)."""
    source_col = header.get("source_col")
    if source_col is None:
        return []
    key = str(source_col)
    row = identifier["row"]
    source_row = identifier.get("source_row", row)
    value = str(value or "").strip()
    positions = {c["row"]: c for c in cells if c["col"] == identifier["col"]}
    # Old draft grids did not store the originating row. An explicit next
    # label, even another spelling of the same text, ends the inherited group.
    next_label = min((r for r, c in positions.items() if r > row and
                      (c.get("raw_text") or c.get("source_token_ids") or c.get("text"))), default=float("inf"))
    printed = bool(identifier.get("raw_text") or identifier.get("source_token_ids") or
                   identifier.get("identifier_source_rows", {}).get(key) == source_row)
    changed = []
    for cell in cells:
        r = cell["row"]
        pending = cell.get("pending_identifier_cols", [])
        manual = cell.get("manual_identifiers", {})
        if source_col not in pending and key not in manual:
            continue
        sources = cell.get("identifier_source_rows")
        if r != row:
            if r < row or not printed:
                continue
            if sources is not None:
                if sources.get(key) != source_row:
                    continue
            elif r >= next_label:
                continue
            if key in manual and manual[key]["source_row"] != source_row:
                continue  # Keep a separate correction made in an inherited blank row.
        manual = dict(manual)
        manual[key] = dict(value=value, source_row=source_row)
        if value:
            pending = [c for c in pending if c != source_col]
        else:
            pending = sorted(set(pending) | {source_col})
        for name, data in (("manual_identifiers", manual), ("pending_identifier_cols", pending)):
            if data:
                cell[name] = data
            else:
                cell.pop(name, None)
        changed.append(cell)
    return changed


def table_spans(cells):
    """Only merge visibly empty covered cells. A saved correction is always visible."""
    occupied = {(c["row"], c["col"]) for c in cells if c.get("text") not in (None, "")
                or c.get("input_text") or c.get("input_invalid") or c.get("needs_review")}
    used = set()
    for cell in cells:
        height, width = cell.get("rowspan", 1), cell.get("colspan", 1)
        if height <= 1 and width <= 1:
            continue
        row, col = cell["row"], cell["col"]
        area = {(r, c) for r in range(row, row + height) for c in range(col, col + width)}
        if used.isdisjoint(area) and occupied.isdisjoint(area - {(row, col)}):
            used.update(area)
            yield row, col, height, width


def reorder_table_cells(cells, order):
    """Carry span membership through column edits, including temporarily separated pairs."""
    positions = {old: new for new, old in enumerate(order) if old is not None}
    result = {(c["row"], c["col"]): dict(c, col=positions[c["col"]])
              for c in cells if c["col"] in positions}
    for cell in cells:
        row, col = cell["row"], cell["col"]
        members = cell.get("span_columns") or range(col, col + cell.get("colspan", 1))
        if len(members) < 2:
            continue
        remaining = [old for old in members if old in positions]
        if not remaining:
            continue
        anchor_col = col if col in positions else remaining[0]
        anchor = result.get((row, anchor_col))
        if anchor is None:
            anchor = result[row, anchor_col] = dict(cell, col=positions[anchor_col])
        elif anchor_col != col:
            if anchor.get("text") not in (None, "") or "input_text" in anchor:
                continue
            # The merged label/statistic belongs to the surviving part too.
            anchor.update({k: v for k, v in cell.items() if k not in
                           ("col", "source_col", "table_role", "pair_id", "span_columns", "colspan")})
            anchor["manual_edit"] = True
        mapped = sorted(positions[old] for old in remaining)
        anchor.pop("colspan", None)
        anchor.pop("span_columns", None)
        if len(mapped) > 1:
            anchor["span_columns"] = mapped
            if mapped == list(range(anchor["col"], anchor["col"] + len(mapped))):
                anchor["colspan"] = len(mapped)
    return list(result.values())


def reread_table_cells(current, candidate, layout_edited):
    """Update a materialized grid only when a retained source row/column has a unique match."""
    old = current.table_cells
    if not old and current.empty_table_rows:
        raise ValueError("已保留人工删除后的空表。")
    edited = layout_edited or any(c.get("manual_edit") or
                                  ("input_text" in c and not pending_cell(c)) for c in old)
    if not edited and not any(c.get("table_role") for c in old):
        return candidate.table_cells, candidate.table_header_rows

    def headers(cells):
        return {c["col"]: (c["source_col"], c.get("table_role"))
                for c in cells if c["row"] == 0 and "source_col" in c}

    old_headers, new_headers = headers(old), headers(candidate.table_cells)
    if not old_headers or not new_headers:
        raise ValueError("原表缺少能核对的列位置，已保留现有列和人工内容。可另行框选原表进行比较。")
    edited = edited or old_headers != new_headers or any(c.get("table_role") == "custom" for c in old)
    if not edited:
        return candidate.table_cells, candidate.table_header_rows
    if (max(c["row"] for c in old) != max(c["row"] for c in candidate.table_cells)
            or not set(old_headers.values()) <= set(new_headers.values())
            or len(set(new_headers.values())) != len(new_headers)):
        raise ValueError("原文行列结构已变化，已保留现有列和人工内容。")
    fresh = {(c["row"], new_headers[c["col"]]): c for c in candidate.table_cells
             if c["col"] in new_headers}
    cells = []
    for cell in old:
        match = fresh.get((cell["row"], old_headers.get(cell["col"])))
        if not match or cell.get("manual_edit") or ("input_text" in cell and not pending_cell(cell)):
            cells.append(cell)
            continue
        before, after = cell.get("source_bbox"), match.get("source_bbox")
        if before and after and (before[3] < after[1] or after[3] < before[1]):
            raise ValueError("原文行位置与当前表格不一致，已保留现有列和人工内容。")
        # A confirmed layout may have moved, split or deleted part of a merged cell.
        updated = dict(match, col=cell["col"])
        if cell.get("manual_identifiers"):
            bindings = cell["manual_identifiers"]
            old_parents = cell.get("identifier_source_rows", {})
            new_parents = match.get("identifier_source_rows", {})
            if any(old_parents.get(k) != new_parents.get(k) for k in bindings):
                raise ValueError("原文标识的所属行已变化，已保留人工核对结果。")
            updated["manual_identifiers"] = dict(bindings)
            pending = {c for c in updated.get("pending_identifier_cols", []) if str(c) not in bindings}
            pending.update(int(k) for k, b in bindings.items() if not b["value"])
            updated.pop("pending_identifier_cols", None)
            if pending:
                updated["pending_identifier_cols"] = sorted(pending)
        for key in ("span_columns", "rowspan", "colspan"):
            updated.pop(key, None)
            if key in cell:
                updated[key] = cell[key]
        cells.append(updated)
    return cells, current.table_header_rows
