"""【V4 Phase 0】多模态消息结构单测（mock 网络，零外部依赖）。

铁律断言：
- image_png=None 时请求体与改动前逐字节一致（向后兼容）；
- 有图时图片块只在 user 消息、system 消息保持纯文本（DeepSeek 约束）。
"""

from __future__ import annotations

import requests

from app.semantics.llm_resolver import LLMResolver


class _FakeResp:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


def _make_resolver() -> LLMResolver:
    return LLMResolver(base_url="https://api.example.com", api_key="sk-test",
                       model="test-model", enabled=True, max_retries=0)


def _capture_post(monkeypatch) -> list:
    calls: list = []

    def fake_post(_self, _url, **kwargs):
        calls.append(kwargs.get("json"))
        return _FakeResp({"choices": [{"message": {"content": "{\"ok\": true}"}}]})

    monkeypatch.setattr(requests.Session, "post", fake_post)
    return calls


def test_text_only_request_unchanged(monkeypatch):
    """纯文本路径：content 仍是字符串，请求体结构与改动前一致。"""
    calls = _capture_post(monkeypatch)
    resolver = _make_resolver()
    out = resolver._chat_json("{\"task\":\"ping\"}")
    assert out == {"ok": True}
    body = calls[0]
    assert body["messages"][1]["role"] == "user"
    assert isinstance(body["messages"][1]["content"], str)
    assert body["messages"][1]["content"] == "{\"task\":\"ping\"}"
    assert body["messages"][0]["role"] == "system"
    assert body["temperature"] == 0 and body["max_tokens"] == 4096
    assert body["model"] == "test-model"


def test_image_only_in_user_message(monkeypatch):
    """多模态路径：图片块在 user 消息的 content 数组首位，文本块随后。"""
    calls = _capture_post(monkeypatch)
    resolver = _make_resolver()
    out = resolver._chat_json("{\"task\":\"see\"}", image_png=b"\x89PNG-fake")
    assert out == {"ok": True}
    body = calls[0]
    content = body["messages"][1]["content"]
    assert isinstance(content, list) and len(content) == 2
    assert content[0]["type"] == "image_url"
    assert content[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert content[1]["type"] == "text"
    assert content[1]["text"] == "{\"task\":\"see\"}"
    # system 消息绝不含图片块（DeepSeek：非 user 消息带图 → HTTP 400）
    assert isinstance(body["messages"][0]["content"], str)


def test_chat_json_passes_image_through(monkeypatch):
    calls = _capture_post(monkeypatch)
    resolver = _make_resolver()
    resolver._chat_json("payload", image_png=b"png-bytes")
    assert isinstance(calls[0]["messages"][1]["content"], list)


def test_disable_thinking_adds_field(monkeypatch):
    """关思考：请求体出现 thinking.type=disabled（DeepSeek 官方参数）。"""
    calls = _capture_post(monkeypatch)
    resolver = _make_resolver()
    resolver._chat_json("p", image_png=b"png", disable_thinking=True)
    assert calls[0].get("thinking") == {"type": "disabled"}


def test_default_has_no_thinking_field(monkeypatch):
    """默认路径不带 thinking 字段——既有文本任务行为零变化。"""
    calls = _capture_post(monkeypatch)
    resolver = _make_resolver()
    resolver._chat_json("p")
    assert "thinking" not in calls[0]
