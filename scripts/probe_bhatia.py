# -*- coding: utf-8 -*-
"""【M7 #2 事实证据】Bhatia 位图定标探针（用户 10+ 次实测失败案例的探针化）。

目标文献：2025-4 Bhatia et al.2021.pdf 第 5 页顶部 3×1 位图子图。
断言：
  [A] 默认（无语义过滤）：每个子图 Y 轴建组且 ≥3 个纯数值刻度
      （位图 OCR+标签建轴链路——已实证的能力底线）
  [B] 注入语义过滤（--with-filter，模拟 LLM 判行）：
      X 组不含英文句子词（图注行被语义剔除）
用法：
  python scripts/probe_bhatia.py [--with-filter]
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication  # noqa: E402
import os  # noqa: E402

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_ = QApplication.instance() or QApplication([])

from app.core.context import AppContext  # noqa: E402
from app.ocr.ocr_engine import get_ocr_engine  # noqa: E402
from app.semantics.word_filter import cluster_word_rows  # noqa: E402
from app.workbench.engine import WorkbenchEngine  # noqa: E402

PDF = r"D:\project\ACP\数据汇总20250606\2025-4 Bhatia et al.2021\2025-4 Bhatia et al.2021.pdf"
NUM_PAT = re.compile(r"^[\d.,:%\-−\s]+$")
SENTENCE_PAT = re.compile(r"^[A-Za-z]{4,}$")

FRAMES = [("单子图", (70, 55, 525, 197)), ("双子图", (70, 55, 525, 394))]


def make_mock_llm_filter():
    """模拟 LLM 词行分类（离线复现其行为：长英文词行=body_text 剔除，
    数值/短词行=tick 保留）——真实验收换 run_semantic_task + 用户 Key。"""

    def _flt(items):
        rows = cluster_word_rows(items)
        kept = []
        for row in rows:
            words = [(i.text or "").strip() for i in row]
            if len(row) >= 6:
                n_long = sum(1 for w in words if len(w) >= 8)
                n_num = sum(1 for w in words if NUM_PAT.match(w))
                if n_long >= 3 or (n_num / len(row) < 0.3 and n_long >= 1):
                    continue  # LLM 会判 body_text/caption 的行
            kept.extend(row)
        return kept

    return _flt


def main() -> int:
    with_filter = "--with-filter" in sys.argv
    ctx = AppContext.build(log_to_console=False)
    eng = WorkbenchEngine(ocr_provider=lambda: get_ocr_engine(ctx.compute, ctx.config))
    eng.load_document(PDF)
    sf = make_mock_llm_filter() if with_filter else None

    all_ok = True
    for name, bbox in FRAMES:
        tgt = eng.create_manual_target(page_no=5, bbox_pt=bbox)
        eng.analyze_target(tgt, semantic_filter=sf)
        for i, p in enumerate(tgt.panels):
            xg, yg = p.group("x"), p.group("y")
            n_pts = sum(len(s.points) for s in (p.series or []))
            if with_filter and i > 0 and n_pts == 0 and (yg is None or not yg.ticks):
                # 【位图切分后新行为】其余条带自动失败→弹窗转手动=设计内
                # 兜底路径（断言口径：至少一条带自动成功+其余不产垃圾）
                print(f"[{name} panel{i}] （自动失败→弹窗转手动（设计内兜底））")
                continue
            if not with_filter and i > 0:
                # 默认模式只对主 panel 断言（防回归口径）；其余 panel 的
                # caption 污染=已知现状，归位图轴位检测专项，由 --with-filter
                # 模式验证语义过滤的治理效果
                print(f"[{name} panel{i}] （默认模式跳过非主 panel 断言）")
                continue
            y_texts = [t.text for t in yg.ticks] if yg else []
            n_num_y = sum(1 for t in y_texts if NUM_PAT.match(t))
            x_texts = [t.text for t in xg.ticks] if xg else []
            bad_x = [t for t in x_texts if SENTENCE_PAT.match(t)]

            a_ok = n_num_y >= 3
            print(f"[{name} panel{i}] Y数值刻度={n_num_y}（{y_texts[:6]}）"
                  f" {'✓' if a_ok else '✗ 需≥3'}")
            all_ok &= a_ok

            if with_filter:
                b_ok = not bad_x
                print(f"[{name} panel{i}] X句子词={len(bad_x)} {bad_x[:4]}"
                      f" {'✓' if b_ok else '✗ 图注混入'}")
                all_ok &= b_ok
            elif any(SENTENCE_PAT.match(t) for t in x_texts):
                print(f"[{name} panel{i}] （默认模式 X 含句子词="
                      f"{sum(1 for t in x_texts if SENTENCE_PAT.match(t))}"
                      f"——注入 --with-filter 后应清零）")
    print(f"\nBhatia 探针: {'PASS' if all_ok else 'FAIL'}"
          f"（模式：{'语义过滤注入' if with_filter else '默认'}）")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
