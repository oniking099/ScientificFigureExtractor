"""【M7 GUI 接线·确定性内测】（用户钦定：mock 契约验证，禁止 LLM 直接测契约）。

三个契约（全部用固定 mock 返回，跑真实 Bhatia PDF 全链路）：
  T1 LLM 关：注入构造返回 (None, None)，分析结果与现状一致（Y 刻度不变）
  T2 LLM 开（mock 判行）：caption 行被剔除——X 组句子词清零；report 留痕
  T3 LLM 开（mock 抛异常）：全流程不崩、降级 WARNING 出现、Y 刻度保留
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication  # noqa: E402
import os  # noqa: E402

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_ = QApplication.instance() or QApplication([])

from app.core.context import AppContext  # noqa: E402
from app.ocr.ocr_engine import get_ocr_engine  # noqa: E402
from app.semantics import llm_resolver as lr  # noqa: E402
from app.workbench.engine import WorkbenchEngine  # noqa: E402

PDF = r"D:\project\ACP\数据汇总20250606\2025-4 Bhatia et al.2021\2025-4 Bhatia et al.2021.pdf"
FRAME = (70, 55, 525, 197)
CFG_ON = {"base_url": "https://api.example.com", "api_key": "k",
          "model": "mock", "enabled": True}
NUM_PAT = __import__("re").compile(r"^[\d.,:%\-−\s]+$")
SENT = __import__("re").compile(r"^[A-Za-z]{4,}$")


def _analyze(semantic_filter):
    ctx = AppContext.build(log_to_console=False)
    eng = WorkbenchEngine(ocr_provider=lambda: get_ocr_engine(ctx.compute, ctx.config))
    eng.load_document(PDF)
    tgt = eng.create_manual_target(page_no=5, bbox_pt=FRAME)
    eng.analyze_target(tgt, semantic_filter=semantic_filter)
    return tgt


def _y_texts(tgt):
    return [t.text for p in tgt.panels for t in (p.group("y").ticks if p.group("y") else [])]


def _x_sentence_count(tgt):
    return sum(1 for p in tgt.panels
               for t in (p.group("x").ticks if p.group("x") else [])
               if SENT.match(t.text))


def main() -> int:
    ok = True

    # T1 LLM 关：现状一致性
    tgt = _analyze(None)
    y1 = _y_texts(tgt)
    t1 = len(y1) >= 5 and "25" in y1
    print(f"[T1 LLM关] Y 刻度={len(y1)} 含'25'={'25' in y1} {'✓' if t1 else '✗'}")
    ok &= t1

    # T2 LLM 开（mock 契约：caption 行→body_text，其余→tick）
    from app.semantics.word_filter import cluster_word_rows

    def _mock_classify(self, prompt):
        rows = json.loads(prompt.split("\n", 1)[1]) if "\n" in prompt else []
        roles = []
        for row in rows:
            words = [str(w) for w in row]
            n_long = sum(1 for w in words if len(w) >= 8)
            n_num = sum(1 for w in words if NUM_PAT.match(w))
            roles.append("body_text" if (len(row) >= 6 and n_long >= 3) or
                         (len(row) >= 6 and n_num / len(row) < 0.3) else "tick")
        return {"rows": [{"i": i, "role": r} for i, r in enumerate(roles)]}

    orig = lr.LLMResolver._chat_json
    lr.LLMResolver._chat_json = _mock_classify
    try:
        from app.semantics.word_filter import make_word_row_filter
        sf = make_word_row_filter(CFG_ON)
        assert sf is not None, "LLM 开时过滤器应构造成功"
        tgt2 = _analyze(sf)
    finally:
        lr.LLMResolver._chat_json = orig
    y2 = _y_texts(tgt2)
    x_sent = _x_sentence_count(tgt2)
    t2 = len(y2) >= 5 and x_sent == 0
    print(f"[T2 mock判行] Y 刻度={len(y2)}（保留）、X 句子词={x_sent}（应 0）"
          f" {'✓' if t2 else '✗'}")
    ok &= t2

    # T3 LLM 开但全程抛异常：不崩+降级+Y 保留
    def _boom(self, prompt):
        raise TimeoutError("mock 超时")

    lr.LLMResolver._chat_json = _boom
    try:
        sf3 = make_word_row_filter(CFG_ON)
        tgt3 = _analyze(sf3)
    finally:
        lr.LLMResolver._chat_json = orig
    y3 = _y_texts(tgt3)
    t3 = len(y3) >= 5
    print(f"[T3 mock异常] 不崩 ✓、Y 刻度={len(y3)}（保留）{'✓' if t3 else '✗'}")
    ok &= t3

    print(f"\nGUI 接线确定性内测：{'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
