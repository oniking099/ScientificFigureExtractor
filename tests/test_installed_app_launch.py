"""Installed launch must not compete with source mode for Windows defaults."""
import os
from pathlib import Path
import subprocess
import sys

from launcher.register_sfeproj import register_sfeproj_association

ROOT = Path(__file__).resolve().parents[1]


def test_personal_default_is_ready_on_clean_executable_launch(tmp_path, monkeypatch):
    import runpy
    import types
    import yaml
    from app.core.config_manager import ConfigManager
    from scripts import build_exe

    user = tmp_path / 'preference.yaml'
    user.write_text(yaml.safe_dump({'llm': {'enabled': False, 'base_url': 'https://example.invalid',
        'api_key': 'fixture-value', 'provider': 'custom', 'model': 'vision-fixture'},
        'unrelated': 'must-not-package'}), encoding='utf8')
    compiled = build_exe.write_personal_model_module(user, tmp_path / 'modules')
    fields = runpy.run_path(str(compiled))['MODEL']
    assert set(fields) == {'base_url', 'api_key', 'provider', 'model'}
    monkeypatch.setitem(sys.modules, 'sfe_personal_model', types.SimpleNamespace(MODEL=fields))
    override = tmp_path / 'prior.yaml'
    override.write_text('llm:\n  enabled: false\n  api_key: ""\nv4:\n  enhance: false\n  bpath: false\n', encoding='utf8')
    config = ConfigManager(default_path=ROOT / 'config/default.yaml', user_path=override)
    assert config.get('llm.enabled') and config.get('v4.enhance') and config.get('v4.bpath')
    assert config.get('llm.model') == fields['model'] and config.get('llm.api_key') == fields['api_key']
    config.save_user_sections({'export': {'require_review_with_autofix': False}})
    assert config.get('llm.enabled') and config.get('v4.enhance')
    assert config.get('llm.api_key') == fields['api_key']
    config.set('llm.enabled', False)
    config.save_user_sections({'export': None})
    assert config.get('llm.enabled')


def test_personal_key_edited_in_dialog_survives_reload_project_and_restart(tmp_path, monkeypatch):
    import types
    from PySide6.QtWidgets import QApplication
    from app.core.config_manager import ConfigManager
    from app.gui.dialogs.llm_settings_dialog import LLMSettingsDialog
    from app.semantics.llm_resolver import LLMResolver

    app = QApplication.instance() or QApplication([])
    preset = dict(provider='custom', base_url='https://example.invalid/v1', model='vision-fixture',
                  api_key='builtin-fixture')
    monkeypatch.setitem(sys.modules, 'sfe_personal_model', types.SimpleNamespace(MODEL=preset))
    def launch():
        return ConfigManager(default_path=ROOT/'config/default.yaml', user_path=tmp_path/'user.yaml')
    cfg = launch()
    dialog = LLMSettingsDialog(cfg)
    dialog.api_key_edit.setText('changed-in-dialog')
    dialog._on_save()
    assert dialog.saved_change is not None
    for reload in (lambda: None, cfg.reload, cfg.activate_personal_models):
        reload()
        assert cfg.get('llm.api_key') == 'changed-in-dialog'
        assert LLMResolver.from_config(cfg.get('llm')).enabled
    restarted = launch()
    assert restarted.get('llm.api_key') == 'changed-in-dialog'
    dialog = LLMSettingsDialog(restarted)
    assert dialog.api_key_edit.text() == 'changed-in-dialog'
    assert dialog.enabled_check.isChecked() and not dialog.enabled_check.isEnabled()
    dialog.api_key_edit.clear()
    dialog._on_save()
    assert dialog.saved_change is not None
    assert launch().get('llm.api_key') == 'builtin-fixture'
    restarted.save_user_sections({'llm': dict(preset, base_url='https://different.invalid/v1', api_key='')})
    assert not restarted.get('llm.api_key')


