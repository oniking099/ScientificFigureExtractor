"""One paper, one sheet. Sources hand over observations in workbench order."""
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import math
import re
import unicodedata

from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from app.core.task_feedback import check_stop
from app.workbench.decimal_display import decimal_text, numeric_condition_text
from app.workbench.metric_units import convert_value, point_export_unit, split_metric_label


@dataclass
class Observation:
    source: str
    conditions: list
    metric: str
    unit: str
    value: object
    error: object = None
    n: object = None
    row_id: object = None
    note: str = ""
    error_unit: str | None = None
    family: str = ""
    value_pending: bool = False
    error_pending: bool = False
    source_key: str = ""
    error_source_key: str = ""
    manual: bool = False
    keep_row: bool = False
    condition_sources: tuple = ()
    independent: bool = False
    statistic_type: str = ""
    chart_error_header: str = ""
    value_decimal: bool = False
    error_decimal: bool = False
    condition_decimals: tuple = ()
    n_decimal: bool = False
    condition_decimal_eligible: tuple = ()


def _text(value):
    return unicodedata.normalize("NFKC", str(value or "")).strip()


def metric_heading(label):
    """Separate the printed quantity and unit, including units outside our conversion library."""
    name, unit = split_metric_label(str(label or ""))
    if not unit:
        suffix = re.fullmatch(r"(.+?)\s*[（(\[]([^()（）\[\]]+)[)）\]]", name, re.S)
        if suffix and re.search(r"[/·%‰]|\^|[−-]\d|⁻[¹²³]", suffix[2]):
            return suffix[1].strip(), suffix[2].strip()
    return name, unit


_PHOTO_SYMBOL = re.compile(r"(?:a|an|asat|anet|amax|agross|alow|ahigh|pn|pnet|ps|pnsat|npr|pmax)", re.I)
_GS_SYMBOL = re.compile(r"(?:gs|gsw|gsc|gsto|gsto2|gsmax|gsat|gsh2o|gshigh|gslow)", re.I)


def metric_family(name):
    label = _text(metric_heading(name)[0])
    symbol = re.sub(r"[\s_-]+", "", label)
    if _GS_SYMBOL.fullmatch(symbol) or re.search(r"\bstomatal\s+conductance\b|气孔导度", label, re.I):
        return "gs"
    if (_PHOTO_SYMBOL.fullmatch(symbol) or re.search(
            r"\b(?:photosynthetic rate|(?:net |gross )?photosynthesis|(?:net )?(?:CO2|carbon) assimilation(?: rate)?)\b|光合(?:速率|速度|作用)", label, re.I)):
        return "A"
    return ""


def metric_symbol(name):
    return canonical_metric(metric_heading(name)[0])


# 2026-12-01 用户确认的规范写法：这些参数大小写不敏感，取点界面与 Excel 统一显示为下列写法。
_METRIC_SPELLING = {
    "a": "A", "an": "An", "anet": "Anet", "asat": "Asat", "amax": "Amax", "agross": "Agross",
    "alow": "Alow", "ahigh": "Ahigh", "pn": "Pn", "pnet": "Pnet", "ps": "Ps", "pnsat": "Pnsat",
    "npr": "Npr", "pmax": "Pmax", "e": "E", "g": "G",
    "gs": "Gs", "gsw": "Gsw", "gsc": "Gsc", "gsto": "Gsto", "gsto2": "Gsto2", "gsmax": "Gsmax",
    "gsat": "Gsat", "gsh2o": "Gsh2o", "gshigh": "Gshigh", "gslow": "Gslow",
}
# 全称与符号算同一参数，统一显示为符号（括号里跟一个符号或说明词的全称也算）。
_METRIC_PHRASES = (
    (r"(?:net\s+)?photosynth(?:etic|esis)(?:\s+rate)?", "A"),
    (r"(?:net\s+)?(?:co2|carbon)\s+assimilation(?:\s+rate)?", "A"),
    (r"stomat(?:al|a)\s+conductance", "Gs"),
)
_PHRASE_NOTE = r"(?:\s*\((?![^()]*[/·%‰^])[^()]+\))?"
# 只有这些参数区分大小写：Ci（胞间 CO2 浓度）与 CI（置信区间）是两个参数。
_CASE_SENSITIVE = {"ci"}
# 没有名字的纵轴不是参数，不同子图的占位符不能并成一列。
_UNNAMED = {"纵轴名称待确认", "y", "value"}


def _compact(name):
    return re.sub(r"[\s_\-]+", "", unicodedata.normalize("NFKC", _text(name)))


