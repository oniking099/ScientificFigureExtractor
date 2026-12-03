"""A rejected measurement must never become a release or an Explorer default."""
import shutil
import sys
import hashlib
import json

import pytest

from launcher import register_sfeproj
from scripts import publish_test_exe as publish


def test_rejected_scientific_check_cannot_publish(tmp_path, monkeypatch):
    releases = tmp_path / 'dist' / '工程关联'
    staged = tmp_path / '.tmp' / 'work' / 'candidate' / 'ScientificFigureExtractor'
    staged.mkdir(parents=True)
    exe = staged / 'ScientificFigureExtractor.exe'
    exe.write_bytes(b'fixture')
    project = tmp_path / 'sample.sfeproj'
    project.write_bytes(b'fixture')
    monkeypatch.setattr(publish, 'ROOT', tmp_path)
    monkeypatch.setattr(publish, 'RELEASES', releases)
    monkeypatch.setattr(publish, 'checked_sources', lambda _: {})
    monkeypatch.setattr(publish, 'offline_runtime_files', lambda *_: {})
    monkeypatch.setattr(publish, 'release_build_info', lambda *_: {'build_id': 'test'})
    monkeypatch.setattr(publish, 'verify_application', lambda *_: {})
    monkeypatch.setattr(publish, 'copy_active_preferences', lambda *_: None)
    monkeypatch.setattr(publish, 'runtime_digest', lambda *_: 'fixture')
    def fail(*args, **kwargs):
        raise ValueError('像素科学核验失败')
    monkeypatch.setattr(publish, 'run_pixel_checks', fail, raising=False)
    legacy_exe = releases / '20261128-110000-123456' / staged.name / exe.name
    legacy_exe.parent.mkdir(parents=True)
    shutil.copyfile(exe, legacy_exe)
    with pytest.raises(ValueError, match='禁止改写'):
        publish.prepare_existing(legacy_exe, project, tmp_path / '.tmp' / 'legacy-work')
    assert not (legacy_exe.parent.parent / publish.EVIDENCE).exists()
    with pytest.raises(ValueError, match='像素科学核验失败'):
        publish.prepare_existing(exe, project, tmp_path / '.tmp' / 'work',
                                 destination=releases / '20261128-120000-123456')
    assert not (releases / '20261128-120000-123456').exists()
    assert not list(releases.glob('*/' + publish.EVIDENCE))


def test_registration_rejects_missing_and_changed_binary_proof(tmp_path, monkeypatch):
    if sys.platform != 'win32':
        pytest.skip('Windows file associations')
    exe = tmp_path / 'ScientificFigureExtractor.exe'
    shutil.copyfile(sys.executable, exe)
    sample = tmp_path / 'case.sfeproj'
    sample.write_bytes(b'fixture')
    monkeypatch.setattr(register_sfeproj, '_extension_bindings', lambda: ('', ''))
    monkeypatch.setattr(register_sfeproj, '_shell_association_string', lambda _: '')
    writes = []
    monkeypatch.setattr(register_sfeproj, '_write_registration', lambda *a, **k: writes.append(1))
    with pytest.raises(ValueError, match='回归'):
        register_sfeproj.register_release_executable(exe, sample)
    assert writes == []
    from launcher.release_evidence import write_stamp, verify_stamp, runtime_digest
    sha = hashlib.sha256(exe.read_bytes()).hexdigest()
    stages = {stage: {'A': {'summary': {'axis': True}, 'objects': {'circle': {'checks': {'center': True}}}}}
              for stage in ('extract', 'extract_range')}
    report = dict(schema_version=1, passed=True, status='passed', regressions=[], fixture_sha256='c'*64,
                  baseline=dict(stages=stages, exe_sha256='b'*64),
                  candidate=dict(stages=stages, exe_sha256=sha, checks={'offline': True}, passed=True),
                  evidence={f'{role}/{stage}.{ext}': 'f'*64 for role in ('baseline', 'candidate')
                            for stage in stages for ext in ('sfeproj', 'xlsx')})
    data = json.dumps(report).encode('utf8')
    stamp = dict(schema_version=1, passed=True, candidate_sha256=sha, baseline_sha256='b'*64,
                 fixture_sha256='c'*64, checker_sha256='d'*64, report_sha256=hashlib.sha256(data).hexdigest(),
                 runtime_sha256=runtime_digest(exe.parent))
    write_stamp(exe.parent, stamp, data)
    assert verify_stamp(exe) == stamp
    with exe.open('ab') as handle:
        handle.write(b'changed')
    with pytest.raises(ValueError, match='回归'):
        register_sfeproj.register_release_executable(exe, sample)
    assert writes == []
