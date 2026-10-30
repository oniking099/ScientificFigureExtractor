"""PyInstaller 完整打包（Phase 16，第五十一节）。

onedir 模式；产物 dist/ScientificFigureExtractor/ScientificFigureExtractor.exe
用法：python scripts/build_exe.py               # 控制台版（开发调试，显示运行日志）
      python scripts/build_exe.py --windowed    # 图形版（对外分发，app.main 入口自带流防护）
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "ScientificFigureExtractor"
CONFIG_FILES = ("default.yaml", "metrics_vocab.txt")


def build_environment() -> dict[str, str]:
    """Resolve Windows system DLLs before unrelated tools added to PATH.

    Qt uses the Windows ICU API. A tool's ICU with the same DLL basename can
    instead be collected by PyInstaller and then hide the system API at runtime.
    Only this build subprocess receives the reordered PATH.
    """
    environment = os.environ.copy()
    if sys.platform == "win32":
        windows = Path(environment.get("SystemRoot", "C:/Windows"))
        entries = [str(windows / "System32"), str(windows)]
        entries.extend(environment.get("PATH", "").split(os.pathsep))
        seen = set()
        environment["PATH"] = os.pathsep.join(
            entry for entry in entries
            if entry and not (entry.casefold() in seen or seen.add(entry.casefold()))
        )
    return environment


def os_pathsep() -> str:
    import os

    return os.pathsep


def main() -> int:
    parser = argparse.ArgumentParser(description="PyInstaller onedir 打包")
    parser.add_argument("--windowed", action="store_true",
                        help="对外分发版：无控制台窗口")
    parser.add_argument("--distpath", type=Path, default=ROOT / "dist",
                        help="独立测试产物目录，不覆盖已有安装版")
    parser.add_argument("--workpath", type=Path, default=ROOT / "build" / "app",
                        help="本轮独立构建缓存目录")
    args = parser.parse_args()
    ocr_spec = importlib.util.find_spec("paddleocr")
    if ocr_spec is None or ocr_spec.origin is None:
        parser.error("当前构建环境缺少 paddleocr，无法生成可识别图表的 EXE")
    ocr_root = Path(ocr_spec.origin).parent
    dist_root, work_root = args.distpath.resolve(), args.workpath.resolve()
    for output in (dist_root, work_root):
        if not output.is_relative_to(ROOT):
            parser.error(f"构建输出必须位于项目目录内：{output}")

    argv = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--name", NAME,
        "--onedir",                     # 第五十一节：默认 onedir
        "--windowed" if args.windowed else "--console",  # 分发版无日志窗（规格默认保留）
        "--paths", str(ROOT),
        # Search the owning site-packages first: paddleocr/ also contains a
        # same-named paddleocr.py which must not shadow its package __init__.
        "--paths", str(ocr_root.parent),
        # PaddleOCR imports tools/ppocr/ppstructure as top-level modules after
        # modifying sys.path; analysis must search the same directory.
        "--paths", str(ocr_root),
        # PGNet's postprocessor performs another sys.path-based absolute import.
        "--paths", str(ocr_root / "ppocr" / "utils" / "e2e_utils"),
        "--distpath", str(dist_root),
        "--workpath", str(work_root),
        "--specpath", str(work_root),
        # paddle 系隐藏导入（PyInstaller 无现成 hook，显式声明）
        "--hidden-import", "paddle",
        "--hidden-import", "paddle.base",
        # Predictor creation loads MKL/CTC libraries dynamically by filename;
        # import analysis alone sees only a subset of Paddle's native runtime.
        "--collect-binaries", "paddle",
        "--hidden-import", "paddleocr",
        "--hidden-import", "paddleocr.pp_structure",
        "--hidden-import", "extract_textpoint_slow",
        "--hidden-import", "extract_textpoint_fast",
        # paddleocr.py also opens tools/__init__.py directly via __file__.
        "--collect-all", "paddleocr",
        # imageio reads importlib.metadata during imgaug/skimage import;
        # collect the already-used image stack's runtime metadata as well.
        "--recursive-copy-metadata", "scikit-image",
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
    # Local credentials remain outside the executable and are never bundled.
    for filename in CONFIG_FILES:
        argv += ["--add-data", f"{ROOT / 'config' / filename}{os_pathsep()}config"]
    # prompt_loader resolves these relative to the bundled module (__file__).
    argv += ["--add-data", f"{ROOT / 'docs' / 'prompts'}{os_pathsep()}docs/prompts"]
    argv.append(str(ROOT / "app" / "main.py"))

    print(">>", " ".join(argv))
    result = subprocess.run(argv, cwd=ROOT, env=build_environment())
    if result.returncode != 0:
        return result.returncode

    target = dist_root / NAME
    (target / "config").mkdir(parents=True, exist_ok=True)
    for filename in CONFIG_FILES:
        destination = target / "config" / filename
        if not destination.exists():
            shutil.copy2(ROOT / "config" / filename, destination)
    print(f"打包完成: {target}")
    print("注意：首次启动会自动初始化 OCR 模型（联网下载一次）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
