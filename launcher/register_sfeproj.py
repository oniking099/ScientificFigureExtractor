"""Register the installed and workspace applications as distinct Windows handlers."""
from __future__ import annotations

import logging
import ntpath
import re
import sys
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "ScientificFigureExtractor"
EXT_KEY = r"Software\Classes\.sfeproj"
INSTALLED_PROGID = "ScientificFigureExtractor.Project"
INSTALLED_NAME = "科研图表提取 V4（安装版）"
V4_PROGID = "ScientificFigureExtractor.V4.Project"
V4_NAME = "科研图表提取 V4"
RELEASE_PROGID = "ScientificFigureExtractor.Release.Project"
RELEASE_HANDLERS = (RELEASE_PROGID, INSTALLED_PROGID, V4_PROGID, "sfeprojfile",
                    rf"Applications\{APP_NAME}.exe")


def installed_executable() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable)
    return ROOT / "dist" / "v4_review_ocr" / APP_NAME / f"{APP_NAME}.exe"


def association_command(exe_path: str | None = None) -> str:
    executable = str(exe_path or installed_executable())
    if '"' in executable:
        raise ValueError("程序路径不能包含双引号")
    return f'"{executable}" "%1"'


def _extension_bindings() -> tuple[str, str]:
    """Read the merged extension default and the separate protected user selection."""
    if sys.platform != "win32":
        return "", ""
    import winreg

    def read(root, key, value):
        try:
            with winreg.OpenKey(root, key) as handle:
                return winreg.QueryValueEx(handle, value)[0]
        except FileNotFoundError:
            return ""

    extension = r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.sfeproj"
    fallback = read(winreg.HKEY_CLASSES_ROOT, ".sfeproj", "")
    choice = (read(winreg.HKEY_CURRENT_USER, extension + r"\UserChoiceLatest\ProgId", "ProgId")
              or read(winreg.HKEY_CURRENT_USER, extension + r"\UserChoice", "ProgId"))
    return str(fallback), str(choice)


def _shell_association_string(field: int) -> str:
    """Ask the Shell for the effective association, including any user override."""
    import ctypes
    from ctypes import wintypes

    query = ctypes.windll.shlwapi.AssocQueryStringW
    query.argtypes = [wintypes.DWORD, ctypes.c_int, wintypes.LPCWSTR, wintypes.LPCWSTR,
                      wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    query.restype = ctypes.c_long
    size = wintypes.DWORD()
    # The size probe returns S_FALSE.
    if query(0, field, ".sfeproj", None, None, ctypes.byref(size)) != 1 or not size.value:
        return ""
    command = ctypes.create_unicode_buffer(size.value)
    if query(0, field, ".sfeproj", None, command, ctypes.byref(size)) != 0:
        return ""
    return command.value


def _shell_open_command() -> str:
    return _shell_association_string(1)  # ASSOCSTR_COMMAND


def _command_opens_project(command: str, exe_path: str | Path) -> bool:
    # The executable may omit quotes if it has no spaces. The project argument
    # must stay quoted because Explorer substitutes the user's actual file path.
    match = re.fullmatch(r'(?:"([^"]+)"|([^"\s]+))[ \t]+"%[1Ll]"', command.strip(' \t'))
    if not match:
        return False
    executable = match[1] or match[2]
    return ntpath.normcase(executable) == ntpath.normcase(exe_path)


def is_installed_sfeproj_default(exe_path: str | Path) -> bool:
    return _command_opens_project(_shell_open_command(), exe_path)


def _notify_association_changed() -> None:
    import ctypes

    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x1000, None, None)


def _verify_scientific_release(exe):
    from launcher.release_evidence import verify_stamp
    exe = Path(exe).resolve()
    if exe.parent.parent.parent == ROOT / 'dist' / '工程关联':
        # The release workstation also has the exact two sets of project/XLSX
        # evidence. Installed portable applications carry the verified report.
        from importlib import import_module
        import_module('scripts.release_pixel_check').check_managed_association(exe)
    else:
        verify_stamp(exe)


def _find_executable(project: Path) -> str:
    import ctypes
    from ctypes import wintypes

    find = ctypes.windll.shell32.FindExecutableW
    find.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPWSTR]
    find.restype = wintypes.HINSTANCE
    resolved = ctypes.create_unicode_buffer(32768)
    result = find(str(project), None, resolved) or 0
    if result <= 32:
        raise OSError(f"FindExecutableW 无法解析工程 {project}（Windows 返回 {result}）")
    return resolved.value


def _can_migrate_extension() -> bool:
    fallback, user_choice = _extension_bindings()
    return not user_choice and fallback.casefold() in ("", "sfeprojfile", V4_PROGID.casefold())


