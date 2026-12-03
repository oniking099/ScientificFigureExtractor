"""Portable scientific-check receipt carried by a distributable application."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile


STAMP = 'scientific-regression.json'
REPORT = 'scientific-regression-report.json'
HASH_FIELDS = ('candidate_sha256', 'baseline_sha256', 'fixture_sha256', 'checker_sha256', 'report_sha256', 'runtime_sha256')


def sha256(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def runtime_digest(install):
    """Hash deployable runtime files, not per-user settings or model request logs."""
    install = Path(install)
    signatures = {}
    for folder in ('_internal', 'ocr-models', 'licenses'):
        base = install / folder
        for path in base.rglob('*'):
            relative = path.relative_to(base)
            if (path.is_file() and relative.parts[0] != '.tmp' and '__pycache__' not in relative.parts):
                signatures[path.relative_to(install).as_posix()] = sha256(path)
    for name in ('config/default.yaml', 'config/metrics_vocab.txt'):
        if (install / name).is_file():
            signatures[name] = sha256(install / name)
    return hashlib.sha256(json.dumps(signatures, sort_keys=True).encode('utf8')).hexdigest()


def _write(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(data)
    tmp = Path(stream.name)
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def write_stamp(directory, stamp, report):
    directory = Path(directory)
    validate_portable(stamp, report, stamp.get('candidate_sha256'))
    _write(directory / REPORT, report)
    _write(directory / STAMP, json.dumps(stamp, ensure_ascii=False, indent=2).encode('utf8'))


def validate_portable(stamp, report_bytes, exe_sha256):
    """Offline install/ZIP verification; no developer fixture or original project is needed."""
    try:
        report = json.loads(report_bytes)
        baseline, candidate = report['baseline'], report['candidate']
        operations = set(candidate['stages'])
        artifacts = report['evidence']
        complete = (
            operations == set(baseline['stages']) and {'extract', 'extract_range'} <= operations
            and all(re.fullmatch('[0-9a-f]{64}', artifacts[f'{side}/{op}.{ext}'])
                    for side in ('baseline', 'candidate') for op in operations for ext in ('sfeproj', 'xlsx'))
            and candidate['checks'] and all(v is True for v in candidate['checks'].values())
            and all(panels and all(
                p['objects'] and p['summary'] and all(v is True for v in p['summary'].values())
                and all(o['checks'] and all(v is True for v in o['checks'].values()) for o in p['objects'].values())
                for p in panels.values()) for panels in candidate['stages'].values()))
        if (complete and isinstance(stamp, dict) and stamp['schema_version'] == report['schema_version'] == 1
                and stamp['passed'] is report['passed'] is candidate['passed'] is True
                and report['status'] == 'passed' and report['regressions'] == []
                and all(re.fullmatch('[0-9a-f]{64}', stamp[key]) for key in HASH_FIELDS)
                and stamp['report_sha256'] == hashlib.sha256(report_bytes).hexdigest()
                and stamp['fixture_sha256'] == report['fixture_sha256']
                and stamp['baseline_sha256'] == baseline['exe_sha256']
                and stamp['candidate_sha256'] == candidate['exe_sha256'] == exe_sha256):
            return stamp
    except (AttributeError, IndexError, KeyError, TypeError, UnicodeError, ValueError):
        pass
    raise ValueError('实际成品、逐对象原图检查和 Excel 回归报告不匹配，请重新核验。')


def verify_stamp(exe):
    exe = Path(exe)
    try:
        stamp = json.loads((exe.parent / STAMP).read_text(encoding='utf-8'))
        result = validate_portable(stamp, (exe.parent / REPORT).read_bytes(), sha256(exe))
        if result['runtime_sha256'] == runtime_digest(exe.parent):
            return result
    except (OSError, UnicodeError, ValueError):
        pass
    raise ValueError(f'此 EXE 缺少有效的原图、上一版及 Excel 回归凭据，请重新核验：{exe}')
