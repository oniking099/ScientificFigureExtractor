"""缓存（第三十九节）：key = file_hash + page_hash + model_version +
algorithm_version + config_hash；任一变化自动失效。
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Optional

from ..core.logger import get_logger

logger = get_logger("core.cache")

ALGORITHM_VERSION = "phase14-v1"


def cache_key(*parts) -> str:
    """稳定缓存键：各部分拼接后 sha256。"""
    digest = hashlib.sha256()
    for part in parts:
        digest.update(str(part).encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()[:32]


class CacheManager:
    """磁盘缓存：.cache/<namespace>/<key>/*。内容按调用方约定存放。"""

    def __init__(self, root: Path, *, enabled: bool = True) -> None:
        self._root = Path(root)
        self._enabled = enabled

    @property
    def enabled(self) -> bool:
        return self._enabled

    def _slot(self, namespace: str, key: str) -> Path:
        return self._root / namespace / key[:2] / key

    def has(self, namespace: str, key: str) -> bool:
        return self._enabled and (self._slot(namespace, key) / "meta.json").exists()

    def put(self, namespace: str, key: str, files: dict[str, Path], meta: Optional[dict] = None) -> Path:
        """files: 目标文件名 → 源文件；meta 写入 meta.json。"""
        if not self._enabled:
            raise RuntimeError("cache disabled")
        slot = self._slot(namespace, key)
        slot.mkdir(parents=True, exist_ok=True)
        for name, source in files.items():
            target = slot / name
            if not target.exists():
                shutil.copy2(source, target)
        (slot / "meta.json").write_text(
            json.dumps({"key": key, **(meta or {})}, ensure_ascii=False), encoding="utf-8"
        )
        logger.debug("缓存写入 %s/%s（%d 个文件）", namespace, key[:8], len(files))
        return slot

    def get(self, namespace: str, key: str) -> Optional[Path]:
        """命中返回 slot 目录；未命中 None。"""
        if not self._enabled:
            return None
        slot = self._slot(namespace, key)
        if (slot / "meta.json").exists():
            logger.debug("缓存命中 %s/%s", namespace, key[:8])
            return slot
        return None

    def invalidate_all(self) -> int:
        """清空缓存（算法升级后由用户/构建触发）。"""
        count = 0
        if self._root.exists():
            for child in self._root.iterdir():
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                    count += 1
        return count

    def stats(self) -> dict:
        entries = 0
        usage = 0
        if self._root.exists():
            for meta in self._root.rglob("meta.json"):
                entries += 1
                usage += meta.stat().st_size
        return {"entries": entries, "bytes": usage}
