"""【E3↑】图表语义结构（figure schema）——7 字段（78 个人工 xlsx 全量普查定稿）。

字段（全部是名称/单位/因子/档位等语义，数值永远来自像素×定标换算——LLM 铁律）：
  1 figure_identity：图号（←caption 登记表，事实）+ A1 语义段（←caption，LLM）
  2 experiment_factors[]：每 treatment 列一因子 {name, levels[], source}（值来源映射：
    图例 marker / panel 标题 / X 轴类别）
  3 metrics[]：{name, unit, axis}
  4 x_var：{name, unit}（未知 → LLM 提案 '?'）
  5 replication：n(leaves)（caption "(n=…)" 有则读出并标注来源；找不到留空——用户允许）
  6 error_notation：{type: SD/SE/CI, significance: [P 档位]}
  7 stats_rows：ANOVA/p-value 行识别（不取值）

输入优先级（用户拍板）：高亮注释 > caption/图例/轴标签 >（不做全文）。
无 LLM 时规则兜底：图号/x_var/metrics 取登记表与轴标签；LLM 字段留空（不猜）。
schema 随工程持久化（ExtractionTarget.figure_schema），重开不丢。
"""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Optional

from ..core.logger import get_logger

logger = get_logger("workbench.schema")

_FIT_STAT = re.compile(r"(?<!\w)(?:AICc?|BIC|(?:adj\.?\s*)?R\s*(?:\^\s*)?[2²]|RMSE)\s*[=:：]\s*[+−-]?(?:\d|\.\d)", re.I)


def _duplicates_point_legend(factor, panel):
    """Collapse only proven legend projections; preserve edits and other factors."""
    if panel is None or factor.get('value_source') not in ('legend', 'series', 'series_name', 'semantic_capture'):
        return False
    field = 'factor:' + str(factor.get('name', ''))
    settings = panel.point_table
    if (field in settings.get('headers', {}) or field in settings.get('cleared_fields', [])
            or field in settings.get('deleted_fields', [])):
        return False
    points = [(s, p) for s in panel.series for p in s.points]
    if not points:
        return False
    for series, point in points:
        bound, value = bound_factor_value(factor, panel.panel_id, series.series_id)
        if not bound:
            value = series.name if series.name in factor.get('levels', []) else None
        values = point.extra.get('table_values', {})
        if (value is None or field in values or field in point.extra.get('manual_fields', [])
                or point.extra.get('legend_semantics', {}).get('value') != value
                or values.get('series') != value):
            return False
    return True


def point_table_factors(schema, panel=None):
    """Return table columns for this panel, keeping inferred titles in the source schema."""
    factors = []
    for factor in schema.experiment_factors if schema else ():
        if panel is not None and factor.get('source')=='x-axis' and not has_bound_factor(factor):
            name = str(factor.get('name',''))
            field = 'factor:' + name
            x_title = panel.point_table.get('headers',{}).get('x_value') or (schema.x_var or {}).get('name','')
            if (name and name.casefold()==str(x_title).casefold()
                    and 'x_value' not in panel.point_table.get('deleted',())
                    and field not in panel.point_table.get('headers',{})
                    and not any(field in p.extra.get('table_values',{}) for s in panel.series for p in s.points)):
                continue
        if _duplicates_point_legend(factor, panel):
            continue
        name = str(factor.get("name", ""))
        generic_group = name.strip().casefold() == "group"
        if generic_group and (schema.sources.get("experiment_factors") in ("rule", "llm")
                              or has_bound_factor(factor)):
            # A guessed figure-wide "group" (often a legend read as one title) is
            # not a point column. Keep any explicit local binding or table edits.
            field = f"factor:{name}"
            if panel is None or not (
                panel.panel_id in factor.get("panel_id_map", {})
                or panel.panel_id in factor.get("series_id_map", {})
                or field in panel.point_table.get("headers", {})
                or field in panel.point_table.get("cleared_fields", [])
                or any(field in p.extra.get("table_values", {}) for s in panel.series for p in s.points)
            ):
                continue
            factors.append(factor)
            continue
        title_factor = factor.get("value_source") == "panel_title" or generic_group
        if title_factor and not has_bound_factor(factor):
            levels = factor.get("levels", [])
            kept = [value for value in levels if not _FIT_STAT.search(str(value))]
            if levels and not kept:
                continue
            if len(kept) != len(levels):
                factor = {**factor, "levels": kept, "panel_map": {
                    key: value for key, value in factor.get("panel_map", {}).items() if value in kept}}
        factors.append(factor)
    return factors


