"""【V4 批次5 / Phase4】HKCU 文件关联：.sfeproj 双击直达本软件。

Windows 用户级注册（HKCU\Software\Classes——无需管理员权限）：
  .sfeproj            → (默认) = sfeprojfile
  sfeprojfile\shell\open\command → "<exe>" "%1"

开发环境：exe 路径自动解析为"当前解释器 -m app.main"包装的命令。
dry_run=True 只返回将要写入的键值（测试/检查用，不写注册表）；幂等可重复。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

EXT_KEY = r"Software\Classes\.sfeproj"
PROG_KEY = r"Software\Classes\sfeprojfile"


def association_command(exe_path: str | None = None) -> str:
    """构造 shell\open\command 的值。exe_path 为空时按开发环境推导。"""
    if exe_path:
        return f'"{exe_path}" "%1"'
    py = Path(sys.executable).as_posix()
    root = ROOT.as_posix()
    return f'"{py}" -c "import sys; sys.path.insert(0, \'{root}\'); ' \
           f'from app.main import main; sys.exit(main([r\'%1\']))"'


def register_sfeproj_association(exe_path: str | None = None,
                                  dry_run: bool = False) -> dict:
    """注册 .sfeproj 关联。返回将要/已经写入的键值映射（幂等）。"""
    plan = {
        EXT_KEY: {"(Default)": "sfeprojfile"},
        rf"{PROG_KEY}": {"(Default)": "科研图表提取工程"},
        rf"{PROG_KEY}\DefaultIcon": {"(Default)": f'"{exe_path or sys.executable}",0'},
        rf"{PROG_KEY}\shell\open\command": {"(Default)": association_command(exe_path)},
    }
    if dry_run:
        return plan
    try:
        import winreg
    except ImportError:
        return {"error": "非 Windows 环境，注册跳过"}
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, EXT_KEY) as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "sfeprojfile")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, PROG_KEY) as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "科研图表提取工程")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                          rf"{PROG_KEY}\DefaultIcon") as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ,
                          f'"{exe_path or sys.executable}",0')
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                          rf"{PROG_KEY}\shell\open\command") as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, association_command(exe_path))
    return plan


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="注册 .sfeproj 双击关联（HKCU 用户级）")
    ap.add_argument("--exe", default=None, help="打包后的 exe 路径（缺省=当前开发环境）")
    ap.add_argument("--dry-run", action="store_true", help="只打印将写入的键值")
    args = ap.parse_args()
    result = register_sfeproj_association(args.exe, dry_run=args.dry_run)
    for key, values in result.items():
        print(f"[{key}]")
        for name, value in values.items():
            print(f"  {name} = {value}")
