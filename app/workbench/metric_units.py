"""Axis-bound metric metadata and deterministic, dimension-checked unit conversion.

No numeric inference: a unit must be stated by the axis/schema/table. Values in
the project are always in the source unit; conversion is an export-only view.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
import unicodedata


def metric_id(name: str) -> str:
    return re.sub(r"[\s_]", "", unicodedata.normalize("NFKC", name or "")).casefold()


@dataclass(frozen=True)
class Unit:
    dimensions: tuple
    factor: float = 1.0
    offset: float = 0.0
    substance: str = ""
    area_basis: str = ""

    @property
    def signature(self):
        return self.dimensions, self.substance, self.area_basis


# Each atom is (dimension, SI multiplier); prefixes are case sensitive.
_ATOMS = {"mol": ("amount", 1.), "m": ("length", 1.), "g": ("mass", .001),
          "s": ("time", 1.), "min": ("time", 60.), "h": ("time", 3600.),
          "d": ("time", 86400.), "day": ("time", 86400.),
          "Pa": ("pressure", 1.), "L": ("volume", .001),
          "ha": ("area", 10000.), "kg": ("mass", 1.)}
for _base in ("mol", "m", "g", "s", "Pa", "L"):
    for _prefix, _factor in (("n", 1e-9), ("u", 1e-6), ("m", .001),
                             ("c", .01), ("d", .1), ("k", 1e3), ("M", 1e6)):
        _ATOMS.setdefault(_prefix + _base, (_ATOMS[_base][0], _ATOMS[_base][1]*_factor))
_ATOMS.update({'pmol': ('amount', 1e-12), 'fmol': ('amount', 1e-15)})
_MOLES = {symbol:factor for symbol,(dimension,factor) in _ATOMS.items() if dimension == 'amount'}
_MOLE_PREFIX = re.compile('|'.join(sorted(_MOLES, key=len, reverse=True)))
_TOKEN = re.compile("(" + "|".join(sorted(_ATOMS, key=len, reverse=True)) + r")(?:\^?([+-]?\d+))?")
_FLUX_DIMENSIONS = (("amount", 1), ("length", -2), ("time", -1))
_HEADING = re.compile(r"^(.*?)[(（\[]((?:[^()（）\[\]]|\([\w]+\))+)[)）\]]\s*$", re.S)


def _flux_parts(text):
    """Recognize a molar prefix only when both flux exponents are explicit."""
    unit = unicodedata.normalize("NFKC", text or "").strip().replace("µ", "u").replace("μ", "u")
    unit = unit.replace("−", "-").replace("–", "-")
    unit = re.sub(r'^u\s+mol', 'umol', unit)
    prefix = _MOLE_PREFIX.match(unit)
    if prefix is None:
        return None
    rest = re.sub(r"[.·⋅\s]+", "", unit[prefix.end():])
    species = r'(?:(?i:CO2|H2O|O3|NO2|O2|CH4|photons?)|(?:[A-Z][a-z]?\d*)+)'
    rest = re.sub(r'\((' + species + r')\)', r'\1', rest)
    terms = re.fullmatch('(' + species + r')?m\^?-2(ground|leaf)?s\^?-1', rest)
    if terms:
        return re.sub(r"\s+", "", prefix[0]), (terms[1] or "").upper(), (terms[2] or "").lower()
    return None


def _flux_spelling(prefix, substance, basis):
    gas = f" {substance}" if substance else ""
    area = f" {basis}" if basis else ""
    return f"{prefix}{gas}.m-2{area}.s-1"


def flux_display_unit(text):
    """Format a proved molar flux; conversion and grouping retain the full source identity."""
    unit = parse_unit(text)
    if unit and unit.dimensions == _FLUX_DIMENSIONS:
        for prefix, factor in _MOLES.items():
            if math.isclose(unit.factor, factor, rel_tol=1e-12):
                return f'{prefix}.m-2.s-1'
    return None


def normalize_flux_heading(label):
    match = _HEADING.fullmatch(label)
    spelling = flux_display_unit(match[2]) if match else None
    if spelling and match[1].strip():
        return f"{match[1].rstrip()}({spelling})"
    return label


def unresolved_flux_heading(label):
    heading = _HEADING.fullmatch(label)
    if heading and flux_display_unit(heading[2]):
        return False
    match = re.search(r"[(（\[]([^()（）\[\]]*)[)）\]]?\s*$", label)
    if not match:
        return False
    unit = unicodedata.normalize("NFKC", match[1]).strip().replace("−", "-")
    looks_like_flux = bool(_amount_prefix(unit) or (
        re.search(r"m[.\s^]*-\d", unit) and re.search(r"s[.\s^]*-\d", unit)))
    return looks_like_flux and (not _HEADING.fullmatch(label) or not point_export_unit({"unit": unit}))


def _amount_prefix(text):
    unit = unicodedata.normalize("NFKC", text or "").strip().replace("μ", "u").replace("µ", "u")
    match = _MOLE_PREFIX.match(re.sub(r'^u\s+mol', 'umol', unit))
    return re.sub(r"\s+", "", match[0]) if match else ""


_MOLAR_TOKEN = re.compile(r"[uµμm]?mol", re.I)


def complete_metric_heading(text: str) -> str:
    """Expand the point-page shorthand ``Amol`` / ``A mol`` into ``A(mol.m-2.s-1)``.

    Only a trailing molar token is a unit: the single letter before ``mol`` selects
    umol or mmol, so ``Asatmol`` keeps ``Asat`` while ``Asat`` alone stays bare.
    A flux typed without brackets (``A umol m-2 s-1``) is bracketed as well.
    Anything else is returned as typed.
    """
    typed = (text or "").strip()
    for token in _MOLAR_TOKEN.finditer(typed):
        name, tail = typed[:token.start()].strip(), typed[token.start():]
        if not name:
            continue
        bare = re.fullmatch(r"([uµμm])?mol", tail, re.I)
        spelling = (f"{(bare[1] or '').replace('µ', 'u').replace('μ', 'u').lower()}mol.m-2.s-1" if bare
                    else flux_display_unit(tail))
        if spelling:
            from app.io.paper_sheet import canonical_metric
            return f"{canonical_metric(name)}({spelling})"
    return text


def point_export_unit(metric) -> str | None:
    """Digitized fluxes share a µmol destination irrespective of the name of the quantity."""
    text = metric.get("unit", "")
    unit = parse_unit(text)
    if flux_display_unit(text) and unit:
        return _flux_spelling("umol", unit.substance, unit.area_basis)
    return None


def parse_unit(text: str) -> Unit | None:
    """Parse a closed scientific unit expression, rejecting unconsumed words.

    Keeps gas identity: CO2 and H2O conductance must not be silently merged.
    """
    flux = _flux_parts(text)
    if flux:
        prefix, gas, basis = flux
        return Unit(_FLUX_DIMENSIONS, _MOLES[prefix],
                    substance=gas, area_basis=basis)
    s = unicodedata.normalize("NFKC", text or "").strip().replace("μ", "u").replace("µ", "u")
    s = s.replace("−", "-").replace("–", "-").replace("**", "^")
    scientific = re.fullmatch(r"10\^?([+-]\d{1,2})\s*(.+)", s)
    if scientific:
        inner = parse_unit(scientific[2])
        if inner and not inner.offset:
            return Unit(inner.dimensions, inner.factor * 10**int(scientific[1]),
                        substance=inner.substance, area_basis=inner.area_basis)
        return None
    s = re.sub(r"\bper\b", "/", s)
    if s in ("°C", "degC", "Celsius"):
        return Unit((("temperature", 1),), 1., 273.15)
    if s in ("°F", "degF", "Fahrenheit"):
        return Unit((("temperature", 1),), 5/9, 273.15-32*5/9)
    if s == "K":
        return Unit((("temperature", 1),))
    if s in ("%", "‰", "ppm", "ppb", "1", "dimensionless", "无量纲"):
        return Unit((), {"%":.01,"‰":.001,"ppm":1e-6,"ppb":1e-9}.get(s,1.))
    s = re.sub(r"\bu\s+mol\b", "umol", s)
    substances = re.findall(r"(?<![A-Za-z])(CO2|H2O|O3)(?![A-Za-z])", s)
    if len(set(substances)) > 1:
        return None
    s = re.sub(r"(?<![A-Za-z])(CO2|H2O|O3)(?![A-Za-z])", "", s)
    basis = re.search(r"\bm(?:\^?-2)\s+(ground|leaf)\b", s)
    if basis:
        s = s[:basis.start(1)] + s[basis.end(1):]
    # Separators carry meaning: m s-1 is velocity, ms-1 is inverse milliseconds.
    s = re.sub(r"[\s.·⋅*]+", " ", s).strip()
    if not s:
        return None
    dims, scale, pos, denominator = {}, 1., 0, False
    last_end, last_power = -1, None
    while pos < len(s):
        if s[pos] == " ":
            pos += 1
            continue
        if s[pos] == "/":
            if pos == 0 or pos == len(s)-1:
                return None
            denominator, pos = True, pos+1
            continue
        match = _TOKEN.match(s, pos)
        if not match:
            return None
        atom, power = match.groups()
        if pos == last_end and power is None and last_power is None:
            # Two adjacent bare symbols need a separator ("gs" is a metric
            # name, not g*s). Exponent-delimited OCR forms m-2s-1 remain valid.
            return None
        exponent = int(power or 1)
        if denominator:
            exponent = -exponent
        dimension, factor = _ATOMS[atom]
        if dimension == "area":
            dimension, exponent = "length", exponent*2
            factor = math.sqrt(factor)
        elif dimension == "volume":
            dimension, exponent = "length", exponent*3
            factor = factor**(1/3)
        if abs(exponent) > 12:
            return None
        dims[dimension] = dims.get(dimension, 0)+exponent
        scale *= factor**exponent
        pos = match.end()
        last_end, last_power = pos, power
    return Unit(tuple(sorted((k,v) for k,v in dims.items() if v)), scale,
                substance=substances[0] if substances else "", area_basis=basis[1] if basis else "")


def split_metric_label(label: str) -> tuple[str, str]:
    """Separate a stated trailing unit; do not misread qualifiers as units."""
    text = (label or "").strip()
    match = _HEADING.fullmatch(text)
    if match and parse_unit(match[2]):
        return match[1].strip(), match[2].strip()
    return text, ""


UNKNOWN_X_TITLE = '横轴名称待确认'


def caption_category_title(caption, labels):
    """Use a caption's stated category only when the axis has multiple named levels."""
    if len({s for s in labels if re.search(r'[A-Za-z]', s)}) < 2:
        return ''
    # A cardinal phrase identifies the variable; just mentioning a cultivar
    # elsewhere (for example in a caption describing two continuous axes) does not.
    kinds = re.findall(r'\b(?:two|three|four|five|six|several|different|\d+)\s+'
                       r'(?:[\w-]+\s+){0,2}?(cultivars?|varieties|genotypes?|species)\b',
                       caption or '', re.I)
    names = {'cultivars':'Cultivar','cultivar':'Cultivar','varieties':'Variety',
             'genotypes':'Genotype','genotype':'Genotype','species':'Species'}
    titles = {names[v.lower()] for v in kinds}
    return titles.pop() if len(titles) == 1 else ''