def rotated_title_consensus(readings):
    """Accept a title name agreed by independent OCR scales; units need full agreement."""
    from .metric_units import metric_id, parse_unit
    parsed = []
    for text in readings:
        match = re.fullmatch(r"\s*([^()]{1,40}?)\s*\(([^()]*)\)?\s*", text)
        if not match:
            continue
        name, unit = match[1].strip(), match[2].strip()
        if name and any(ch.isalpha() for ch in name):
            parsed.append((name, unit, parse_unit(unit)))
    if len(parsed) < 2 or len({metric_id(p[0]) for p in parsed}) != 1:
        return None
    valid = all(p[2] is not None for p in parsed)
    same = valid and len({(p[2].signature, p[2].factor, p[2].offset) for p in parsed}) == 1
    return {"name":parsed[0][0], "unit":parsed[-1][1] if same else "",
            "uncertain_unit":not same, "readings":list(readings)}

_RE_N = re.compile(r"[（(]?\s*n\s*=\s*([0-9]+(?:\s*[-–~]\s*[0-9]+)?)\s*[)）]?")
_RE_SIGNIF = re.compile(r"(\*{1,4})\s*P?\s*[<=]\s*(0\.\d+)", re.IGNORECASE)


@dataclass
class FigureSchema:
    # 1 身份
    figure_no: str = ""              # ← caption 登记表（事实，绝不猜）
    a1_semantic: str = ""            # "A & Gs"（数据是什么——LLM 从 caption 生成）
    # 2 实验因子（多列 treatment）
    experiment_factors: list[dict] = field(default_factory=list)
    # 3 指标
    metrics: list[dict] = field(default_factory=list)
    # 4 x 变量
    x_var: dict = field(default_factory=dict)
    # 5 重复数
    replication: str = ""
    # 6 误差记法 + 显著性
    error_notation: dict = field(default_factory=dict)
    # 7 统计行
    stats_rows: list[str] = field(default_factory=list)
    # 来源标注（field → llm | rule | caption | highlight）——GUI 徽标/可撤销依据
    sources: dict = field(default_factory=dict)
    # Confirmed local metadata: panel_id -> fields / series -> series_id -> fields.
    scoped_metadata: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "figure_no": self.figure_no, "a1_semantic": self.a1_semantic,
            "experiment_factors": self.experiment_factors, "metrics": self.metrics,
            "x_var": self.x_var, "replication": self.replication,
            "error_notation": self.error_notation, "stats_rows": self.stats_rows,
            "sources": self.sources,
            **({"scoped_metadata": deepcopy(self.scoped_metadata)} if self.scoped_metadata else {}),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "FigureSchema":
        return cls(
            figure_no=data.get("figure_no", ""), a1_semantic=data.get("a1_semantic", ""),
            experiment_factors=data.get("experiment_factors", []),
            metrics=data.get("metrics", []),
            x_var=data.get("x_var", {}), replication=data.get("replication", ""),
            error_notation=data.get("error_notation", {}),
            stats_rows=data.get("stats_rows", []),
            sources=data.get("sources", {}),
            scoped_metadata=deepcopy(data.get("scoped_metadata") or {}),
        )

    def a1_title(self) -> str:
        """A1 完整句："A & Gs from Fig2"——语义段（LLM）+ 图号（登记表）。"""
        head = self.a1_semantic.strip()
        no = self.figure_no.replace(" ", "").replace(".", "")
        if head and no:
            return f"{head} from {no}"
        return head or no


# ------------------------------------------------------------------ 高亮提取

def extract_highlights(document, max_per_page: int = 50) -> list[dict]:
    """用户读文献时的高亮注释（方法学关键信息："ssp. ilex…"、"15 L pots"）。

    PyMuPDF page.annots() Highlight（type 8）+ rect 取词；12 篇实测 11 篇有、
    每篇 5-13 处。schema 输入优先级的第一位。
    """
    from ..core.task_feedback import progress_checkpoint
    doc = getattr(document, "_doc", None)
    if doc is None:
        return []
    out: list[dict] = []
    try:
        for page_index in range(doc.page_count):
            progress_checkpoint()
            page = doc[page_index]
            for annot in page.annots() or []:
                if annot.type[0] != 8:   # 8 = Highlight
                    continue
                try:
                    text = page.get_textbox(annot.rect).strip()
                except Exception:
                    text = ""
                if text:
                    out.append({"page_no": page_index + 1, "text": re.sub(r"\s+", " ", text)})
                if len(out) >= max_per_page * doc.page_count:
                    return out
    except Exception:
        logger.debug("高亮注释提取失败（非 PDF 或无注释）", exc_info=True)
    return out


# ------------------------------------------------------------------ schema 构建