def canonical_metric(name):
    """统一写法：全称、符号与大小写变体写成用户确认的符号；其余名称原样返回。"""
    label = _text(name)
    for pattern, symbol in _METRIC_PHRASES:
        if re.fullmatch(pattern + _PHRASE_NOTE, label, re.I):
            return symbol
    return _METRIC_SPELLING.get(_compact(label).casefold(), label)


def metric_identity(name):
    """列身份：大小写不敏感（Ci/CI 除外），单位已剥离；名称里的其它字符一律敏感。"""
    compact = _compact(canonical_metric(metric_heading(name)[0]))
    return compact if compact.casefold() in _CASE_SENSITIVE else compact.casefold()


_STAT_SUFFIX = re.compile(r"[-_\s]+(?:error|sd|se|sem|ci)$", re.I)


def canonical_heading(label):
    """列头的统一写法：只替换参数部分，单位、误差后缀和空白原样保留。"""
    text = str(label or "")
    name, _ = metric_heading(text)
    if not name or not text.strip().startswith(name):
        return text
    statistic = _STAT_SUFFIX.search(name)
    base = _STAT_SUFFIX.sub("", name)
    symbol = canonical_metric(base)
    # 只差 Unicode 归一化（如 µ 与 μ）不算写法统一，保持原文。
    if symbol == _text(base):
        return text
    return symbol + (statistic[0] if statistic else "") + text.strip()[len(name):]


def column_family(name, *, chart=False, owner=""):
    """One column per parameter across every subplot and table; an unnamed axis keeps its own column."""
    key = metric_identity(name)
    if key in _UNNAMED:
        return f"extra:chart:{owner}" if chart else "extra:"
    return ("extra:chart:" if chart else "extra:") + key


def _column_rank(name):
    family = metric_family(name)
    return 0 if family == "A" else 1 if family == "gs" else 2


def normalize_source(source):
    name = _text(source)
    match = re.fullmatch(r"(fig(?:ure)?|图|tab(?:le)?|表)[.\s_-]*(S?\d+)([a-z]?)", name, re.I)
    if match:
        number = match[2].upper()
        if match[1].casefold() in ("table", "tab", "表"):
            return "Table" + number + match[3]
        return "fig" + number
    return name or "图号待确认"


def is_leaf_header(label):
    name = re.sub(r"[\s_]+", "", _text(label)).casefold()
    return name in {
        "n",
        "n(leaves)", "n(leaf)", "nleaves", "numberofleaves", "leafsamplecount", "叶片数", "叶片样本量"}


_CONDITIONS = {
    "series": "treatment", "系列": "treatment", "treatments": "treatment", "处理": "treatment", "处理方式": "treatment",
    "时间": "time", "月份": "month", "月": "month", "months": "month", "weeks": "week", "周": "week", "周次": "week",
    "品种": "cultivar", "variety": "cultivar", "varieties": "cultivar", "cultivars": "cultivar",
}


def sample_count(values):
    """Keep one typed value; retain distinct manual readings together if aliases disagree."""
    readings = []
    for value in values:
        if value is not None and value != "" and value not in readings:
            readings.append(value)
    if len(readings) <= 1:
        return readings[0] if readings else None
    return "\n".join(str(value) for value in readings)


def _condition_cells(conditions, headers):
    counts = Counter()
    cells = {}
    for title, value in conditions:
        name = " ".join(_text(title).casefold().split())
        meaning = _CONDITIONS.get(name, name)
        counts[meaning] += 1
        key = (meaning, counts[meaning])
        headers.setdefault(key, title or "条件")
        cells[key] = value
    return cells


def _decimal_dimensions(obs, keys):
    selected = {key for key, enabled in zip(keys, obs.condition_decimals) if enabled}
    if obs.n_decimal and _known(obs.n):
        selected.add(None)  # The sample column precedes all named conditions.
    return selected


def _known(value):
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def _match_value(key, value):
    if isinstance(value, str):
        value = " ".join(unicodedata.normalize("NFKC", value).split())
        if key[0] in {"month", "week", "day", "days", "year"} and re.fullmatch(r"\d+(?:\.\d+)?", value):
            return Decimal(value)
    return value