def test_associated_project_uses_personal_model_defaults(monkeypatch, tmp_path):
    from app.main import build_parser
    from launcher.register_sfeproj import register_sfeproj_association
    from app.core.config_manager import ConfigManager
    import types

    file = tmp_path / 'a project.sfeproj'
    assert Path(build_parser().parse_args([str(file)]).project) == file
    exe = str(tmp_path / 'ScientificFigureExtractor.exe')
    assert any(values.get('(Default)') == f'"{exe}" "%1"' for values in
               register_sfeproj_association(exe, dry_run=True).values())
    monkeypatch.setitem(sys.modules, 'sfe_personal_model', types.SimpleNamespace(
        MODEL={'api_key':'dummy', 'model':'vision-fixture', 'base_url':'https://example.invalid'}))
    cfg = ConfigManager(default_path=ROOT/'config/default.yaml', user_path=tmp_path/'absent')
    assert cfg.get('llm.enabled') and cfg.get('llm.model') == 'vision-fixture'


def test_registration_advertises_support_without_changing_default(monkeypatch, tmp_path):
    from launcher import register_sfeproj as registration

    exe = r'C:\取点 软件\ScientificFigureExtractor.exe'
    command = f'"{exe}" "%1"'
    ext_key = r'Software\Classes\.sfeproj'
    prog_id = 'ScientificFigureExtractor.Project'
    prog_key = rf'Software\Classes\{prog_id}'
    monkeypatch.setattr(registration, '_extension_bindings', lambda: ('sfeprojfile', ''), raising=False)
    plan = register_sfeproj_association(exe, dry_run=True)
    assert plan[ext_key + r'\OpenWithProgids'] == {prog_id: ''}
    assert plan[prog_key + r'\shell\open\command'] == {'(Default)': command}
    assert plan[prog_key + r'\DefaultIcon'] == {'(Default)': f'"{exe}",0'}
    capabilities = plan[r'Software\RegisteredApplications']['科研图表提取 V4（安装版）']
    assert plan[capabilities + r'\FileAssociations'] == {'.sfeproj': prog_id}
    assert plan[ext_key] == {'(Default)': prog_id}
    assert all('UserChoice' not in key and 'sfeprojfile' not in key
               and registration.V4_PROGID not in key for key in plan)

    monkeypatch.setattr(registration, '_extension_bindings', lambda: ('', ''))
    assert register_sfeproj_association(exe, dry_run=True)[ext_key] == {'(Default)': prog_id}
    monkeypatch.setattr(registration, '_extension_bindings', lambda: ('sfeprojfile', 'Other.App'))
    assert ext_key not in register_sfeproj_association(exe, dry_run=True)
    monkeypatch.setattr(registration, '_extension_bindings', lambda: ('Other.App', ''))
    assert ext_key not in register_sfeproj_association(exe, dry_run=True)

    monkeypatch.setattr(registration, '_shell_open_command', lambda: command)
    assert registration.is_installed_sfeproj_default(exe)
    monkeypatch.setattr(registration, '_shell_open_command', lambda: r'"D:\旧版\ScientificFigureExtractor.exe" "%1"')
    assert not registration.is_installed_sfeproj_default(exe)

    simple_exe = r'C:\取点\ScientificFigureExtractor.exe'
    monkeypatch.setattr(registration, '_shell_open_command', lambda: simple_exe.upper() + '\t  "%L"  ')
    assert registration.is_installed_sfeproj_default(simple_exe)
    monkeypatch.setattr(registration, '_shell_open_command', lambda: f'"{exe}"')
    assert not registration.is_installed_sfeproj_default(exe)
    monkeypatch.setattr(registration, '_shell_open_command', lambda: f'"{exe}" %1')
    assert not registration.is_installed_sfeproj_default(exe)

    if sys.platform == "win32":
        _verify_isolated_registration(plan, monkeypatch, tmp_path)


