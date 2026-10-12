"""ScientificFigureExtractor 在线安装器（打包为 SFE安装器.exe，windowed 无控制台）。

双击后的完整流程（图形进度条，全程无命令行）：
  1. 查询 GitHub 私有仓库最新 release（token 由构建脚本注入）
  2. 下载程序包 zip（显示百分比 / 已下载量 / 速度）
  3. SHA256 校验（不符自动整包重试）
  4. 解压安装到 %LOCALAPPDATA%\\ScientificFigureExtractor（免管理员）
     —— 升级时保留旧版 config\\user.yaml（用户 LLM Key 等不丢）
  5. 创建桌面 + 开始菜单快捷方式
  6. 完成页一键启动主程序（首次启动由主程序自动联网初始化 OCR 模型）

仅标准库；token 来自 launcher/_installer_secret.py（构建时生成、不入仓库）。
本地自测私网源：设 SFE_INSTALLER_ALLOW_PRIVATE_HOST=1 可豁免 host 校验。
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlparse

try:  # 构建时生成；缺失时直接弹窗提示而非崩溃
    from launcher._installer_secret import GITHUB_TOKEN
except ImportError:  # 直接跑源码（开发态）
    GITHUB_TOKEN = ""

REPO_API = "https://api.github.com/repos/oniking099/ScientificFigureExtractor"
APP_DIR_NAME = "ScientificFigureExtractor"
MANIFEST_ASSET = "release-manifest.json"
VERSION_FILE = "version.txt"
HTTP_TIMEOUT = 60
DOWNLOAD_RETRIES = 3
UA = "SFE-installer/1.0"
# 发布包名白名单（release_pack.py 生成的固定格式，防 manifest 篡改注入路径）
ZIP_NAME_RE = re.compile(r"^SFE-full-[A-Za-z0-9._-]+\.zip$")

LOG_DIR = Path(tempfile.gettempdir()) / "SFE-installer"
LOG_PATH = LOG_DIR / "installer.log"
# 实际安装位置记录（跨会话记忆：升级时预填 + 启动/版本检测用）
LOCATION_FILE = Path(os.environ.get("APPDATA", "")) / "SFE-installer" / "location.txt"

# 固定内容的快捷方式生成脚本（参数经 argv 传入，不经命令字符串）
_MKLNK_PS1 = """param($Lnk, $Target, $WorkDir)
$ws = New-Object -ComObject WScript.Shell
$s = $ws.CreateShortcut($Lnk)
$s.TargetPath = $Target
$s.WorkingDirectory = $WorkDir
$s.Save()
"""


def log(message: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}"
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def install_root() -> Path:
    """默认安装目录（%LOCALAPPDATA% 下固定位置）；环境异常时拒绝而非写向别处。"""
    root = Path(os.environ["LOCALAPPDATA"]) / APP_DIR_NAME
    home = Path.home().resolve()
    resolved = root.resolve()
    if home != resolved and home not in resolved.parents:
        raise RuntimeError("LOCALAPPDATA 环境异常，安装目录越界，拒绝继续")
    return root


def read_install_location() -> Path:
    """实际安装位置：记录文件优先（用户上次选择），回落默认路径。"""
    try:
        if LOCATION_FILE.is_file():
            loc = Path(LOCATION_FILE.read_text(encoding="utf-8").strip())
            if (loc / "ScientificFigureExtractor.exe").is_file():
                return loc
    except OSError:
        pass
    return install_root()


def _save_install_location(loc: Path) -> None:
    try:
        LOCATION_FILE.parent.mkdir(parents=True, exist_ok=True)
        LOCATION_FILE.write_text(str(loc), encoding="utf-8")
    except OSError:
        pass


def _assert_writable_parent(target: Path) -> None:
    """安装位置防御：系统关键目录拒绝 + 父目录可写检查（Program Files 等
    需管理员权限的位置给出说人话提示）。盘根只禁"装在根上"，不禁整盘。"""
    t = str(target.resolve()).lower().rstrip("\\/")
    anchor = str(target.resolve().anchor).lower().rstrip("\\/")  # 如 c:
    if t == anchor:  # 装在盘根（如 C:\SFE 的父级是根时仍允许，直接 C:\ 不允许）
        raise RuntimeError("不允许直接安装到盘根，请选一个子文件夹（如 D:\\软件\\SFE）。")
    prefix_forbidden = [
        str(Path(os.environ.get("SystemRoot", r"C:\Windows")).resolve()).lower(),
        str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")).resolve()).lower(),
    ]
    for f in prefix_forbidden:
        f = f.rstrip("\\/")
        if t.startswith(f + "\\"):
            raise RuntimeError(
                f"不允许安装到系统目录：{f}\n"
                f"请换一个位置（如 D:\\软件\\SFE）。")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        probe = target.parent / ".sfe_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise RuntimeError(
            f"安装位置不可写（可能需要管理员权限）：{target}\n"
            f"请换一个位置后重试。({exc})") from exc


# ---------------------------------------------------------------- host 安全校验
def assert_safe_url(url: str) -> None:
    """请求前校验：仅 http/https；拒绝 localhost/环回/私有/保留地址。"""
    if os.environ.get("SFE_INSTALLER_ALLOW_PRIVATE_HOST") == "1":
        return
    if any(ord(ch) < 0x20 or ch == "\x7f" for ch in url):
        raise ValueError("URL 含控制字符")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"不支持的协议: {parsed.scheme}")
    host = (parsed.hostname or "").strip("[]").lower()
    if not host:
        raise ValueError("URL 缺少主机名")
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        raise ValueError(f"禁止访问本机地址: {host}")
    try:  # 字面 IP 严格校验；域名交由 DNS 场景（GitHub/CDN）正常解析
        ip = ipaddress.ip_address(host)
    except ValueError:
        return
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified or ip.is_multicast:
        raise ValueError(f"禁止访问内网/保留地址: {host}")


class _StripAuthRedirect(urllib.request.HTTPRedirectHandler):
    """GitHub asset 下载 302 跳到 S3 预签名 URL——携带外来 Authorization 会被拒。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        assert_safe_url(newurl)
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            new_req.headers.pop("Authorization", None)
            new_req.unredirected_hdrs.pop("Authorization", None)
        return new_req


