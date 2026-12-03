"""LLM 语义解析器（第三十三节）：只处理语义，绝不猜数值。

- OpenAI 兼容 /chat/completions；llm.enabled=false 时全部调用直接返回 None（优雅降级）
- 输入必须是结构化文本（OCR 文本 + CV 结果摘要 + 候选），不是图片
- 网络错误/超时不抛出上层——记录日志并返回 None（基础流程不受影响）
"""

from __future__ import annotations

import json
from typing import Optional

from ..core.exceptions import LLMError
from ..core.logger import get_logger

logger = get_logger("semantics.llm")

SYSTEM_PROMPT = (
    "You are a scientific figure semantics assistant. You receive structured OCR text "
    "and CV detection results from scientific charts. Answer ONLY from the given "
    "evidence in JSON. If the evidence is insufficient, answer null. Never guess "
    "numeric values from images."
)


def _request_in_child(resolver, user_payload, image_png, max_tokens, disable_thinking):
    reply = resolver._chat(user_payload, image_png, max_tokens, disable_thinking)
    return reply, resolver.last_error_text


class LLMResolver:
    def __init__(self, base_url: str = "", api_key: str = "", model: str = "",
                 timeout_s: int = 20, max_retries: int = 1, enabled: bool = False,
                 proxy: str = "") -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._timeout = timeout_s
        self._max_retries = max_retries
        self._enabled = enabled
        self._proxy = proxy.strip()
        self.last_error_text = ""

    @classmethod
    def from_config(cls, llm_config: dict) -> "LLMResolver":
        """从配置段构造（GUI 保存后的标准入口）。"""
        return cls(
            base_url=llm_config.get("base_url", ""),
            api_key=llm_config.get("api_key", ""),
            model=llm_config.get("model", ""),
            timeout_s=int(llm_config.get("timeout_s", 20)),
            max_retries=int(llm_config.get("max_retries", 2)),
            enabled=bool(llm_config.get("enabled", False)),
            proxy=llm_config.get("proxy", ""),
        )

    @property
    def enabled(self) -> bool:
        return bool(self._enabled and self._base_url and self._model)

    # ------------------------------------------------------------------ 连接测试

    def test_connection(self) -> tuple[bool, str]:
        """最小请求验证（GUI"测试连接"按钮）。返回 (成功, 说明)。"""
        if not self._base_url:
            return False, "未填写接口地址（base_url）"
        if not self._model:
            return False, "未选择模型"
        try:
            reply = self._chat('{"task":"ping","question":"reply with the single word: pong"}')
            if reply is None:
                detail = getattr(self, "last_error_text", "")
                hint = f"：{detail}" if detail else "（超时或网络不可达）"
                return False, f"请求失败{hint}——若本机有代理软件，请在下方代理栏填写代理地址后重试"
            return True, f"连接成功，模型已应答：{reply[:40]!r}"
        except Exception as exc:
            return False, f"连接失败：{exc}"

    # ------------------------------------------------------------------ 底层调用

    def _chat(self, user_payload: str,
              image_png: Optional[bytes] = None,
              max_tokens: Optional[int] = None,
              disable_thinking: bool = False) -> Optional[str]:
        if not self.enabled:
            return None
        from app.core.task_feedback import current_control, interruptible_call
        if current_control() is not None:
            reply, self.last_error_text = interruptible_call(
                _request_in_child, self, user_payload, image_png, max_tokens, disable_thinking)
            return reply
        import time

        import requests

        # 【V4 Phase 0】多模态：图片仅进 user 消息（DeepSeek 官方约束：图片放
        # 非 user 消息返回 HTTP 400）。image_png=None 时请求体与纯文本路径
        # 逐字节一致（向后兼容铁律，单测守门）
        user_content: object = user_payload
        if image_png:
            import base64

            images = image_png if isinstance(image_png, (list, tuple)) else [image_png]
            user_content = [
                {"type": "image_url", "image_url": {
                    "url": "data:image/png;base64," + base64.b64encode(data).decode("ascii")}}
                for data in images
            ] + [{"type": "text", "text": user_payload}]
        last_error: Optional[Exception] = None
        # 显式禁用系统代理环境变量（http_proxy 常指向失效代理导致直连 API 全挂）；
        # 用户可经 llm.proxy 配置显式代理
        session = requests.Session()
        session.trust_env = False
        proxies = {"http": self._proxy, "https": self._proxy} if self._proxy else None
        for attempt in range(self._max_retries + 1):
            try:
                request_body = {
                    "model": self._model,
                    "messages": [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": user_content},
                    ],
                    "temperature": 0,
                    # 推理型模型（deepseek-flash）reasoning_tokens 与最终 content
                    # 共享 max_tokens 预算：512 时思考占满 content 为空（2026-10-13
                    # 事故）；4096 在视觉任务同样不够（2026-10-15 Phase 0 实测）。
                    # 视觉调用两条对策：传大 max_tokens + disable_thinking（官方
                    # 参数 thinking.type=disabled，2026-10-15 实证可用）
                    "max_tokens": max_tokens or 4096,
                }
                if disable_thinking:
                    request_body["thinking"] = {"type": "disabled"}
                response = session.post(
                    f"{self._base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self._api_key}"} if self._api_key else {},
                    json=request_body,
                    timeout=self._timeout,
                    proxies=proxies,
                )
                response.raise_for_status()
                content = response.json()["choices"][0]["message"]["content"]
                return content
            except requests.exceptions.ProxyError as exc:
                logger.error("LLM 代理错误（检查 llm.proxy 配置）: %s", exc)
                self.last_error_text = f"代理错误：{exc}"
                return None
            except requests.exceptions.ConnectTimeout:
                last_error = RuntimeError("连接超时（接口地址不可达或需代理）")
                self.last_error_text = str(last_error)
                logger.warning("LLM 连接超时（第 %d 次）", attempt + 1)
                time.sleep(min(2 ** attempt, 8))
            except requests.exceptions.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else "?"
                body = ""
                try:
                    body = exc.response.text[:300]
                except Exception:
                    pass
                hint = {401: "API Key 无效", 404: "接口地址或模型名错误",
                        400: f"请求被拒绝（{body or '详见日志'}）",
                        429: "限流/余额不足"}.get(status, f"HTTP {status}")
                last_error = RuntimeError(f"HTTP {status}（{hint}）")
                self.last_error_text = str(last_error)
                logger.warning("LLM HTTP %s（%s）响应体：%s", status, hint, body)
                if status in (400, 401, 404):
                    return None  # 配置/请求错误重试无意义
                time.sleep(min(2 ** attempt, 8))
            except Exception as exc:  # 网络/5xx/超时：重试后降级
                last_error = exc
                self.last_error_text = str(exc)
                logger.warning("LLM 调用失败（第 %d 次）: %s", attempt + 1, exc)
                time.sleep(min(2 ** attempt, 8))
        logger.error("LLM 不可用，语义字段降级为规则结果：%s", last_error)
        return None

    def _chat_json(self, payload: str, image_png: Optional[bytes] = None,
                   max_tokens: Optional[int] = None,
                   disable_thinking: bool = False) -> Optional[dict]:
        content = self._chat(payload, image_png=image_png,
                             max_tokens=max_tokens,
                             disable_thinking=disable_thinking)
        if content is None:
            return None
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            # 容忍 ```json 包裹
            import re

            match = re.search(r"\{.*\}", content, re.DOTALL)
            if match:
                try:
                    return json.loads(match.group(0))
                except json.JSONDecodeError:
                    pass
            logger.warning("LLM 返回非 JSON：%s", content[:120])
            return None

    # ------------------------------------------------------------------ 语义任务

    def resolve_error_type(self, caption_candidates: list[str]) -> Optional[str]:
        """误差类型语义判断（输入是结构化候选文本）。"""
        payload = json.dumps({
            "task": "error_type",
            "candidates": ["SD", "SE", "SEM", "CI", "95% CI", "Range", "IQR", "Min-Max", "Unknown"],
            "evidence_text": caption_candidates,
        }, ensure_ascii=False)
        result = self._chat_json(payload)
        if result and result.get("error_type") in (
            "SD", "SE", "SEM", "CI", "95% CI", "Range", "IQR", "Min-Max", "Unknown"
        ):
            return result["error_type"]
        return None

    def resolve_units(self, axis_labels: list[str], caption: str) -> Optional[list[str]]:
        payload = json.dumps({
            "task": "unit_extraction",
            "axis_labels": axis_labels, "caption": caption,
        }, ensure_ascii=False)
        result = self._chat_json(payload)
        if result and isinstance(result.get("units"), list):
            return [str(u) for u in result["units"]]
        return None

    def resolve_tick_values(self, tick_texts: list[str]) -> Optional[dict]:
        """刻度文本语义解释（仅文本→数值映射，不涉及像素）。

        输入 OCR 刻度文本列表，输出 {"values": [数值...], "kind": "numeric|datetime"}。
        规则引擎解析失败（日期变体/混合格式）时的兜底；LLM 不做任何像素判断。
        """
        import json as _json

        payload = _json.dumps({
            "task": "tick_value_interpretation",
            "ticks": tick_texts,
            "rules": [
                "Interpret each tick label as a number or ISO datetime (YYYY-MM-DD).",
                "For month names/abbreviations/letters, use the month number (1-12).",
                "Return a JSON object: {\"values\": [number_or_ISO_string_or_null, ...], \"kind\": \"numeric\" or \"datetime\"}",
                "values must align 1:1 with ticks; use null only if a label is truly uninterpretable.",
            ],
        }, ensure_ascii=False)
        result = self._chat_json(payload)
        if not result or not isinstance(result.get("values"), list):
            return None
        if len(result["values"]) != len(tick_texts):
            return None
        # 归一：ISO 字符串 → timestamp 数值
        from datetime import datetime as _dt
        from ..utils.dates import date_seconds

        values = []
        for value in result["values"]:
            if isinstance(value, (int, float)):
                values.append(float(value))
            elif isinstance(value, str):
                try:
                    values.append(date_seconds(_dt.fromisoformat(value.strip())))
                    result["kind"] = "datetime"
                except ValueError:
                    try:
                        values.append(float(value.strip()))
                    except ValueError:
                        values.append(None)
            else:
                values.append(None)
        if all(v is None for v in values):
            return None
        result["values"] = values
        return result

    def disambiguate_ocr(self, raw_text: str, neighbors: list[str], context: str) -> Optional[str]:
        """OCR 歧义消解（第三十三节）：O/0、l/1 等由上下文判断。"""
        payload = json.dumps({
            "task": "ocr_disambiguation",
            "raw_text": raw_text, "neighbor_texts": neighbors, "context": context,
        }, ensure_ascii=False)
        result = self._chat_json(payload)
        if result and isinstance(result.get("resolved"), str):
            return result["resolved"]
        return None

    def resolve_figure_schema(self, inputs: dict) -> Optional[dict]:
        """【E3↑】图表语义结构（figure schema 7 字段的 LLM 部分）。

        铁律不变：只产名称/单位/因子/档位等语义字段，绝不产生 x/y/sd/n 的
        数值（数值 100% 来自像素×人工定标换算）。输入是纯文本（高亮 >
        caption > 图例 > 轴标签），不足字段返回 null（留空人工）。"""
        payload = json.dumps({
            "task": "figure_schema",
            "rules": [
                "Extract the semantic structure of this scientific figure.",
                "Return ONLY a JSON object with these keys (null when evidence is insufficient):",
                '{"a1_semantic": "what is plotted, e.g. \'A & gs\' (short phrase for Excel A1)',
                ' "experiment_factors": [{"name": "factor name (e.g. fumigation, subspecies)", '
                '"levels": ["CFA", "NFA"], "source": "legend|x-axis|panel-title"}],',
                ' "metrics": [{"name": "e.g. Asat", "unit": "umol m-2 s-1", "axis": "left|right"}],',
                ' "x_var": {"name": "e.g. month (use \'?\' if unknown)", "unit": ""},',
                ' "replication": "n value from (n=...) if stated, else null",',
                ' "error_notation": {"type": "SD|SE|CI|null", "significance": [{"stars": "*", "p": "0.05"}]},',
                ' "stats_rows": ["ANOVA row names found"]}',
                "NEVER output numeric data values (x/y/sd numbers). Semantics only.",
            ],
            "evidence": inputs,
        }, ensure_ascii=False)
        return self._chat_json(payload)

    def resolve_series_names(self, legend_words: list[str], series_names,
                             caption: str) -> Optional[dict]:
        """【E3 环节 2】系列名规范化（纯文本语义，绝不碰数值）：把聚类名
        （Series 1/2/3）映射为图例语义名（"CFA (■)"→"CFA"）。
        series_names 兼容两种输入：旧=平列表 ["Series 1",...]；新=panel 语境
        [{"panel": "a", "panel_title_hint": "subsp. ilex", "series": [...]}]。
        返回 {"mapping": {当前名或"panel:当前名": 语义名, ...}}。
        【E3↑】panel 语境进 payload：多子图（subsp.ilex/ballota 各含 3 系列）
        同名 Series 在不同子图语义不同——"panel:系列"颗粒度映射。"""
        panels_hint = ""
        flat_names: list[str] = []
        if series_names and isinstance(series_names[0], dict):
            flat_names = [n for pc in series_names for n in pc.get("series", [])]
            panels_hint = json.dumps(series_names, ensure_ascii=False)
        else:
            flat_names = list(series_names)
        payload = json.dumps({
            "task": "series_name_normalization",
            "rules": [
                "Map each current series name to its legend label (normalized: strip "
                "marker symbols like (■)/(●), keep the semantic name).",
                "If panel context is given, output keys as 'panel:series_name' for "
                "names that differ per panel (e.g. subsp.ilex vs subsp.ballota); "
                "otherwise plain series_name keys.",
                "Legend semantics often live in the caption (e.g. 'circles, CFA; "
                "triangles, NFA') — prefer caption-derived names over panel titles.",
                "If a series cannot be matched, keep its current name.",
                'Return {"mapping": {current_name_or_panel_key: legend_name, ...}}.',
            ],
            "legend_words": legend_words,
            "current_series_names": flat_names,
            "panels": panels_hint or None,
            "caption": caption,
        }, ensure_ascii=False)
        result = self._chat_json(payload)
        if result and isinstance(result.get("mapping"), dict):
            return result
        return None

    def fetch_models(self) -> tuple[bool, list, str]:
        """【批次 3】GET {base}/models 拉取真实模型列表（API id + 产品名）。

        治"官网填法反而不通"：官网展示的是产品名（DeepSeek-R1），接口认的是
        API 模型 ID（deepseek-reasoner）——从此不需要对照官网。
        返回 (成功, [(api_id, display_name)], 说明)。
        """
        if not self._base_url:
            return False, [], "未填写接口地址"
        import requests

        session = requests.Session()
        session.trust_env = False
        proxies = {"http": self._proxy, "https": self._proxy} if self._proxy else None
        try:
            response = session.get(
                f"{self._base_url}/models",
                headers={"Authorization": f"Bearer {self._api_key}"} if self._api_key else {},
                timeout=self._timeout, proxies=proxies)
            response.raise_for_status()
            data = response.json().get("data", [])
            models = []
            for item in data:
                model_id = str(item.get("id", "")).strip()
                if not model_id:
                    continue
                name = str(item.get("name", "")).strip() or model_id
                models.append((model_id, name))
            if not models:
                return False, [], "接口应答中无模型列表"
            return True, models, f"获取到 {len(models)} 个模型"
        except Exception as exc:
            self.last_error_text = str(exc)
            return False, [], f"获取失败：{exc}"