def x_axis_heading(target, panel):
    """Return one panel's X title for both point grids and the workbook."""
    axis = panel.group('x') if panel else None
    schema = getattr(target, 'figure_schema', None)
    shared = (schema.x_var or {}) if schema else {}
    name, unit = ((axis.label or '').strip(), (axis.unit or '').strip()) if axis else ('', '')
    confirmed = schema.sources.get('semantic_capture', {}) if schema else {}
    manual = axis and any(r.get('axis_group_id') == axis.group_id and
                          r.get('field') in ('axis_label', 'axis_unit') for r in confirmed.values())
    if not manual:
        if not name or name in ('X', 'x', 'X轴', '?'):
            name = (shared.get('name') or '').strip()
        if (name and not unit and name == shared.get('name')
                and not axis_unit_is_manual(target, panel, axis)):
            unit = shared.get('unit') or ''
        if not name or name in ('X', 'x', 'X轴', '?'):
            name = caption_category_title(getattr(target,'caption',''), [tick.text for tick in axis.ticks] if axis else [])
    return f'{name} ({unit})' if name and unit else name or UNKNOWN_X_TITLE


def axis_unit_is_manual(target, panel, axis) -> bool:
    schema = getattr(target, 'figure_schema', None)
    if not schema or not axis:
        return False
    sources = schema.sources
    if 'unit' in sources.get('axis_manual_fields', {}).get(panel.panel_id, {}).get(axis.group_id, {}):
        return True
    return any(r.get('field') == 'axis_unit' and r.get('panel_id') == panel.panel_id
               and r.get('axis_group_id') == axis.group_id
               and r.get('source') != 'semantic_capture_automatic'
               for r in sources.get('semantic_capture', {}).values())


