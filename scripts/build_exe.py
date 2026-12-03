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


def write_personal_model_module(user_path: Path, directory: Path) -> Path:
    """Freeze only the personal model connection requested for this build."""
    import yaml
    settings = yaml.safe_load(user_path.read_text(encoding="utf-8")) or {}
    llm = settings.get("llm") or {}
    fields = {key: llm[key] for key in ("provider", "model", "base_url", "api_key")
              if isinstance(llm.get(key), str) and llm[key].strip()}
    if not {"model", "base_url", "api_key"} <= fields.keys():
        raise ValueError("个人版构建需要当前模型的地址、模型名和 Key。")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "sfe_personal_model.py"
    path.write_text(f"MODEL = {fields!r}\n", encoding="utf-8")
    return path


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


def update_build_date(today=None) -> bool:
    """把 app/__init__.py 的 APP_BUILD_DATE 刷成打包当日。

    版本常量随发版手刷的老习惯（2026-11-02 用户反馈 11-02 打包仍显示 11-01）
    改为构建期自动同步：标题栏、build_id、卸载登记 DisplayVersion 全链路取自
    该常量，打包树=源码树，verify_sources 校验不受影响。同日重打不重写文件。
    """
    import datetime
    import re

    day = (today or datetime.date.today()).isoformat()
    init = ROOT / "app" / "__init__.py"
    text = init.read_text(encoding="utf-8")
    updated, count = re.subn(
        r'APP_BUILD_DATE = "[^"]*"', f'APP_BUILD_DATE = "{day}"', text, count=1)
    if count != 1:
        raise SystemExit(f"[版本注入失败] {init} 中未找到 APP_BUILD_DATE 常量")
    if updated != text:
        init.write_text(updated, encoding="utf-8")
        print(f">> APP_BUILD_DATE 已刷新为 {day}")
        return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="PyInstaller onedir 打包")
    update_build_date()
    parser.add_argument("--windowed", action="store_true",
                        help="对外分发版：无控制台窗口")
    parser.add_argument("--personal", action="store_true",
                        help="按本机模型配置构建个人版，默认启用文本及视觉模型")
    parser.add_argument("--distpath", type=Path, default=ROOT / "dist",
                        help="独立测试产物目录，不覆盖已有安装版")
    parser.add_argument("--workpath", type=Path, default=ROOT / "build" / "app",
                        help="本轮独立构建缓存目录")
    args = parser.parse_args()
    ocr_spec = importlib.util.find_spec("paddleocr")
    if ocr_spec is None or ocr_spec.origin is None:
        parser.error("当前构建环境缺少 paddleocr，无法生成可识别图表的 EXE")
    ocr_root = Path(ocr_spec.origin).parent
    table_ocr_root = ROOT / "config" / "table_ocr"
    dist_root, work_root = args.distpath.resolve(), args.workpath.resolve()
    for output in (dist_root, work_root):
        if not output.is_relative_to(ROOT):
            parser.error(f"构建输出必须位于项目目录内：{output}")

    argv = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--name", NAME,
        "--manifest", str(ROOT / "scripts" / "v4-windows.manifest"),
        "--onedir",                     # 第五十一节：默认 onedir
        "--windowed" if args.windowed else "--console",  # 分发版无日志窗（规格默认保留）
        "--paths", str(ROOT),
        # Local CPU runtime, OCR dictionaries (in the ONNX weights) and models.
        "--paths", str(table_ocr_root),
        "--hidden-import", "rapidocr_onnxruntime",
        "--hidden-import", "onnxruntime.capi.onnxruntime_pybind11_state",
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
    if args.personal:
        module = write_personal_model_module(ROOT / "config/user.yaml", work_root / "personal_model")
        argv += ["--paths", str(module.parent), "--hidden-import", module.stem]
    for filename in CONFIG_FILES:
        argv += ["--add-data", f"{ROOT / 'config' / filename}{os_pathsep()}config"]
    # makespec processes --collect-* before Analysis applies --paths. Enumerate
    # our vendored package data and native files by absolute path at spec time.
    rapid = table_ocr_root / "rapidocr_onnxruntime"
    capi = table_ocr_root / "onnxruntime" / "capi"
    argv += ["--add-data", f"{rapid / 'config.yaml'}{os_pathsep()}rapidocr_onnxruntime"]
    for name in ("ch_PP-OCRv4_det_infer.onnx", "ch_PP-OCRv4_rec_infer.onnx",
                 "ch_ppocr_mobile_v2.0_cls_infer.onnx"):
        argv += ["--add-data", f"{rapid / 'models' / name}{os_pathsep()}rapidocr_onnxruntime/models"]
    for name in ("onnxruntime.dll", "onnxruntime_providers_shared.dll",
                 "onnxruntime_pybind11_state.pyd"):
        argv += ["--add-binary", f"{capi / name}{os_pathsep()}onnxruntime/capi"]
    for notice in (table_ocr_root / "NOTICE.txt", table_ocr_root / "Apache-2.0.txt",
                   table_ocr_root / "onnxruntime" / "LICENSE",
                   table_ocr_root / "onnxruntime" / "ThirdPartyNotices.txt",
                   table_ocr_root / "onnxruntime" / "Privacy.md"):
        argv += ["--add-data", f"{notice}{os_pathsep()}licenses/table-ocr"]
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