def _verify_isolated_registration(plan, monkeypatch, tmp_path):
    """Exercise real winreg operations against a private hive outside the OS namespace."""
    import ctypes
    from ctypes import wintypes
    import pytest
    import winreg
    from launcher import register_sfeproj as registration

    hive = wintypes.HKEY()
    result = ctypes.windll.advapi32.RegLoadAppKeyW(
        str(tmp_path / 'isolated.hiv'), ctypes.byref(hive), winreg.KEY_ALL_ACCESS, 1, 0)
    assert result == 0
    try:
        monkeypatch.setattr(winreg, 'HKEY_CURRENT_USER', hive.value)
        monkeypatch.setattr(registration, '_extension_bindings', lambda: ('sfeprojfile', ''))
        registration._write_registration(plan)
        with winreg.OpenKey(hive.value, registration.EXT_KEY) as key:
            assert winreg.QueryValueEx(key, '') == (registration.INSTALLED_PROGID, winreg.REG_SZ)
        with winreg.CreateKeyEx(hive.value, 'Existing') as key:
            winreg.SetValueEx(key, 'Old', 0, winreg.REG_EXPAND_SZ, '%TEMP%')
        set_value = winreg.SetValueEx

        def fail_after_concurrent_edit(handle, name, reserved, kind, value):
            if name == 'Stop':
                with winreg.OpenKey(hive.value, 'Existing', 0, winreg.KEY_SET_VALUE) as existing:
                    set_value(existing, 'Concurrent', 0, winreg.REG_SZ, 'external')
                raise PermissionError('simulated write failure')
            set_value(handle, name, reserved, kind, value)

        monkeypatch.setattr(winreg, 'SetValueEx', fail_after_concurrent_edit)
        with pytest.raises(PermissionError, match='simulated write failure'):
            registration._write_registration({'Existing': {'Old': 'new', 'Concurrent': 'ours'},
                                              r'New\Child': {'First': 'one', 'Stop': 'two'}})
        with winreg.OpenKey(hive.value, 'Existing') as key:
            assert winreg.QueryValueEx(key, 'Old') == ('%TEMP%', winreg.REG_EXPAND_SZ)
            assert winreg.QueryValueEx(key, 'Concurrent') == ('external', winreg.REG_SZ)
        with pytest.raises(FileNotFoundError):
            winreg.OpenKey(hive.value, 'New')
    finally:
        winreg.CloseKey(hive.value)


def test_workspace_registration_exposes_a_distinct_sfeproj_handler():
    from launcher.register_sfeproj import V4_NAME, V4_PROGID

    plan = register_sfeproj_association(workspace=True, dry_run=True)
    capabilities = plan[r'Software\RegisteredApplications'][V4_NAME]
    assert plan[capabilities + r'\FileAssociations'] == {'.sfeproj': V4_PROGID}
    assert V4_PROGID in plan[r'Software\Classes\.sfeproj\OpenWithProgids']
    assert plan[rf'Software\Classes\{V4_PROGID}\shell\open\command']['(Default)'] == (
        f'"{ROOT / ".venv/Scripts/pythonw.exe"}" -B "{ROOT / "launcher/open_sfeproj.py"}" "%1"')
    assert r'Software\Classes\.sfeproj' not in plan
    assert all('UserChoice' not in key and r'Applications\pythonw.exe' not in key for key in plan)


def test_release_plan_respects_windows_choice_and_install_ownership(tmp_path, monkeypatch):
    import shutil
    import pytest
    from launcher import register_sfeproj as registration

    if sys.platform != 'win32':
        pytest.skip('Windows file associations')
    exe = tmp_path / 'ScientificFigureExtractor.exe'
    shutil.copyfile(sys.executable, exe)
    project = tmp_path / '旧 工程.sfeproj'
    project.touch()
    command = f'"{exe}" "%1"'
    monkeypatch.setattr(registration, '_shell_association_string', lambda field: 'Unknown')
    for selected in (registration.INSTALLED_PROGID, registration.V4_PROGID, 'sfeprojfile'):
        monkeypatch.setattr(registration, '_extension_bindings', lambda: ('', selected))
        result = registration.register_release_executable(exe, project, dry_run=True)
        assert result['plan'] == {
            rf'Software\Classes\{selected}\shell\open\command': {'(Default)': command}}
        assert result['verified'] is False

    monkeypatch.setattr(registration, '_extension_bindings', lambda: ('', ''))
    result = registration.register_release_executable(exe, project, dry_run=True)
    assert result['plan'][registration.EXT_KEY] == {'(Default)': registration.RELEASE_PROGID}
    monkeypatch.setattr(registration, '_extension_bindings', lambda: ('', 'Other.Editor'))
    with pytest.raises(OSError, match='Other.Editor'):
        registration.register_release_executable(exe, project, dry_run=True)


