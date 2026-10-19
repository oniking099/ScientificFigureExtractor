"""【V4 Phase 0】vlm_cache 单测：key 稳定性/区分度、put-get 往返。"""

from __future__ import annotations

from app.semantics.vlm_cache import VLMCache, make_key


def test_key_stable_and_discriminates():
    a = make_key("https://x", "m", "P2-v6", "prompt", b"img")
    assert a == make_key("https://x", "m", "P2-v6", "prompt", b"img")
    assert a != make_key("https://x", "m", "P2-v7", "prompt", b"img")    # 升版本 → 新键
    assert a != make_key("https://x", "m", "P2-v6", "prompt2", b"img")   # 文本变 → 新键
    assert a != make_key("https://x", "m2", "P2-v6", "prompt", b"img")   # 换模型 → 新键
    assert a != make_key("https://x", "m", "P2-v6", "prompt", b"img2")   # 换图   → 新键
    assert a == make_key("https://x/", "m", "P2-v6", "prompt", b"img")   # 尾斜杠归一


def test_roundtrip_and_missing(tmp_path):
    cache = VLMCache(tmp_path / "sub" / "c.json")
    assert cache.get("missing") is None
    cache.put("k1", {"points": []}, meta={"model": "m", "task": "p2"})
    reloaded = VLMCache(tmp_path / "sub" / "c.json")
    assert reloaded.get("k1") == {"points": []}
    assert len(reloaded) == 1
    assert reloaded.get("k1") != {"points": [{"x": 1}]}
