"""程序入口。

用法：
    python -m app.main                # 启动 GUI
    python -m app.main --check-env    # 仅检测计算环境并打印，退出码 0
    python -m app.main --config path/to/user.yaml
"""

from __future__ import annotations

import argparse
import sys


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ScientificFigureExtractor", description="科研论文图表数据提取与人工校核工作台")
    parser.add_argument("--config", default=None, help="默认配置路径（默认 config/default.yaml）")
    parser.add_argument("--check-env", action="store_true", help="检测 CPU/GPU 环境后退出（无 GUI）")
    parser.add_argument("--debug", action="store_true", help="DEBUG 日志级别")
    parser.add_argument("--batch", action="store_true", help="打开旧版批量自动模式（跳过人工校核工作台）")
    parser.add_argument("--document", default="", help="直接打开指定 PDF/DOCX 进入工作台")
    parser.add_argument("--automation", action="store_true",
                        help="启动 AVL 自动化验证服务器（仅开发环境；不进打包 exe）")
    parser.add_argument("project", nargs="?", default="",
                        help="直接打开 .sfeproj 工程文件（双击文件关联走此参数）")
    return parser


def run_check_env(context) -> int:
    compute = context.compute
    info = compute.describe()
    caps = compute.capabilities
    print("=" * 62)
    print("ScientificFigureExtractor 计算环境自检")
    print("=" * 62)
    for key, value in info.items():
        print(f"  {key:　<4}: {value}")
    print(f"  PyTorch CUDA : {'可用' if caps.torch_cuda else '不可用/未安装'}")
    print(f"  Paddle CUDA  : {'可用' if caps.paddle_cuda else '不可用/未安装'}")
    print(f"  DirectML     : {'可用' if caps.directml else '不可用/未安装'}")
    if caps.system_gpus:
        print("  物理 GPU     :")
        for gpu in caps.system_gpus:
            vram = f"{gpu.vram_gb}GB" if gpu.vram_gb else "显存未知"
            print(f"    - [{gpu.vendor}] {gpu.model}（{vram}）")
    print(f"  CPU 并行     : {context.config.cpu_workers()} 线程")
    print(f"  Python       : {sys.version.split()[0]}")
    print("=" * 62)
    print(compute.summary_line())
    if compute.fallback_reason:
        print(f"[提示] {compute.fallback_reason}")
    return 0


def _ensure_writable_streams() -> None:
    """windowed exe（无控制台）下 sys.stdout/stderr 为 None：tqdm/paddleocr 等库会崩。

    换 StringIO 并禁用 tqdm（V2 时代验证过的做法）；控制台模式零影响。
    """
    import io
    import os

    if sys.stdout is None:
        sys.stdout = io.StringIO()
        os.environ["TQDM_DISABLE"] = "1"
    if sys.stderr is None:
        sys.stderr = io.StringIO()


def main(argv: list[str] | None = None) -> int:
    _ensure_writable_streams()
    args = build_parser().parse_args(argv)

    from app.core.context import AppContext

    context = AppContext.build(config_path=args.config)
    from app.core.logger import get_logger

    get_logger("startup").info(
        "启动：executable=%s frozen=%s config=%s project=%s",
        sys.executable, bool(getattr(sys, "frozen", False)),
        context.config.default_path, args.project or "(new)",
    )
    if getattr(sys, "frozen", False):
        import json
        from pathlib import Path
        manifest = Path(sys.executable).with_name("build-info.json")
        if manifest.is_file():
            get_logger("startup").info("安装版 build=%s", json.loads(manifest.read_text("utf-8"))["build_id"])
    if args.debug:
        from app.core.logger import setup_logging

        setup_logging(level="DEBUG", console=True)

    if args.check_env:
        result = run_check_env(context)
        if args.document:
            # Release smoke check uses the distributed OCR engine on a real page.
            from pathlib import Path
            from app.io.document import Document
            from app.ocr.ocr_engine import get_ocr_engine
            document = Document(Path(args.document))
            try:
                ocr = get_ocr_engine(context.compute, context.config)
                page = ocr.process_page(document.render_page(1, 120), 1)
                get_logger("startup").info("OCR 自检 engine=%s items=%d", ocr.name, len(page.items))
                if page.degraded or not page.items:
                    result = 1
            finally:
                document.close()
        return result

    from PySide6.QtWidgets import QApplication

    if args.batch:
        from app.gui.main_window import MainWindow

        app = QApplication(sys.argv)
        window = MainWindow(context)
        window.show()
        window.show_welcome_once()
        return app.exec()

    from app.gui.workbench_window import WorkbenchWindow

    app = QApplication(sys.argv)
    window = WorkbenchWindow(context, document_path=args.document,
                             automation=args.automation)
    window.show()
    if args.project:
        # 【批次5 Phase4】argv 工程直开（双击 .sfeproj 文件关联同路径）
        window.load_project_file(args.project)
    if args.automation:
        # 【V4 批次0 §5.7】懒加载：import 必须留在分支内——顶部 import 会让
        # PyInstaller 静态分析照样打包，构建层排除失效
        from app.gui.automation import AutomationServer

        try:
            window._automation_server = AutomationServer(window)
        except RuntimeError as exc:
            print(f"[automation] 启动失败：{exc}", file=sys.stderr)

    return app.exec()


if __name__ == "__main__":
    # Frozen spawn workers must dispatch before argparse, configuration, or Qt.
    from multiprocessing import freeze_support
    freeze_support()
    raise SystemExit(main())
