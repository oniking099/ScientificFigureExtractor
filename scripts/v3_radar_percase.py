# -*- coding: utf-8 -*-
"""【基线管理】per-case 雷达采集与 A/B 对比工具（2026-10-12 归因实战沉淀）。

背景：v3_radar.py 只输出聚合指标——节点回归归因必须 per-case diff 才能定位
"哪个 case、哪条链路"变了。本工具补这个缺口。

用法：
  采集（当前代码水位）:
    python scripts/v3_radar_percase.py out.json
  对比（两份采集结果 diff，按命中差异排序）:
    python scripts/v3_radar_percase.py --compare old.json new.json

采集复用 v3_radar 的 run_engine/eval_case（口径与官方雷达完全一致）；
全量 520 例约 15-20 分钟（CPU）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import v3_radar  # noqa: E402


def collect(out_path: Path) -> int:
    tier = ROOT / "v3test" / "tier1"
    rows = []
    for cj in sorted(tier.glob("case_*.json")):
        gt = json.loads(cj.read_text(encoding="utf-8"))
        pdf = cj.with_suffix(".pdf")
        if not pdf.exists():
            continue
        tgt = v3_radar.run_engine(pdf, tuple(gt["figure_bbox"]))
        if isinstance(tgt, Exception) or tgt is None:
            rows.append({"case": cj.stem, "engine_fail": 1, **gt["dims"]})
            continue
        r = v3_radar.eval_case(tgt, gt)
        rows.append({
            "case": cj.stem,
            "pt_hit": r["pt_hit"], "pt_gt": r["pt_gt"],
            "panel_hit": r["panel_hit"], "panels_gt": r["panels_gt"],
            "axis_ok": r["axis_ok"],
            "tick_tp": r["tick_tp"], "tick_fp": r["tick_fp"], "tick_fn": r["tick_fn"],
            "chart_type": getattr(tgt, "chart_type", "?"),
            "panels_pred": len(tgt.panels),
            **gt["dims"],
        })
    out_path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    tot_gt = sum(x.get("pt_gt", 0) for x in rows)
    tot_hit = sum(x.get("pt_hit", 0) for x in rows)
    print(f"cases={len(rows)} point_recall={tot_hit}/{tot_gt}="
          f"{tot_hit / max(tot_gt, 1):.3f}")
    print(f"已写出: {out_path}")
    return 0


def compare(old_path: Path, new_path: Path) -> int:
    old = {x["case"]: x for x in json.loads(old_path.read_text(encoding="utf-8"))}
    new = {x["case"]: x for x in json.loads(new_path.read_text(encoding="utf-8"))}
    diff = []
    for c in sorted(old):
        o, n = old[c], new.get(c)
        if not n:
            continue
        keys = ("pt_hit", "pt_gt", "panel_hit", "axis_ok", "chart_type")
        if any(o.get(k) != n.get(k) for k in keys):
            diff.append((c, o, n))
    print(f"行为差异 case: {len(diff)} / {len(old)}")
    for c, o, n in diff:
        print(f"  {c}: pt {o.get('pt_hit')}/{o.get('pt_gt')} -> "
              f"{n.get('pt_hit')}/{n.get('pt_gt')}  "
              f"panel {o.get('panel_hit')} -> {n.get('panel_hit')}  "
              f"type {o.get('chart_type')} -> {n.get('chart_type')}  "
              f"[plot={n.get('plot')} err={n.get('err')} layout={n.get('layout')}]")
    return 0


def main() -> int:
    args = sys.argv[1:]
    if args and args[0] == "--compare":
        return compare(Path(args[1]), Path(args[2]))
    if not args:
        print(__doc__)
        return 1
    return collect(Path(args[0]))


if __name__ == "__main__":
    raise SystemExit(main())
