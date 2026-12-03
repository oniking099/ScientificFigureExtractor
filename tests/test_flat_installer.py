import json
import hashlib
import zipfile
import pytest
from launcher import offline_installer as installer, uninstall_v4


@pytest.fixture
def synthetic_programs(monkeypatch):
    # These filesystem transaction fixtures use a few bytes in place of a Windows program.
    monkeypatch.setattr(installer, 'verify_stamp', lambda exe: {'passed': exe.is_file()})


def test_flat_registration_points_to_application_directory(tmp_path):
    exe = tmp_path / '科研软件' / installer.EXE
    values = next(iter(installer._uninstall_registration(exe, 'V4').values()))
    assert values['InstallLocation'] == str(exe.parent)
    assert values['UninstallString'] == f'"{exe.parent / uninstall_v4.UNINSTALL_EXE}"'


def test_flat_uninstall_preserves_project(tmp_path):
    root = tmp_path / '科研软件'
    root.mkdir()
    (root / installer.RECEIPT).write_text(json.dumps({'format': installer.FORMAT, 'release': '.'}))
    binary = root / 'program.dll'
    binary.write_bytes(b'program')
    project = root / 'project.sfeproj'
    project.write_bytes(b'project')
    uninstall_v4.remove_payload(root, {'program.dll': uninstall_v4._sha256(binary),
                                      'project.sfeproj': uninstall_v4._sha256(project)})
    assert not binary.exists()
    assert project.read_bytes() == b'project'


def package(tmp_path, version):
    payload = tmp_path / (version + '.zip')
    files = {installer.EXE: version.encode(), 'SFE-V4-uninstall.exe': b'uninstaller',
             'build-info.json': json.dumps({'build_id': version}).encode(),
             'config/default.yaml': b'default', '_internal/program.dll': version.encode()}
    for role in ('det', 'rec', 'cls'):
        for name in ('inference.pdmodel', 'inference.pdiparams', 'inference.pdiparams.info'):
            files[f'ocr-models/{role}/{name}'] = b'model'
    with zipfile.ZipFile(payload, 'w') as z:
        for name, data in files.items():
            z.writestr(name, data)
    manifest = tmp_path / (version + '.json')
    manifest.write_text(json.dumps({'build_id': version, 'sha256': hashlib.sha256(payload.read_bytes()).hexdigest(),
                                    'pixel_regression': {'passed': True},
                                    'size_bytes': payload.stat().st_size,
                                    'unpacked_bytes': sum(map(len, files.values()))}))
    return payload, manifest


def test_unverified_payload_rejected_before_switching_files(tmp_path):
    selected = tmp_path / '安装目录'
    selected.mkdir()
    old = selected / installer.EXE
    old.write_bytes(b'previous release')
    receipt = selected / installer.RECEIPT
    receipt.write_text(json.dumps({'format': installer.FORMAT, 'release': '.', 'build_id': 'old'}))
    old_receipt = receipt.read_bytes()
    with pytest.raises(ValueError, match='回归|核验'):
        installer._prepare_flat(*package(tmp_path, 'untested'), selected)
    assert old.read_bytes() == b'previous release'
    assert receipt.read_bytes() == old_receipt
    assert not list(tmp_path.glob('.sfe-flat-stage-*'))


def test_legacy_migration_and_cleanup_preserves_work(tmp_path, synthetic_programs):
    selected = tmp_path / '安装 目录'
    old = selected / 'SFE-V4' / ('release-' + 'a' * 32)
    (old / 'tasks').mkdir(parents=True)
    (old / 'config').mkdir()
    (old / 'tasks/old.sfeproj').write_bytes(b'project')
    (old / installer.EXE).write_bytes(b'old binary')
    (old / 'build-info.json').write_text('{}')
    (old.parent / installer.RECEIPT).write_text(json.dumps({'format': installer.FORMAT, 'release': old.name}))
    prepared = installer._prepare_flat(*package(tmp_path, 'v1'), selected)
    calls = []
    exe, warnings = installer._activate_flat(prepared, lambda exe, version: calls.append(exe))
    assert exe == selected / installer.EXE
    assert calls == [exe] and exe.read_bytes() == b'v1' and not warnings
    assert (exe.parent / 'tasks/old.sfeproj').read_bytes() == b'project'
    assert not list(selected.rglob('release-*/ScientificFigureExtractor.exe'))


def test_failed_registration_restores_previous_installation(tmp_path, synthetic_programs):
    selected = tmp_path / 'install'
    prepared = installer._prepare_flat(*package(tmp_path, 'v1'), selected)
    exe, _ = installer._activate_flat(prepared, lambda *_: None)
    original = exe.read_bytes()
    prepared = installer._prepare_flat(*package(tmp_path, 'v2'), selected)
    def failed(*_):
        raise PermissionError('registration failure')
    with pytest.raises(PermissionError):
        installer._activate_flat(prepared, failed)
    assert exe.read_bytes() == original
    assert json.loads((exe.parent / installer.RECEIPT).read_text())['release'] == '.'


