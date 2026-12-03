"""【M7】LLM 语义层框架：任务注册 / 统一调用入口 / 差异报告 / 失败可见。

设计对齐 V3 纲领（用户钦定 LLM 边界）：
- LLM 介入除"像素→数值换算/取点"外的一切语义环节；
- **数值提取 100% 禁止 LLM**——本层所有任务的输出 schema 只允许
  语义类字段（分类标签/文本拆分/命名/结构描述），出现数值字段即拒绝；
- 失败可见：LLM 不可用/超时/返回不合法 → SemanticResult.ok=False，
  调用方据此降级（全流程无 LLM 必须可跑）并在 UI 留 WARNING；
- 差异报告：每次语义介入记录（任务/输入摘要/输出/模型/耗时/状态），
  随 ExtractionTarget 持久化——"开 LLM 前后差异"可审计。

用法（语义任务提供方）：
    @semantic_task("word_row_classify", output_keys={"role"})
    def classify_word_row(resolver, payload) -> dict: ...
    result = run_semantic_task("word_row_classify", payload, llm_config)
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

_TASKS: dict[str, dict] = {}

# 语义任务的输出字段白名单（数值禁区：任何数值语义字段必须走换算管线）。
# 坐标类键（x/y/pixel/points）默认同禁——【V4 Phase 2】提点任务需输出
# 归一化候选坐标，须显式 allow_candidate_xy=True 放行（且 value/numeric
# 仍禁）：候选坐标≠最终数值，最终数值 100% 由像素×轴模型换算产生
_FORBIDDEN_OUTPUT_KEYS = {"value", "pixel", "x", "y", "numeric", "number", "points"}
_COORD_KEYS = {"pixel", "x", "y", "points"}
_VALUE_KEYS = {"value", "numeric", "number"}


def semantic_task(name: str, output_keys: set[str], timeout_s: int = 20,
                  allow_candidate_xy: bool = False):
    """注册一个语义任务：name 全局唯一；output_keys 声明输出字段（禁区校验）。

    allow_candidate_xy=True 时放行坐标类键（x/y/pixel/points——归一化候选
    坐标，须由调用方经 CV 墨点吸附落地），数值类键（value/numeric/number）
    仍然禁止——铁律精确化：VLM 产候选位置，不产最终数值。
    """
    if not allow_candidate_xy and output_keys & _FORBIDDEN_OUTPUT_KEYS:
        raise ValueError(f"语义任务 {name} 的输出字段触数值禁区: "
                         f"{output_keys & _FORBIDDEN_OUTPUT_KEYS}")
    if allow_candidate_xy and output_keys & _VALUE_KEYS:
        raise ValueError(f"语义任务 {name} 显式坐标模式下数值键仍禁止: "
                         f"{output_keys & _VALUE_KEYS}")

    def deco(fn: Callable):
        if name in _TASKS:
            raise ValueError(f"语义任务重名: {name}")
        _TASKS[name] = {"fn": fn, "output_keys": set(output_keys),
                        "timeout_s": timeout_s}
        return fn
    return deco


@dataclass
class SemanticResult:
    ok: bool
    data: Optional[dict] = None
    error: str = ""
    model: str = ""
    latency_ms: int = 0
    task: str = ""

    def to_dict(self) -> dict:
        return {"ok": self.ok, "data": self.data, "error": self.error,
                "model": self.model, "latency_ms": self.latency_ms,
                "task": self.task}


class SemanticReport:
    """差异报告：一次分析（target）的全部语义介入留痕。"""

    def __init__(self) -> None:
        self.entries: list[dict] = []

    def add(self, result: SemanticResult, payload_summary: str) -> None:
        self.entries.append({**result.to_dict(), "input": payload_summary[:200]})

    @property
    def summary(self) -> dict:
        return {"total": len(self.entries),
                "ok": sum(1 for e in self.entries if e["ok"]),
                "failed": sum(1 for e in self.entries if not e["ok"]),
                "tasks": sorted({e["task"] for e in self.entries})}

    def to_dict(self) -> dict:
        return {"entries": self.entries, "summary": self.summary}

    @staticmethod
    def from_dict(data: dict) -> "SemanticReport":
        rep = SemanticReport()
        rep.entries = list(data.get("entries", []))
        return rep


def run_semantic_task(name: str, payload: dict, llm_config: Optional[dict],
                      report: Optional[SemanticReport] = None) -> SemanticResult:
    """统一入口：任务未注册/LLM 未配置/调用失败/输出越权 → ok=False 降级。"""
    def _resolver_model(resolver) -> str:
        return getattr(resolver, "_model", "") or getattr(resolver, "model", "")

    task = _TASKS.get(name)
    if task is None:
        res = SemanticResult(ok=False, error=f"语义任务未注册: {name}", task=name)
    else:
        from .llm_resolver import LLMResolver

        resolver = None
        try:
            resolver = LLMResolver.from_config(llm_config or {})
        except Exception as exc:
            res = SemanticResult(ok=False, error=f"resolver 构建失败: {exc}", task=name)
        if resolver is not None:
            if not resolver.enabled:
                res = SemanticResult(ok=False, error="LLM 未配置（离线模式）",
                                     task=name)
            else:
                t0 = time.monotonic()
                try:
                    from app.core.task_feedback import TaskCancelled, check_stop
                    check_stop()
                    data = task["fn"](resolver, payload)
                    check_stop()
                    ms = int((time.monotonic() - t0) * 1000)
                    if not isinstance(data, dict):
                        res = SemanticResult(ok=False, error="输出非对象", task=name,
                                             model=_resolver_model(resolver), latency_ms=ms)
                    elif not (set(data) <= task["output_keys"]):
                        extra = set(data) - task["output_keys"]
                        res = SemanticResult(
                            ok=False,
                            error=f"输出字段越权: {sorted(extra)}（声明={sorted(task['output_keys'])}）",
                            task=name, model=_resolver_model(resolver), latency_ms=ms)
                    else:
                        res = SemanticResult(ok=True, data=data, task=name,
                                             model=_resolver_model(resolver), latency_ms=ms)
                except TaskCancelled:
                    raise
                except Exception as exc:
                    ms = int((time.monotonic() - t0) * 1000)
                    res = SemanticResult(ok=False, error=f"{type(exc).__name__}: {exc}",
                                         task=name, model=_resolver_model(resolver), latency_ms=ms)
    if report is not None:
        try:
            summary = json.dumps(payload, ensure_ascii=False)[:200]
        except Exception:
            summary = str(payload)[:200]
        report.add(res, summary)
    return res


def registered_tasks() -> list[str]:
    return sorted(_TASKS)


# ---------------------------------------------------------------- 内置任务
@semantic_task("word_row_classify",
               output_keys={"rows", "notes"})
def _classify_word_rows(resolver, payload: dict) -> dict:
    """词行语义分类（#2 的 LLM 端）：payload={"rows": [[词...], ...]} →
    每行 role ∈ {tick, caption, legend, body_text, junk}。数值禁区：只输出
    语义标签，不产生任何刻度数值。"""
    rows = payload.get("rows") or []
    if not rows:
        return {"rows": [], "notes": "空输入"}
    # 【事故修复】只送含字母词的行（纯数字刻度行直接 tick 不问）——
    # 全量行送推理模型曾致输出超限 JSON 截断；行号制输出防错位
    import re as _re2

    _alpha = _re2.compile(r"[A-Za-z一-鿿]")
    ask_idx = [i for i, row in enumerate(rows)
               if any(_alpha.search(str(w)) for w in row)]
    roles = ["tick"] * len(rows)
    if not ask_idx:
        return {"rows": roles, "notes": "全部数值行，无需判定"}
    # 【事故修复 2】分批 8 行/请求：全量行一次请求推理型模型会超
    # max_tokens（推理+输出）→ JSON 截断 None；小载荷实测 stop+合法
    filled = 0
    for start in range(0, len(ask_idx), 8):
        batch = ask_idx[start:start + 8]
        prompt = (
            "你是科研图表解析助手。下面是 PDF 图表区域内读出的词行。判断每行"
            "角色，只能从这些里选：tick=坐标轴刻度标签, caption=图注句子, "
            "legend=图例说明, body_text=正文/无关文字, junk=噪声。只输出 JSON："
            '{"rows":[{"i":行号,"role":"..."},...]}，i 用输入里给的行号。\n'
            + json.dumps([{"i": i, "words": rows[i]} for i in batch],
                         ensure_ascii=False)
        )
        out = resolver._chat_json(prompt)
        if not isinstance(out, dict) or "rows" not in out:
            continue   # 单批失败跳过（该批保持 tick 默认，不整体崩）
        for item in out["rows"]:
            try:
                i = int(item.get("i", -1))
            except (TypeError, ValueError):
                continue
            if i in batch:
                role = str(item.get("role", "tick"))
                roles[i] = role if role in {"tick", "caption", "legend",
                                            "body_text", "junk"} else "tick"
                filled += 1
    if filled == 0:
        raise RuntimeError("LLM 未返回任何有效行号")
    return {"rows": roles, "notes": f"判定 {filled}/{len(ask_idx)} 行（分批）"}


@semantic_task("ocr_disambiguate",
               output_keys={"text", "confidence"})
def _ocr_disambiguate(resolver, payload: dict) -> dict:
    """OCR 连读/误读修复（#3 的 LLM 端）：输入原始词+邻居+语境 →
    输出拆分后的文本（纯文本语义，无数值产生）。"""
    raw = str(payload.get("raw", ""))
    neighbors = payload.get("neighbors") or []
    context = str(payload.get("context", ""))
    out = resolver._chat_json(
        "你是 OCR 纠错助手。科研图表 OCR 常把上标/下标/紧邻字符粘连"
        f"（如 'PM130e03eC02' 应为 'PM1+30e O3 eCO2'）。原词: {raw!r}，"
        f"邻近词: {neighbors!r}，语境: {context[:300]!r}。"
        '只输出 JSON: {"text": "拆分后的词", "confidence": 0~1}')
    if not isinstance(out, dict) or "text" not in out:
        raise RuntimeError("LLM 返回结构不合法")
    conf = out.get("confidence", 0.5)
    return {"text": str(out["text"]).strip(),
            "confidence": float(conf) if isinstance(conf, (int, float)) else 0.5}


@semantic_task("panel_layout",
               output_keys={"share_x", "share_y", "layout"})
def _panel_layout(resolver, payload: dict) -> dict:
    """多子图共享方向判断（#4，用户钦点方案）：LLM 只判"上下共享 X/左右
    共享 Y"语义，切分执行归规则层。"""
    out = resolver._chat_json(
        "你是图表布局分析助手。输入是多子图区域的文字描述（子图标签/轴标签"
        f"位置）：{json.dumps(payload, ensure_ascii=False)[:800]}。"
        '判断共享轴方向，只输出 JSON: {"share_x": true/false, "share_y": '
        'true/false, "layout": "rows|cols|grid|single"}')
    if not isinstance(out, dict):
        raise RuntimeError("LLM 返回结构不合法")
    return {"share_x": bool(out.get("share_x", False)),
            "share_y": bool(out.get("share_y", False)),
            "layout": str(out.get("layout", "grid"))}


