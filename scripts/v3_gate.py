# -*- coding: utf-8 -*-
"""【V3-M8】能力回归门（v3_gate）：雷达对比 baseline，任一能力项下降 >1% 即 exit 1。

用法（改动代码后的合并门）：
  python scripts/v3_gate.py                    # 跑全量 suite 对比 radar_baseline.json
  python scripts/v3_gate.py --run radar_x.json # 复用既有雷达产物（不重跑，秒级）

对照基准 = v3test/tier1/radar_baseline.json（上一节点稳定水位——按 AGENTS.md
纪律 2 的基线管理条款，每节点收口时刷新，绝不对照 M1 旧基线）。
能力项：panel_seg / panel_iou_mean / axis_detect / tick_precision / tick_recall /
point_recall / errbar_cover（engine_fail 增加也拦截）。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "v3test" / "tier1" / "radar_baseline.json"
METRICS = ("panel_seg", "panel_iou_mean", "axis_detect", "tick_precision",
           "tick_recall", "point_recall", "errbar_cover")
TOLERANCE = 0.01  # 任一能力项相对下降 >1% 阻止合并


def main() -> int:
    args = sys.argv[1:]
    if not BASELINE.exists():
        print(f"[gate] 缺基线 {BASELINE}——先跑 v3_radar 建基线")
        return 1
    base = json.loads(BASELINE.read_text(encoding="utf-8"))
    if args and args[0] == "--run":
        run_path = Path(args[1])
        if not run_path.exists():
            print(f"[gate] 雷达产物不存在: {run_path}")
            return 1
    else:
        print("[gate] 跑全量雷达（约 15-20 分钟）…")
        rc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "v3_radar.py"),
             str(ROOT / "v3test" / "tier1"), "--tag", "gate"],
            cwd=str(ROOT)).returncode
        if rc != 0:
            return rc
        run_path = ROOT / "v3test" / "tier1" / "radar_gate.json"
    cur = json.loads(run_path.read_text(encoding="utf-8"))

    failed = False
    print(f"{'指标':<18}{'基线':>8}{'当前':>8}{'变化':>9}")
    for m in METRICS:
        b, c = float(base.get(m, 0.0)), float(cur.get(m, 0.0))
        delta = c - b
        drop = delta < -TOLERANCE and abs(b) > 1e-9
        flag = "  ✗ 超门槛" if drop else ""
        print(f"{m:<18}{b:>8.3f}{c:>8.3f}{delta:>+9.3f}{flag}")
        if drop:
            failed = True
    bf, cf = int(base.get("engine_fail", 0)), int(cur.get("engine_fail", 0))
    if cf > bf:
        print(f"engine_fail {bf} → {cf}  ✗ 引擎失败增多")
        failed = True
    if failed:
        print("\n[gate] 拦截：能力下降超 1% 门槛，阻止合并。"
              "定位用 scripts/v3_radar_percase.py --compare 做 per-case diff。")
        return 1
    print("\n[gate] 通过：无能力项下降超门槛。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
