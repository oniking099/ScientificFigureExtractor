"""【V4】prompt 加载与装配（docs/prompts 为唯一正本）。

家族纪律（V4 方案附录 C.1）：正文零注记；占位符 `{...}` 由代码填充；
改动必升版本号（正文哈希参与缓存 key）。PyInstaller 打包时本目录映射
的 docs/prompts 需随包分发（Phase 5 收口处理）。
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
PROMPTS_DIR = _ROOT / "docs" / "prompts"


def load_prompt(filename: str) -> tuple[str, str]:
    """读取 docs/prompts/<file>.md → (xml 正文, 版本号)。"""
    text = (PROMPTS_DIR / filename).read_text(encoding="utf-8")
    match = re.search(r"```xml\s*(.*?)\s*```", text, re.DOTALL)
    if not match:
        raise RuntimeError(f"{filename} 未找到 ```xml 代码块")
    version_match = re.search(r"-\s*版本：(\S+?-v\d+)", text)
    return match.group(1), (version_match.group(1) if version_match else "unknown")


def replace_block(xml: str, tag: str, content) -> str:
    """整块替换 <tag ...>...</tag>；content=None → 删除该块。"""
    pat = re.compile(r"<%s[\s\S]*?</%s>" % (tag, tag))
    if content is None:
        return pat.sub("", xml)
    return pat.sub(lambda _m: content, xml)


def fill_scalar(xml: str, tag: str, value: str) -> str:
    """替换 <tag>...</tag> 的值为 <tag>value</tag>。"""
    pat = re.compile(r"<%s>[\s\S]*?</%s>" % (tag, tag))
    return pat.sub(lambda _m: f"<{tag}>{value}</{tag}>", xml)
