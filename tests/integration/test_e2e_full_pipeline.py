"""端到端：合成图表 PDF → 完整 Pipeline → final JSON 数据记录。"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.generator import ChartFactory  # noqa: E402

import pymupdf as fitz  # noqa: E402

from app.core.pipeline import Pipeline  # noqa: E402
from app.core.task_manager import TaskManager, TaskState  # noqa: E402


@pytest.fixture(scope="module")
def engine():
    from app.core.compute_manager import ComputeManager
    from app.core.config_manager import ConfigManager
    from app.ocr.ocr_engine import NullOCREngine, get_ocr_engine

    eng = get_ocr_engine(ComputeManager("cpu"), ConfigManager())
    if isinstance(eng, NullOCREngine):
        pytest.skip("PaddleOCR 不可用")
    return eng


def _chart_pdf(tmp_path: Path) -> tuple[Path, dict]:
    factory = ChartFactory()
    ys = [1.0, 3.5, 2.2, 5.1, 4.3, 6.0]
    canvas, gt = factory.line_chart(
        [0, 2, 4, 6, 8, 10],
        [("Series A", ys, {"color": "tab:blue", "marker": "o"})],
    )
    png = tmp_path / "chart.png"
    import cv2

    cv2.imwrite(str(png), canvas[..., ::-1])

    doc = fitz.open()
    page = doc.new_page(width=480, height=400)
    page.insert_text((20, 25), "Figure 1. Synthetic response curve for testing.")
    page.insert_image(fitz.Rect(20, 40, 460, 360), filename=str(png))
    pdf_path = tmp_path / "paper.pdf"
    doc.save(str(pdf_path))
    doc.close()
    return pdf_path, gt


def test_full_pipeline_produces_records(tmp_path, engine):
    pdf_path, gt = _chart_pdf(tmp_path)

    import yaml

    from app.core.config_manager import ConfigManager

    config_file = tmp_path / "default.yaml"
    config_file.write_text(yaml.safe_dump({
        "app": {"name": "t"}, "compute": {"mode": "cpu"}, "parallel": {"cpu_workers": 2},
        "logging": {"level": "WARNING"}, "tasks": {"work_root": str(tmp_path / "tasks")},
        "preprocessing": {"target_dpi": 150, "max_page_pixels": 8_000_000},
        "ocr": {"lang": "en"},
    }), encoding="utf-8")
    config = ConfigManager(default_path=config_file)

    manager = TaskManager(
        config, pipeline_factory=lambda _m: Pipeline(
            services={"ocr_provider": lambda: engine, "config": config}
        )
    )
    try:
        task = manager.submit([pdf_path])
        deadline = time.time() + 180
        while time.time() < deadline and not task.state.is_terminal:
            time.sleep(0.1)
        assert task.state == TaskState.COMPLETED, f"任务状态 {task.state}: {task.error}"

        final_files = list((task.work_dir / "final").glob("results_*.json"))
        assert len(final_files) == 1
        final = json.loads(final_files[0].read_text(encoding="utf-8"))
        records = final["records"]
        assert len(records) >= 5, f"记录数 {len(records)}"
        assert final["stats"]["records"] == len(records)
        assert "validation" in final

        y_range = gt.axes["y"]["ylim"][1] - gt.axes["y"]["ylim"][0]
        matched = 0
        for record in records:
            for point in gt.series[0]["points"]:
                if abs(record["x_value"] - point["x"]) < 0.25 and \
                   abs(record["y_value"] - point["y"]) <= 0.03 * y_range + 0.08:
                    matched += 1
                    break
        assert matched >= 5, f"匹配 GT 的记录 {matched}/{len(records)}"

        # 可追溯字段齐备（第八节）
        for record in records:
            assert record["source_file"] == "paper.pdf"
            assert record["page"] == 1
            assert record["figure_id"].startswith("fig")
            assert record["source_bbox"] and len(record["source_bbox"]) == 4
    finally:
        manager.shutdown(wait=True)