@dataclass
class _Row:
    conditions: dict
    n: object
    metrics: dict
    local_id: object
    condition_sources: dict = field(default_factory=dict)
    decimal_dimensions: set = field(default_factory=set)
    kept_observation: Observation | None = None

    def condition_key(self):
        return tuple(sorted((k, _match_value(k, v)) for k, v in self.conditions.items()))

    def has_identified_conditions(self):
        return bool(self.conditions) and all(
            _known(v) and k[0] not in ("", "横轴名称待确认", "条件待确认")
            and not re.fullmatch(r"(?:series|系列)\s*\d+|类别待核|（先到定标页补 X 刻度）", str(v), re.I)
            for k, v in self.conditions.items())


def _pair_rows(rows, *, local):
    """Original table rows explicitly associate values even when labels repeat."""
    buckets = defaultdict(list)
    for index, row in enumerate(rows):
        check_stop()
        if local:
            if row.local_id is not None:
                buckets[row.local_id, row.condition_key()].append(index)
        elif (row.metrics and row.has_identified_conditions()
              and not any(data[0].independent for data in row.metrics.values())):
            buckets[row.condition_key()].append(index)
    absorbed = set()
    for indices in buckets.values():
        groups = defaultdict(list)
        for i in indices:
            n = rows[i].n
            try:
                key = Decimal(str(n)) if _known(n) else None
            except InvalidOperation:
                key = str(n).strip()
            groups[key].append(i)
        known = [k for k in groups if k is not None]
        if len(known) == 1 and None in groups:
            groups[known[0]] = sorted(groups[known[0]] + groups.pop(None))
        for members in groups.values():
            if len(members) < 2:
                continue
            # Multiple measurements of the same quantity are independent replicates.
            counts = Counter(f for i in members for f in rows[i].metrics)
            if any(v > 1 for v in counts.values()):
                continue
            first = rows[members[0]]
            for i in members[1:]:
                first.metrics.update(rows[i].metrics)
                first.decimal_dimensions.update(rows[i].decimal_dimensions)
                for key, refs in rows[i].condition_sources.items():
                    first.condition_sources.setdefault(key, set()).update(refs)
                if not _known(first.n):
                    first.n = rows[i].n
                absorbed.add(i)
    return [row for i, row in enumerate(rows) if i not in absorbed]


def _sheet_number(value, unit, *, error=False, pending=False):
    if not _known(value):
        return None, ""
    source = str(unit or "").strip()
    if pending:
        return str(value), source
    if isinstance(value, str):
        try:
            value = float(value.strip().replace("−", "-"))
        except ValueError:
            return value, source
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
        return str(value), source
    destination = point_export_unit({"unit": source})
    if destination:
        # Only prefix-normalize per square metre per second. Equivalent
        # dimensions using cm², hours etc. keep their original paper unit.
        tail = re.sub(r"^\s*[a-zA-Zµμ]?\s*mol", "", _text(source)).replace("−", "-")
        tail = re.sub(r"\s|[.·⋅^()]|ground|leaf|H2O|CO2|O3|NO2|CH4|O2|photons?", "", tail)
        if not re.fullmatch(r"(?:m-2|/m2)(?:s-1|/s)", tail):
            destination = None
    if not destination or destination == source:
        return value, source
    # Prefix conversions are exact powers of ten. Decimal avoids adding a
    # spurious fraction to a printed 489.31 mmol when expressing it in umol.
    factor = convert_value(1, source, destination, error=error)
    exponent = round(math.log10(factor))
    return float(Decimal(str(value)).scaleb(exponent)), destination


_NUMBER_TEXT = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_TEXT_DIMENSION = re.compile(
    r"\b(?:ids?|codes?|identifiers?|labels?|names?|cultivars?|variet(?:y|ies)|genotypes?|"
    r"species|accessions?|barcodes?|(?:sample|plot|plant|group|record)(?:id|code))\b|"
    r"编号|编码|代码|条码|名称|标签|品种|物种|基因型|样本号|批号|序列号", re.I)
_QUANTITATIVE_DIMENSION = re.compile(
    r"\b(?:days?|months?|years?|weeks?|hours?|minutes?|seconds?|time|age|concentrations?|"
    r"doses?|temperatures?|levels?|counts?|DAS|DAP|DOF|DAG|DAT)\b|"
    r"月份|年份|月|天数|周次|时间|时长|浓度|剂量|温度|数量|叶龄", re.I)


def _number_text(value):
    normalized = unicodedata.normalize("NFKC", value).strip().replace("−", "-")
    return normalized if _NUMBER_TEXT.fullmatch(normalized) else ""