_OPENER = urllib.request.build_opener(_StripAuthRedirect)


def http_get_json(url: str) -> dict:
    assert_safe_url(url)
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "User-Agent": UA,
        "Accept": "application/vnd.github+json",
    })
    with _OPENER.open(req, timeout=HTTP_TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def download_asset(url: str, dest: Path, progress, stop_check, total_hint: int = 0) -> None:
    """流式下载 release asset（API 端点 + 302 预签名直链），progress(done_bytes, total, speed)。"""
    assert_safe_url(url)
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "User-Agent": UA,
        "Accept": "application/octet-stream",
    })
    with _OPENER.open(req, timeout=HTTP_TIMEOUT) as resp, dest.open("wb") as fh:
        total = int(resp.headers.get("Content-Length") or total_hint)
        done = 0
        window_start, window_bytes = time.monotonic(), 0
        while True:
            if stop_check():
                raise _Cancelled()
            chunk = resp.read(1 << 16)
            if not chunk:
                break
            fh.write(chunk)
            done += len(chunk)
            window_bytes += len(chunk)
            now = time.monotonic()
            if now - window_start >= 0.5:  # 0.5s 滑动窗口估速
                speed = window_bytes / (now - window_start)
                progress(done, total, speed)
                window_start, window_bytes = now, 0
        progress(done, total or done, 0.0)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


class _Cancelled(Exception):
    pass