def set_manual_axis_unit(target, panel, axis, value):
    """Keep explicit blank units distinct from missing automatic recognition."""
    from .figure_schema import FigureSchema
    if target.figure_schema is None:
        target.figure_schema = FigureSchema(figure_no=target.figure_no)
    axis.unit = value
    panel.point_table.get('header_source_units', {}).pop(axis.group_id, None)
    per_axis = panel.point_table.get("axis_y_headers", {})
    if axis.group_id in per_axis:
        label = per_axis[axis.group_id]
        match = _HEADING.fullmatch(label)
        if match:
            label = match[1].rstrip()
        per_axis[axis.group_id] = normalize_flux_heading(f"{label}({value})") if value else label
    if (axis.role == "y" and len([a for a in panel.axis_groups if a.role == "y"]) == 1
            and panel.point_table.get("header_unit_axis") in (None, axis.group_id)):
        headers = panel.point_table.get("headers", {})
        label, old_unit = split_metric_label(headers.get("y_value", ""))
        if _flux_parts(old_unit):
            headers["y_value"] = normalize_flux_heading(f"{label}({value})") if value else label
        panel.point_table.pop("header_unit_axis", None)
    target.figure_schema.sources.setdefault('axis_manual_fields', {}).setdefault(
        panel.panel_id, {}).setdefault(axis.group_id, {})['unit'] = value
    for metric in target.figure_schema.metrics:
        if metric.get('panel_id') == panel.panel_id and metric.get('axis_group_id') == axis.group_id:
            metric['unit'] = value