def _condition_value(title, value):
    """Write scalar quantities as numbers; keep printed identifiers and exact long strings."""
    if not isinstance(value, str) or not (spelling := _number_text(value)):
        return value, None
    label = _text(title).replace("_", " ").replace("-", " ")
    count = is_leaf_header(label)
    padded = re.fullmatch(r"[+-]?(0[0-9]+)", spelling)
    quantity = count or _QUANTITATIVE_DIMENSION.search(label)
    if not count and (_TEXT_DIMENSION.search(label) or (padded and not quantity)):
        return value, None
    try:
        number = Decimal(spelling)
    except InvalidOperation:
        return value, None
    # Excel stores at most 15 significant decimal digits. A longer identifier
    # or an out-of-range literal must survive a save unchanged.
    digits = "".join(map(str, number.as_tuple().digits)).rstrip("0")
    if (len(digits) > 15 or (number and not -307 <= number.adjusted() <= 307)
            or (padded and not count and len(padded[1]) > 255)):
        return value, None
    numeric = int(number) if number == number.to_integral_value() and number.adjusted() < 16 else float(number)
    return numeric, "0" * len(padded[1]) if padded and not count else None


def _cell(sheet, r, c, value, *, mask=None, unit=None, decimal_display=False):
    cell = sheet.cell(r, c)
    unit_mask = "General"
    if decimal_display and (shown := decimal_text(value)) is not None:
        rounded = float(shown)
        if math.isfinite(rounded):
            value = rounded
            unit_mask = mask = "0.00" if len(shown.rsplit(".", 1)[1]) == 2 else "0.000"
    if isinstance(value, str):
        cell.value = ILLEGAL_CHARACTERS_RE.sub(lambda m: f"_x{ord(m[0]):04X}_", value)
        cell.data_type = "s"  # A literal treatment name may start with '='.
        if _number_text(value):
            cell.number_format = "@"  # Literal code or unresolved source text.
    elif value is not None:
        cell.value = value
    if mask:
        cell.number_format = mask
    if unit and isinstance(value, (float, int)):
        display_unit = ILLEGAL_CHARACTERS_RE.sub("�", unit)
        cell.number_format = unit_mask + '" ' + display_unit.replace('"', '""') + '"'
    return cell


def _quantity_signature(obs):
    # A materialized editor uses display units, while an overlapping automatic crop
    # can still hold the same physical reading in the printed units.
    value = _sheet_number(obs.value, obs.unit, pending=obs.value_pending)
    error = _sheet_number(obs.error, obs.error_unit or obs.unit, error=True, pending=obs.error_pending)
    conditions = _condition_cells(obs.conditions, {})
    return (tuple(sorted((k, _match_value(k, v)) for k, v in conditions.items())),
            obs.n, obs.metric, value, error)


def _stated_family(obs):
    """Column key of an observation; grids saved with the earlier A/gs families are re-derived.

    The same parameter is one column whether it was read from a chart or a table, so
    the chart prefix is dropped here. It only told us to keep the chart heading verbatim.
    """
    stated = obs.family if str(obs.family or "").startswith("extra:") else column_family(obs.metric)
    return "extra:" + stated[len("extra:chart:"):] if stated.startswith("extra:chart:") else stated


def _deduplicate_cells(observations):
    """Consolidate repeated crops only when they identify the same printed measurement."""
    candidates = list(observations)
    groups = defaultdict(list)
    for i, obs in enumerate(candidates):
        if obs.source_key:
            groups[(obs.source_key, _stated_family(obs))].append(i)
    replacements, skipped = {}, set()
    for indices in groups.values():
        if len(indices) < 2:
            continue
        manual = [i for i in indices if candidates[i].manual]
        pool = manual or indices
        unique = {}
        for i in pool:
            obs = candidates[i]
            unique.setdefault(_quantity_signature(obs), obs)
        # Repeated crops of the same printed measurement may carry different
        # cell selections. Combine them after matching the original readings.
        for i in indices:
            obs = candidates[i]
            if not (obs.value_decimal or obs.error_decimal or obs.n_decimal or any(obs.condition_decimals)):
                continue
            signature = _quantity_signature(obs)
            chosen = unique.get(signature)
            if chosen is None or chosen is obs:
                continue
            keys = _condition_cells(chosen.conditions, {})
            dimensions = _decimal_dimensions(chosen, keys)
            dimensions.update(_decimal_dimensions(obs, _condition_cells(obs.conditions, {})))
            unique[signature] = replace(
                chosen, value_decimal=chosen.value_decimal or obs.value_decimal,
                error_decimal=chosen.error_decimal or obs.error_decimal, n_decimal=None in dimensions,
                condition_decimals=tuple(key in dimensions for key in keys))
        # Keep both incompatible readings, in source order, for manual verification.
        replacements[indices[0]] = list(unique.values())
        skipped.update(indices[1:])
    for i, obs in enumerate(candidates):
        if i not in skipped:
            yield from replacements.get(i, (obs,))


