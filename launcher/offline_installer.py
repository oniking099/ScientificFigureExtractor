"""Current-user offline Windows installer. Its only inputs are the bundled ZIP and manifest."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import queue
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Callable

if __name__ == '__main__' and not getattr(sys, 'frozen', False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from launcher.release_evidence import verify_stamp


EXE = "ScientificFigureExtractor.exe"
STORE = "SFE-V4"
RECEIPT = "installed.json"
FORMAT = "ScientificFigureExtractor.offline.v1"
FLAT_JOURNAL = '.sfe-flat-transaction.json'
Progress = Callable[[str], None]


@contextmanager
def _install_lock(directory: Path):
    """A crashed installer releases its lock. Different destinations share the Windows shell."""
    if os.name != "nt":  # Allows filesystem-only verification on POSIX.
        import fcntl

        fd = os.open(directory, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)
        return
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    kernel.CreateMutexW.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.WaitForSingleObject.restype = ctypes.c_uint32
    kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.CreateMutexW(None, False, r"Local\ScientificFigureExtractor.V4.OfflineInstaller")
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        result = kernel.WaitForSingleObject(handle, 0)
        if result == 258:
            raise RuntimeError("另一个安装器正在运行，请在它结束后重试。")
        if result not in (0, 128):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            kernel.ReleaseMutex(handle)
    finally:
        kernel.CloseHandle(handle)


def _check_regular(path: Path) -> None:
    """Reject junctions as well as symlinks, including broken ones."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"路径含链接或重解析点，请改选本机的普通目录：{path}")


def _install_dir(path: Path) -> Path:
    path = Path(path)
    if not path.is_absolute() or str(path).startswith("\\\\") or ".." in path.parts:
        raise ValueError("请选择本机磁盘上的完整安装路径。")
    for component in (*reversed(path.parents), path):
        _check_regular(component)
    path = path.resolve()
    if not path.name:
        raise ValueError("请选择盘符下的文件夹。")
    for key in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)"):
        if key in os.environ and path.is_relative_to(Path(os.environ[key]).resolve()):
            raise ValueError("安装位置需要当前用户可写，请选择个人目录。")
    return path


