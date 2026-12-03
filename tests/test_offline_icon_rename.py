"""The offline installer names its desktop icon after the current version and retires its own older icons."""
import os
import subprocess
import tempfile
from pathlib import Path

import pytest

from launcher import offline_installer as installer

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Requires Windows Shell shortcuts")

CURRENT = "科研图表提取 V5.lnk"
RENAMED = "科研V4.lnk"  # Written by an earlier installer under another name, then renamed by the user.


def _personal_link(path, target):
    """A link the user made themselves: it carries no installer description."""
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command",
                    "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:TEST_LINK);"
                    "$s.TargetPath=$env:TEST_TARGET; $s.Save()"],
                   env={**os.environ, "TEST_LINK": str(path), "TEST_TARGET": str(target)}, check=True,
                   creationflags=subprocess.CREATE_NO_WINDOW)


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    folder = tmp_path / "临时 桌面"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(installer, "_desktop_directory", lambda: folder)
    old = tmp_path / "旧 版本" / installer.EXE
    new = tmp_path / "新 版本" / installer.EXE
    for exe in (old, new):
        exe.parent.mkdir()
        exe.touch()
    with installer._named_desktop_shortcut(folder, old, RENAMED, True):
        pass
    return folder, old, new


def test_install_replaces_the_renamed_icon_and_keeps_personal_links(desktop):
    folder, old, new = desktop
    personal = folder / "自己建的快捷方式.lnk"  # Same program, but made by the user: not ours.
    other = folder / "记事本.lnk"
    _personal_link(personal, old)
    _personal_link(other, Path(os.environ["SystemRoot"]) / "System32/notepad.exe")
    assert (folder / RENAMED).is_file()

    with installer._desktop_shortcut(new, True):
        pass

    assert (folder / CURRENT).is_file()
    assert not (folder / RENAMED).exists()
    assert personal.is_file() and other.is_file()


def test_failed_registration_puts_the_renamed_icon_back(desktop):
    folder, old, new = desktop
    before = (folder / RENAMED).read_bytes()

    with pytest.raises(PermissionError, match="registration failed"):
        with installer._desktop_shortcut(new, True):
            assert not (folder / RENAMED).exists() and (folder / CURRENT).is_file()
            raise PermissionError("registration failed")

    assert (folder / RENAMED).read_bytes() == before
    assert not (folder / CURRENT).exists()


def test_uninstall_and_opt_out_remove_renamed_icons_only(desktop):
    folder, old, new = desktop
    personal = folder / "自己建的快捷方式.lnk"
    _personal_link(personal, old)
    kept = personal.read_bytes()

    with installer._desktop_shortcut(new, False):
        assert not (folder / RENAMED).exists() and personal.is_file()

    assert personal.read_bytes() == kept