def observation_cells(observations, *, summary_origins=False):
    """Make the editable table's cells and source list in final Excel units."""
    conditions, names, units, sources = {}, {}, defaultdict(set), {}
    errors = defaultdict(set)
    chart_error_headers = defaultdict(set)
    chart_titles = set()   # columns whose title came from a chart heading
    rows = []
    for obs in _deduplicate_cells(observations):
        check_stop()
        stated = obs.family if str(obs.family or "").startswith("extra:") else column_family(obs.metric)
        chart_heading = stated.startswith("extra:chart:")
        family = "extra:" + stated[len("extra:chart:"):] if chart_heading else stated
        chart_titles.add(family) if chart_heading else None
        if obs.keep_row:
            sources[normalize_source(obs.source)] = None
            dimensions = _condition_cells(obs.conditions, conditions)
            rows.append(_Row(dimensions, obs.n, {}, None, decimal_dimensions=_decimal_dimensions(obs, dimensions),
                             kept_observation=obs if summary_origins else None))
            continue
        if not family.startswith("extra:"):
            continue
        if not (_known(obs.value) or _known(obs.error)):
            continue
        source = normalize_source(obs.source)
        sources[source] = None
        if chart_heading and not obs.unit:
            # The chart heading is kept verbatim; only a bare symbol takes the agreed spelling.
            name = obs.metric
            if not metric_heading(name)[1]:
                name = canonical_metric(name)
        else:
            name = canonical_metric(metric_heading(obs.metric)[0] if obs.family else obs.metric)
        names.setdefault(family, name or family)
        value, value_unit = _sheet_number(obs.value, obs.unit, pending=obs.value_pending)
        error, error_unit = _sheet_number(obs.error, obs.error_unit or obs.unit, error=True, pending=obs.error_pending)
        if value is not None:
            units[family].add(value_unit)
        if error is not None:
            units[family].add(error_unit)
            errors[family].add(obs.statistic_type)
            if obs.chart_error_header:
                chart_error_headers[family].add(obs.chart_error_header)
        local_id = (source, obs.row_id) if obs.row_id is not None else None
        data = (obs, value, error, value_unit, error_unit)
        dimensions = _condition_cells(obs.conditions, conditions)
        refs = {}
        for key, location in zip(dimensions, obs.condition_sources):
            if location:
                refs[key] = {location} if isinstance(location, str) else set(location)
        rows.append(_Row(dimensions, obs.n, {family: data}, local_id, refs, _decimal_dimensions(obs, dimensions)))
    rows = _pair_rows(_pair_rows(rows, local=True), local=False)
    if not rows:
        return [], list(sources)

    headers = []
    def heading(title, role, **fields):
        headers.append(dict(row=0, col=len(headers), text=title, table_role=role, row_role="header", **fields))

    heading("n(leaves)", "identifier", is_leaf_count=True)
    for title in conditions.values():
        heading(title, "identifier")
    # A 族在前、气孔导度族其次、其余按首次出现的顺序（族内不同参数各占一列）。
    order = sorted(names, key=lambda family: _column_rank(names[family]))
    for family in order:
        unit = next(iter(units[family])) if len(units[family]) == 1 else ""
        fields = dict(family=family, pair_id=family, source_unit=unit)
        if family in chart_titles:
            fields["chart_heading"] = True
        heading(f"{names[family]}({unit})" if unit else names[family], "value", **fields)
        if family in errors:
            error_name = metric_heading(names[family])[0] if family in chart_titles else names[family]
            kinds = errors[family]
            if len(chart_error_headers[family]) == 1:
                title = next(iter(chart_error_headers[family]))
                heading(title, "error", display_title=title, **fields)
            elif len(kinds) == 1 and kinds <= {"SD", "SE"}:
                kind = next(iter(kinds))
                title = f"{error_name}-{kind}"
                heading(title, "error", display_title=title, statistic_type=kind, **fields)
            else:
                heading(error_name + "-error", "error", **fields)

    cells = list(headers)
    dimension_keys = [None, *conditions]
    for r, row in enumerate(rows, 1):
        check_stop()
        dim_values = [row.n, *(row.conditions.get(key) for key in conditions)]
        chart_dimensions = {}
        if summary_origins:
            members = [data[0] for data in row.metrics.values()] or [row.kept_observation]
            for member in members:
                if member and member.condition_decimal_eligible:
                    for key, eligible in zip(_condition_cells(member.conditions, {}), member.condition_decimal_eligible):
                        chart_dimensions[key] = chart_dimensions.get(key, True) and eligible
        for header in headers:
            c = header["col"]
            cell = dict(row=r, col=c, text=None, row_role="observation")
            cells.append(cell)
            if c < len(dim_values):
                key = dimension_keys[c]
                scalar, mask = _condition_value(header["text"], dim_values[c])
                cell["text"] = scalar
                if key in row.decimal_dimensions and (type(scalar) in (int, float)
                                                      or numeric_condition_text(scalar, header["text"]) is not None):
                    cell["decimal_display"] = True
                if key in chart_dimensions:
                    cell["summary_numeric"] = chart_dimensions[key]
                if c == 0 and row.kept_observation:
                    _set_summary_origin(cell, row.kept_observation)
                if mask:
                    cell["number_mask"] = mask
                sources_for_cell = row.condition_sources.get(key)
                if sources_for_cell:
                    cell["condition_sources"] = sorted(sources_for_cell)
                continue
            family = header["family"]
            if family not in row.metrics:
                continue
            obs, value, error, vu, eu = row.metrics[family]
            is_error = header["table_role"] == "error"
            if is_error:
                number, unit, decimal_display, pending = error, eu, obs.error_decimal, obs.error_pending
            else:
                number, unit, decimal_display, pending = value, vu, obs.value_decimal, obs.value_pending
            cell.update(text=number, source_unit=unit)
            if summary_origins:
                _set_summary_origin(cell, obs)
            if decimal_display and not pending:
                cell["decimal_display"] = True
            if obs.statistic_type:
                cell["statistic_type"] = obs.statistic_type
                if obs.chart_error_header and is_error:
                    cell["chart_error_type"] = obs.statistic_type
            if obs.source_key:
                cell["source_key"] = obs.source_key
            if obs.error_source_key:
                cell["error_source_key"] = obs.error_source_key
            if obs.note:
                cell["observation_note"] = obs.note
            if obs.manual:
                cell["manual_edit"] = True
            if pending:
                cell.update(needs_review=True, raw_text=cell["text"])
            if len(units[family]) > 1:
                cell["excel_unit"] = cell["source_unit"]
    return cells, list(sources)


