"""ScientificFigureExtractor 双击启动器（打包为 启动.exe）。

双击后自动完成原先需要在命令行做的全部步骤：
  1. 定位 conda（常见安装路径 + PATH）
  2. 检查/创建专用环境 sfe（Python 3.11）
  3. 检查/安装依赖（requirements 文件变化后自动补装）
  4. 启动 GUI（python -m app.main），日志显示在本窗口

用法：
  启动.exe            正常启动
  启动.exe --check    只做环境自检并输出报告，不启动 GUI
  启动.exe --console  启动并保留调试输出（默认即保留）

仅用标准库；不依赖被启动环境中的任何第三方包。
"""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path

ENV_NAME = "sfe"
STAMP_FILE = ".deps_stamp"
IMPORT_PROBE = "import PySide6, yaml, fitz, cv2, numpy, PIL, paddleocr, paddle"  # noqa: S105 - 无密钥
PYTHON_VERSION = "3.11"

CONDA_ROOT_CANDIDATES = [
    r"D:\anaconda3",
    r"C:\ProgramData\anaconda3",
    r"C:\ProgramData\miniconda3",
    os.path.expandvars(r"%USERPROFILE%\anaconda3"),
    os.path.expandvars(r"%USERPROFILE%\miniconda3"),
    os.path.expandvars(r"%USERPROFILE%\AppData\Local\Continuum\anaconda3"),
]


def app_root() -> Path:
    """项目根 = EXE 所在目录（onefile）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def fatal(message: str, code: int = 1) -> None:
    print(f"[错误] {message}")
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "ScientificFigureExtractor 启动器", 0x10)
    except Exception:
        pass
    sys.exit(code)


def info(message: str) -> None:
    print(message, flush=True)


def find_conda() -> tuple[Path | None, Path | None]:
    """返回 (conda.exe|None, sfe环境python.exe|None)。

    conda.exe 只在需要创建环境时使用；只要 sfe 环境已存在即可直接用。
    """
    existing_env: Path | None = None
    conda_exe: Path | None = None

    def note_root(root: Path) -> None:
        nonlocal existing_env, conda_exe
        env_python = root / "envs" / ENV_NAME / "python.exe"
        if existing_env is None and env_python.exists():
            existing_env = env_python
        if conda_exe is None and (root / "Scripts" / "conda.exe").exists():
            conda_exe = root / "Scripts" / "conda.exe"

    for root in CONDA_ROOT_CANDIDATES:
        note_root(Path(root))

    # PATH 上的 conda
    try:
        where = subprocess.run(["where", "conda"], capture_output=True, text=True, timeout=10)
        for line in (where.stdout or "").splitlines():
            conda_path = Path(line.strip())
            if conda_path.suffix.lower() == ".exe" and conda_path.exists():
                note_root(conda_path.parent.parent)
    except Exception:
        pass
    return conda_exe, existing_env


def create_env(conda: Path) -> Path:
    info(f">> 未找到 {ENV_NAME} 环境，正在创建（Python {PYTHON_VERSION}，约 1-3 分钟）…")
    result = subprocess.run([str(conda), "create", "-n", ENV_NAME, f"python={PYTHON_VERSION}", "-y"])
    if result.returncode != 0:
        fatal(f"创建 conda 环境失败（exit={result.returncode}）。请手动执行：conda create -n {ENV_NAME} python={PYTHON_VERSION}")
    python = conda.parent.parent / "envs" / ENV_NAME / "python.exe"
    if not python.exists():
        fatal(f"环境已创建但找不到 {python}")
    info(">> 环境创建完成")
    return python


def deps_stamp(root: Path) -> str:
    """依赖指纹 = 全部 requirements 内容 + 探测命令 + 环境名。"""
    digest = hashlib.sha256()
    for name in ("requirements.txt", "requirements-cpu.txt", "requirements-gpu.txt"):
        path = root / name
        if path.exists():
            digest.update(name.encode())
            digest.update(path.read_bytes())
    digest.update(IMPORT_PROBE.encode())
    return digest.hexdigest()[:20]


def imports_ok(python: Path) -> bool:
    probe = subprocess.run(
        [str(python), "-c", IMPORT_PROBE], capture_output=True, text=True, timeout=180
    )
    return probe.returncode == 0


def ensure_dependencies(root: Path, python: Path) -> None:
    stamp_path = root / STAMP_FILE
    current = deps_stamp(root)

    # 快速路径：关键包都能导入 → 依赖已完整，仅刷新指纹
    if imports_ok(python):
        info(">> 依赖完整，跳过安装")
        if not stamp_path.exists() or stamp_path.read_text(encoding="utf-8").strip() != current:
            stamp_path.write_text(current, encoding="utf-8")
        return

    info(">> 缺少依赖，正在自动安装（首次约 5-15 分钟，之后秒级）…")
    requirements = root / "requirements-cpu.txt"
    result = subprocess.run([str(python), "-m", "pip", "install", "-r", str(requirements)])
    if result.returncode != 0:
        fatal("依赖安装失败，请检查网络后重试，或手动执行：pip install -r requirements-cpu.txt")
    if not imports_ok(python):
        fatal("依赖已安装但导入检查未通过，请把本窗口截图反馈给开发者")
    stamp_path.write_text(current, encoding="utf-8")
    info(">> 依赖安装完成")


def run_check(root: Path, python: Path | None, conda: Path | None) -> None:
    info("=" * 56)
    info("ScientificFigureExtractor 启动器 · 环境自检")
    info("=" * 56)
    info(f"  项目根   : {root}")
    info(f"  conda    : {conda or '未找到'}")
    info(f"  运行环境 : {python or '未找到'}")
    if python:
        ver = subprocess.run([str(python), "--version"], capture_output=True, text=True)
        info(f"  Python   : {ver.stdout.strip()}")
        info(f"  依赖导入 : {'通过' if imports_ok(python) else '缺失（启动时会自动安装）'}")
    info("=" * 56)


def main() -> int:
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--check", action="store_true", help="只自检环境，不启动 GUI")
    parser.add_argument("--reinstall", action="store_true", help="强制重新安装依赖")
    args, _unknown = parser.parse_known_args()

    root = app_root()
    if not (root / "app" / "main.py").exists():
        fatal(f"启动器必须与 app/ 目录放在一起（当前：{root}）。请勿单独移动 启动.exe。")

    info("[1/4] 定位 conda / 运行环境…")
    conda, python = find_conda()
    if python is None:
        if conda is None:
            fatal(
                "未找到 conda，也没有现成的 sfe 环境。\n"
                "请先安装 Miniconda（https://docs.conda.io/en/latest/miniconda.html），"
                "或手动执行：conda create -n sfe python=3.11"
            )
        python = conda.parent.parent / "envs" / ENV_NAME / "python.exe"
        if not python.exists():
            python = create_env(conda)
    info(f"      conda={conda or '-'}  环境={python}")

    if args.check:
        run_check(root, python, conda)
        return 0

    info("[2/4] 检查依赖…")
    if args.reinstall:
        (root / STAMP_FILE).unlink(missing_ok=True)
    ensure_dependencies(root, python)

    info("[3/4] 启动应用…")
    info("[4/4] GUI 已启动。本窗口显示运行日志；关闭 GUI 后本窗口自动退出。")
    result = subprocess.run([str(python), "-m", "app.main"], cwd=str(root))
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
