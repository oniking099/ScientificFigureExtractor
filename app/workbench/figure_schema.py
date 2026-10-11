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
from dataclasses import dataclass, field
from typing import Optional

from ..core.logger import get_logger

logger = get_logger("workbench.schema")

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

    def to_dict(self) -> dict:
        return {
            "figure_no": self.figure_no, "a1_semantic": self.a1_semantic,
            "experiment_factors": self.experiment_factors, "metrics": self.metrics,
            "x_var": self.x_var, "replication": self.replication,
            "error_notation": self.error_notation, "stats_rows": self.stats_rows,
            "sources": self.sources,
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
    doc = getattr(document, "_doc", None)
    if doc is None:
        return []
    out: list[dict] = []
    try:
        for page_index in range(doc.page_count):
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
    x_labels = {g.label for p in panels for g in p.axis_groups if g.role == "x" and g.label}
    if x_labels:
        label = sorted(x_labels)[0]
        schema.x_var = {"name": label, "unit": ""}
        schema.sources["x_var"] = "rule"
    y_groups = [g for p in panels for g in p.axis_groups
                if g.role == "y" and (g.label or g.unit)]
    for g in y_groups:
        schema.metrics.append({"name": g.label, "unit": g.unit,
                               "axis": f"Y({'right' if g.side == 'right' else 'left'})"})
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
    titles = [p.title for p in panels if getattr(p, "title", "")]
    if titles:
        uniq = list(dict.fromkeys(titles))          # 保序去重
        if not schema.experiment_factors:
            schema.experiment_factors = [
                {"name": "group", "levels": uniq,
                 "value_source": "panel_title",
                 "panel_map": {p.label: p.title for p in panels
                               if getattr(p, "title", "")}},
            ]
            schema.sources["experiment_factors"] = "rule"
    return schema


def apply_llm_schema(schema: FigureSchema, llm_result: dict) -> FigureSchema:
    """LLM 语义字段并入（仅名称/语义类字段；已有 caption/登记表事实不覆盖）。"""
    if not isinstance(llm_result, dict):
        return schema
    if llm_result.get("a1_semantic") and not schema.a1_semantic:
        schema.a1_semantic = str(llm_result["a1_semantic"]).strip()
        schema.sources["a1_semantic"] = "llm"
    if isinstance(llm_result.get("experiment_factors"), list) and llm_result["experiment_factors"]:
        schema.experiment_factors = [
            {"name": str(f.get("name", "")), "levels": [str(v) for v in f.get("levels", [])],
             "source": str(f.get("source", ""))}
            for f in llm_result["experiment_factors"] if isinstance(f, dict) and f.get("name")
        ]
        schema.sources["experiment_factors"] = "llm"
    if isinstance(llm_result.get("metrics"), list) and not schema.metrics:
        schema.metrics = [
            {"name": str(m.get("name", "")), "unit": str(m.get("unit", "")),
             "axis": str(m.get("axis", ""))}
            for m in llm_result["metrics"] if isinstance(m, dict) and m.get("name")
        ]
        schema.sources["metrics"] = "llm"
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