def point_metric_heading(target, panel, axis, *, display_default=True) -> str:
    """Format the point-page label without changing the source metric or unit."""
    metric = series_metric(target, panel, axis=axis)
    name = metric["name"] if metric["name"] != "value" else "纵轴名称待确认"
    unit = metric["unit"]
    if display_default and not axis_unit_is_manual(target, panel, axis):
        unit = "umol.m-2.s-1"
    return normalize_flux_heading(f"{name}({unit})") if unit else name


def _owns_schema_metric(target, panel, group, metric):
    """An unbound legacy label needs exactly one possible Y axis in its scope."""
    if metric.get("axis_group_id"):
        return group is not None and metric["axis_group_id"] == group.group_id
    owners = []
    for candidate in target.panels:
        if metric.get("panel_id") and metric["panel_id"] != candidate.panel_id:
            continue
        axes = [axis for axis in candidate.axis_groups if axis.role == "y"]
        for axis in axes or [None]:
            side = axis.side if axis is not None else "left"
            if metric.get("axis") in (None, "", side, f"Y({side})"):
                owners.append((candidate.panel_id, axis.group_id if axis else None))
    return owners == [(panel.panel_id, group.group_id if group else None)]


def series_metric(target, panel, series=None, *, axis=None) -> dict:
    groups = [g for g in panel.axis_groups if g.role == "y"]
    group = axis or next((g for g in groups if series and g.group_id == series.axis_group_id), None)
    binding = series.axis_group_id if series else ""
    if group is None and len(groups) == 1 and not binding:
        group = groups[0]
    name, inline_unit = split_metric_label(group.label if group else "")
    unit = (group.unit if group else "") or inline_unit
    schema = getattr(target, "figure_schema", None)
    candidates = list(schema.metrics if schema else [])
    binding = group.group_id if group else binding
    candidates = [m for m in candidates
                  if (not m.get("panel_id") or m["panel_id"] == panel.panel_id)
                  and (not m.get("axis_group_id") or m["axis_group_id"] == binding)]
    # New schemas retain the binding; old schemas are usable only if unambiguous.
    if group:
        bound = [m for m in candidates if m.get("axis_group_id") == group.group_id]
        candidates = bound or [m for m in candidates if not m.get("axis_group_id")
                              and (not m.get("panel_id") or m["panel_id"] == panel.panel_id)]
        side = "right" if group.side == "right" else "left"
        candidates = [m for m in candidates if m.get("axis") in (None,"",side,f"Y({side})")]
    if name:
        candidates = [m for m in candidates if metric_id(split_metric_label(m.get("name", ""))[0]) == metric_id(name)]
    elif len(target.panels) > 1 or len(groups) > 1:
        candidates = [m for m in candidates if _owns_schema_metric(target, panel, group, m)]
    identities = {metric_id(split_metric_label(m.get("name", ""))[0]) for m in candidates}
    if not name and len(identities) == 1 and candidates:
        name, inline_unit = split_metric_label(candidates[0].get("name", ""))
        unit = unit or inline_unit
    if not unit:
        units = {m.get("unit") or split_metric_label(m.get("name", ""))[1] for m in candidates}
        units.discard("")
        if len(units) == 1:
            unit = units.pop()
    if axis_unit_is_manual(target, panel, group):
        unit = group.unit
    if group and (len(groups) == 1 or group.group_id == panel.point_table.get("header_unit_axis")
                  or group.group_id in panel.point_table.get("axis_y_headers", {})):
        from .point_table import scoped_point_settings
        header = scoped_point_settings(panel, group.group_id).get("headers", {}).get("y_value", "")
        header_name, header_unit = split_metric_label(header)
        if not header_unit:
            header_name, header_unit = split_metric_label(normalize_flux_heading(header))
        if header and not header_unit:
            header_unit = panel.point_table.get('header_source_units', {}).get(group.group_id, '')
        stated = flux_display_unit(header_unit)
        if unresolved_flux_heading(header):
            return {"name": header_name, "unit": header_unit}
        heading_applies = (not axis_unit_is_manual(target, panel, group)
                           or panel.point_table.get("header_unit_axis") == group.group_id
                           or group.group_id in panel.point_table.get("axis_y_headers", {}))
        if stated and header_name and heading_applies:
            observed = parse_unit(unit)
            typed = parse_unit(header_unit)
            gas = typed.substance or (observed.substance if observed and observed.dimensions == _FLUX_DIMENSIONS else "")
            basis = typed.area_basis or (observed.area_basis if observed and observed.dimensions == _FLUX_DIMENSIONS else "")
            name, unit = header_name, _flux_spelling(stated.partition('.')[0], gas, basis)
        elif not unit and not axis_unit_is_manual(target, panel, group) and header_unit and header_name:
            name, unit = header_name, header_unit
    return {"name": name or "value", "unit": unit or ""}


