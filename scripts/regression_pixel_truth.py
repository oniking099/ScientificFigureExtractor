"""Compare two offline Windows builds against the same real printed objects in Gao Fig. 2."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys


SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
from pixel_truth_runtime import digest
from pixel_truth_score import evaluate, regressions

ROOT = SCRIPTS.parent
FIXTURE = ROOT / "tests/fixtures/pixel_truth/gao55"
FROZEN = {
    "actions.json": "08dd90d461afd97965b9ebea7881130cd16200628719b094cbaaec1998060d52",
    "source.pdf": "8db48c328e0666ee96c229419646e51cfffd7fb92e58f0f21a29362a1d90829d",
    "truth.json": "9b8b02f39b4b22770a5d097a49a797751d64104d33d5d594196006a0d6c015fc",
}


def fixture_digest():
    actual = {name: digest(FIXTURE / name) for name in FROZEN}
    if actual != FROZEN:
        raise ValueError("工程 55 的冻结原文、操作输入或独立标注与登记摘要不同")
    return hashlib.sha256(json.dumps(actual, sort_keys=True).encode("ascii")).hexdigest()


def _measure(exe, model_cache, output, truth):
    command = [sys.executable, "-B", "-X", "utf8", str(SCRIPTS / "pixel_truth_runtime.py"),
               "--exe", str(exe), "--fixture", str(FIXTURE), "--output", str(output),
               "--temp-root", str(ROOT / ".tmp")]
    if model_cache is not None:
        command.extend(["--model-cache", str(model_cache)])
    subprocess.run(command, cwd=ROOT, check=True)
    return evaluate(output, truth)


def verify(baseline_exe, candidate_exe, output, candidate_model_cache=None):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    report = dict(schema_version=1, passed=False, status="error", fixture="gao55/fig2ab",
                  regressions=[], evidence={})
    code = 2
    try:
        report["fixture_sha256"] = fixture_digest()
        truth = json.loads((FIXTURE / "truth.json").read_text("utf-8"))
        for role, path, cache in (("baseline", baseline_exe, None), ("candidate", candidate_exe, candidate_model_cache)):
            path = Path(path).resolve(strict=True)
            if role == "baseline" and not (path.parent / "build-info.json").is_file():
                raise ValueError("上一已核验版本缺少成品清单")
            report[role] = _measure(path, cache, output / role, truth)
        report["regressions"] = regressions(report["baseline"], report["candidate"])
        report["passed"] = report["candidate"]["passed"] and not report["regressions"]
        report["status"] = "passed" if report["passed"] else "failed"
        code = 0 if report["passed"] else 1
    except Exception as exc:
        # Broken ZIPs, spreadsheets, package readers and subprocesses raise
        # different exception families. All mean incomplete evidence here.
        report["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        report["evidence"] = {p.relative_to(output).as_posix(): digest(p) for p in sorted(output.rglob("*")) if p.is_file()}
        (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), "utf-8")
    print(f"工程 55 真值门 {report['status']} | {output / 'report.json'}", flush=True)
    return code


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-exe", required=True, type=Path)
    parser.add_argument("--candidate-exe", required=True, type=Path)
    parser.add_argument("--candidate-model-cache", type=Path)
    parser.add_argument("--output", required=True, type=Path, help="本轮尚不存在的证据目录")
    args = parser.parse_args()
    try:
        result = verify(args.baseline_exe, args.candidate_exe, args.output, args.candidate_model_cache)
    except OSError as error:
        parser.exit(2, f"不能建立全新证据目录：{error}\n")
    raise SystemExit(result)
