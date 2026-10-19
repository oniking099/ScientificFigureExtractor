"""【V4 Phase 1】一致性探针：同一目标多次提取，数值结果必须逐位一致。

场景（V4 方案 §八 Phase 1 门）：
  A 纯 CV 双跑：两个全新引擎各自 analyze+后处理 → 数值快照完全相等（==）
  C 重复取点：analyze → re_extract → re_extract（每次后接 V4 后处理）
    → 三份快照完全相等
一致性来源=数值唯一换算管线（像素×轴模型）+ V4 后处理全部为确定性纯函数。
LLM/VLM 不参与（其不确定性由响应缓存冻结，归工程级 vlm_cache，不在此测）。

用法：
  .venv/Scripts/python.exe scripts/v3_consistency_probe.py [alonso]
退出码：任一场景不一致 → 1；文献缺失 → 0（SKIP，CI 安全）。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import logging  # noqa: E402

logging.disable(logging.CRITICAL)

ALONSO = r"D:\project\ACP\数据汇总20250606\2025-1 Alonso et al.2014\2025-1 Alonso et al.2014.pdf"
BBOX = (240, 258, 560, 475)     # p5 四象限（acceptance_probes 同框，真值 4×21）


def make_engine():
    from app.core.context import AppContext
    from app.gui.workbench_window import _ocr_provider_factory
    from app.workbench.engine import WorkbenchEngine

    ctx = AppContext.build(log_to_console=False)
    return WorkbenchEngine(ocr_provider=_ocr_provider_factory(ctx))


def value_snapshot(target):
    return sorted(
        (round(p.x_value, 9) if p.x_value is not None else None,
         round(p.y_value, 9) if p.y_value is not None else None)
        for panel in target.panels
        for s in panel.series for p in s.points)


def analyze_once(engine, page_no=5, bbox=BBOX):
    from app.workbench.v4_pipeline import post_process_target

    engine.load_document(Path(ALONSO))
    target = engine.create_manual_target(page_no, bbox, kind="chart")
    engine.analyze_target(target)
    post_process_target(target, engine=engine)
    return target


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if not Path(ALONSO).exists():
        print("[SKIP] 文献缺失：", ALONSO)
        return 0
    ok = True

    print("== 场景 A：纯 CV 双跑（两个全新引擎） ==")
    t1 = analyze_once(make_engine())
    snap1 = value_snapshot(t1)
    t2 = analyze_once(make_engine())
    snap2 = value_snapshot(t2)
    n = len(snap1)
    same = snap1 == snap2
    print(f"  引擎1: {n} 点 | 引擎2: {len(snap2)} 点 | 快照完全一致: {same}")
    if not same:
        ok = False
        for a, b in zip(snap1, snap2):
            if a != b:
                print(f"  首个差异: {a} vs {b}")
                break

    print("== 场景 C：重复取点（analyze → re_extract ×2，每次后接后处理） ==")
    engine = make_engine()
    target = analyze_once(engine)
    snaps = [value_snapshot(target)]
    for i in range(2):
        engine.re_extract(target)
        from app.workbench.v4_pipeline import post_process_target
        post_process_target(target, engine=engine)
        snaps.append(value_snapshot(target))
    same_c = snaps[0] == snaps[1] == snaps[2]
    print(f"  三次快照点数: {[len(s) for s in snaps]} | 完全一致: {same_c}")
    if not same_c:
        ok = False

    print(f"一致性：{'✅ PASS（逐位一致）' if ok else '❌ FAIL——diff≠0，阻断合并'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