def metric_key(metric: dict):
    unit = parse_unit(metric.get("unit", ""))
    signature = unit.signature if unit else ("unknown", metric.get("unit", "").strip())
    return metric_id(metric.get("name", "")), signature


def export_unit(metric: dict) -> str:
    source = metric.get("unit", "")
    parsed = parse_unit(source)
    flux = (("amount", 1), ("length", -2), ("time", -1))
    if parsed and not parsed.area_basis and parsed.dimensions == flux:
        name = metric_id(metric.get("name", ""))
        prefix = "mol" if name in ("gs", "gsw", "gsc") else "umol" if name in ("asat", "ps", "pn", "anet", "amax") else None
        if prefix:
            gas = f" {parsed.substance}" if parsed.substance else ""
            return f"{prefix}{gas}.m-2.s-1"
    return source


def convert_value(value, source: str, destination: str, *, error=False):
    if value is None or value == "":
        return ""
    if source == destination:
        return value
    a, b = parse_unit(source), parse_unit(destination)
    if a is None or b is None or a.signature != b.signature:
        raise ValueError(f"单位不能换算：{source or '未注明'} → {destination or '未注明'}")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"不能对非有限数值进行单位换算：{value!r}")
    return value*(a.factor/b.factor) + (0 if error else (a.offset-b.offset)/b.factor)