@semantic_task("legend_semantics",
               output_keys={"entries"})
def _legend_semantics(resolver, payload: dict) -> dict:
    """【批2·项2】图例词条语义判定（LLM 优先，规则兜底）：OCR 读出的图例
    词哪些是真系列名、正名是什么（'PM130e03eC02' 这类连读词 OCR 分不出，
    LLM 有理解能力）。输出 is_series 布尔 + clean 文本——纯语义，
    颜色↔系列对应仍由规则像素采样完成（数值禁区不破）。"""
    entries = payload.get("entries") or []
    if not entries:
        return {"entries": []}
    prompt = (
        "你是科研图表图例解析助手。下面是图例区 OCR 读出的词条（可能含噪声/"
        "连读/单位词）。判断每条是否为真系列名并给出干净写法。只输出 JSON："
        '{"entries":[{"i":0,"is_series":true,"clean":"Amb"},...]}，'
        "不要输出任何数值或坐标。\n"
        + json.dumps(entries, ensure_ascii=False)
    )
    out = resolver._chat_json(prompt)
    if not isinstance(out, dict) or "entries" not in out:
        raise RuntimeError(f"LLM 返回结构不合法: {str(out)[:120]}")
    results = []
    for src, item in zip(entries, out["entries"]):
        is_series = bool(item.get("is_series", True))
        clean = str(item.get("clean", "")).strip() or str(src.get("text", "")).strip()
        results.append({"is_series": is_series, "clean": clean})
    if len(results) != len(entries):
        raise RuntimeError("LLM 条目数不符")
    return {"entries": results}


