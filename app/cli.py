"""CLI 无界面运行（第四十六节）。

模式：
  纯算法 AUTO：PDF → 自动发现 → 自动取点 → Excel（无 LLM，无 GUI）
  半自动：--page/--bbox 指定目标 → 自动取点 → 导出

用法示例：
  python -m app.cli paper.pdf --out out_dir
  python -m app.cli paper.pdf --page 7 --bbox 90,120,520,400 --kind chart --out out_dir
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sfe-cli", description="科研论文图表数据提取（无界面）")
    parser.add_argument("input", help="PDF / DOCX 路径")
    parser.add_argument("--page", type=int, default=0, help="半自动模式：目标页码")
    parser.add_argument("--bbox", default="", help="半自动模式：page pt 框选 x1,y1,x2,y2")
    parser.add_argument("--kind", choices=["chart", "table"], default="chart")
    parser.add_argument("--dpi", type=float, default=300.0, help="分析渲染 DPI")
    parser.add_argument("--out", default="cli_out", help="输出目录")
    parser.add_argument("--pages", default="", help="AUTO 模式：仅处理这些页（逗号分隔），空=全部")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    from app.core.context import AppContext
    from app.io.exporter import export_workbench
    from app.workbench.engine import WorkbenchEngine
    from app.workbench.models import WorkbenchProject

    context = AppContext.build(log_to_console=True)
    engine = WorkbenchEngine(ocr_provider=lambda: __import__(
        "app.ocr.ocr_engine", fromlist=["get_ocr_engine"]).get_ocr_engine(
        context.compute, context.config))
    engine.load_document(Path(args.input))

    project = WorkbenchProject(document_path=str(Path(args.input).absolute()),
                               document_hash=engine.document.file_hash,
                               mode="AUTO")

    if args.page and args.bbox:
        bbox = tuple(float(v) for v in args.bbox.split(","))
        target = engine.create_manual_target(args.page, bbox, kind=args.kind)
        target.analysis_dpi = args.dpi
        engine.analyze_target(target)
        project.targets.append(target)
        print(f"[CLI] 半自动目标: page={args.page} bbox={bbox}")
    else:
        pages = [int(p) for p in args.pages.split(",") if p.strip()] or \
            list(range(1, engine.document.page_count + 1))
        for page_no in pages:
            for target in engine.auto_discover(page_no):
                target.analysis_dpi = args.dpi
                engine.analyze_target(target)
                project.targets.append(target)
                points = sum(len(s.points) for p in target.panels for s in p.series)
                print(f"[CLI] 第{page_no}页 {target.kind} {target.target_id}: "
                      f"{len(target.panels)} panel / {points} 点")

    outputs = export_workbench(project, engine, Path(args.out), base_name="cli_results")
    print(f"[CLI] 导出完成：{outputs['xlsx']}")
    total = sum(len(s.points) for t in project.targets for p in t.panels for s in p.series)
    print(f"[CLI] 共 {len(project.targets)} 个目标 / {total} 个数据点（无 LLM 参与）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
