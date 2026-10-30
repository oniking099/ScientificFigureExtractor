"""【批2·项4 证据】参数域判定只标注疑似系列，不擅自删导出数据。"""

from __future__ import annotations

from app.io.exporter import build_user_sheet
from app.semantics import llm_resolver as lr
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import DataPoint, ExtractionTarget, Panel, Series


CFG = {"base_url": "https://x.com", "api_key": "k", "model": "m",
       "enabled": True}


def _target_with_two_series():
    t = ExtractionTarget(page_no=1, bbox_pt=(0, 0, 100, 100))
    p = Panel(label="a", bbox_analysis=(0, 0, 100, 100))
    s1 = Series(name="gs")
    s1.points.append(DataPoint(pixel_x=1, pixel_y=1, x_value=1.0, y_value=2.0))
    s2 = Series(name="decorative_inset")
    s2.points.append(DataPoint(pixel_x=1, pixel_y=1, x_value=1.0, y_value=9.9))
    p.series = [s1, s2]
    t.panels = [p]
    return t, s1, s2


def test_metric_filter_marks_suspect_series(monkeypatch):
    def _judge(self, prompt):
        # 契约：decorative_inset 非参数，gs 是参数
        is_metric = "gs" in prompt and "decorative" not in prompt.split("系列名")[-1][:60]
        return {"is_metric": is_metric, "reason": "示意数据"}

    monkeypatch.setattr(lr.LLMResolver, "_chat_json", _judge)
    eng = WorkbenchEngine()
    eng._llm_config_provider = lambda: CFG
    from unittest.mock import MagicMock
    tgt, s1, s2 = _target_with_two_series()
    panel = tgt.panels[0]
    eng._metric_domain_filter(panel, tgt)
    assert "decorative_inset" in tgt.non_metric_series
    assert "gs" not in tgt.non_metric_series
    codes = [w["code"] for w in panel.warnings]
    assert "NON_METRIC_SERIES" in codes

    # 旧字段只记录疑似判断，序列化后仍须保留供人工核对。
    d = tgt.to_dict()
    tgt2 = ExtractionTarget.from_dict(d)
    assert tgt2.non_metric_series == ["decorative_inset"]


def test_metric_filter_offline_noop():
    eng = WorkbenchEngine()  # 无 provider
    tgt, _, _ = _target_with_two_series()
    eng._metric_domain_filter(tgt.panels[0], tgt)
    assert tgt.non_metric_series == []