def _set_summary_origin(cell, obs):
    row_id = obs.row_id
    if isinstance(row_id, (list, tuple)) and row_id:
        cell["summary_target"] = row_id[0]
        # A materialized editor row number changes when the user moves rows.
        if not (len(row_id) > 1 and row_id[1] == "edited"):
            cell["summary_origin"] = row_id


def _summary_hash(parts):
    encoded = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return sha256(encoded.encode("utf-8")).hexdigest()


def _summary_positions(cells, headings, header_rows, target_id):
    """Bind output cells to printed measurements or chart objects, across layout changes."""
    roles = {}
    for col, header in headings.items():
        role = header.get("table_role", "")
        title = str(header.get("text") or "")
        if role in ("value", "error", "standalone_error"):
            name = _STAT_SUFFIX.sub("", metric_heading(title)[0]) if role != "value" else title
            identity = header.get("family") or column_family(name)
        else:
            name = " ".join(_text(title).casefold().split())
            identity = _CONDITIONS.get(name, name)
        roles[col] = (role, identity)

    rows = defaultdict(list)
    for entry in cells:
        if entry["row"] >= header_rows:
            rows[entry["row"]].append(entry)
    grouped = defaultdict(list)
    row_contents, column_contents = {}, defaultdict(list)
    for r, entries in rows.items():
        check_stop()
        owners, targets, printed_rows = {}, set(), set()
        fingerprint = []
        for entry in entries:
            col = entry["col"]
            role = roles.get(col, ("", ""))[0]
            source = entry.get("error_source_key") if role in ("error", "standalone_error") else None
            source = source or entry.get("source_key")
            if source:
                owners[col] = _summary_hash(("printed-cell", source))
            elif entry.get("summary_origin"):
                owners[col] = _summary_hash(("object", entry["summary_origin"]))
            if entry.get("summary_target"):
                targets.add(str(entry["summary_target"]))
            if entry.get("source_row") is not None:
                printed_rows.add((entry.get("source_page") or 0, entry["source_row"]))
            if _known(entry.get("text")):
                raw = (roles.get(col), entry.get("text"), entry.get("source_unit", ""))
                fingerprint.append(_summary_hash(raw))
        row_contents[r] = _summary_hash(sorted(fingerprint))
        scope = sorted(targets) or ([target_id] if target_id else [])
        if owners:
            row_owner = sorted(set(owners.values()))
        elif printed_rows:
            row_owner = ("printed-row", scope, sorted(printed_rows))
        else:
            row_owner = ("contents", scope, row_contents[r])
        # A sample may occupy several source columns but has one output cell (C).
        grouped[_summary_hash((row_owner, "n(leaves)"))].append((r, -1))
        for entry in entries:
            col = entry["col"]
            key = _summary_hash((owners.get(col, row_owner), roles.get(col)))
            grouped[key].append((r, col))
            column_contents[col].append(_summary_hash((row_contents[r], entry.get("text"))))

    result = {}
    column_fingerprints = {}
    for base, positions in grouped.items():
        if len(positions) == 1:
            result[positions[0]] = base
            continue
        # Conflicting crops and repeated titles need the actual row/column
        # contents. Occurrence breaks ties only for otherwise identical copies.
        seen = Counter()
        for r, col in positions:
            if col not in column_fingerprints:
                column_fingerprints[col] = _summary_hash(sorted(column_contents.get(col, ())))
            signature = (base, row_contents[r], column_fingerprints[col])
            seen[signature] += 1
            result[r, col] = _summary_hash((signature, seen[signature]))
    return result


