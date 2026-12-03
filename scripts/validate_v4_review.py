"""Explicit validation commands for the approved V4 review plan.

Developer checks never replace the recorded real EXE / GUI project acceptance.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUTPUT = ROOT / "测试产物/20261020_方案执行"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["baseline", "geometry", "objects"])
    parser.add_argument("--project", type=Path,
                        help="GUI实际保存的工程；geometry/objects必填，只读核验")
    args = parser.parse_args()
    try:
        from scripts.probe_v4_review import baseline_report, geometry_report, objects_report

        if args.stage == "baseline":
            report = baseline_report()
            OUTPUT.mkdir(parents=True, exist_ok=True)
            (OUTPUT / "T0_输入与独立真值.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            if args.project is None:
                raise ValueError("--project必须指定GUI实际保存的工程")
            validator = geometry_report if args.stage == "geometry" else objects_report
            report = validator(args.project.resolve())
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["passed"] else 1
    except Exception as exc:
        print(json.dumps({"stage": args.stage, "passed": False, "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
