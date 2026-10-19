"""【V4 Phase 0】VLM 响应缓存：一致性冻结的落点。

一致性不靠解码参数（temperature=0/seed 仍可能因服务端批式推理微漂移——
2026-10-14 外部核实，见 V4 方案附录 B），靠"首次调用、之后永远回放"：
cache key = sha256(base_url|model|prompt_version|temperature|prompt哈希|图片哈希)。
Phase 0 探针是第一个消费者（真实响应录入 v3test/vlm_fixtures/）；
Phase 1 起工程级缓存（WorkbenchProject.vlm_cache）复用同一 key 规则。
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Optional


def make_key(base_url: str, model: str, prompt_version: str,
             prompt_text: str, image_png: Optional[bytes],
             temperature: object = 0,
             max_tokens: object = None,
             thinking: object = None) -> str:
    """缓存键：任一要素变化（换模型/升 prompt 版本/改文本/换图/解码参数）→ 新键。"""
    parts = [
        (base_url or "").rstrip("/"),
        model or "",
        str(prompt_version),
        str(temperature),
        str(max_tokens or ""),
        str(thinking or ""),
        hashlib.sha256((prompt_text or "").encode("utf-8")).hexdigest(),
        hashlib.sha256(image_png or b"").hexdigest(),
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:32]


class VLMCache:
    """JSON 文件后端：get 命中返回响应 dict；put 写入（附保存元数据）。"""

    def __init__(self, path) -> None:
        self.path = Path(path)
        self._data: dict = {}
        if self.path.exists():
            try:
                self._data = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                self._data = {}

    def get(self, key: str) -> Optional[dict]:
        entry = self._data.get(key)
        return entry.get("response") if entry else None

    def put(self, key: str, response: dict, meta: Optional[dict] = None) -> None:
        self._data[key] = {
            "response": response,
            "meta": {"saved_at": time.time(), **(meta or {})},
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )

    def __len__(self) -> int:
        return len(self._data)
