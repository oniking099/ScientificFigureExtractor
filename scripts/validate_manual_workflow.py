"""Run the approved manual-workflow checks, preserving evidence for every attempt.

This orchestrates existing offline tests/probes/radar; it does not change their
thresholds, the repository baseline, application configuration, or user projects.
"""
from __future__ import annotations

import argparse
import ast
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
RUN_ROOT = ROOT / '测试产物/开发回归/20261028_manual_workflow'
METRICS = ('panel_seg', 'panel_iou_mean', 'axis_detect', 'tick_precision',
           'tick_recall', 'point_recall', 'errbar_cover')
LOCAL_PROBES = ('alonso', 'e4', 'p6', 'chaudhary')
PLACEHOLDER_PROBES = ('lyu', 'p7')
ONLINE_PROBES = ('jothi_p13_vlm', 'chaudhary_vlm')
NEW = {
    'T00': ['test_manual_workflow_gate.py', 'test_manual_auto_compat.py'],
    'T01': ['test_manual_mode_entry.py'], 'T02': ['test_manual_panel_calibration.py'],
    'T03': ['test_manual_series_binding.py'], 'T04': ['test_manual_continuous_pick.py'],
    'T05': ['test_manual_metadata_edit.py'], 'T06': ['test_manual_export_roundtrip.py'],
    'T07': ['test_manual_workflow_end_to_end.py'],
}
REUSED = {
    'T00': ['test_project_operation_history.py', 'test_paper_output_flow.py',
            'test_v4_review_crop.py', 'test_semantic_capture_auto.py', 'test_semantic_capture_simple_gui.py'],
    'T01': ['test_self_contained_project.py', 'test_project_history_gui.py', 'test_installed_app_launch.py'],
    'T02': ['test_v4_review_crop.py', 'test_v4_review_axis_anchors.py', 'test_v4_review_b07_manual.py'],
    'T03': ['test_v4_review_b07_manual.py', 'test_metric_units_flow.py'],
    'T04': ['test_manual_point_error_interaction.py', 'test_project_history_gui.py'],
    'T05': ['test_semantic_capture.py', 'test_semantic_capture_auto.py', 'test_semantic_capture_simple_gui.py', 'test_metric_units_flow.py'],
    'T06': ['test_paper_output_flow.py', 'test_self_contained_project.py', 'test_history_export_identity.py', 'test_metric_units_flow.py', 'test_x_error_export.py'],
}


class ValidationError(Exception):
    pass


def check_pytest(path, rc, *, red=False):
    try:
        cases = ET.parse(path).findall('.//testcase')
    except (OSError, ET.ParseError) as exc:
        raise ValidationError(f'Missing/invalid pytest artifact: {path}') from exc
    failures = [c.find('failure') for c in cases if c.find('failure') is not None]
    errors = [c for c in cases if c.find('error') is not None]
    skipped = [f"{c.get('classname', '')}::{c.get('name', '')}" for c in cases if c.find('skipped') is not None]
    result = dict(collected=len(cases), failed=len(failures), errors=len(errors), skipped=skipped,
                  passed=len(cases)-len(failures)-len(errors)-len(skipped))
    valid = bool(cases) and len(cases) > len(skipped) and not errors
    if red:
        valid = valid and rc == 1 and bool(failures) and all(
            ('AssertionError' in (f.get('message', '') + (f.text or ''))
             or f.get('message', '').startswith('assert ')) for f in failures)
    else:
        valid = valid and rc == 0 and not failures
    if not valid:
        raise ValidationError(f'Invalid {"RED" if red else "GREEN"} pytest result rc={rc}: {result}')
    return result


def check_probes(output, rc):
    try:
        summary = ast.literal_eval(output.rsplit('汇总:', 1)[1].splitlines()[0].strip())
    except (IndexError, SyntaxError, ValueError) as exc:
        raise ValidationError('Missing probe summary') from exc
    if rc or any(summary.get(p) != 'PASS' for p in (*LOCAL_PROBES, *PLACEHOLDER_PROBES)) or any(
            summary.get(p) != 'SKIP' for p in ONLINE_PROBES):
        raise ValidationError(f'Probe failures/incomplete execution rc={rc}: {summary}')
    # These two historical functions return True without evaluating a paper.
    summary.update(dict.fromkeys(PLACEHOLDER_PROBES, 'PLACEHOLDER'))
    return summary


def check_audit_probe(output, rc, case):
    prefix = {'f2': 'F1/F2 PASS:', 'p7': 'p7 PASS:'}[case]
    if rc or not any(line.startswith(prefix) for line in output.splitlines()):
        raise ValidationError(f'Real audit probe {case} failed/incomplete: rc={rc}')
    return 'PASS'