def build_rule_schema(target) -> FigureSchema:
    """规则兜底（无 LLM 也工作）：图号/x_var/metrics 取登记表与轴标签；
    语义字段留空——不猜。"""
    schema = FigureSchema(figure_no=getattr(target, "figure_no", ""))
    schema.sources["figure_no"] = "caption"
    panels = target.panels
    x_labels = {(g.label, g.unit) for p in panels for g in p.axis_groups if g.role == "x" and g.label}
    if len(x_labels) == 1:
        label, unit = x_labels.pop()
        schema.x_var = {"name": label, "unit": unit}
        schema.sources["x_var"] = "rule"
    from .metric_units import split_metric_label
    for panel in panels:
        for g in panel.axis_groups:
            if g.role != "y" or not (g.label or g.unit):
                continue
            name, inline_unit = split_metric_label(g.label)
            schema.metrics.append({"name": name, "unit": g.unit or inline_unit,
                                   "axis": f"Y({'right' if g.side == 'right' else 'left'})",
                                   "panel_id": panel.panel_id, "axis_group_id": g.group_id})
    if schema.metrics:
        schema.sources["metrics"] = "rule"
    caption = getattr(target, "caption", "")
    if caption:
        hit = _RE_N.search(caption)
        if hit:
            schema.replication = hit.group(1)
            schema.sources["replication"] = "caption"
        sig = [(stars, p) for stars, p in _RE_SIGNIF.findall(caption)]
        if sig:
            schema.error_notation = {"significance": [
                {"stars": s, "p": p} for s, p in sig]}
            schema.sources["error_notation"] = "caption"
    # 【E1】分析期落在 panel 层的星号/ns 标注（_mark_significance 时 schema 未建）
    marks = [dict(m, panel=p.label) for p in panels for m in p.significance_marks]
    if marks:
        if not isinstance(schema.error_notation, dict):
            schema.error_notation = {}
        schema.error_notation.setdefault("significance_marks", []).extend(marks)
        schema.sources.setdefault("error_notation", "rule")
    # 【E3↑ 修复】panel 标题提取 → experiment_factors：多子图（subsp.
    # ilex/ballota 各一列数据）的 treatment 第 1 列=subsp 名、第 2 列=
    # 图例系列名（78 xlsx 普查：treatment 平均 2 列）——列数按框选内容
    # 动态变化（用户实测"subsp.ilex 只写 ilex、ballota 也标 ilex"的根因
    # 就是列被固定成 1 列）
    titles = [p.title for p in panels if getattr(p, "title", "") and not _FIT_STAT.search(p.title)]
    if titles:
        uniq = list(dict.fromkeys(titles))          # 保序去重
        if not schema.experiment_factors:
            schema.experiment_factors = [
                {"name": "group", "levels": uniq,
                 "value_source": "panel_title",
                 "panel_map": {p.label: p.title for p in panels
                               if p.title in uniq}},
            ]
            schema.sources["experiment_factors"] = "rule"
            if all(p.title and p.collection.get('printed_panel_identity',{}).get('species')==p.title
                   for p in panels):
                factor = schema.experiment_factors[0]
                factor.pop('panel_map', None)
                factor['panel_id_map'] = {p.panel_id:p.title for p in panels}
    preserve_confirmed_schema(target, schema)
    return schema