@contextmanager
def _registration_lock():
    """Keep competing installs and workspace registrations from interleaving."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    mutex = wintypes.HANDLE(kernel.CreateMutexW(None, False, r"Local\ScientificFigureExtractor.Association"))
    if not mutex.value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        wait = kernel.WaitForSingleObject(mutex, 10000)
        if wait == 258:
            raise TimeoutError("另一个安装程序正在登记工程，请稍后重试")
        if wait not in (0, 0x80):  # Acquired normally, or after the prior owner exited.
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            kernel.ReleaseMutex(mutex)
    finally:
        kernel.CloseHandle(mutex)


def _ensure_key(root, path: str) -> bool:
    """RegCreateKeyEx's disposition distinguishes our new key from a concurrent create."""
    import ctypes
    from ctypes import wintypes
    import winreg

    handle = wintypes.HKEY()
    disposition = wintypes.DWORD()
    create = ctypes.windll.advapi32.RegCreateKeyExW
    error = create(wintypes.HKEY(root), path, 0, None, 0, winreg.KEY_QUERY_VALUE,
                   None, ctypes.byref(handle), ctypes.byref(disposition))
    if error:
        raise ctypes.WinError(error)
    winreg.CloseKey(handle.value)
    return disposition.value == 1  # REG_CREATED_NEW_KEY


def _write_registration(plan: dict, after_write: Callable[[], None] | None = None) -> None:
    import winreg

    root = winreg.HKEY_CURRENT_USER
    access = winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE
    visited = set()
    created = []
    changed = []

    def stored(handle, name):
        try:
            return winreg.QueryValueEx(handle, name)
        except FileNotFoundError:
            return None

    try:
        for path, values in plan.items():
            if path == EXT_KEY and not _can_migrate_extension():
                continue
            prefix = ""
            for component in path.split("\\"):
                prefix = ntpath.join(prefix, component)
                if prefix not in visited:
                    if _ensure_key(root, prefix):
                        created.append(prefix)
                    visited.add(prefix)
            with winreg.OpenKey(root, path, 0, access) as handle:
                for label, value in values.items():
                    name = "" if label == "(Default)" else label
                    before = stored(handle, name)
                    after = (value, winreg.REG_SZ)
                    if before != after:
                        winreg.SetValueEx(handle, name, 0, winreg.REG_SZ, value)
                        changed.append((path, name, before, after))
        if after_write:
            after_write()
    except OSError as failure:
        rollback_errors = []
        for path, name, before, after in reversed(changed):
            try:
                with winreg.OpenKey(root, path, 0, access) as handle:
                    if stored(handle, name) == after:
                        if before is None:
                            winreg.DeleteValue(handle, name)
                        else:
                            data, kind = before
                            winreg.SetValueEx(handle, name, 0, kind, data)
            except FileNotFoundError:
                pass
            except OSError as error:
                rollback_errors.append(str(error))
        for path in reversed(created):
            try:
                with winreg.OpenKey(root, path) as handle:
                    empty = winreg.QueryInfoKey(handle)[:2] == (0, 0)
                if empty:
                    winreg.DeleteKey(root, path)
            except FileNotFoundError:
                pass
            except OSError as error:
                rollback_errors.append(str(error))
        if rollback_errors:
            raise OSError(f"{failure}；部分登记未能恢复：{'；'.join(rollback_errors)}") from failure
        raise


def register_sfeproj_association(exe_path: str | None = None,
                                  dry_run: bool = False, *, workspace: bool = False,
                                  extra_registration: dict | None = None) -> dict:
    if workspace and exe_path is not None:
        raise ValueError("工作区模式使用本工程的解释器")
    executable = str(ROOT / ".venv/Scripts/pythonw.exe" if workspace else exe_path or installed_executable())
    entry = ROOT / "launcher/open_sfeproj.py"
    command = f'"{executable}" -B "{entry}" "%1"' if workspace else association_command(executable)
    prog_id = V4_PROGID if workspace else INSTALLED_PROGID
    prog_key = rf"Software\Classes\{prog_id}"
    capabilities = rf"Software\{prog_id}\Capabilities"
    app_name = V4_NAME if workspace else INSTALLED_NAME
    icon = f'"{executable}",0'
    plan = {
        rf"{EXT_KEY}\OpenWithProgids": {prog_id: ""},
        prog_key: {"(Default)": f"{app_name}工程"},
        rf"{prog_key}\DefaultIcon": {"(Default)": icon},
        rf"{prog_key}\shell\open\command": {"(Default)": command},
        rf"{prog_key}\Application": {"ApplicationName": app_name, "ApplicationIcon": icon},
        capabilities: {
            "ApplicationName": app_name,
            "ApplicationDescription": "打开包含原文、定标、取点与人工修改的科研图表工程",
            "ApplicationIcon": icon,
        },
        rf"{capabilities}\FileAssociations": {".sfeproj": prog_id},
        r"Software\RegisteredApplications": {app_name: capabilities},
    }
    if not workspace:
        application = rf"Software\Classes\Applications\{APP_NAME}.exe"
        plan[application] = {"FriendlyAppName": app_name}
        plan[rf"{application}\SupportedTypes"] = {".sfeproj": ""}
        plan[rf"{application}\shell\open\command"] = {"(Default)": command}
        if _can_migrate_extension():
            plan[EXT_KEY] = {"(Default)": INSTALLED_PROGID}
    if extra_registration:
        plan.update(extra_registration)
    if dry_run:
        return plan
    path = Path(executable)
    if not path.is_absolute() or path.suffix.lower() != ".exe" or not path.is_file():
        raise ValueError(f"请指定已安装的 EXE 完整路径：{executable}")
    if workspace and not entry.is_file():
        raise ValueError(f"缺少工程打开入口：{entry}")
    try:
        with _registration_lock():
            if not workspace:
                _verify_scientific_release(path)
            _write_registration(plan)
        _notify_association_changed()
    except OSError:
        logging.getLogger(__name__).exception("工程文件支持注册失败")
        raise
    return plan