def check_radar(data):
    for key in ('cases', 'engine_fail'):
        if type(data.get(key)) is not int or data[key] < 0:
            raise ValidationError(f'Invalid radar count: {key}')
    if data['cases'] + data['engine_fail'] != 520:
        raise ValidationError('Radar did not account for all 520 cases')
    for key in METRICS:
        value = data.get(key)
        if not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
            raise ValidationError(f'Missing/invalid radar metric: {key}')
    if not isinstance(data.get('by_dim'), dict) or not data['by_dim']:
        raise ValidationError('Missing radar dimensions')
    return data


def read_radar(path):
    try:
        return check_radar(json.loads(Path(path).read_text(encoding='utf-8')))
    except (OSError, ValueError) as exc:
        raise ValidationError(f'Missing/invalid radar artifact: {path}') from exc


def compare_radar(before, after):
    problems = [key for key in METRICS if after[key] < before[key]]
    if after['engine_fail'] > before['engine_fail']:
        problems.append('engine_fail')
    for dim, groups in before['by_dim'].items():
        for group, values in groups.items():
            actual = after['by_dim'].get(dim, {}).get(group, {})
            for metric in ('n', 'panel', 'axis', 'point'):
                if actual.get(metric, -1) < values[metric]:
                    problems.append(f'{dim}/{group}/{metric}')
    if problems:
        raise ValidationError(f'Capability decline: {problems}')


def check_inputs(directory, *, expected=520):
    cases = sorted(Path(directory).glob('case_*.json'))
    if len(cases) != expected or any(not c.with_suffix('.pdf').is_file() for c in cases):
        raise ValidationError(f'Expected {expected} JSON/PDF pairs at {directory}, got {len(cases)} JSON files')
    return [p for c in cases for p in (c, c.with_suffix('.pdf'))]


def hashes(paths):
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


def source_hashes():
    paths = sorted(p for folder in ('app', 'tests', 'scripts', 'launcher')
                   for p in (ROOT/folder).rglob('*.py') if '__pycache__' not in p.parts)
    return hashes(paths + [ROOT/'启动V4.bat', ROOT/'config/default.yaml'])


def accepted(node):
    candidates = []
    for path in sorted(RUN_ROOT.glob(f'{node}_*/result.json')):
        data = json.loads(path.read_text(encoding='utf-8'))
        if data.get('status') == 'PASS' and data['phase'] != 'red':
            candidates.append((path.parent, data))
    if not candidates:
        raise ValidationError(f'No accepted baseline for {node}')
    directory, data = candidates[-1]
    if node == 'T00' and 'audit_f2' not in data:
        supplement = json.loads((directory/'probe_supplement.json').read_text(encoding='utf-8'))
        entries = {entry['case']: entry for entry in supplement['supplement']}
        for case in ('f2', 'p7'):
            entry = entries[case]
            log = Path(entry['log'])
            if hashlib.sha256(log.read_bytes()).hexdigest() != entry['sha256']:
                raise ValidationError('T00 supplementary probe log changed')
            check_audit_probe(log.read_text(encoding='utf-8'), entry['exit_code'], case)
    return directory, data