@contextmanager
def _closed_application(previous: Path):
    """Keep the executable closed while taking the upgrade snapshot on Windows."""
    exe = previous / EXE
    _check_regular(exe)
    if os.name != "nt" or not exe.is_file():
        yield
        return
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                   ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.CreateFileW(str(exe), 0x80000000, 0, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise OSError(f"无法锁定旧版，请保存工程并关闭正在运行的软件后重试：{exe}")
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


def _previous_release(store: Path) -> Path | None:
    _check_regular(store)
    if not store.exists():
        return None
    receipt = store / RECEIPT
    _check_regular(receipt)
    if store.is_dir() and receipt.is_file():
        meta = json.loads(receipt.read_text(encoding="utf-8"))
        if meta == {"format": FORMAT, "release": None}:
            return None  # Owned store; a first installation has not yet been activated.
        if isinstance(meta, dict) and meta.get('format') == FORMAT and meta.get('release') == '.':
            return store
        if (isinstance(meta, dict) and meta.get("format") == FORMAT
                and re.fullmatch(r"release-[0-9a-f]{32}", str(meta.get("release")))):
            release = store / meta["release"]
            _check_regular(release)
            return release
    raise ValueError(f"目录已存在，无法确认为本安装器创建。请选择其他安装位置：{store}")


def _commit_path(staged: Path, installed: Path, *, replace_file: bool = False) -> None:
    # Antivirus/Windows Search can briefly retain newly written files. For directories
    # preserve rename's fail-if-exists semantics; only replace owned receipt files.
    for attempt in range(6):
        try:
            if replace_file:
                staged.replace(installed)
            else:
                staged.rename(installed)
            return
        except OSError as exc:
            if getattr(exc, "winerror", 0) not in (5, 32, 33) or attempt == 5:
                raise
            time.sleep(0.1 * (2 ** attempt))


def _member_parts(member):
    parts = member.filename.removesuffix("/").split("/")
    if (any(not name or name in (".", "..") or name.endswith((" ", "."))
            or re.search(r'[<>:"|?*\\\x00-\x1f]', name) or PureWindowsPath(name).is_reserved()
            for name in parts) or stat.S_ISLNK(member.external_attr >> 16)):
        raise ValueError(f"程序包含非法路径：{member.filename}")
    return parts


def _installed_payload_matches(archive, previous):
    checked_dirs = set()
    for member in archive.infolist():
        path = previous.joinpath(*_member_parts(member))
        for parent in path.relative_to(previous).parents:
            if parent not in checked_dirs:
                _check_regular(previous / parent)
                checked_dirs.add(parent)
        _check_regular(path)
        if member.is_dir():
            continue
        if not path.is_file() or path.stat().st_size != member.file_size:
            return False
        with path.open("rb") as installed, archive.open(member) as bundled:
            if hashlib.file_digest(installed, "sha256").digest() != hashlib.file_digest(bundled, "sha256").digest():
                return False
    return True


def _extract(archive: zipfile.ZipFile, destination: Path, expected: int, progress: Progress) -> None:
    members = archive.infolist()
    if expected <= 0 or sum(member.file_size for member in members) != expected:
        raise ValueError("离线程序包的解包大小与清单不符，请重新取得安装包。")
    if shutil.disk_usage(destination).free < expected + 32 * 1024**2:
        raise OSError(f"安装位置剩余空间不足，请至少留出 {expected / 1024**3 + 0.04:.2f} GiB。")
    done = 0
    last_percent = -1
    installed_files = {}
    for member in members:
        out = destination.joinpath(*_member_parts(member))
        if member.is_dir():
            out.mkdir(parents=True, exist_ok=True)
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(member) as src, out.open("xb") as dst:
            shutil.copyfileobj(src, dst, 1024 * 1024)
        with out.open('rb') as stream:
            installed_files[member.filename] = hashlib.file_digest(stream, 'sha256').hexdigest()
        done += member.file_size
        percent = done * 100 // expected
        if percent != last_percent:
            progress(f"正在展开程序和 OCR 模型… {percent}%")
            last_percent = percent
    if not (destination / EXE).is_file():
        raise ValueError(f"离线程序包缺少 {EXE}，请重新取得安装包。")
    (destination / '.sfe-installed-files.json').write_text(json.dumps(installed_files), encoding='utf-8')


def _check_bundle(staged: Path, build_id: str, expected_stamp) -> None:
    required = ["build-info.json", "config/default.yaml"]
    for role in ("det", "rec", "cls"):
        for name in ("inference.pdmodel", "inference.pdiparams", "inference.pdiparams.info"):
            required.append(f"ocr-models/{role}/{name}")
    for name in required:
        file = staged / name
        if not file.is_file() or not file.stat().st_size:
            raise ValueError(f"安装包缺少或含空文件 {name}，请重新取得安装包。")
    if json.loads((staged / "build-info.json").read_text(encoding="utf-8")).get("build_id") != build_id:
        raise ValueError("build-info.json 的构建标识与程序清单不符，请重新取得安装包。")
    if verify_stamp(staged / EXE) != expected_stamp:
        raise ValueError('离线清单与程序的回归核验记录不同。')


def _copy_work_directory(src: Path, dst: Path) -> None:
    _check_regular(src)
    if not src.is_dir():
        raise ValueError(f"旧工作目录无法读取：{src}")
    # Never follow a junction out of the project tree or merge work into program binaries.
    dst.mkdir(parents=True, exist_ok=False)
    for entry in src.iterdir():
        _check_regular(entry)
        if entry.is_dir():
            _copy_work_directory(entry, dst / entry.name)
        elif entry.is_file():
            shutil.copy2(entry, dst / entry.name)
        else:
            raise ValueError(f"工作目录含无法安全迁移的文件：{entry}")


def _migrate(previous: Path, staged: Path) -> None:
    # Absolute work roots stay in place. The old release including logs/caches always remains.
    work = Path("tasks")
    config = previous / "config"
    _check_regular(config)
    settings = config / "user.yaml"
    _check_regular(settings)
    if settings.is_file():
        import yaml

        try:
            overrides = yaml.safe_load(settings.read_text(encoding="utf-8")) or {}
            work = Path(overrides.get("tasks", {}).get("work_root", "tasks"))
        except (AttributeError, TypeError, ValueError, yaml.YAMLError) as exc:
            raise ValueError(f"旧配置无法读取，请检查后重试：{settings}") from exc
        (staged / "config").mkdir(exist_ok=True)
        shutil.copy2(settings, staged / "config/user.yaml")
    if work.is_absolute():
        return
    if not work.parts or work.anchor or ".." in work.parts:
        raise ValueError(f"旧配置中的工作目录无法安全迁移，请先将 tasks.work_root 设为绝对路径：{settings}")
    for parent in reversed(work.parents):
        _check_regular(previous / parent)
    src = previous / work
    _check_regular(src)
    if src.exists():
        if staged.is_relative_to(src.resolve()):
            raise ValueError("安装位置位于旧版工作目录内，请选择工作目录之外的位置。")
        _copy_work_directory(src, staged / work)


@dataclass(frozen=True)
class _PreparedRelease:
    exe: Path
    previous_receipt: bytes
    next_receipt: bytes
    stamp: dict


def _stage_payload(payload_zip: Path, manifest_path: Path, selected: Path, report: Progress,
                   *, last_location: Path | None = None) -> _PreparedRelease:
    """Called under the install lock. A staged release does not replace the active one."""
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    if (not isinstance(manifest.get("build_id"), str) or not manifest["build_id"].strip()
            or not re.fullmatch(r"[0-9a-fA-F]{64}", str(manifest.get("sha256")))):
        raise ValueError("离线程序清单无效，请重新取得安装包。")
    store = selected / STORE
    with Path(payload_zip).open("rb") as payload:
        previous = _previous_release(store)
        owned = store.exists()
        before = ((store / RECEIPT).read_bytes() if owned else
                  json.dumps({"format": FORMAT, "release": None}).encode("utf-8"))
        report("正在校验离线程序包完整性…")
        if (os.fstat(payload.fileno()).st_size != manifest["size_bytes"]
                or hashlib.file_digest(payload, "sha256").hexdigest() != manifest["sha256"].lower()):
            raise ValueError("离线程序包的大小或 SHA256 不符，请重新取得安装包。")
        payload.seek(0)
        if previous and json.loads(before).get("payload_sha256") == manifest["sha256"]:
            with zipfile.ZipFile(payload) as archive:
                if _installed_payload_matches(archive, previous):
                    _check_bundle(previous, manifest["build_id"], manifest.get("pixel_regression"))
                    return _PreparedRelease(previous / EXE, before, before, manifest["pixel_regression"])
            payload.seek(0)
        release_name = "release-" + uuid.uuid4().hex
        with tempfile.TemporaryDirectory(prefix=".sfe-install-", dir=selected) as tmp:
            staged_store = Path(tmp) / STORE
            staged = staged_store / release_name
            staged.mkdir(parents=True)
            with zipfile.ZipFile(payload) as archive:
                _extract(archive, staged, manifest["unpacked_bytes"], report)
            _check_bundle(staged, manifest["build_id"], manifest.get("pixel_regression"))
            migration_source = previous
            if (migration_source is None and last_location is not None and selected != last_location
                    and (last_location / STORE / RECEIPT).is_file()):
                migration_source = _previous_release(_install_dir(last_location) / STORE)
            if (previous is None and (selected / EXE).is_file()
                    and (selected / "version.txt").is_file() and (selected / "config/default.yaml").is_file()):
                migration_source = selected  # Verified layout of the legacy onedir installer.
            if migration_source is not None:
                report("正在保留用户配置及工作目录…")
                with _closed_application(migration_source):
                    _migrate(migration_source, staged)
            record = {"format": FORMAT, "release": release_name, "build_id": manifest["build_id"],
                      "payload_sha256": manifest["sha256"]}
            if not owned:
                (staged_store / RECEIPT).write_bytes(before)
                _commit_path(staged_store, store)
            else:
                _commit_path(staged, store / release_name)
        return _PreparedRelease(store / release_name / EXE, before, json.dumps(record).encode("utf-8"),
                                manifest["pixel_regression"])


@contextmanager
def _receipt_transaction(prepared: _PreparedRelease):
    store = prepared.exe.parent.parent
    receipt = store / RECEIPT
    _previous_release(store)  # Validate ownership and rule out replaced links before a retry.
    _check_regular(prepared.exe.parent)
    _check_regular(prepared.exe)
    if not prepared.exe.is_file() or receipt.read_bytes() != prepared.previous_receipt:
        raise ValueError("有效版本或程序已更改，请关闭安装器并重新打开。")
    if verify_stamp(prepared.exe) != prepared.stamp:
        raise ValueError('安装回归核验的程序已被替换。')
    with tempfile.TemporaryDirectory(prefix=".sfe-activate-", dir=store, ignore_cleanup_errors=True) as tmp:
        previous = Path(tmp) / "previous.json"
        next_record = Path(tmp) / "next.json"
        previous.write_bytes(prepared.previous_receipt)
        next_record.write_bytes(prepared.next_receipt)
        _commit_path(next_record, receipt, replace_file=True)
        try:
            yield
        except BaseException:
            _commit_path(previous, receipt, replace_file=True)
            raise


def install_payload(payload_zip: Path, manifest_path: Path, install_dir: Path, *,
                    progress: Progress | None = None) -> Path:
    """Verify and atomically install in a new owned release. No desktop or registry writes."""
    selected = _install_dir(install_dir)
    selected.mkdir(parents=True, exist_ok=True)
    with _install_lock(selected):
        prepared = _stage_payload(payload_zip, manifest_path, selected, progress or (lambda _: None))
        with _receipt_transaction(prepared):
            return prepared.exe


def _default_directory() -> Path:
    from launcher.register_sfeproj import INSTALLED_PROGID
    import winreg

    try:
        key = rf"Software\Classes\{INSTALLED_PROGID}\DefaultIcon"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            value = winreg.QueryValueEx(handle, "")[0]
        match = re.fullmatch(r'"([^"]+)",0', value) if isinstance(value, str) else None
        if match:
            exe = Path(match[1])
            if exe.is_absolute() and exe.name == EXE and (exe.parent / RECEIPT).is_file():
                info = json.loads((exe.parent / RECEIPT).read_text(encoding='utf-8'))
                if info.get('format') == FORMAT and info.get('release') == '.':
                    return exe.parent
            if exe.is_absolute() and exe.name == EXE and exe.parent.name == STORE:
                return exe.parent.parent
            if exe.is_absolute() and exe.name == EXE and exe.parent.parent.name == STORE:
                return exe.parent.parent.parent
    except (OSError, ValueError):
        pass
    # The previous installer remembered the user's selection here.
    if "APPDATA" in os.environ:
        old_location = Path(os.environ["APPDATA"]) / "SFE-installer/location.txt"
        try:
            previous = _install_dir(Path(old_location.read_text(encoding="utf-8").strip()))
            if (previous / EXE).is_file() and (previous / "version.txt").is_file():
                return previous
        except (OSError, ValueError):
            pass
    return Path(os.environ["LOCALAPPDATA"]) / "ScientificFigureExtractor"


def _desktop_directory() -> Path:
    # FOLDERID_Desktop follows OneDrive and administrator folder redirection.
    folder_id = (ctypes.c_ubyte * 16).from_buffer_copy(
        uuid.UUID("B4BFCC3A-DB2C-424C-B029-7FE99A87C641").bytes_le)
    location = ctypes.c_void_p()
    shell = ctypes.windll.shell32.SHGetKnownFolderPath
    shell.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    result = shell(ctypes.byref(folder_id), 0, None, ctypes.byref(location))
    try:
        if result != 0 or not location:
            raise OSError("Windows 未能定位当前用户的桌面，请检查桌面位置后重试。")
        return Path(ctypes.wstring_at(location))
    finally:
        ctypes.windll.ole32.CoTaskMemFree(location)


_SHORTCUT_SCRIPT = """
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
$tag = 'ScientificFigureExtractor.OfflineInstaller.V4'
if ([IO.File]::Exists($env:SFE_OLD_LINK)) {
    $old = $shell.CreateShortcut($env:SFE_OLD_LINK)
    if ($old.Description -cne $tag) { exit 42 }
}
if (-not $env:SFE_NEW_LINK) { exit 0 }
$link = $shell.CreateShortcut($env:SFE_NEW_LINK)
$link.TargetPath = $env:SFE_TARGET
$link.WorkingDirectory = $env:SFE_WORKDIR
$link.Description = $tag
$link.Save()
$check = $shell.CreateShortcut($env:SFE_NEW_LINK)
if ($check.TargetPath -ne $env:SFE_TARGET -or $check.WorkingDirectory -ne $env:SFE_WORKDIR -or $check.Arguments) {
    exit 43
}
"""


def _check_shortcut(exe: Path, existing: Path, staged: Path | None = None) -> bool:
    """Verify ownership and, when requested, build and verify a replacement."""
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    env = {**os.environ, "SFE_OLD_LINK": str(existing), "SFE_NEW_LINK": str(staged) if staged else "",
           "SFE_TARGET": str(exe), "SFE_WORKDIR": str(exe.parent)}
    result = subprocess.run([str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive",
                             "-Command", _SHORTCUT_SCRIPT], env=env, timeout=60,
                            creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True)
    if result.returncode == 42:
        return False
    if result.returncode or (staged is not None and not staged.is_file()):
        raise OSError(f"桌面图标校验失败（{result.returncode}），请检查桌面权限：{existing}")
    return True


DESKTOP_LINK = "科研图表提取 V5.lnk"

_RENAMED_LINK_SCRIPT = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$shell = New-Object -ComObject WScript.Shell
$tag = 'ScientificFigureExtractor.OfflineInstaller.V4'
foreach ($file in Get-ChildItem -LiteralPath $env:SFE_DESKTOP -Filter *.lnk -File) {
    if ($file.FullName -ieq $env:SFE_KEEP) { continue }
    if ($file.Attributes -band 0x00400000 -or $file.Attributes -band 0x00001000) { continue }
    try { $link = $shell.CreateShortcut($file.FullName) } catch { continue }
    if ($link.Description -ceq $tag -and [IO.Path]::GetFileName($link.TargetPath) -ieq $env:SFE_EXE) {
        [Console]::Out.WriteLine($file.FullName)
    }
}
"""


def _renamed_links(desktop: Path, exe: Path, keep: Path) -> list[Path]:
    """Icons this installer wrote under another name, including ones the user renamed."""
    if not any(desktop.glob("*.lnk")):
        return []
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    env = {**os.environ, "SFE_DESKTOP": str(desktop), "SFE_KEEP": str(keep), "SFE_EXE": exe.name}
    result = subprocess.run([str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive",
                             "-Command", _RENAMED_LINK_SCRIPT], env=env, timeout=60,
                            creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True)
    if result.returncode:
        raise OSError(f"桌面图标检查失败（{result.returncode}），请检查桌面权限：{desktop}")
    found = []
    for line in result.stdout.decode("utf-8-sig", errors="replace").splitlines():
        path = Path(line.strip())
        if path.parent != desktop or path.suffix.lower() != ".lnk":
            continue
        info = path.lstat()
        # Same rule as for the icon itself: cloud placeholders are files, links are left alone.
        if stat.S_ISREG(info.st_mode) and not getattr(info, "st_reparse_tag", 0) & 0x20000000:
            found.append(path)
    return found


@contextmanager
def _retired_desktop_shortcuts(desktop: Path, exe: Path, keep: Path):
    """Take our icons under other names away; put them back if the enclosing step fails."""
    links = _renamed_links(desktop, exe, keep)
    if not links:
        yield
        return
    with tempfile.TemporaryDirectory(prefix=".sfe-link-", dir=desktop, ignore_cleanup_errors=True) as tmp:
        moved = []
        try:
            for index, link in enumerate(links):
                backup = Path(tmp) / f"old{index}.lnk"
                original = link.read_bytes()
                link.rename(backup)
                moved.append((link, backup))
                if backup.read_bytes() != original:
                    raise OSError(f"快捷方式已被其他程序修改，请重试：{link}")
            yield
        except BaseException:
            for link, backup in moved:
                if not os.path.lexists(link):
                    backup.rename(link)
            raise


@contextmanager
def _desktop_shortcut(exe: Path, create_shortcut: bool):
    try:
        desktop = _desktop_directory()
    except OSError:
        if create_shortcut:
            raise
        # A first installation without an icon does not need a configured desktop.
        yield
        return
    with _named_desktop_shortcut(desktop, exe, DESKTOP_LINK, create_shortcut), \
            _retired_desktop_shortcuts(desktop, exe, desktop / DESKTOP_LINK):
        yield


@contextmanager
def _named_desktop_shortcut(desktop: Path, exe: Path, name: str, create_shortcut: bool):
    link = desktop / name
    # Cloud Files placeholders on a redirected Desktop are valid .lnk files. Reject link
    # redirections (symlink/junction/name-surrogate) without rejecting the cloud tag.
    try:
        info = link.lstat()
    except FileNotFoundError:
        info = None
    if info and (not stat.S_ISREG(info.st_mode) or getattr(info, "st_reparse_tag", 0) & 0x20000000):
        if create_shortcut:
            raise ValueError(f"桌面存在同名链接，请先改名或取消创建桌面图标：{link}")
        yield
        return
    if not create_shortcut:
        if info is None:
            yield
            return
        # Check a snapshot: a replacement in Explorer must not inherit the first
        # file's ownership decision. An unrelated icon needs no desktop write access.
        with tempfile.TemporaryDirectory(prefix=".sfe-inspect-") as tmp:
            snapshot = Path(tmp) / "existing.lnk"
            original = link.read_bytes()
            snapshot.write_bytes(original)
            owned = _check_shortcut(exe, snapshot)
        if not owned:
            yield
            return
        with tempfile.TemporaryDirectory(prefix=".sfe-link-", dir=desktop, ignore_cleanup_errors=True) as tmp:
            backup = Path(tmp) / "old.lnk"
            link.rename(backup)
            try:
                if backup.read_bytes() != original:
                    raise OSError(f"快捷方式已被其他程序修改，请重试：{link}")
                yield
            except BaseException:
                if not os.path.lexists(link):
                    backup.rename(link)
                raise
        return
    with tempfile.TemporaryDirectory(prefix=".sfe-link-", dir=desktop, ignore_cleanup_errors=True) as tmp:
        staged = Path(tmp) / "new.lnk"
        backup = Path(tmp) / "old.lnk"
        exists = link.exists()
        if exists:
            shutil.copy2(link, backup)
        if not _check_shortcut(exe, backup, staged):
            raise FileExistsError(f"桌面已有同名快捷方式，请将原图标改名，或取消创建桌面图标：{link}")
        generated_link = staged.read_bytes()
        if exists:
            if link.read_bytes() != backup.read_bytes():
                raise OSError(f"快捷方式已被其他程序修改，请重试：{link}")
            staged.replace(link)
        else:
            staged.rename(link)  # On Windows this fails if another file appeared meanwhile.
        try:
            yield
        except BaseException:
            if link.is_file() and link.read_bytes() == generated_link:
                if exists:
                    backup.replace(link)
                else:
                    link.unlink()
            raise


def _activate_shell(prepared: _PreparedRelease, with_icon: bool) -> None:
    from launcher.register_sfeproj import register_sfeproj_association
    from launcher.uninstall_v4 import UNINSTALL_EXE

    if not (prepared.exe.parent / UNINSTALL_EXE).is_file():
        raise ValueError('安装包缺少卸载程序，请重新取得安装包。')

    # Desktop preparation and its verification can fail before we touch the receipt.
    # The OS registry transaction commits last. If it fails, both enclosing contexts roll back.
    with _desktop_shortcut(prepared.exe, with_icon), _receipt_transaction(prepared):
        info = json.loads(prepared.next_receipt.decode('utf-8'))
        register_sfeproj_association(str(prepared.exe), extra_registration=_uninstall_registration(
            prepared.exe, info.get('build_id', 'V4')))


def _uninstall_registration(exe: Path, version: str) -> dict:
    from launcher.uninstall_v4 import UNINSTALL_EXE, UNINSTALL_KEY

    uninstaller = exe.parent / UNINSTALL_EXE
    return {UNINSTALL_KEY: {
        'DisplayName': '科研图表提取 V5',
        'DisplayVersion': version,
        'Publisher': 'ScientificFigureExtractor',
        'DisplayIcon': f'"{exe}",0',
        'InstallLocation': str(exe.parent.parent if re.fullmatch(r'release-[0-9a-f]{32}', exe.parent.name) else exe.parent),
        'UninstallString': f'"{uninstaller}"',
    }}


def _registration_checkpoint(exe: Path, version: str, snapshot=None):
    """Capture, or restore only the values this installation actually replaced."""
    import winreg
    from launcher import register_sfeproj as association

    plan = association.register_sfeproj_association(
        str(exe), dry_run=True, extra_registration=_uninstall_registration(exe, version))
    # The optional fallback may have become the installed ProgID since the snapshot.
    if snapshot is not None and association.EXT_KEY in snapshot:
        plan[association.EXT_KEY] = {'(Default)': association.INSTALLED_PROGID}
    saved = {}
    with association._registration_lock():
        for path, values in plan.items():
            saved[path] = {}
            for label, target in values.items():
                name = '' if label == '(Default)' else label
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
                        data, kind = winreg.QueryValueEx(key, name)
                    current = [kind, data.hex() if isinstance(data, bytes) else data, isinstance(data, bytes)]
                except FileNotFoundError:
                    current = None
                if snapshot is None:
                    saved[path][label] = current
                    continue
                if label not in snapshot.get(path, {}) or current != [winreg.REG_SZ, target, False]:
                    continue
                before = snapshot[path][label]
                if current != before:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
                        if before is None:
                            winreg.DeleteValue(key, name)
                        else:
                            kind, data, binary = before
                            winreg.SetValueEx(key, name, 0, kind, bytes.fromhex(data) if binary else data)
        if snapshot is not None:
            association._notify_association_changed()
    return saved


@dataclass(frozen=True)
class _FlatPrepared:
    selected: Path
    stage: Path
    snapshot: bytes | None
    record: dict
    reuse: bool = False


def _flat_previous(selected: Path):
    """Recognize an owned flat install or the prior SFE-V4 release layout."""
    _check_regular(selected)
    if not selected.exists():
        return None, None
    if not selected.is_dir():
        raise ValueError('安装位置不是文件夹。')
    receipt = selected / RECEIPT
    _check_regular(receipt)
    if receipt.is_file():
        raw = receipt.read_bytes()
        record = json.loads(raw)
        if record.get('format') != FORMAT or record.get('release') != '.':
            raise ValueError('安装目录记录无效，请选择其他文件夹。')
        return selected, raw
    legacy = selected / STORE
    _check_regular(legacy)
    if (legacy / RECEIPT).is_file():
        return _previous_release(legacy), (legacy / RECEIPT).read_bytes()
    if any(selected.iterdir()):
        raise ValueError('请选择空文件夹，或原有的科研图表提取安装文件夹。')
    return None, None


def _flat_journal(selected: Path) -> Path:
    key = hashlib.sha256(os.path.normcase(str(selected)).encode('utf-8')).hexdigest()[:20]
    return selected.parent / ('.sfe-flat-journal-' + key + '.json')


def _prepare_flat(payload_zip: Path, manifest_path: Path, selected: Path, *, last_location: Path | None = None):
    selected = _install_dir(selected)
    selected.parent.mkdir(parents=True, exist_ok=True)
    previous, snapshot = _flat_previous(selected)
    manifest = json.loads(Path(manifest_path).read_text(encoding='utf-8'))
    if (not isinstance(manifest.get('build_id'), str) or not manifest['build_id'].strip()
            or not re.fullmatch(r'[0-9a-fA-F]{64}', str(manifest.get('sha256')))):
        raise ValueError('离线程序清单无效，请重新取得安装包。')
    stage = selected.parent / ('.sfe-flat-stage-' + uuid.uuid4().hex)
    _check_regular(stage)
    with Path(payload_zip).open('rb') as payload:
        if (os.fstat(payload.fileno()).st_size != manifest['size_bytes'] or
                hashlib.file_digest(payload, 'sha256').hexdigest() != manifest['sha256'].lower()):
            raise ValueError('离线程序包的大小或 SHA256 不符，请重新取得安装包。')
        payload.seek(0)
        record = {'format': FORMAT, 'release': '.', 'build_id': manifest['build_id'],
                  'payload_sha256': manifest['sha256'], 'pixel_regression': manifest.get('pixel_regression')}
        if previous == selected and snapshot and json.loads(snapshot).get('payload_sha256') == manifest['sha256']:
            with zipfile.ZipFile(payload) as archive:
                if _installed_payload_matches(archive, selected):
                    _check_bundle(selected, manifest['build_id'], record['pixel_regression'])
                    return _FlatPrepared(selected, selected, snapshot, record, True)
            payload.seek(0)
        stage.mkdir()
        try:
            with zipfile.ZipFile(payload) as archive:
                _extract(archive, stage, manifest['unpacked_bytes'], lambda _: None)
            _check_bundle(stage, manifest['build_id'], record['pixel_regression'])
            source = previous
            if source is None and last_location and selected != last_location:
                source, _ = _flat_previous(_install_dir(last_location))
            if source:
                with _closed_application(source):
                    _migrate(source, stage)
            (stage / RECEIPT).write_text(json.dumps(record), encoding='utf-8')
        except BaseException:
            _discard_flat_stage(stage, selected)
            raise
    return _FlatPrepared(selected, stage, snapshot, record)


def _discard_flat_stage(stage: Path, selected: Path) -> None:
    _check_regular(stage)
    if stage.parent.resolve() != selected.parent.resolve() or not re.fullmatch(r'\.sfe-flat-stage-[0-9a-f]{32}', stage.name):
        raise ValueError('临时安装目录不安全，未删除。')
    if stage.exists():
        shutil.rmtree(stage)


def _clean_backup(backup: Path, active: Path) -> list[str]:
    from launcher.uninstall_v4 import _safe_file, PROTECTED
    _check_regular(backup)
    if backup.parent.resolve() != active.parent.resolve() or not re.fullmatch(r'\.sfe-flat-previous-[0-9a-f]{32}', backup.name):
        raise ValueError('旧安装目录不安全，未清理。')
    names = json.loads((active / '.sfe-installed-files.json').read_text(encoding='utf-8'))
    legacy = backup / STORE
    _check_regular(legacy)
    if (legacy / RECEIPT).is_file():
        old_record = json.loads((legacy / RECEIPT).read_text(encoding='utf-8'))
        if old_record.get('format') != FORMAT:
            raise ValueError('旧安装记录无效。')
        roots = [p for p in legacy.iterdir() if re.fullmatch(r'release-[0-9a-f]{32}', p.name)]
    elif (backup / RECEIPT).is_file():
        old_record = json.loads((backup / RECEIPT).read_text(encoding='utf-8'))
        if old_record.get('format') != FORMAT or old_record.get('release') != '.':
            raise ValueError('旧安装记录无效。')
        roots = [backup]
    elif not any(backup.iterdir()):
        backup.rmdir()
        return []
    else:
        raise ValueError('旧安装记录缺失，已保留旧目录。')
    warnings = []
    for old in roots:
        try:
            _check_regular(old)
            old_names = dict(names)
            manifest = old / '.sfe-installed-files.json'
            _check_regular(manifest)
            if manifest.is_file():
                extra = json.loads(manifest.read_text(encoding='utf-8'))
                if not isinstance(extra, dict):
                    raise ValueError('旧版文件清单无效。')
                old_names.update(extra)
            paths = []
            for name in old_names:
                path = _safe_file(old, name)
                if (path.suffix.lower() in PROTECTED or name.lower().startswith(('tasks/', 'logs/'))
                        or name.lower() == 'config/user.yaml'):
                    continue
                paths.append(path)
            for path in paths:
                if path.is_file():
                    path.unlink()
            directories = {p for path in paths for p in path.parents if p != old and old in p.parents}
            for directory in sorted(directories, key=lambda p: len(p.parts), reverse=True):
                try:
                    directory.rmdir()
                except OSError:
                    pass
        except (OSError, ValueError, TypeError) as error:
            warnings.append(f'{old}: {error}')
    preserved = active.parent / (active.name + '-旧版保留数据')
    _check_regular(preserved)
    preserved.mkdir(exist_ok=True)
    backup.rename(preserved / backup.name)
    return warnings


def _clean_legacy(legacy: Path, active: Path) -> list[str]:
    """Remove known old binaries without moving the selected installation directory."""
    from launcher.uninstall_v4 import _safe_file, PROTECTED
    _check_regular(legacy)
    if legacy.parent.resolve() != active.resolve() or legacy.name != STORE:
        raise ValueError('旧版安装目录不安全，未清理。')
    record = json.loads((legacy / RECEIPT).read_text(encoding='utf-8'))
    if record.get('format') != FORMAT:
        raise ValueError('旧版安装记录无效。')
    names = json.loads((active / '.sfe-installed-files.json').read_text(encoding='utf-8'))
    if not isinstance(names, dict):
        raise ValueError('新版本文件清单无效。')
    warnings = []
    for old in legacy.iterdir():
        if not re.fullmatch(r'release-[0-9a-f]{32}', old.name):
            continue
        try:
            _check_regular(old)
            old_names = dict(names)
            manifest = old / '.sfe-installed-files.json'
            _check_regular(manifest)
            if manifest.is_file():
                extra = json.loads(manifest.read_text(encoding='utf-8'))
                if not isinstance(extra, dict):
                    raise ValueError('旧版文件清单无效。')
                old_names.update(extra)
            paths = []
            for name in old_names:
                path = _safe_file(old, name)
                if (path.suffix.lower() in PROTECTED or name.lower().startswith(('tasks/', 'logs/'))
                        or name.lower() == 'config/user.yaml'):
                    continue
                paths.append(path)
            for path in paths:
                if path.is_file():
                    path.unlink()
            directories = {p for path in paths for p in path.parents if p != old and old in p.parents}
            for directory in sorted(directories, key=lambda p: len(p.parts), reverse=True):
                try:
                    directory.rmdir()
                except OSError:
                    pass
        except (OSError, ValueError, TypeError) as error:
            warnings.append(f'{old}: {error}')
    preserved = active.parent / (active.name + '-旧版保留数据')
    _check_regular(preserved)
    preserved.mkdir(exist_ok=True)
    legacy.rename(preserved / ('.sfe-legacy-' + uuid.uuid4().hex))
    return warnings


def _recover_flat(selected: Path, register_previous=None, *, discard_stage=False, restore_shell=None) -> None:
    selected = _install_dir(selected)
    journal = _flat_journal(selected)
    _check_regular(journal)
    if not journal.exists():
        return
    entry = json.loads(journal.read_text(encoding='utf-8'))
    token = entry.get('token')
    if not isinstance(token, str) or not re.fullmatch(r'[0-9a-f]{32}', token):
        raise ValueError('安装恢复记录无效，请保留安装目录并联系开发者。')
    stage = selected.parent / ('.sfe-flat-stage-' + token)
    backup = selected.parent / ('.sfe-flat-previous-' + token)
    for path in (selected, stage, backup):
        _check_regular(path)
    new_names, old_names = entry.get('new_names'), entry.get('old_names')
    def safe_names(names):
        return (isinstance(names, list) and len(names) == len(set(names)) and
                all(isinstance(name, str) and name not in ('', '.', '..') and
                    Path(name).name == name and not any(c in name for c in '/\\:') for name in names))
    if not safe_names(new_names) or not safe_names(old_names) or not set(old_names) <= set(new_names):
        raise ValueError('安装恢复记录中的文件名无效，未改动现有文件。')
    if not stage.is_dir() or not backup.is_dir() or not selected.is_dir():
        raise ValueError('安装恢复目录缺失，未改动现有文件。')
    for name in reversed(new_names):
        source, destination = selected / name, stage / name
        _check_regular(source)
        _check_regular(destination)
        if not os.path.lexists(destination) and os.path.lexists(source):
            source.rename(destination)
    for name in old_names:
        source, destination = backup / name, selected / name
        _check_regular(source)
        _check_regular(destination)
        if os.path.lexists(source):
            if os.path.lexists(destination):
                raise ValueError(f'安装恢复文件冲突，未覆盖：{destination}')
            source.rename(destination)
    previous, _ = _flat_previous(selected)
    if 'registration_before' in entry and restore_shell is not None:
        restore_shell(selected / EXE, entry['new_build_id'], entry['registration_before'])
    elif previous and register_previous:
        register_previous(previous / EXE)
    if discard_stage and stage.exists():
        _discard_flat_stage(stage, selected)
    if backup.exists():
        backup.rmdir()
    if not entry.get('had_selected', True) and selected.exists():
        try:
            selected.rmdir()
        except OSError:
            pass
    journal.unlink()


def _activate_flat(prepared: _FlatPrepared, register: Callable[[Path, str], None], *, checkpoint=None):
    selected, stage = prepared.selected, prepared.stage
    previous, snapshot = _flat_previous(selected)
    if snapshot != prepared.snapshot or not (stage / EXE).is_file():
        raise ValueError('安装状态已改变，请重新打开安装器。')
    if verify_stamp(stage / EXE) != prepared.record['pixel_regression']:
        raise ValueError('待切换目录与原离线包的回归核验记录不同。')
    if prepared.reuse:
        register(selected / EXE, prepared.record.get('build_id', 'V4'))
        return selected / EXE, []
    if previous:
        with _closed_application(previous):
            pass
    token = stage.name.removeprefix('.sfe-flat-stage-')
    if not re.fullmatch(r'[0-9a-f]{32}', token) or stage.parent.resolve() != selected.parent.resolve():
        raise ValueError('临时安装目录不安全。')
    backup = selected.parent / ('.sfe-flat-previous-' + token)
    journal = _flat_journal(selected)
    for path in (stage, backup, journal):
        _check_regular(path)
    if backup.exists() or journal.exists():
        raise ValueError('检测到未完成的安装，请重新打开安装器恢复。')
    new_names = sorted((item.name for item in stage.iterdir()), key=lambda n: (n == EXE, n))
    if STORE in new_names:
        raise ValueError('程序包与旧版安装目录冲突，未进行安装。')
    had_selected = selected.exists()
    if not had_selected:
        selected.mkdir()
    old_names = []
    old_owned = set()
    if previous == selected:
        from launcher.uninstall_v4 import MANIFEST
        old_manifest = selected / MANIFEST
        _check_regular(old_manifest)
        entries = json.loads(old_manifest.read_text(encoding='utf-8'))
        if not isinstance(entries, dict):
            raise ValueError('旧版文件清单无效，未进行安装。')
        old_owned = {name.split('/')[0] for name in entries} | {RECEIPT, MANIFEST, 'tasks'}
    for name in new_names:
        destination = selected / name
        _check_regular(destination)
        if os.path.lexists(destination):
            if previous != selected or name not in old_owned:
                raise ValueError(f'安装目录已有同名个人文件，未覆盖：{destination}')
            old_names.append(name)
    entry = {'token': token, 'new_build_id': prepared.record['build_id'], 'had_selected': had_selected,
             'new_names': new_names, 'old_names': old_names}
    if checkpoint is not None:
        entry['registration_before'] = checkpoint(selected / EXE, entry['new_build_id'])
    backup.mkdir()
    journal_tmp = selected.parent / ('.sfe-flat-journal-' + token)
    journal_tmp.write_text(json.dumps(entry), encoding='utf-8')
    journal_tmp.rename(journal)
    try:
        for name in old_names:
            (selected / name).rename(backup / name)
        for name in new_names:
            (stage / name).rename(selected / name)
        register(selected / EXE, prepared.record.get('build_id', 'V4'))
    except BaseException:
        _recover_flat(selected, restore_shell=checkpoint)
        raise
    journal.unlink()
    stage.rmdir()
    try:
        warnings = _clean_backup(backup, selected) if backup.exists() else []
    except (OSError, ValueError, TypeError) as error:
        warnings = [f'旧版保留在 {backup}：{error}']
    legacy = selected / STORE
    if previous and previous != selected and previous.parent == legacy:
        try:
            warnings.extend(_clean_legacy(legacy, selected))
        except (OSError, ValueError, TypeError) as error:
            warnings.append(f'旧版保留在 {legacy}：{error}')
    return selected / EXE, warnings


def _cleanup_old_releases(exe: Path) -> list[str]:
    """After activation, remove only recognized program paths from older owned releases."""
    from launcher.uninstall_v4 import _safe_file, PROTECTED, UNINSTALL_EXE

    current = exe.parent
    store = current.parent
    _check_regular(store)
    _check_regular(current)
    names = json.loads((current / '.sfe-installed-files.json').read_text(encoding='utf-8'))
    if not isinstance(names, dict):
        raise ValueError('新版本文件清单无效，无法清理旧版本。')
    warnings = []
    for old in store.iterdir():
        if old == current or not re.fullmatch(r'release-[0-9a-f]{32}', old.name):
            continue
        try:
            _check_regular(old)
            if not old.is_dir() or not ((old / 'build-info.json').is_file() or
                                        (old / '.sfe-installed-files.json').is_file()):
                raise ValueError('无法确认目录归属')
            with _closed_application(old):
                pass
            paths = []
            for name in names:
                path = _safe_file(old, name)
                if (path.suffix.lower() in PROTECTED or name.lower().startswith(('tasks/', 'logs/'))
                        or name.lower() == 'config/user.yaml'):
                    continue
                paths.append(path)
            for path in paths:
                if path.is_file():
                    path.unlink()
            directories = {parent for path in paths for parent in path.parents
                           if parent != old and old in parent.parents}
            for directory in sorted(directories, key=lambda p: len(p.parts), reverse=True):
                try:
                    directory.rmdir()
                except OSError:
                    pass
            # Keep all unrecognized files, including work and configuration.
        except (OSError, ValueError) as error:
            warnings.append(f'{old}: {error}')
    return warnings


def run_gui() -> int:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    from launcher.register_sfeproj import INSTALLED_NAME, is_installed_sfeproj_default

    root = tk.Tk()
    root.title("科研图表提取 V5 · 离线安装")
    root.minsize(480, 205)
    panel = ttk.Frame(root, padding=24)
    panel.pack(fill="both", expand=True)
    ttk.Label(panel, text="安装科研图表提取 V5",
              font=("Microsoft YaHei UI", 15, "bold")).pack(anchor="w")
    last_location = _default_directory()
    path_var = tk.StringVar(value=str(last_location))
    icon_var = tk.BooleanVar(value=True)
    status = tk.StringVar()
    detail = tk.StringVar()
    entry_row = ttk.Frame(panel)
    entry_row.pack(fill="x", pady=(14, 0))
    ttk.Label(entry_row, text="安装位置").pack(side="left")
    entry = ttk.Entry(entry_row, textvariable=path_var)
    entry.pack(side="left", fill="x", expand=True, padx=8)

    def browse():
        selected = filedialog.askdirectory(parent=root, title="选择安装位置")
        if selected:
            path_var.set(selected)

    browse_btn = ttk.Button(entry_row, text="浏览…", command=browse)
    browse_btn.pack(side="right")
    icon_btn = ttk.Checkbutton(panel, text="创建桌面图标", variable=icon_var)
    icon_btn.pack(anchor="w", pady=(10, 14))
    ttk.Label(panel, textvariable=status, font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w")
    bar = ttk.Progressbar(panel, mode="indeterminate")
    ttk.Label(panel, textvariable=detail, wraplength=540, justify="left").pack(anchor="w", fill="x")
    actions = ttk.Frame(panel)
    actions.pack(side="bottom", fill="x", pady=(15, 0))
    events = queue.Queue()
    busy = False
    prepared = None
    bundle = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))

    def install():
        nonlocal busy
        if busy:
            return
        selected = Path(path_var.get().strip())
        existing = prepared
        with_icon = icon_var.get()
        busy = True
        for control in (entry, browse_btn, icon_btn, install_btn):
            control.configure(state="disabled")
        status.set("正在安装…")
        detail.set("")
        bar.pack(fill="x", before=actions, pady=7)
        bar.start()

        def work():
            try:
                location = _install_dir(selected)
                location.parent.mkdir(parents=True, exist_ok=True)
                with _install_lock(location):
                    from launcher.register_sfeproj import register_sfeproj_association, _registration_lock

                    def register_flat(exe, version):
                        with _desktop_shortcut(exe, with_icon):
                            register_sfeproj_association(str(exe), extra_registration=_uninstall_registration(exe, version))

                    # Old flat transactions have no registry snapshot. Restoring their
                    # original files preserves the existing binding at the same path.
                    with _registration_lock():
                        _recover_flat(location, restore_shell=_registration_checkpoint, discard_stage=existing is None)
                    candidate = existing
                    if candidate is None:
                        candidate = _prepare_flat(bundle / "payload.zip", bundle / "payload.json", location,
                                                  last_location=last_location)
                        events.put(("prepared", candidate))
                    with _registration_lock():
                        final_exe, cleanup_warnings = _activate_flat(candidate, register_flat, checkpoint=_registration_checkpoint)
                    try:
                        active = is_installed_sfeproj_default(final_exe)
                    except OSError:
                        active = False  # Registration succeeded; Windows can be checked again.
                events.put(("done", (active, cleanup_warnings)))
            except Exception as exc:
                events.put(("failed", str(exc)))

        threading.Thread(target=work, daemon=True).start()
        root.after(100, poll)

    def poll():
        nonlocal busy, prepared
        while not events.empty():
            kind, value = events.get_nowait()
            if kind == "prepared":
                prepared = value
            elif kind in ("failed", "done"):
                bar.stop()
                bar.pack_forget()
                busy = False
                if kind == "done":
                    active, cleanup_warnings = value
                    entry_row.pack_forget()
                    icon_btn.pack_forget()
                    status.set("安装完成")
                    detail.set(("" if active else f"如工程仍由旧版打开，右键工程选「打开方式」，选择「{INSTALLED_NAME}」并设为默认。") +
                               ("\n部分旧文件未能清理：" + '；'.join(cleanup_warnings) if cleanup_warnings else ""))
                    install_btn.configure(text="完成", state="normal", command=root.destroy)
                    install_btn.focus_set()
                else:
                    status.set("新版本尚未启用" if prepared else "安装未完成")
                    detail.set(value)
                    for control in (install_btn, icon_btn):
                        control.configure(state="normal")
                    if prepared:
                        install_btn.configure(text="重试")
                    else:
                        entry.configure(state="normal")
                        browse_btn.configure(state="normal")
                return
        root.after(100, poll)

    def close():
        if busy:
            messagebox.showinfo("安装正在进行", "请等待当前步骤完成后关闭。", parent=root)
        else:
            root.destroy()

    install_btn = ttk.Button(actions, text="确定安装", command=install)
    install_btn.pack(side="right")
    root.protocol("WM_DELETE_WINDOW", close)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_gui())
