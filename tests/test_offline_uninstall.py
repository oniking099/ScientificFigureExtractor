import json
from pathlib import Path

from launcher import offline_installer, uninstall_v4


def test_windows_registration_has_real_uninstall_command(tmp_path):
    exe = tmp_path / 'SFE-V4' / ('release-' + 'a' * 32) / offline_installer.EXE
    data = offline_installer._uninstall_registration(exe, 'V4-test')
    values = next(iter(data.values()))
    assert values['DisplayName'] == '科研图表提取 V5'
    assert str(exe.parent / uninstall_v4.UNINSTALL_EXE) in values['UninstallString']
    assert values['InstallLocation'] == str(exe.parent.parent)


def test_uninstall_removes_only_unmodified_payload_preserving_user_data(tmp_path):
    release = tmp_path / 'SFE-V4' / ('release-' + 'a' * 32)
    release.mkdir(parents=True)
    program = release / 'program.dll'
    modified = release / 'changed.dll'
    project = release / 'tasks' / '研究.sfeproj'
    sheet = release / '结果.xlsx'
    for file in (program, modified, project, sheet):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b'original')
    manifest = {name: uninstall_v4._sha256(release / name) for name in
                ('program.dll', 'changed.dll', 'tasks/研究.sfeproj', '结果.xlsx')}
    modified.write_bytes(b'user modification')
    uninstall_v4.remove_payload(release, manifest)
    assert not program.exists()
    assert modified.read_bytes() == b'user modification'
    assert project.read_bytes() == b'original'
    assert sheet.read_bytes() == b'original'


def test_uninstall_rejects_traversal_and_keeps_outside_file(tmp_path):
    release = tmp_path / 'SFE-V4' / ('release-' + 'b' * 32)
    release.mkdir(parents=True)
    outside = release.parent / 'important.dll'
    outside.write_bytes(b'keep')
    try:
        uninstall_v4.remove_payload(release, {'../important.dll': uninstall_v4._sha256(outside)})
    except ValueError:
        pass
    else:
        raise AssertionError('unsafe path accepted')
    assert outside.read_bytes() == b'keep'


def test_uninstall_refuses_to_remove_another_installed_version(tmp_path, monkeypatch):
    import winreg
    from contextlib import nullcontext

    release = tmp_path / 'SFE-V4' / ('release-' + 'c' * 32)
    release.mkdir(parents=True)
    program = release / 'program.dll'
    program.write_bytes(b'keep')
    monkeypatch.setattr(offline_installer, '_install_lock', lambda _: nullcontext())
    monkeypatch.setattr(offline_installer, '_closed_application', lambda _: nullcontext())
    monkeypatch.setattr(winreg, 'OpenKey', lambda *a: nullcontext(object()))
    monkeypatch.setattr(winreg, 'QueryValueEx', lambda key, name:
                        (str(release.parent) if name == 'InstallLocation' else 'other-version', winreg.REG_SZ))
    try:
        uninstall_v4.uninstall(release)
    except ValueError:
        pass
    else:
        raise AssertionError('obsolete uninstaller accepted')
    assert program.read_bytes() == b'keep'


def test_uninstall_removes_registration_after_preserving_projects(tmp_path, monkeypatch):
    import winreg
    from contextlib import nullcontext

    release = tmp_path / 'SFE-V4' / ('release-' + 'd' * 32)
    release.mkdir(parents=True)
    program = release / 'program.dll'
    program.write_bytes(b'program')
    project = release / 'data.sfeproj'
    project.write_bytes(b'project')
    (release / uninstall_v4.MANIFEST).write_text(json.dumps({'program.dll': uninstall_v4._sha256(program)}))
    monkeypatch.setattr(offline_installer, '_install_lock', lambda _: nullcontext())
    monkeypatch.setattr(offline_installer, '_closed_application', lambda _: nullcontext())
    monkeypatch.setattr(offline_installer, '_desktop_shortcut', lambda *_: nullcontext())
    monkeypatch.setattr(winreg, 'OpenKey', lambda *a: nullcontext(object()))
    values = {'InstallLocation': str(release.parent),
              'UninstallString': f'"{release / uninstall_v4.UNINSTALL_EXE}"'}
    monkeypatch.setattr(winreg, 'QueryValueEx', lambda _, name: (values[name], winreg.REG_SZ))
    removed = []
    monkeypatch.setattr(winreg, 'DeleteKey', lambda _, key: removed.append(key))
    uninstall_v4.uninstall(release)
    assert removed == [uninstall_v4.UNINSTALL_KEY]
    assert not program.exists()
    assert project.read_bytes() == b'project'
