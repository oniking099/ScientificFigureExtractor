"""Phase 14 缓存与并行测试。"""

from __future__ import annotations

from pathlib import Path

from app.core.cache_manager import ALGORITHM_VERSION, CacheManager, cache_key


def test_cache_put_get_roundtrip(tmp_path: Path):
    cache = CacheManager(tmp_path)
    source = tmp_path / "data.txt"
    source.write_text("hello", encoding="utf-8")

    assert cache.get("ocr", "abc123") is None
    cache.put("ocr", "abc123", files={"ocr.json": source}, meta={"page": 1})
    slot = cache.get("ocr", "abc123")
    assert slot is not None
    assert (slot / "ocr.json").read_text(encoding="utf-8") == "hello"
    assert cache.has("ocr", "abc123")


def test_cache_key_sensitivity():
    base = cache_key("filehash", 1, 200, ALGORITHM_VERSION, "confighash")
    assert cache_key("filehash", 1, 200, ALGORITHM_VERSION, "confighash") == base
    # 任一要素变化 → key 变化（第三十九节）
    assert cache_key("otherfile", 1, 200, ALGORITHM_VERSION, "confighash") != base
    assert cache_key("filehash", 2, 200, ALGORITHM_VERSION, "confighash") != base
    assert cache_key("filehash", 1, 150, ALGORITHM_VERSION, "confighash") != base
    assert cache_key("filehash", 1, 200, "new-algo", "confighash") != base
    assert cache_key("filehash", 1, 200, ALGORITHM_VERSION, "new-config") != base


def test_cache_disabled(tmp_path: Path):
    cache = CacheManager(tmp_path, enabled=False)
    assert cache.get("x", "y") is None
    assert not cache.enabled


def test_cache_invalidate_all(tmp_path: Path):
    cache = CacheManager(tmp_path)
    source = tmp_path / "s.txt"
    source.write_text("x", encoding="utf-8")
    cache.put("a", "1111", {"f": source})
    cache.put("a", "2222", {"f": source})
    assert cache.stats()["entries"] == 2
    assert cache.invalidate_all() >= 1
    assert cache.stats()["entries"] == 0
