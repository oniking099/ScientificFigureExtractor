"""LLM 厂商预设（OpenAI 兼容接口）：选厂商 → 填 Key 即用。

所有预设均走 /chat/completions 兼容协议；base_url 可改写。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class LLMProvider:
    key: str
    label: str                      # 界面显示名
    base_url: str
    default_models: tuple[str, ...] = ()
    needs_key: bool = True
    key_hint: str = ""
    website: str = ""               # 获取 Key 的网址（界面可展示）


PROVIDERS: dict[str, LLMProvider] = {p.key: p for p in [
    LLMProvider(
        "openai", "OpenAI", "https://api.openai.com/v1",
        ("gpt-5-mini", "gpt-5", "gpt-4o-mini"),
        key_hint="sk-…", website="https://platform.openai.com/api-keys",
    ),
    LLMProvider(
        # 2026-10 官网 api-docs.deepseek.com：现行 API 模型仅 deepseek-flash
        # （DeepSeek-V4.1-Flash 服务，快速）与 deepseek-v4-pro（旗舰）；
        # 旧 ID deepseek-chat/deepseek-reasoner（V3/R1 时代）已不在官方文档
        "deepseek", "DeepSeek（深度求索）", "https://api.deepseek.com",
        ("deepseek-flash（V4.1 Flash·快速·推荐）",
         "deepseek-v4-pro（V4 Pro·旗舰）"),
        key_hint="sk-…", website="https://platform.deepseek.com/api_keys",
    ),
    LLMProvider(
        "zhipu", "智谱 GLM", "https://open.bigmodel.cn/api/paas/v4",
        ("glm-4-flash（免费）", "glm-4.6", "glm-4.5v"),
        key_hint="…（OpenAI 兼容 Key）", website="https://open.bigmodel.cn/usercenter/apikeys",
    ),
    LLMProvider(
        "dashscope", "阿里通义（百炼）", "https://dashscope.aliyuncs.com/compatible-mode/v1",
        ("qwen-plus", "qwen-turbo", "qwen-max", "qwen3-32b"),
        key_hint="sk-…", website="https://bailian.console.aliyun.com/",
    ),
    LLMProvider(
        "moonshot", "月之暗面 Kimi", "https://api.moonshot.cn/v1",
        ("kimi-k2-0905-preview", "kimi-latest"),
        key_hint="sk-…", website="https://platform.moonshot.cn/console/api-keys",
    ),
    LLMProvider(
        "openrouter", "OpenRouter（聚合多模型）", "https://openrouter.ai/api/v1",
        ("openai/gpt-5-mini", "deepseek/deepseek-v4-flash", "qwen/qwen3-32b"),
        key_hint="sk-or-…", website="https://openrouter.ai/keys",
    ),
    LLMProvider(
        "siliconflow", "硅基流动 SiliconFlow", "https://api.siliconflow.cn/v1",
        ("Qwen/Qwen3-8B", "deepseek-ai/DeepSeek-V3.1", "THUDM/glm-4-9b-chat"),
        key_hint="sk-…", website="https://cloud.siliconflow.cn/account/ak",
    ),
    LLMProvider(
        "ollama", "Ollama（本机部署，无需 Key）", "http://127.0.0.1:11434/v1",
        ("qwen3:8b", "llama3.1:8b", "deepseek-v3.1:8b"),
        needs_key=False, key_hint="无需填写",
    ),
    LLMProvider(
        "custom", "自定义（任意 OpenAI 兼容服务）", "",
        (), key_hint="按服务方提供的内容填写",
    ),
]}


def get_provider(key: str) -> LLMProvider:
    return PROVIDERS.get(key, PROVIDERS["custom"])


def provider_labels() -> list[tuple[str, str]]:
    """[(key, label)]，界面下拉用。"""
    return [(p.key, p.label) for p in PROVIDERS.values()]