def _write_cells(workbook, cells, sources, *, header_rows=1, decimal_keys=None, summary_decimals=(), target_id=""):
    from app.tables.numeric_export import pending_cell, table_decimal_headers, table_decimal_text, visible_table_value

    sheet = workbook.active
    sheet.title = "Sheet1"
    _cell(sheet, 1, 1, "A&GS from " + " and ".join(sources))
    widths = defaultdict(int)
    headings = {entry["col"]: entry for entry in cells if entry["row"] == 0}
    record_keys = decimal_keys is not None or bool(summary_decimals)
    if record_keys:
        key_headings = table_decimal_headers(cells, header_rows)
        positions = _summary_positions(cells, key_headings, header_rows, target_id)
    sample_cols = {col for col, header in headings.items() if is_leaf_header(visible_table_value(header))}
    samples = defaultdict(list)
    decimal_samples = set()
    available_samples = set()
    type_prompts = {}
    _cell(sheet, 4, 3, "n(leaves)").font = Font(name="宋体", size=11, bold=True)
    widths[3] = len("n(leaves)")
    for entry in cells:
        col = entry["col"]
        r = entry["row"] + 4
        value = visible_table_value(entry)
        decimal_display = (entry.get("decimal_display") and entry["row"] >= header_rows
                           and not entry.get("input_invalid") and not pending_cell(entry))
        if col in sample_cols:
            if entry["row"] >= header_rows:
                samples[r].append(value)
                if decimal_display and _known(value):
                    decimal_samples.add(r)
                if record_keys and _known(value) and table_decimal_text(entry, key_headings.get(col, {})) is not None:
                    available_samples.add(r)
            continue
        c = col + 4 - sum(s < col for s in sample_cols)
        if entry["row"] == 0 and (entry.get("chart_heading")
                                  or str(entry.get("family", "")).startswith("extra:chart:")):
            # This is the retained chart heading, not a source-table input to reparse.
            value = entry["text"]
        mask = entry.get("number_mask")
        header = headings.get(entry["col"], {})
        if entry["row"] >= header_rows and header.get("table_role") in ("identifier", "custom"):
            if entry.get("manual_edit") and "input_text" in entry:
                value, mask = _condition_value(header.get("text", ""), entry["input_text"])
            elif isinstance(value, str):
                value, mask = _condition_value(header.get("text", ""), value)
            if decimal_display and type(value) not in (int, float):
                decimal_display = numeric_condition_text(value, header.get("text", "")) is not None
        if record_keys and entry["row"] >= header_rows and not mask and entry.get("summary_numeric", True):
            # A quantitative chart X field can have an arbitrary heading. Its
            # axis already determined eligibility when building the observation.
            quantity_header = None if entry.get("summary_numeric") else key_headings.get(col, {})
            if table_decimal_text(entry, quantity_header) is not None:
                stable_key = positions[entry["row"], col]
                if decimal_keys is not None:
                    decimal_keys[r, c] = stable_key
                decimal_display = decimal_display or stable_key in summary_decimals
        cell = _cell(sheet, r, c, value, mask=mask, unit=entry.get("excel_unit"), decimal_display=decimal_display)
        kind = entry.get("chart_error_type")
        if kind and value is not None:
            from openpyxl.worksheet.datavalidation import DataValidation
            if kind not in type_prompts:
                prompt = DataValidation(showInputMessage=True,promptTitle="误差类型",prompt=str(kind)[:255])
                sheet.add_data_validation(prompt)
                type_prompts[kind] = prompt
            type_prompts[kind].add(cell)
        if entry["row"] < header_rows:
            cell.font = Font(name="宋体", size=11, bold=True)
        if value is not None:
            widths[c] = max(widths[c], len(str(value)) + len(entry.get("excel_unit") or ""))
    for r, values in samples.items():
        value, mask = _condition_value("n(leaves)", sample_count(values))
        decimal_display = r in decimal_samples
        eligible = ((decimal_display or r in available_samples)
                    and numeric_condition_text(value, "n(leaves)") is not None)
        if r in available_samples and eligible:
            stable_key = positions[r - 4, -1]
            if decimal_keys is not None:
                decimal_keys[r, 3] = stable_key
            decimal_display = decimal_display or stable_key in summary_decimals
        _cell(sheet, r, 3, value, mask=mask, decimal_display=decimal_display and eligible)
        if value is not None:
            widths[3] = max(widths[3], len(str(value)))
    for c, width in widths.items():
        sheet.column_dimensions[get_column_letter(c)].width = min(65, max(12, width + 3))
    return sheet