@semantic_task("error_form_classify",
               output_keys={"form", "note"})
def _error_form_classify(resolver, payload: dict) -> dict:
    """【批2·项3】误差画法类型前置判定：stem_cap（常规茎帽）/ band（带状）/
    none / unconventional（非常规——锯齿/星号族等，几何不支持时提前说人话，
    绝不硬取）。输入 caption 误差原文+视觉形态摘要，输出枚举标签。"""
    out = resolver._chat_json(
        "你是科研图表误差画法判定助手。图内检测到的视觉形态："
        f"{json.dumps(payload.get('visual', {}), ensure_ascii=False)}；"
        f"图注原文片段：{str(payload.get('caption', ''))[:300]!r}。"
        "判断误差画法类型，只能从这些里选：stem_cap, band, none, "
        "unconventional。只输出 JSON: {\"form\": \"...\", \"note\": \"一句说明\"}")
    if not isinstance(out, dict) or "form" not in out:
        raise RuntimeError("LLM 返回结构不合法")
    form = str(out.get("form", "stem_cap"))
    if form not in {"stem_cap", "band", "none", "unconventional"}:
        form = "stem_cap"
    return {"form": form, "note": str(out.get("note", ""))[:120]}


@semantic_task("series_is_metric",
               output_keys={"is_metric", "reason"})
