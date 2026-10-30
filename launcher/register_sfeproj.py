"""Register installed file support explicitly; Windows owns user defaults."""
from __future__ import annotations

import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_NAME = "ScientificFigureExtractor"
EXT_KEY = r"Software\Classes\.sfeproj"
PROG_KEY = r"Software\Classes\sfeprojfile"
CAPABILITIES_KEY = r"Software\ScientificFigureExtractor\Capabilities"


def installed_executable() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable)
    return ROOT / "dist" / "v4_review_ocr" / APP_NAME / f"{APP_NAME}.exe"


def association_command(exe_path: str | None = None) -> str:
    executable = str(exe_path or installed_executable())
    if '"' in executable:
        raise ValueError("程序路径不能包含双引号")
    return f'"{executable}" "%1"'


def register_sfeproj_association(exe_path: str | None = None,
                                  dry_run: bool = False) -> dict:
    executable = str(exe_path or installed_executable())
    command = association_command(executable)
    plan = {
        rf"{EXT_KEY}\OpenWithProgids": {"sfeprojfile": ""},
        PROG_KEY: {"(Default)": "科研图表提取工程"},
        rf"{PROG_KEY}\DefaultIcon": {"(Default)": f'"{executable}",0'},
        rf"{PROG_KEY}\shell\open\command": {"(Default)": command},
        rf"{PROG_KEY}\Application": {"ApplicationName": "科研图表提取", "ApplicationIcon": f'"{executable}",0'},
        rf"Software\Classes\Applications\{APP_NAME}.exe\SupportedTypes": {".sfeproj": ""},
        rf"Software\Classes\Applications\{APP_NAME}.exe\shell\open\command": {"(Default)": command},
        CAPABILITIES_KEY: {
            "ApplicationName": "科研图表提取",
            "ApplicationDescription": "打开包含原文、定标、取点与人工修改的科研图表工程",
            "ApplicationIcon": f'"{executable}",0',
        },
        rf"{CAPABILITIES_KEY}\FileAssociations": {".sfeproj": "sfeprojfile"},
        r"Software\RegisteredApplications": {APP_NAME: CAPABILITIES_KEY},
    }
    if dry_run:
        return plan
    path = Path(executable)
    if not path.is_absolute() or path.suffix.lower() != ".exe" or not path.is_file():
        raise ValueError(f"请指定已安装的 EXE 完整路径：{executable}")
    import winreg
    import ctypes

    try:
        for key, values in plan.items():
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as handle:
                for name, value in values.items():
                    winreg.SetValueEx(handle, "" if name == "(Default)" else name,
                                     0, winreg.REG_SZ, value)
        # Notify advertised support, without writing the user's default choice.
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)
    except OSError:
        logging.getLogger(__name__).exception("工程文件支持注册失败")
        raise
    return plan


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="注册已安装软件的 .sfeproj 支持（不修改用户默认选择）")
    parser.add_argument("--exe", default=None, help="现有已安装 EXE 的完整路径")
    parser.add_argument("--dry-run", action="store_true", help="仅显示注册内容")
    args = parser.parse_args()
    try:
        result = register_sfeproj_association(args.exe, dry_run=args.dry_run)
    except (OSError, ValueError) as error:
        print(f"注册失败：{error}", file=sys.stderr)
        raise SystemExit(1)
    for key, values in result.items():
        print(f"[{key}] {values}")
    if not args.dry_run:
        print("文件支持已登记；若默认程序未选中，请在 Windows 默认应用中选择科研图表提取。双击结果需另行核验。")