# ---------------------------------------------------------------- 安装动作（工作线程）
class Installer(threading.Thread):
    def __init__(self, events: "queue.Queue[tuple]", stop_flag: threading.Event,
                 install_dir: Path) -> None:
        super().__init__(daemon=True)
        self.events = events
        self.stop_flag = stop_flag
        self.install_dir = install_dir

    def _stage(self, text: str) -> None:
        self.events.put(("stage", text))

    def _detail(self, text: str) -> None:
        self.events.put(("detail", text))

    def _stopped(self) -> bool:
        return self.stop_flag.is_set()

    def run(self) -> None:
        try:
            self._run()
            self.events.put(("done", None))
        except _Cancelled:
            self.events.put(("cancelled", None))
        except Exception as exc:  # 全部异常落日志 + 弹窗
            log("FATAL " + traceback.format_exc())
            self.events.put(("error", f"{exc}\n\n详细日志：{LOG_PATH}"))

    def _run(self) -> None:
        root_dir = self.install_dir
        if str(root_dir).strip() == "":
            raise RuntimeError("安装位置不能为空，请填写或浏览选择")
        root_dir = root_dir.resolve()

        self._stage("正在检查最新版本…")
        release = http_get_json(f"{REPO_API}/releases/latest")
        tag = str(release.get("tag_name", ""))
        if not re.fullmatch(r"v[0-9][A-Za-z0-9.-]*", tag):
            raise RuntimeError(f"版本号异常: {tag!r}，请重新发布")
        assets = {a["name"]: a for a in release.get("assets", [])}
        if MANIFEST_ASSET not in assets:
            raise RuntimeError(f"最新版本 {tag} 缺少 {MANIFEST_ASSET}，请重新发布")
        self._detail(f"最新版本 {tag}")

        manifest_bytes = self._download_to_temp(assets[MANIFEST_ASSET]["url"], "manifest")
        manifest = json.loads(manifest_bytes.read_text(encoding="utf-8"))
        zip_name = str(manifest["zip_name"])
        if not ZIP_NAME_RE.match(zip_name):
            raise RuntimeError(f"manifest 包名非法: {zip_name!r}")
        if zip_name not in assets:
            raise RuntimeError(f"发布缺少程序包 {zip_name}")
        expect_sha = str(manifest["sha256"]).lower()
        if not re.fullmatch(r"[0-9a-f]{64}", expect_sha):
            raise RuntimeError("manifest 校验值格式非法")
        expect_size = int(manifest.get("size_bytes") or assets[zip_name].get("size") or 0)

        # 已是最新 → 通知 UI 直接给"启动"选项
        current = self._installed_version(root_dir)
        if current == tag:
            self.events.put(("uptodate", tag))
            return
        # 安装位置合法性（用户可自选路径）：越权位置（系统目录）拒绝
        _assert_writable_parent(root_dir)

        tmp_dir = Path(tempfile.mkdtemp(prefix="SFE-setup-"))
        zip_path = tmp_dir / zip_name
        try:
            self._stage(f"正在下载程序文件（约 {expect_size / (1 << 20):.0f} MB）…")
            last_error: Exception | None = None
            for attempt in range(1, DOWNLOAD_RETRIES + 1):
                if self._stopped():
                    raise _Cancelled()
                try:
                    download_asset(
                        assets[zip_name]["url"], zip_path,
                        self._on_progress, self._stopped, expect_size,
                    )
                    break
                except _Cancelled:
                    raise
                except Exception as exc:
                    last_error = exc
                    log(f"下载第 {attempt} 次失败: {exc}")
                    self._detail(f"下载中断，正在重试（{attempt}/{DOWNLOAD_RETRIES}）…")
            else:
                raise RuntimeError(f"下载失败（已重试 {DOWNLOAD_RETRIES} 次）：{last_error}")

            self._stage("正在校验文件完整性…")
            actual = sha256_of(zip_path)
            if actual != expect_sha:
                raise RuntimeError("文件校验不一致（可能下载损坏），请重新运行安装器")
            log(f"sha256 校验通过 {actual[:12]}…")

            self._stage("正在安装…（保留用户配置）")
            self._install(zip_path, root_dir)
            self._make_shortcuts(root_dir)
            (root_dir / VERSION_FILE).write_text(tag, encoding="utf-8")
            _save_install_location(root_dir)
            log(f"安装完成 {tag} -> {root_dir}")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            try:
                manifest_bytes.unlink(missing_ok=True)
            except OSError:  # 清理失败不影响安装结果
                pass

    def _download_to_temp(self, asset_url: str, suffix: str) -> Path:
        fd, name = tempfile.mkstemp(prefix=f"sfe-{suffix}-", suffix=".json")
        os.close(fd)  # Windows：未关句柄会锁文件，后续清理抛 PermissionError
        tmp = Path(name)
        download_asset(asset_url, tmp, lambda *a: None, self._stopped)
        return tmp

    def _on_progress(self, done: int, total: int, speed: float) -> None:
        if self._stopped():
            raise _Cancelled()
        self.events.put(("progress", (done, total, speed)))

    def _installed_version(self, root_dir: Path) -> str:
        try:
            return (root_dir / VERSION_FILE).read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    @staticmethod
    def _check_zip_members(zip_path: Path) -> None:
        """zip-slip 防护：成员名禁止绝对路径、盘符、.. 上跳。"""
        with zipfile.ZipFile(zip_path) as zf:
            for member in zf.namelist():
                normalized = member.replace("\\", "/")
                parts = normalized.split("/")
                if normalized.startswith("/") or ".." in parts or ":" in member:
                    raise RuntimeError(f"程序包含非法路径: {member}")

    def _install(self, zip_path: Path, root_dir: Path) -> None:
        staging = root_dir.parent / f"{APP_DIR_NAME}-staging"
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        self._check_zip_members(zip_path)
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(staging)
        staged_app = staging / APP_DIR_NAME
        if not (staged_app / "ScientificFigureExtractor.exe").exists():
            raise RuntimeError("程序包结构异常（缺少主程序），请重新发布")

        # 升级保留用户配置（LLM Key 等）：路径为固定字面量
        keep_src = root_dir / "config" / "user.yaml"
        saved_user_yaml = keep_src.read_bytes() if keep_src.exists() else None

        if root_dir.exists():
            shutil.rmtree(root_dir)  # 旧版占用时抛错 → 提示关闭程序后重试
        shutil.move(str(staged_app), str(root_dir))
        shutil.rmtree(staging, ignore_errors=True)

        if saved_user_yaml is not None:
            keep_dst = root_dir / "config" / "user.yaml"
            keep_dst.parent.mkdir(parents=True, exist_ok=True)
            keep_dst.write_bytes(saved_user_yaml)

    def _make_shortcuts(self, root_dir: Path) -> None:
        target = root_dir / "ScientificFigureExtractor.exe"
        desktop = Path(os.environ["USERPROFILE"]) / "Desktop"
        start_menu = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs"
        for lnk_path in (desktop / "科研图表提取.lnk", start_menu / "科研图表提取.lnk"):
            try:
                self._create_shortcut(target, lnk_path)
            except Exception as exc:
                log(f"快捷方式创建失败 {lnk_path}: {exc}")

    @staticmethod
    def _create_shortcut(target: Path, lnk_path: Path) -> None:
        # 固定内容 .ps1 + -File 调用：路径只经 argv 传递，不进入命令字符串
        ps1 = LOG_DIR / "mklnk.ps1"
        ps1.parent.mkdir(parents=True, exist_ok=True)
        ps1.write_text(_MKLNK_PS1, encoding="utf-8")
        result = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(ps1), str(lnk_path), str(target), str(target.parent)],
            capture_output=True, timeout=30,
        )
        if result.returncode != 0:
            log(f"快捷方式 ps1 失败: {result.stderr.decode('gbk', errors='ignore')}")