def runtime_environment(run_name):
    # OpenCV's Windows filename API cannot write Unicode paths. Keep transient
    # fixtures in the workspace's ASCII directory; reports stay in RUN_ROOT.
    temp_root = ROOT / '.pytest_tmp/manual_workflow' / run_name
    runtime = temp_root / 'runtime'
    runtime.mkdir(parents=True, exist_ok=False)
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8',
               PYTHONUTF8='1', PYTHONUNBUFFERED='1', PYTHONDONTWRITEBYTECODE='1',
               TEMP=str(runtime), TMP=str(runtime),
               PYTHONPATH=os.pathsep.join((str(ROOT/'tests'), str(ROOT))))
    return env, temp_root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--node', choices=NEW, required=True)
    parser.add_argument('--phase', choices=('red', 'green', 'baseline', 'integration'), required=True)
    args = parser.parse_args()
    if ((args.node == 'T00') != (args.phase == 'baseline') or
            (args.node == 'T07') != (args.phase == 'integration')):
        parser.error('T00 requires baseline; T07 requires integration; T01–T06 require red/green')
    out = RUN_ROOT / f'{args.node}_{args.phase}_{datetime.now():%Y%m%d_%H%M%S_%f}'
    out.mkdir(parents=True)
    result = dict(node=args.node, phase=args.phase, status='RUNNING', commands=[])
    env, temp_root = runtime_environment(out.name)
    result['temporary_directory'] = str(temp_root)
    python = str(ROOT / '.venv/Scripts/python.exe')
    print(f'Evidence: {out}', flush=True)

    def persist():
        (out / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')

    def run(label, argv):
        command = [python, '-B', *map(str, argv)]
        print(f'START {label}', flush=True)
        with (out / f'{label}.log').open('w', encoding='utf-8') as log:
            rc = subprocess.run(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
        result['commands'].append(dict(stage=label, argv=command, exit_code=rc))
        persist()
        print(f'END {label}: exit={rc}', flush=True)
        return rc

    def pytest_run(label, files, red=False):
        xml = out / f'{label}.xml'
        rc = run(label, ['-m', 'pytest', *files, '-q', '-o', 'addopts=', '-p', 'v4_review_offline',
            '-p', 'no:cacheprovider', '--tb=short', f'--junitxml={xml}', f'--basetemp={temp_root / label}'])
        result[label] = check_pytest(xml, rc, red=red)

    def offline(script, *argv):
        return [str(Path(__file__).resolve()), '--offline-script', script, *argv]

    result['source_hashes'] = source_hashes()
    persist()
    try:
        references = []
        if args.node != 'T00':
            references = [accepted('T00'), accepted(f'T{int(args.node[1:])-1:02d}')]
        files = NEW[args.node] if args.phase == 'red' else NEW[args.node] + REUSED.get(args.node, [])
        if args.node == 'T07':
            files = list(dict.fromkeys(f for values in [*NEW.values(), *REUSED.values()] for f in values))
        pytest_run('targeted', [str(ROOT/'tests'/f) for f in files], red=args.phase == 'red')
        if args.phase != 'red':
            pytest_run('full', [str(ROOT/'tests')])
            for ref_dir, ref in references:
                if set(result['full']['skipped']) - set(ref['full']['skipped']):
                    raise ValidationError(f'New skipped tests compared to {ref_dir}')
                if result['full']['collected'] < ref['full']['collected']:
                    raise ValidationError(f'Test collection shrank compared to {ref_dir}')
            rc = run('probes', offline('acceptance_probes.py'))
            result['probes'] = check_probes((out/'probes.log').read_text(encoding='utf-8'), rc)
            for case in ('f2', 'p7'):
                stage = f'audit_{case}'
                rc = run(stage, offline('probe_audit_regressions.py', '--case', case))
                result[stage] = check_audit_probe((out/f'{stage}.log').read_text(encoding='utf-8'), rc, case)
            tier = ROOT / 'v3test/tier1'
            result['input_hashes'] = hashes(check_inputs(tier))
            tag = f'manual_workflow_{args.node}'
            radar_path = tier / f'radar_{tag}.json'
            old_hash = hashlib.sha256(radar_path.read_bytes()).hexdigest() if radar_path.exists() else None
            if radar_path.exists():
                shutil.copy2(radar_path, out/'previous_named_radar.json')
            started = datetime.now().timestamp()
            rc = run('radar', offline('v3_radar.py', str(tier), '--limit', '1000000', tag))
            if rc or not radar_path.exists() or radar_path.stat().st_mtime < started:
                raise ValidationError(f'Radar execution failed or artifact stale: rc={rc}, previous={old_hash}')
            shutil.copy2(radar_path, out/'radar.json')
            result['radar'] = read_radar(out/'radar.json')
            if run('gate', [str(ROOT/'scripts/v3_gate.py'), '--run', str(out/'radar.json')]):
                raise ValidationError('Existing repository capability gate failed')
            for ref_dir, ref in references:
                if result['input_hashes'] != ref['input_hashes']:
                    raise ValidationError(f'Radar inputs changed compared to {ref_dir}')
                compare_radar(ref['radar'], result['radar'])
        if source_hashes() != result['source_hashes']:
            raise ValidationError('Sources changed during validation')
        result['status'] = 'PASS'
    except (ValidationError, OSError, ValueError) as exc:
        result['status'] = 'FAIL'; result['reason'] = str(exc)
        print(f'BLOCKED: {exc}', flush=True)
    finally:
        persist()
    print(f'{result["status"]}: {out}', flush=True)
    return 0 if result['status'] == 'PASS' else 1


if __name__ == '__main__':
    if len(sys.argv) > 2 and sys.argv[1] == '--offline-script':
        sys.path[:0] = [str(ROOT/'tests'), str(ROOT)]
        from v4_review_offline import install_guards
        install_guards()
        script = ROOT/'scripts'/sys.argv[2]
        sys.argv = [str(script), *sys.argv[3:]]
        runpy.run_path(str(script), run_name='__main__')
    else:
        raise SystemExit(main())