def metric_header(metric: dict, suffix: str = "") -> str:
    return f"{metric['name']}{suffix} ({metric.get('unit') or '单位待确认'})"


def table_metric(header):
    """Read the stored source unit, including legacy labels with an embedded unit."""
    text = str(header.get("text") or "").strip()
    name, printed_unit = split_metric_label(text)
    unit = header.get("source_unit", printed_unit) or ""
    if unit and not printed_unit and name.endswith(f"({unit})"):
        name = name[:-len(unit)-2].strip()
    error = header.get("table_role") in ("error", "standalone_error")
    if error:
        name = re.sub(r"[-_\s]+(?:error|sd|se|sem|ci)$", "", name, flags=re.I).strip()
    return {"name": name, "unit": unit, "error_kind": "error" if error else ""}


def table_metric_title(name, unit):
    unit = flux_display_unit(unit) or unit
    return f"{name}({unit})" if unit else name


def table_metrics(target) -> dict:
    """Explicit column headers only; adjacent bare SE/SD inherits its value unit."""
    headers = [cell for cell in target.table_cells if cell["row"] < target.table_header_rows]
    if any(cell.get("table_role") for cell in headers):
        # A pair can be split, moved or partially deleted in the saved layout.
        # Only measured columns participate in conversion; a custom column may have any title.
        pairs = {cell["pair_id"]: table_metric(cell) for cell in headers
                 if cell.get("table_role") == "value" and cell.get("pair_id")}
        result = {}
        for cell in headers:
            if cell.get("table_role") not in ("value", "error", "standalone_error"):
                continue
            metric = table_metric(cell)
            partner = pairs.get(cell.get("pair_id"))
            if metric["error_kind"] and partner:
                metric["name"] = partner["name"]
                if "source_unit" not in cell and not metric["unit"]:
                    metric["unit"] = partner["unit"]
            result[cell["col"]] = metric
        return result
    cols = sorted({c["col"] for c in target.table_cells})
    # These are source-text cells (mean ± error and possibly significance letters).
    # Export the whole column with its printed header and unit.
    composite = {c["col"] for c in target.table_cells if c["row"] >= target.table_header_rows
                 and re.match(r"^\s*[+−-]?\d[\d.,]*\s*±\s*\d",str(c["text"]))}
    result, previous = {}, None
    for col in cols:
        if col in composite:
            previous = None
            continue
        parts = [c["text"] for c in sorted(target.table_cells, key=lambda c:c["row"])
                 if c["col"] == col and c["row"] < target.table_header_rows]
        # Metric/unit and statistic may occupy different header rows.
        parts = [str(p).strip() for p in parts if str(p).strip()]
        parsed_parts = [("", p) if parse_unit(p) else split_metric_label(p) for p in parts]
        with_units = [(n,u) for n,u in parsed_parts if u]
        if len({(metric_id(n),u) for n,u in with_units}) > 1:
            previous = None
            continue
        name, unit = with_units[0] if with_units else (" ".join(parts), "")
        if unit and not name:
            names = [n for n,u in parsed_parts if n and not u
                     and n.upper() not in ("MEAN","VALUE","SD","SE","SEM","CI")]
            name = " ".join(names) or f"列{col+1}"
        statistic = next((p for p in parts if p.upper() in ("SD","SE","SEM","CI")), "")
        if statistic and with_units:
            name += "-" + statistic
        match = re.match(r"^(.*?)(?:[-_ ](SD|SE|SEM|CI|error))$", name, re.I)
        error_kind = match[2].lower() if match else ""
        if match:
            name = match[1].strip()
        elif name.upper() in ("SD", "SE", "SEM", "CI") and previous:
            error_kind, name, unit = name.lower(), previous["name"], unit or previous["unit"]
        if not unit and error_kind and previous and metric_id(name) == metric_id(previous["name"]):
            unit = previous["unit"]
        if unit:
            result[col] = {"name":name, "unit":unit, "error_kind":error_kind}
            if not error_kind:
                previous = result[col]
        else:
            previous = None
    return result


