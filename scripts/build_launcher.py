"""打包双击启动器 启动.exe（onefile，仅标准库，体积小启动快）。

用法：python scripts/build_launcher.py
产物：项目根目录 启动.exe
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    argv = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onefile",
        "--console",
        "--name", "启动",
        "--distpath", str(ROOT),
        "--workpath", str(ROOT / "build" / "launcher"),
        "--specpath", str(ROOT / "build" / "launcher"),
        str(ROOT / "launcher" / "bootstrap.py"),
    ]
    print(">>", " ".join(argv))
    return subprocess.run(argv, cwd=ROOT).returncode


if __name__ == "__main__":
    raise SystemExit(main())