# ---------------------------------------------------------------- UI（主线程）
def mb_to_str(num: float) -> str:
    return f"{num / (1 << 20):.1f} MB"


def run_gui() -> int:
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # 高 DPI 清晰
    except Exception:
        pass
    import tkinter as tk
    from tkinter import messagebox, ttk

    events: "queue.Queue[tuple]" = queue.Queue()
    stop_flag = threading.Event()
    worker: Installer | None = None

    root = tk.Tk()
    root.title("ScientificFigureExtractor 安装")
    root.minsize(620, 380)
    root.geometry("680x420")
    root.resizable(True, True)
    # 居中显示（更新几何后再算）
    root.update_idletasks()
    _cx = (root.winfo_screenwidth() - root.winfo_reqwidth()) // 2
    _cy = (root.winfo_screenheight() - root.winfo_reqheight()) // 2
    root.geometry(f"+{max(_cx, 0)}+{max(_cy, 0)}")

    frame = ttk.Frame(root, padding=24)
    frame.pack(fill="both", expand=True)

    ttk.Label(frame, text="科研图表提取软件 · 在线安装",
              font=("Microsoft YaHei UI", 13, "bold")).pack(anchor="w")
    ttk.Label(frame, text="安装位置可自行选择（程序自带运行环境，无需另装 Python）",
              font=("Microsoft YaHei UI", 9)).pack(anchor="w", pady=(2, 10))

    # 安装位置行：默认上次位置/LOCALAPPDATA，可浏览更换
    path_row = ttk.Frame(frame)
    path_row.pack(fill="x", pady=(0, 14))
    ttk.Label(path_row, text="安装位置：").pack(side="left")
    try:
        _default_dir = read_install_location()
    except Exception:
        _default_dir = install_root()
    path_var = tk.StringVar(value=str(_default_dir))
    path_entry = ttk.Entry(path_row, textvariable=path_var)
    path_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

    def _browse() -> None:
        from tkinter import filedialog

        chosen = filedialog.askdirectory(parent=root, title="选择安装位置",
                                         initialdir=path_var.get() or "/")
        if chosen:
            path_var.set(chosen)

    ttk.Button(path_row, text="浏览…", command=_browse).pack(side="left")

    stage_var = tk.StringVar(value="准备中…")
    detail_var = tk.StringVar(value="")
    ttk.Label(frame, textvariable=stage_var, font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w")
    ttk.Label(frame, textvariable=detail_var, font=("Microsoft YaHei UI", 9)).pack(anchor="w", pady=(4, 10))

    bar = ttk.Progressbar(frame, maximum=1000)
    bar.pack(fill="x")
    pct_var = tk.StringVar(value="")
    ttk.Label(frame, textvariable=pct_var, anchor="e").pack(fill="x", pady=(2, 8))

    action_row = ttk.Frame(frame)
    action_row.pack(side="bottom", anchor="e", fill="x")

    def start_worker() -> None:
        nonlocal worker
        try:
            chosen = Path(path_var.get().strip())
        except Exception:
            messagebox.showerror("安装位置无效", "安装位置路径无法解析，请重新填写。")
            return
        worker = Installer(events, stop_flag, chosen)
        worker.start()

    def launch_app() -> None:
        # 目标路径来自记录的实际安装位置（回退默认）；os.startfile 等同双击
        try:
            exe = read_install_location() / "ScientificFigureExtractor.exe"
        except Exception:
            exe = install_root() / "ScientificFigureExtractor.exe"
        if not exe.is_file():
            messagebox.showerror("启动失败", f"未找到主程序：\n{exe}")
            return
        os.startfile(str(exe))  # noqa: S606 - 固定安装路径
        root.destroy()

    def finish_ui(tag_text: str, allow_reinstall: bool) -> None:
        for child in action_row.winfo_children():
            child.destroy()
        run_btn = ttk.Button(action_row, text="立即启动", command=launch_app)
        run_btn.pack(side="left", padx=(0, 8))
        if allow_reinstall:
            ttk.Button(action_row, text="重新安装", command=root.destroy).pack(side="left")
        close_btn = ttk.Button(action_row, text="完成", command=root.destroy)
        close_btn.pack(side="left")
        run_btn.focus_set()

    def poll() -> None:
        try:
            while True:
                kind, payload = events.get_nowait()
                if kind == "stage":
                    stage_var.set(payload)
                    detail_var.set("")
                    bar["value"] = 0
                    pct_var.set("")
                elif kind == "detail":
                    detail_var.set(payload)
                elif kind == "progress":
                    done, total, speed = payload
                    if total > 0:
                        bar["value"] = int(done / total * 1000)
                        pct_var.set(f"{mb_to_str(done)} / {mb_to_str(total)}"
                                    + (f"（{speed / (1 << 20):.1f} MB/s）" if speed else ""))
                    else:
                        pct_var.set(mb_to_str(done))
                elif kind == "uptodate":
                    stage_var.set(f"已是最新版本 {payload}，无需重新安装")
                    detail_var.set("首次启动会自动联网初始化 OCR 模型（约 1-2 分钟）")
                    finish_ui(payload, allow_reinstall=True)
                elif kind == "done":
                    stage_var.set("安装完成")
                    detail_var.set("首次启动会自动联网初始化 OCR 模型（约 1-2 分钟）")
                    finish_ui("latest", allow_reinstall=False)
                elif kind == "cancelled":
                    root.destroy()
                    return
                elif kind == "error":
                    log(f"UI error: {payload}")
                    messagebox.showerror("安装失败", payload)
                    root.destroy()
                    return
        except queue.Empty:
            pass
        root.after(120, poll)

    ttk.Button(action_row, text="取消", command=lambda: stop_flag.set()).pack(side="right")
    root.protocol("WM_DELETE_WINDOW", lambda: (stop_flag.set(), root.after(200, root.destroy)))
    root.after(120, poll)

    if not GITHUB_TOKEN:
        messagebox.showerror(
            "安装器异常",
            "本安装器未内嵌发布凭证（token），\n请联系提供者重新打包。\n\n详细日志：" + str(LOG_PATH),
        )
        return 1
    start_worker()
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_gui())
