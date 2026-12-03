"""Run the offline measurement comparison before publishing; rebind it before promotion."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from launcher import register_sfeproj
from launcher.release_evidence import REPORT, STAMP, runtime_digest, sha256, verify_stamp, write_stamp

RELEASES = ROOT / 'dist' / '工程关联'
NAME = 'ScientificFigureExtractor'
RECEIPT = '工程关联核验.json'
RUNS = '定标取点回归'


def _verified_baseline(exe):
    exe = Path(exe).resolve(strict=True)
    manifest = json.loads((exe.parent / 'build-info.json').read_text('utf8'))
    signature = sha256(exe)
    if manifest.get('exe_sha256') != signature:
        raise ValueError(f'上一版 EXE 与其构建清单不符：{exe}')
    if exe.parent.parent.parent == RELEASES:
        prior = json.loads((exe.parent.parent / RECEIPT).read_text('utf8'))
        if (prior.get('exe_sha256') != signature or prior.get('check_env_exit_code') != 0
                or not prior.get('normal_project_restore') or prior.get('build_id') != manifest.get('build_id')):
            raise ValueError(f'上一版缺少匹配的成品核验记录：{exe}')
    elif (exe.parent / STAMP).exists() or (exe.parent / REPORT).exists():
        # An already installed pre-gate version is a valid comparison input.
        # A present but damaged receipt is not a valid baseline.
        verify_stamp(exe)
    return exe


def previous_release(candidate, recorded=None):
    """Prefer the actual desktop version; never silently fall back from a damaged baseline."""
    candidate = Path(candidate).resolve()
    if sys.platform == 'win32':
        selected = register_sfeproj._shell_association_string(2)
        active = Path(selected).resolve() if selected else None
        if active and active.name.casefold() == (NAME + '.exe').casefold():
            if active != candidate:
                return _verified_baseline(active)
            if recorded and Path(recorded).resolve() != candidate:
                return _verified_baseline(recorded)
    candidates = sorted((p for p in RELEASES.glob('*/' + RECEIPT)
                         if re.fullmatch(r'\d{8}-\d{6}(?:-\d{6})?', p.parent.name)
                         and (candidate.parent.parent.parent != RELEASES
                              or p.parent.name < candidate.parent.parent.name)), reverse=True)
    if not candidates:
        raise ValueError('未找到已核验的上一版 EXE，无法完成同输入回归。')
    return _verified_baseline(candidates[0].parent / NAME / (NAME + '.exe'))


def checker_digest():
    scripts = Path(__file__).resolve().parent
    files = sorted([scripts / 'regression_pixel_truth.py', *scripts.glob('pixel_truth_*.py')])
    signatures = [(f.name, sha256(f)) for f in files]
    return hashlib.sha256(json.dumps(signatures).encode()).hexdigest()


def fixture_digest():
    from scripts.regression_pixel_truth import fixture_digest as compute
    return compute()


def _stamp_and_report(baseline, exe, report_path):
    report = json.loads(report_path.read_text('utf8'))
    candidate_hash, baseline_hash = sha256(exe), sha256(baseline)
    fixture_hash = fixture_digest()
    if (report.get('schema_version') != 1 or report.get('passed') is not True
            or report.get('regressions') != [] or report.get('fixture_sha256') != fixture_hash
            or report.get('baseline', {}).get('exe_sha256') != baseline_hash
            or report.get('candidate', {}).get('exe_sha256') != candidate_hash):
        raise ValueError(f'上一版、原图、Excel 或候选版本的回归核验失败：{report_path}')
    # Keep machine paths in the developer's full report. A portable copy carries
    # the measurements and their checks, without that machine's environment.
    portable = {k: report[k] for k in ('schema_version', 'passed', 'status', 'regressions', 'fixture_sha256', 'evidence')}
    for role in ('baseline', 'candidate'):
        portable[role] = {k: report[role][k] for k in ('build_id', 'exe_sha256', 'passed', 'checks', 'stages')}
    data = json.dumps(portable, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf8')
    stamp = dict(schema_version=1, passed=True, baseline_sha256=baseline_hash,
                 candidate_sha256=candidate_hash, fixture_sha256=fixture_hash,
                 checker_sha256=checker_digest(), report_sha256=hashlib.sha256(data).hexdigest(),
                 runtime_sha256=runtime_digest(exe.parent))
    return stamp, data


def _evidence_hashes(directory):
    path = directory / 'report.json'
    report = json.loads(path.read_bytes())
    actual = {p.relative_to(directory).as_posix(): sha256(p) for p in sorted(directory.rglob('*'))
              if p.is_file() and p != path}
    if not actual or actual != report['evidence']:
        raise ValueError(f'回归报告列出的证据与实际文件不符：{directory}')
    return {**actual, 'report.json': sha256(path)}


def run_pixel_checks(exe, evidence_parent, *, model_cache=None):
    baseline = previous_release(exe)
    original_runtime = runtime_digest(exe.parent)
    relative = Path(RUNS) / (datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '-' + uuid4().hex[:8])
    output = Path(evidence_parent) / relative
    output.parent.mkdir(parents=True, exist_ok=True)
    args = [sys.executable, '-B', '-X', 'utf8', str(ROOT / 'scripts/regression_pixel_truth.py'),
            '--baseline-exe', str(baseline), '--candidate-exe', str(exe), '--output', str(output)]
    if model_cache is not None:
        args.extend(['--candidate-model-cache', str(model_cache)])
    rc = subprocess.run(args, cwd=ROOT).returncode
    if rc:
        raise ValueError(f'定标取点回归未通过（退出码 {rc}），发布已停止。证据：{output}')
    stamp, data = _stamp_and_report(baseline, exe, output / 'report.json')
    if stamp['runtime_sha256'] != original_runtime:
        raise ValueError('回归运行期间成品依赖发生变化，不能发布。')
    files = _evidence_hashes(output)
    write_stamp(exe.parent, stamp, data)
    return dict(stamp=stamp, baseline_exe=str(baseline), directory=relative.as_posix(), files=files)


def validate_pixel_checks(exe, evidence_parent, receipt):
    if not isinstance(receipt, dict) or not receipt.get('baseline_exe') or not receipt.get('directory'):
        raise ValueError('缺少双版本、原图及 Excel 回归记录，不能关联 EXE。')
    baseline = previous_release(exe, receipt['baseline_exe'])
    if baseline != Path(receipt['baseline_exe']).resolve():
        raise ValueError(f'当前上一版已经变化，请重新执行双版本回归：{baseline}')
    directory = (Path(evidence_parent) / receipt['directory']).resolve()
    if directory.parent != (Path(evidence_parent) / RUNS).resolve():
        raise ValueError('回归报告目录不属于本次发布。')
    stamp, _ = _stamp_and_report(baseline, exe, directory / 'report.json')
    if (receipt.get('stamp') != stamp or verify_stamp(exe) != stamp
            or receipt.get('files') != _evidence_hashes(directory)):
        raise ValueError('回归报告、测试样本、工作簿或程序已变化，请重新核验。')


def check_managed_association(exe):
    parent = exe.parent.parent
    receipt = json.loads((parent / RECEIPT).read_text('utf8'))
    if any(p.parent.name > parent.name for p in RELEASES.glob('*/' + RECEIPT)
           if re.fullmatch(r'\d{8}-\d{6}(?:-\d{6})?', p.parent.name)):
        raise ValueError('已有更新的已核验版本，不能关联旧候选。')
    validate_pixel_checks(exe, parent, receipt.get('pixel_regression'))