def apply_llm_schema(schema: FigureSchema, llm_result: dict) -> FigureSchema:
    """LLM 语义字段并入（仅名称/语义类字段；已有 caption/登记表事实不覆盖）。"""
    if not isinstance(llm_result, dict):
        return schema
    if llm_result.get("a1_semantic") and not schema.a1_semantic:
        schema.a1_semantic = str(llm_result["a1_semantic"]).strip()
        schema.sources["a1_semantic"] = "llm"
    if isinstance(llm_result.get("experiment_factors"), list) and llm_result["experiment_factors"]:
        confirmed = [f for f in schema.experiment_factors if has_bound_factor(f)]
        confirmed_names = {f.get("name") for f in confirmed}
        schema.experiment_factors = confirmed + [
            {"name": str(f.get("name", "")), "levels": [str(v) for v in f.get("levels", [])],
             "source": str(f.get("source", ""))}
            for f in llm_result["experiment_factors"] if isinstance(f, dict) and f.get("name")
            and f.get("name") not in confirmed_names
        ]
        schema.sources["experiment_factors"] = "llm"
    if isinstance(llm_result.get("metrics"), list) and not schema.metrics:
        schema.metrics = [
            {"name": str(m.get("name", "")), "unit": str(m.get("unit", "")),
             "axis": str(m.get("axis", ""))}
            for m in llm_result["metrics"] if isinstance(m, dict) and m.get("name")
        ]
        schema.sources["metrics"] = "llm"
    elif isinstance(llm_result.get("metrics"), list):
        # 规则已识别名字也必须允许补缺失单位；仅唯一同名/同轴/同子图证据。
        # 不覆盖原图或人工填写的非空单位。
        from .metric_units import metric_id
        def axis_side(value):
            return str(value or "").strip().casefold().removeprefix("y(").removesuffix(")")
        for metric in schema.metrics:
            if metric.get("unit"):
                continue
            candidates = [m for m in llm_result["metrics"] if isinstance(m, dict)
                          and metric_id(m.get("name", "")) == metric_id(metric.get("name", ""))
                          and (not m.get("axis") or not metric.get("axis") or axis_side(m["axis"]) == axis_side(metric["axis"]))
                          and (not m.get("panel_id") or m["panel_id"] == metric.get("panel_id"))
                          and m.get("unit")]
            units = {str(m["unit"]) for m in candidates}
            if len(units) == 1:
                metric["unit"] = units.pop()
                schema.sources["metric_units"] = "llm"
    if isinstance(llm_result.get("x_var"), dict) and not schema.x_var:
        schema.x_var = {"name": str(llm_result["x_var"].get("name", "?")),
                        "unit": str(llm_result["x_var"].get("unit", ""))}
        schema.sources["x_var"] = "llm"
    if llm_result.get("replication") and not schema.replication:
        schema.replication = str(llm_result["replication"])
        schema.sources["replication"] = "llm"
    if isinstance(llm_result.get("error_notation"), dict) and not schema.error_notation:
        schema.error_notation = llm_result["error_notation"]
        schema.sources["error_notation"] = "llm"
    if isinstance(llm_result.get("stats_rows"), list):
        schema.stats_rows = [str(r) for r in llm_result["stats_rows"]]
        schema.sources["stats_rows"] = "llm"
    return schema


def has_bound_factor(factor: dict) -> bool:
    return "panel_id_map" in factor or "series_id_map" in factor


def bound_factor_value(factor: dict, panel_id: str, series_id: str = "") -> tuple[bool, str]:
    """Explicit ID binding wins; new local factors never fall back to name matching."""
    series_map = factor.get("series_id_map", {}).get(panel_id, {})
    if series_id and series_id in series_map:
        return True, series_map[series_id]
    panel_map = factor.get("panel_id_map", {})
    if panel_id in panel_map:
        return True, panel_map[panel_id]
    return factor.get("value_source") == "semantic_capture", ""


def scoped_metadata_value(target, panel_id: str, series_id: str, field: str, default="") -> str:
    schema = getattr(target, "figure_schema", None)
    local = schema.scoped_metadata.get(panel_id, {}) if schema else {}
    return local.get("series", {}).get(series_id, {}).get(field, local.get(field, default))


def preserve_confirmed_schema(target, schema: FigureSchema) -> None:
    """Carry confirmed metadata through background rule rebuilding, without replaying points."""
    previous = getattr(target, "figure_schema", None)
    if previous is None or not previous.sources.get("semantic_capture"):
        return
    records = previous.sources["semantic_capture"]
    fields = {r.get("field") for r in records.values()}
    if "a1_semantic" in fields:
        schema.a1_semantic = previous.a1_semantic
    confirmed = [deepcopy(f) for f in previous.experiment_factors if has_bound_factor(f)]
    names = {f.get("name") for f in confirmed}
    schema.experiment_factors = confirmed + [f for f in schema.experiment_factors if f.get("name") not in names]
    schema.scoped_metadata = deepcopy(previous.scoped_metadata)
    schema.sources["semantic_capture"] = deepcopy(records)


def schema_prompt_inputs(target, highlights: list[dict]) -> dict:
    """LLM 输入打包（优先级：高亮 > caption/图例/轴标签；不做全文）。"""
    panels = target.panels
    legend_texts = []
    axis_labels = []
    for panel in panels:
        for group in panel.axis_groups:
            label = " ".join(x for x in (group.label, group.unit) if x).strip()
            if label:
                axis_labels.append(f"{group.role.upper()}({group.side}): {label}")
        for series in panel.series:
            if series.name and series.name not in legend_texts \
                    and not series.name.startswith(("Series", "Unknown", "bar", "scatter", "Manual")):
                legend_texts.append(series.name)
    return {
        "figure_no": getattr(target, "figure_no", ""),
        "highlights": [h["text"] for h in highlights][:40],
        "caption": getattr(target, "caption", ""),
        "legend_texts": legend_texts,
        "axis_labels": axis_labels,
    }