def test_release_registration_checks_shell_and_rolls_back_on_mismatch(tmp_path, monkeypatch):
    import ctypes
    import shutil
    import pytest
    from launcher import register_sfeproj as registration

    winreg = pytest.importorskip('winreg')
    from ctypes import wintypes

    exe = tmp_path / 'ScientificFigureExtractor.exe'
    shutil.copyfile(sys.executable, exe)
    project = tmp_path / '旧 工程.sfeproj'
    project.touch()
    hive = wintypes.HKEY()
    # This private registry hive exercises the post-gate registration/rollback only.
    monkeypatch.setattr(registration, '_verify_scientific_release', lambda _: None)
    assert ctypes.windll.advapi32.RegLoadAppKeyW(
        str(tmp_path / 'release.hiv'), ctypes.byref(hive), winreg.KEY_ALL_ACCESS, 1, 0) == 0
    try:
        monkeypatch.setattr(winreg, 'HKEY_CURRENT_USER', hive.value)
        monkeypatch.setattr(winreg, 'HKEY_CLASSES_ROOT', hive.value)
        choice_path = r'Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.sfeproj\UserChoiceLatest\ProgId'
        prog = registration.INSTALLED_PROGID
        with winreg.CreateKey(hive.value, choice_path) as key:
            winreg.SetValueEx(key, 'ProgId', 0, winreg.REG_SZ, prog)
        assert registration._extension_bindings() == ('', prog)
        open_path = rf'Software\Classes\{prog}\shell\open\command'
        previous = r'"D:\旧版\ScientificFigureExtractor.exe" "%1"'
        with winreg.CreateKey(hive.value, open_path) as key:
            winreg.SetValueEx(key, '', 0, winreg.REG_SZ, previous)
        def shell_string(field):
            if field == 20:
                return prog
            with winreg.OpenKey(hive.value, open_path) as key:
                return winreg.QueryValueEx(key, '')[0]
        monkeypatch.setattr(registration, '_shell_association_string', shell_string)
        monkeypatch.setattr(registration, '_notify_association_changed', lambda: None)
        monkeypatch.setattr(registration, '_find_executable', lambda path: r'D:\旧版.exe')
        with pytest.raises(OSError, match='FindExecutableW'):
            registration.register_release_executable(exe, project)
        assert shell_string(1) == previous
        monkeypatch.setattr(registration, '_find_executable', lambda path: str(exe) if path == project else '')
        receipt = registration.register_release_executable(exe, project)
        assert receipt['verified'] and receipt['find_executable'] == str(exe)
        assert receipt['shell_command'] == f'"{exe}" "%1"'
    finally:
        winreg.CloseKey(hive.value)


def test_normal_gui_startup_does_not_write_file_associations():
    script = '''
import sys
sys.path.insert(0, "tests")
from v4_review_offline import install_guards, cleanup_qt_windows
install_guards()
import winreg
attempts = []
def forbidden(*args, **kwargs):
    attempts.append(str(args[1]))
    raise PermissionError("test: registry must not be written on startup")
winreg.CreateKey = forbidden
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
original_exec = QApplication.exec
def finish():
    QTimer.singleShot(100, QApplication.instance().quit)
    return original_exec()
QApplication.exec = staticmethod(finish)
from app.main import main
assert main([]) == 0
cleanup_qt_windows()
assert attempts == [], attempts
'''
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8', PYTHONUTF8='1')
    result = subprocess.run([sys.executable, '-c', script], cwd=ROOT, env=env,
                            capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def test_build_includes_runtime_prompts_without_user_credentials(monkeypatch, tmp_path):
    from scripts import build_exe
    captured = []
    # Substitute only the expensive external compiler; verify the actual builder's inputs.
    def compile_command(argv, **kwargs):
        captured.extend(argv)
        return subprocess.CompletedProcess(argv, 0)
    monkeypatch.setattr(build_exe, 'ROOT', tmp_path)
    (tmp_path / 'config').mkdir()
    for name in ('default.yaml', 'metrics_vocab.txt'):
        (tmp_path / 'config' / name).write_text('fixture', encoding='utf-8')
    (tmp_path / 'docs' / 'prompts').mkdir(parents=True)
    monkeypatch.setattr(build_exe.subprocess, 'run', compile_command)
    monkeypatch.setattr(sys, 'argv', ['build_exe.py', '--windowed'])
    assert build_exe.main() == 0
    datas = [captured[i + 1] for i, value in enumerate(captured) if value == '--add-data']
    assert any(str(tmp_path / 'docs' / 'prompts') in item for item in datas)
    assert not any('user.yaml' in item for item in datas)