def test_flat_upgrade_keeps_data_and_no_old_executable(tmp_path, synthetic_programs):
    selected = tmp_path / 'install'
    exe, _ = installer._activate_flat(installer._prepare_flat(*package(tmp_path, 'v1'), selected), lambda *_: None)
    (exe.parent / 'tasks').mkdir()
    (exe.parent / 'tasks/data.xlsx').write_bytes(b'user data')
    exe2, warnings = installer._activate_flat(installer._prepare_flat(*package(tmp_path, 'v2'), selected), lambda *_: None)
    assert exe2 == exe and exe.read_bytes() == b'v2' and not warnings
    assert (exe.parent / 'tasks/data.xlsx').read_bytes() == b'user data'
    assert len(list(selected.rglob(installer.EXE))) == 1


def test_project_association_targets_flat_executable(tmp_path):
    from launcher.register_sfeproj import register_sfeproj_association, INSTALLED_PROGID
    exe = tmp_path / '科研软件' / installer.EXE
    plan = register_sfeproj_association(str(exe), dry_run=True)
    command = plan[rf'Software\Classes\{INSTALLED_PROGID}\shell\open\command']['(Default)']
    assert command == f'"{exe}" "%1"'


def test_interrupted_switch_restores_prior_installation(tmp_path, synthetic_programs):
    selected = tmp_path / 'install'
    exe, _ = installer._activate_flat(installer._prepare_flat(*package(tmp_path, 'v1'), selected), lambda *_: None)
    prepared = installer._prepare_flat(*package(tmp_path, 'v2'), selected)
    token = 'e' * 32
    stage = selected.parent / ('.sfe-flat-stage-' + token)
    backup = selected.parent / ('.sfe-flat-previous-' + token)
    journal = installer._flat_journal(selected)
    prepared.stage.rename(stage)
    backup.mkdir()
    (selected / installer.RECEIPT).rename(backup / installer.RECEIPT)
    (stage / installer.RECEIPT).rename(selected / installer.RECEIPT)
    new_names = [item.name for item in stage.iterdir()] + [installer.RECEIPT]
    journal.write_text(json.dumps({'token': token, 'new_build_id': 'v2',
                                   'new_names': new_names, 'old_names': [installer.RECEIPT]}))
    restored = []
    installer._recover_flat(selected, lambda old: restored.append(old))
    assert exe.read_bytes() == b'v1'
    assert restored == [exe]
    assert not journal.exists()


def test_flat_uninstall_removes_registration_preserves_user_data(tmp_path, monkeypatch):
    import winreg
    from contextlib import nullcontext
    root = tmp_path / '科研软件'
    root.mkdir()
    (root / installer.RECEIPT).write_text(json.dumps({'format': installer.FORMAT, 'release': '.'}))
    binary = root / 'program.dll'
    binary.write_bytes(b'program')
    sheet = root / 'data.xlsx'
    sheet.write_bytes(b'work')
    (root / uninstall_v4.MANIFEST).write_text(json.dumps({'program.dll': uninstall_v4._sha256(binary)}))
    values = {'InstallLocation': str(root), 'UninstallString': f'"{root / uninstall_v4.UNINSTALL_EXE}"'}
    monkeypatch.setattr(installer, '_install_lock', lambda _: nullcontext())
    monkeypatch.setattr(installer, '_closed_application', lambda _: nullcontext())
    monkeypatch.setattr(installer, '_desktop_shortcut', lambda *_: nullcontext())
    monkeypatch.setattr(winreg, 'OpenKey', lambda *args: nullcontext(object()))
    monkeypatch.setattr(winreg, 'QueryValueEx', lambda _, name: (values[name], winreg.REG_SZ))
    deleted = []
    monkeypatch.setattr(winreg, 'DeleteKey', lambda _, key: deleted.append(key))
    uninstall_v4.uninstall(root)
    assert not binary.exists() and sheet.read_bytes() == b'work'
    assert deleted == [uninstall_v4.UNINSTALL_KEY]


@pytest.mark.skipif(__import__('os').name != 'nt', reason='Windows directory sharing semantics')
def test_legacy_install_when_selected_directory_is_open(tmp_path, monkeypatch, synthetic_programs):
    import ctypes
    from pathlib import Path
    selected = tmp_path / '打开中的安装目录'
    old = selected / 'SFE-V4' / ('release-' + 'f' * 32)
    (old / 'config').mkdir(parents=True)
    (old / installer.EXE).write_bytes(b'old')
    (old / 'build-info.json').write_text('{}')
    (old.parent / installer.RECEIPT).write_text(json.dumps({'format': installer.FORMAT, 'release': old.name}))
    local_installer = selected / '用户下载的安装包.exe'
    local_installer.write_bytes(b'user file')
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                   ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.CreateFileW(str(selected), 0x80, 3, None, 3, 0x02000000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        rename = Path.rename
        def deny_root_rename(path, target):
            if path == selected:
                raise PermissionError(5, '拒绝重命名选定安装目录', str(path))
            return rename(path, target)
        monkeypatch.setattr(Path, 'rename', deny_root_rename)
        prepared = installer._prepare_flat(*package(tmp_path, 'v1'), selected)
        exe, warnings = installer._activate_flat(prepared, lambda *_: None)
        assert exe == selected / installer.EXE and exe.read_bytes() == b'v1'
        assert local_installer.read_bytes() == b'user file'
        assert not warnings
    finally:
        kernel.CloseHandle(handle)
