"""PyInstaller 完整打包（Phase 16，第五十一节）。

onedir 模式；产物 dist/ScientificFigureExtractor/ScientificFigureExtractor.exe
用法：python scripts/build_exe.py               # 控制台版（开发调试，显示运行日志）
      python scripts/build_exe.py --windowed    # 图形版（对外分发，app.main 入口自带流防护）
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "ScientificFigureExtractor"
DATA_DIRS = ("config",)


def os_pathsep() -> str:
    import os

    return os.pathsep


def main() -> int:
    parser = argparse.ArgumentParser(description="PyInstaller onedir 打包")
    parser.add_argument("--windowed", action="store_true",
                        help="对外分发版：无控制台窗口")
    args = parser.parse_args()

    argv = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--name", NAME,
        "--onedir",                     # 第五十一节：默认 onedir
        "--windowed" if args.windowed else "--console",  # 分发版无日志窗（规格默认保留）
        "--paths", str(ROOT),
        "--distpath", str(ROOT / "dist"),
        "--workpath", str(ROOT / "build" / "app"),
        "--specpath", str(ROOT / "build" / "app"),
        # paddle 系隐藏导入（PyInstaller 无现成 hook，显式声明）
        "--hidden-import", "paddle",
        "--hidden-import", "paddle.base",
        "--hidden-import", "paddleocr",
        "--hidden-import", "paddleocr.pp_structure",
        "--collect-submodules", "paddleocr",
        "--collect-data", "paddleocr",
        "--hidden-import", "scipy.special.cython_special",
        "--hidden-import", "pywt",
        "--hidden-import", "skimage",
        "--hidden-import", "shapely",
        "--hidden-import", "pyclipper",
        "--exclude-module", "matplotlib",   # 仅测试用
        "--exclude-module", "pytest",
        "--exclude-module", "IPython",
        "--exclude-module", "torch",        # Phase 5 未启用 torch（体积）
    ]
    for directory in DATA_DIRS:
        argv += ["--add-data", f"{ROOT / directory}{os_pathsep()}{directory}"]
    argv.append(str(ROOT / "app" / "main.py"))

    print(">>", " ".join(argv))
    result = subprocess.run(argv, cwd=ROOT)
    if result.returncode != 0:
        return result.returncode

    target = ROOT / "dist" / NAME
    for directory in DATA_DIRS:
        src, dst = ROOT / directory, target / directory
        if src.exists() and not dst.exists():
            shutil.copytree(src, dst)
    print(f"打包完成: {target}")
    print("注意：首次启动会自动初始化 OCR 模型（联网下载一次）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