def _rotated_axis_titles(page, region):
    """Reassemble vertically typeset titles using glyph positions along the writing axis."""
    import pymupdf as fitz
    titles = []
    for block in page.get_text("rawdict", clip=region, flags=0)["blocks"]:
        lines = block.get("lines", [])
        if not lines or not all(abs(l["dir"][1]) > .95 for l in lines):
            continue
        direction = lines[0]["dir"][1]
        if any(l["dir"][1] * direction < 0 for l in lines):
            continue
        chars = [c for l in lines for span in l["spans"] for c in span["chars"]]
        if not chars:
            continue
        chars.sort(key=lambda c: direction * c["origin"][1])
        text = " ".join("".join(c["c"] for c in chars).split())
        name, unit = split_metric_label(text)
        box = fitz.Rect(block["bbox"])
        if name and unit and box.height > 2 * box.width:
            titles.append((name, unit, box))
    return titles


def _bind_rotated_units(target, panel, titles):
    from statistics import median
    groups = [g for g in panel.axis_groups if g.role == "y"]
    series = [s for s in panel.series if s.points]
    alias = panel.point_table.get("headers", {}).get("y_value", "") if len(groups) == 1 else ""
    alias_name, alias_unit = split_metric_label(alias)
    for group in groups:
        if group.unit or axis_unit_is_manual(target, panel, group):
            continue
        owners = [s for s in series if s.axis_group_id == group.group_id or
                  (not s.axis_group_id and len(groups) == 1)]
        xs = [target.transform.analysis_to_page(p.pixel_x, p.pixel_y)[0]
              for s in owners for p in s.points if p.pixel_x is not None and p.pixel_y is not None]
        ys = [target.transform.analysis_to_page(0, t.pixel)[1] for t in group.ticks if t.pixel is not None]
        if len(xs) < 2 or len(ys) < 2 or max(xs) <= min(xs) or max(ys) <= min(ys):
            continue
        native_ticks = [target.transform.analysis_to_page(*t.image_position)[0] for t in group.ticks
                        if t.image_position and t.source == "manual"]
        width = max(xs) - min(xs)
        if len(native_ticks) >= 2 and max(native_ticks) - min(native_ticks) <= .1 * width:
            axis_x = median(native_ticks)
        else:
            box = panel.plot_bbox_analysis or panel.bbox_analysis
            axis_x = target.transform.analysis_to_page(box[2] if group.side == "right" else box[0], 0)[0]
        left = axis_x < min(xs)
        if not left and axis_x <= max(xs):
            continue
        options = []
        for name, unit, text_box in titles:
            gap = axis_x - text_box.x1 if left else text_box.x0 - axis_x
            center = (text_box.y0 + text_box.y1) / 2
            if 0 <= gap <= max(3 * text_box.width, .25 * width) and min(ys) <= center <= max(ys):
                options.append((name, unit))
        if len(options) != 1:
            continue
        name, unit = options[0]
        label_name = group.label.partition("(")[0].strip()
        if label_name and metric_id(name) not in (metric_id(label_name), metric_id(alias_name)):
            continue
        if alias_unit:
            typed, printed = parse_unit(alias_unit), parse_unit(unit)
            if (typed.dimensions != printed.dimensions or typed.factor != printed.factor
                    or (typed.substance and typed.substance != printed.substance)
                    or (typed.area_basis and typed.area_basis != printed.area_basis)):
                continue
        group.unit = unit
        if not group.label or (alias_name and metric_id(label_name) == metric_id(alias_name)):
            group.label = alias_name if alias and alias_unit else name


