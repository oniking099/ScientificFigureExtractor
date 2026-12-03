import json
from pathlib import Path
from launcher import offline_installer as installer


def test_cleanup_old_programs_preserves_active_and_user_data(tmp_path):
    store = tmp_path / 'SFE-V4'
    old = store / ('release-' + 'a' * 32)
    current = store / ('release-' + 'b' * 32)
    for release in (old, current):
        (release / '_internal').mkdir(parents=True)
        (release / '_internal' / 'library.dll').write_bytes(b'binary')
        (release / installer.EXE).write_bytes(b'program')
        (release / 'build-info.json').write_text('{}')
        (release / 'tasks').mkdir()
        (release / 'tasks' / '研究.sfeproj').write_bytes(b'project')
    (current / '.sfe-installed-files.json').write_text(json.dumps({'_internal/library.dll': 'x', installer.EXE: 'x', 'build-info.json': 'x'}))
    warnings = installer._cleanup_old_releases(current / installer.EXE)
    assert warnings == []
    assert not (old / '_internal/library.dll').exists()
    assert not (old / installer.EXE).exists()
    assert (old / 'tasks/研究.sfeproj').read_bytes() == b'project'
    assert (current / installer.EXE).exists()


def test_cleanup_rejects_unowned_old_directory(tmp_path):
    store = tmp_path / 'SFE-V4'
    old = store / ('release-' + 'c' * 32)
    current = store / ('release-' + 'd' * 32)
    old.mkdir(parents=True)
    current.mkdir()
    (old / installer.EXE).write_bytes(b'user data')
    (current / '.sfe-installed-files.json').write_text(json.dumps({installer.EXE: 'x'}))
    assert installer._cleanup_old_releases(current / installer.EXE)
    assert (old / installer.EXE).read_bytes() == b'user data'