def register_release_executable(exe_path: str | Path, sample_path: str | Path, *,
                                dry_run: bool = False, before_write: Callable | None = None) -> dict:
    """Point double-clicks at the verified release while retaining installer ownership."""
    import ctypes
    from ctypes import wintypes

    if sys.platform != "win32":
        raise OSError("发布工程关联需要在 Windows 上执行")
    exe, project = Path(exe_path), Path(sample_path)
    if not exe.is_absolute() or exe.name.casefold() != f"{APP_NAME}.exe".casefold() or not exe.is_file():
        raise ValueError(f"请指定 {APP_NAME}.exe 主程序的完整路径：{exe}")
    exe = exe.resolve(strict=True)
    binary_type = wintypes.DWORD()
    if not ctypes.windll.kernel32.GetBinaryTypeW(str(exe), ctypes.byref(binary_type)) or binary_type.value not in (0, 6):
        raise ValueError(f"路径未指向 Windows 主程序：{exe}")
    if not project.is_absolute() or project.suffix.casefold() != ".sfeproj" or not project.is_file():
        raise ValueError(f"请指定用于核验的现有 .sfeproj 工程完整路径：{project}")
    project = project.resolve(strict=True)
    command = association_command(str(exe))
    handlers = {name.casefold(): name for name in RELEASE_HANDLERS}

    with _registration_lock():
        fallback, choice = _extension_bindings()
        effective = _shell_association_string(20)  # ASSOCSTR_PROGID
        # Windows resolves an unassociated extension to the system Open With dialog.
        selected = (effective if effective.casefold() not in ("", "unknown") else choice or fallback)
        for prog in (choice, selected):
            if prog and prog.casefold() not in handlers:
                raise OSError(f".sfeproj 的默认应用是 {prog}。如需使用本版，请在 Windows 的“打开方式”"
                              f"中选择“始终”并指定 {exe}，然后重新核验。")
        prog_id = handlers[selected.casefold()] if selected else RELEASE_PROGID
        prog_key = rf"Software\Classes\{prog_id}"
        plan = {rf"{prog_key}\shell\open\command": {"(Default)": command}}
        if prog_id == RELEASE_PROGID:
            plan[prog_key] = {"(Default)": "科研图表提取 V4 工程"}
            plan[rf"{prog_key}\DefaultIcon"] = {"(Default)": f'"{exe}",0'}
            plan[rf"{EXT_KEY}\OpenWithProgids"] = {prog_id: ""}
        if not selected:
            plan[EXT_KEY] = {"(Default)": prog_id}
        receipt = {"exe_path": str(exe), "sample_path": str(project), "prog_id": prog_id,
                   "command": command, "verified": False}
        if dry_run:
            return {**receipt, "plan": plan}
        _verify_scientific_release(exe)
        if before_write is not None:
            before_write()

        def verify():
            _notify_association_changed()
            shell_command = _shell_open_command()
            found = _find_executable(project)
            if not _command_opens_project(shell_command, exe) or Path(found).resolve() != exe:
                raise OSError(f"工程关联核验失败。目标为 {exe}，Shell 命令为 {shell_command!r}，"
                              f"FindExecutableW 对工程 {project} 返回 {found!r}。")
            receipt.update(shell_command=shell_command, find_executable=found, verified=True)

        try:
            _write_registration(plan, after_write=verify)
        except OSError:
            _notify_association_changed()  # Refresh the Shell after the registry rollback.
            raise
    return receipt


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="注册已安装软件的 .sfeproj 支持（不修改用户默认选择）")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--exe", default=None, help="现有已安装 EXE 的完整路径")
    mode.add_argument("--workspace", action="store_true", help="登记当前工作区的科研图表提取 V4")
    parser.add_argument("--dry-run", action="store_true", help="仅显示注册内容")
    args = parser.parse_args()
    try:
        result = register_sfeproj_association(args.exe, dry_run=args.dry_run, workspace=args.workspace)
    except (OSError, ValueError) as error:
        print(f"注册失败：{error}", file=sys.stderr)
        raise SystemExit(1)
    for key, values in result.items():
        print(f"[{key}] {values}")
    if not args.dry_run:
        print(f"文件支持已登记。在 Windows 默认应用中可为 .sfeproj 选择{V4_NAME if args.workspace else INSTALLED_NAME}。")