def _series_is_metric(resolver, payload: dict) -> dict:
    """【批2·项4】参数域过滤：系列是否为目标科研参数（对照指标词表+语境）。
    非参数系列（示意图/装饰数据）标注不取——输出布尔+理由，无数值。"""
    out = resolver._chat_json(
        "你是科研数据提取助手。判断以下数据系列是否为目标科研参数数据"
        "（词表参考+轴/图例语境）。词表："
        f"{str(payload.get('vocab', ''))[:600]!r}；系列名："
        f"{str(payload.get('series_name', ''))!r}；Y 轴标签："
        f"{str(payload.get('axis_label', ''))!r}；图例词："
        f"{str(payload.get('legend_words', ''))[:200]!r}。"
        '只输出 JSON: {"is_metric": true/false, "reason": "一句理由"}')
    if not isinstance(out, dict) or "is_metric" not in out:
        raise RuntimeError("LLM 返回结构不合法")
    return {"is_metric": bool(out.get("is_metric", True)),
            "reason": str(out.get("reason", ""))[:120]}


def semantic_warning(res: SemanticResult) -> Optional[dict]:
    """失败可见：ok=False 时生成 UI WARNING（调用方挂到 panel/target）。"""
    if res.ok:
        return None
    return {"code": "LLM_SEMANTIC_FAILED", "level": "INFO",
            "message": f"LLM 语义任务 {res.task} 未生效（{res.error}）——"
                       f"已降级为规则路径，结果不受影响"}
