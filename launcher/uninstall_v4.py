"""Uninstall only verified installation payload, never user-created data."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
from pathlib import Path, PureWindowsPath

UNINSTALL_EXE = 'SFE-V4-uninstall.exe'
MANIFEST = '.sfe-installed-files.json'
UNINSTALL_KEY = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\ScientificFigureExtractor.V4'
PROTECTED = {'.sfeproj', '.xlsx', '.xls', '.csv', '.pdf', '.docx'}


def _sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _safe_file(release, name):
    parts = name.split('/')
    if (not parts or any(not part or part in ('.', '..') or '\\' in part
                         or ':' in part or PureWindowsPath(part).is_reserved() for part in parts)):
        raise ValueError(f'安装清单中含不安全路径：{name}')
    path = release
    for part in parts:
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f'安装路径含链接，停止卸载：{path}')
    return path


def remove_payload(release, manifest):
    release = Path(release)
    receipt = release / 'installed.json'
    try:
        flat = json.loads(receipt.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        flat = {}
    if not (flat.get('format') == 'ScientificFigureExtractor.offline.v1' and flat.get('release') == '.' or
            (re.fullmatch(r'release-[0-9a-f]{32}', release.name) and release.parent.name == 'SFE-V4')):
        raise ValueError('无法确认安装目录，停止卸载。')
    if not isinstance(manifest, dict):
        raise ValueError('安装文件清单无效。')
    # Validate the complete list before removing anything.
    paths = [(_safe_file(release, name), name, digest) for name, digest in manifest.items()]
    for path, name, digest in paths:
        if (path.suffix.lower() in PROTECTED or name == UNINSTALL_EXE
                or name.lower() == 'config/user.yaml' or name.lower().startswith('tasks/')):
            continue
        if path.is_file() and _sha256(path) == digest:
            path.unlink()
    directories = {parent for path, _, _ in paths for parent in path.parents
                   if parent != release and release in parent.parents}
    for folder in sorted(directories, key=lambda p: len(p.parts), reverse=True):
        try:
            folder.rmdir()
        except OSError:
            pass


def uninstall(release):
    import winreg
    from launcher.offline_installer import _closed_application, _install_lock, _desktop_shortcut

    release = Path(release)
    try:
        receipt = json.loads((release / 'installed.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        receipt = {}
    store = release if receipt.get('format') == 'ScientificFigureExtractor.offline.v1' and receipt.get('release') == '.' else release.parent
    with _install_lock(store.parent):
        with _closed_application(release):
            pass
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as key:
            location = winreg.QueryValueEx(key, 'InstallLocation')[0]
            command = winreg.QueryValueEx(key, 'UninstallString')[0]
        expected = f'"{release / UNINSTALL_EXE}"'
        if os.path.normcase(location) != os.path.normcase(str(store)) or command != expected:
            raise ValueError('当前卸载入口已属于其他版本，请从 Windows 设置选择当前版本卸载。')
        manifest = json.loads((release / MANIFEST).read_text(encoding='utf-8'))
        remove_payload(release, manifest)
        # Only the installer-owned shortcut is touched; the install lock excludes upgrades.
        with _desktop_shortcut(release / 'ScientificFigureExtractor.exe', False):
            pass
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
    return store


def main():
    import tkinter as tk
    from tkinter import messagebox
    root = tk.Tk()
    root.withdraw()
    if not messagebox.askyesno('卸载科研图表提取 V5', '确定卸载科研图表提取 V5？\n\n工程、XLSX 和其他用户数据会保留。', parent=root):
        return 0
    try:
        release = Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path(sys.argv[1])
        store = uninstall(release)
    except Exception as error:
        messagebox.showerror('卸载未完成', f'{error}\n\n请关闭软件后重试。', parent=root)
        return 1
    messagebox.showinfo('卸载完成', f'程序登记已移除。工程和 XLSX 已保留。\n\n旧版本或用户文件可能仍保存在：\n{store}', parent=root)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