def enrich_target_units(target, pdf) -> None:
    """Fill missing axis units from target-local PDF title lines, no reanalysis.

    Shared row labels are allowed only on the same plot band and same metric.
    Existing units (including manual ones) are never overwritten.
    """
    for panel in target.panels:
        for group in panel.axis_groups:
            if axis_unit_is_manual(target, panel, group):
                continue
            name, unit = split_metric_label(group.label)
            if unit and not group.unit:
                group.label, group.unit = name, unit
    if pdf is None or target.transform is None or not 1 <= target.page_no <= len(pdf):
        return
    import pymupdf as fitz
    region = fitz.Rect(target.bbox_pt)
    rotated = _rotated_axis_titles(pdf[target.page_no - 1], region)
    for panel in target.panels:
        _bind_rotated_units(target, panel, rotated)
    titles = []
    for block in pdf[target.page_no-1].get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            text = "".join(s["text"] for s in line["spans"])
            name, unit = split_metric_label(text)
            box = fitz.Rect(line["bbox"])
            if unit and region.contains(box):
                titles.append((name, unit, box))
    geometry = {}
    for panel in target.panels:
        box = panel.plot_bbox_analysis or panel.bbox_analysis
        geometry[panel.panel_id] = (*target.transform.analysis_to_page(box[0], box[1]),
                                   *target.transform.analysis_to_page(box[2], box[3]))
    owned_titles = []
    for name, unit, title_box in titles:
        owners = []
        for pid,(x1,y1,x2,y2) in geometry.items():
            if not y1 <= (title_box.y0+title_box.y1)/2 <= y2:
                continue
            if title_box.x1 <= x1:
                owners.append((x1-title_box.x1,pid,"left"))
            if title_box.x0 >= x2:
                owners.append((title_box.x0-x2,pid,"right"))
        owners.sort()
        # A title inside a narrow gutter can be either the preceding right axis
        # or the next left axis. Nearest-edge distance alone is not enough.
        plausible = [(pid,side) for distance,pid,side in owners
                     if distance <= max(3*min(title_box.width,title_box.height),
                                        .2*(geometry[pid][2]-geometry[pid][0]))]
        if any(p1!=p2 and s1!=s2 for p1,s1 in plausible for p2,s2 in plausible):
            continue
        if owners and (len(owners)==1 or owners[1][0]-owners[0][0] > .15*min(title_box.width,title_box.height)):
            _,pid,side=owners[0]
            owned_titles.append((name,unit,title_box,pid,side))
    for panel in target.panels:
        x1,y1,x2,y2 = geometry[panel.panel_id]
        for group in panel.axis_groups:
            if group.role != "y" or group.unit or not group.label or axis_unit_is_manual(target, panel, group):
                continue
            candidates = [(u,b,pid) for n,u,b,pid,side in owned_titles
                          if metric_id(n)==metric_id(group.label) and side==group.side
                          and y1 <= (b.y0+b.y1)/2 <= y2
                          and ((b.x0 >= x2 if group.side == "right" else b.x1 <= x1))]
            if not candidates:
                continue
            local = [c for c in candidates if c[2] == panel.panel_id]
            candidates = local or candidates
            # Shared labels must agree; a neighbor's opposite axis is never evidence.
            units = {c[0] for c in candidates}
            if len(units)==1:
                group.unit = units.pop()


def enrich_project_units(project) -> None:
    """Read only the embedded original; no network, numeric recompute or disk writes."""
    import pymupdf as fitz
    payload = getattr(project, "source_document_bytes", None)
    pdf = None
    try:
        needs_pdf = any(g.role == "y" and not g.unit and t.transform
                        for t in project.targets for p in t.panels for g in p.axis_groups)
        if needs_pdf and payload and payload.startswith(b"%PDF"):
            try:
                pdf = fitz.open(stream=payload, filetype="pdf")
            except (fitz.FileDataError, RuntimeError):
                # 元数据补全不能破坏既有工程保存/恢复；保留缺失状态供人工核对。
                from ..core.logger import get_logger
                get_logger("workbench.units").warning("原文不能读取，缺失单位保留待确认")
        for target in project.targets:
            enrich_target_units(target, pdf)
    finally:
        if pdf is not None:
            pdf.close()