def write_observations(workbook, observations, *, decimal_keys=None, summary_decimals=()):
    cells, sources = observation_cells(observations, summary_origins=decimal_keys is not None or bool(summary_decimals))
    if not cells:
        cells = [dict(row=0, col=0, text="n(leaves)", table_role="identifier")]
    return _write_cells(workbook, cells, sources, decimal_keys=decimal_keys, summary_decimals=summary_decimals)


def project_observations(project, *, point_notes=None, summary_origins=False):
    from app.workbench.printed_conditions import prepare_printed_conditions
    prepare_printed_conditions(project)
    from app.io.paper_chart import chart_observations
    from app.tables.selected_view import export_table_observations

    if point_notes is None:
        from app.io.paper_evidence import paper_evidence
        _, point_notes = paper_evidence(project)
    for target in project.targets:
        check_stop()
        if target.merged_into:
            continue
        if target.kind == "table":
            yield from export_table_observations(project, target)
        else:
            yield from chart_observations(target, point_notes, focus=project.view_state.get("points_focus_mode", True),
                                          summary_origins=summary_origins)


def table_output_conflicts(project, target):
    """Explain incompatible manual readings of one printed cell on the selected table page."""
    from app.tables.selected_view import edited_observations

    if project is None or "cells" not in target.table_output:
        return ""
    selected = {obs.source_key: _quantity_signature(obs) for obs in edited_observations(target)
                if obs.source_key and obs.manual}
    if not selected:
        return ""
    others = []
    for other in project.targets:
        if (other is target or other.kind != "table" or other.page_no != target.page_no
                or other.merged_into or "cells" not in other.table_output):
            continue
        if any(obs.manual and obs.source_key in selected and selected[obs.source_key] != _quantity_signature(obs)
               for obs in edited_observations(other)):
            others.append(f"{other.figure_no or '表格'}（{other.target_id}）")
    if not others:
        return ""
    return f"第 {target.page_no} 页同一原文格在重叠选框中有不同的人工内容，已分别保留。请核对 " + "、".join(others)


def write_paper_sheet(workbook, project, *, decimal_keys=None):
    """Write Sheet1 and optionally report eligible Excel coordinates and their persistent source keys."""
    summary_decimals = set((getattr(project, "export_overrides", None) or {}).get("decimal_summary_cells") or ())
    if decimal_keys is not None:
        decimal_keys.clear()
    targets = [t for t in project.targets if not t.merged_into]
    if len(targets) == 1 and targets[0].kind == "table":
        from app.tables.selected_view import selected_table_view
        target = targets[0]
        view = selected_table_view(project, target)
        return _write_cells(workbook, view.table_cells, [normalize_source(target.figure_no)] if view.table_cells else [],
                            header_rows=view.table_header_rows, target_id=target.target_id,
                            decimal_keys=decimal_keys, summary_decimals=summary_decimals)
    observations = project_observations(project, point_notes={},
                                        summary_origins=decimal_keys is not None or bool(summary_decimals))
    return write_observations(workbook, observations, decimal_keys=decimal_keys, summary_decimals=summary_decimals)
