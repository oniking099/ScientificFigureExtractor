"""用户反馈 5 项修复的回归测试。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.utils.dates import infer_single_letter_months, parse_time  # noqa: E402


# ---------------------------------------------------------------- 月份缩写（问题3）

def test_two_letter_months():
    assert parse_time("Ja").value == 1
    assert parse_time("Fe").value == 2
    assert parse_time("Mr").value == 3
    assert parse_time("Oc").value == 10
    assert parse_time("De").value == 12


def test_single_letter_sequences():
    assert infer_single_letter_months(["J", "F", "M"]) == [1, 2, 3]
    # MJJAS 两解（Mar起跳3月 / May起全连续）等价，算法取连续（gap 最小）
    assert infer_single_letter_months(["M", "J", "J", "A", "S"]) == [5, 6, 7, 8, 9]
    # JAS OND → Jul..Dec（间隔最小路径）
    assert infer_single_letter_months(["J", "A", "S", "O", "N", "D"]) == [7, 8, 9, 10, 11, 12]
    # 非月份字母
    assert infer_single_letter_months(["A", "B", "C"]) == [4, None, None]


def test_month_kind_axis_linear():
    """月号刻度（kind=month）应按数值线性定标，x_value=月号。"""
    from app.axes.axis_calibrator import AxisCalibrator
    from app.axes.axis_model import AxisType, Tick

    ticks = [Tick(str(m), str(m), 100.0 + 80 * i, float(m), "month")
             for i, m in enumerate([7, 8, 9, 10, 11, 12])]
    model = AxisCalibrator().fit("x", ticks)
    assert model.axis_type == AxisType.LINEAR
    assert model.pixel_to_value(140.0) == pytest.approx(7.5)


# ---------------------------------------------------------------- LLM 代理（问题5）

def test_llm_ignores_env_proxy(monkeypatch):
    """系统代理环境变量不得影响 LLM 请求（trust_env=False）。"""
    import requests

    from app.semantics.llm_resolver import LLMResolver

    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9999")  # 死代理
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:9999")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9999")

    captured = {}

    class FakeSession:
        def __init__(self):
            self.trust_env = True

        def post(self, url, **kwargs):
            captured["trust_env"] = self.trust_env
            captured["proxies"] = kwargs.get("proxies")

            class R:
                def raise_for_status(self):
                    pass

                def json(self):
                    return {"choices": [{"message": {"content": "pong"}}]}

            return R()

    monkeypatch.setattr(requests, "Session", FakeSession)
    resolver = LLMResolver.from_config({
        "enabled": True, "base_url": "https://api.test/v1",
        "api_key": "k", "model": "m", "max_retries": 0,
    })
    assert resolver._chat("ping") == "pong"
    assert captured["trust_env"] is False      # 不走系统代理
    assert captured["proxies"] is None          # 未配代理时直连


def test_llm_explicit_proxy_passed(monkeypatch):
    import requests

    from app.semantics.llm_resolver import LLMResolver

    captured = {}

    class FakeSession:
        trust_env = False

        def post(self, url, **kwargs):
            captured["proxies"] = kwargs.get("proxies")

            class R:
                def raise_for_status(self):
                    pass

                def json(self):
                    return {"choices": [{"message": {"content": "pong"}}]}

            return R()

    monkeypatch.setattr(requests, "Session", FakeSession)
    resolver = LLMResolver.from_config({
        "enabled": True, "base_url": "https://api.test/v1",
        "api_key": "k", "model": "m", "proxy": "http://127.0.0.1:12000",
        "max_retries": 0,
    })
    assert resolver._chat("ping") == "pong"
    assert captured["proxies"]["https"] == "http://127.0.0.1:12000"


def test_llm_http_error_hint(monkeypatch):
    """401/404 直接给出人话提示，不无限重试。"""
    import requests

    from app.semantics.llm_resolver import LLMResolver

    class FakeResponse:
        status_code = 401

        def raise_for_status(self):
            raise requests.exceptions.HTTPError("401", response=self)

    class FakeSession:
        trust_env = False

        def post(self, url, **kwargs):
            raise requests.exceptions.HTTPError("401", response=FakeResponse())

        def close(self):
            pass

    original = requests.Session
    requests.Session = FakeSession
    try:
        resolver = LLMResolver.from_config({
            "enabled": True, "base_url": "https://api.test/v1",
            "api_key": "bad", "model": "m", "max_retries": 3,
        })
        assert resolver._chat("x") is None  # 401 不重试
        assert "API Key 无效" in resolver.last_error_text
    finally:
        requests.Session = original


# ---------------------------------------------------------------- 查看器（问题1）

def test_document_viewer_view_dpi():
    import app.gui.pages.document_page as dp

    assert dp.VIEW_DPI == 200.0  # 提升后清晰度


def test_points_page_single_view_no_duplicate():
    """核验页只有一个图像视图（问题4：两个一模一样的图）。"""
    import inspect

    from app.gui.pages import points_page

    source = inspect.getsource(points_page.PointsPage._build_ui)
    assert "overlay_view" not in source
    assert source.count("ChartImageView()") == 1


def test_kind_dialog_has_two_big_buttons():
    import inspect

    from app.gui.pages.document_page import _ask_target_kind

    source = inspect.getsource(_ask_target_kind)
    assert source.count("QPushButton(") >= 2
    assert "图表" in source and "表格" in source
