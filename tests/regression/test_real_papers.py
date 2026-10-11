"""真实论文回归（Phase 15）：papers/ 的真实 PDF 走完整流水线。

真实论文没有逐点 GT——断言工程行为：任务完成、产物齐备、统计可报告、
不崩溃（单页/单图失败不影响任务，第四十二节）。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PAPERS_DIR = Path(r"G:\project\ACP\papers\pdfs")
SAMPLES = sorted(PAPERS_DIR.glob("*.pdf"))[:2] if PAPERS_DIR.exists() else []

pytestmark = pytest.mark.skipif(
    not SAMPLES, reason="本机无真实论文样本（G:\\project\\ACP\\papers\\pdfs）"
)


@pytest.fixture(scope="module")
def engine():
    from app.core.compute_manager import ComputeManager
    from app.core.config_manager import ConfigManager
    from app.ocr.ocr_engine import NullOCREngine, get_ocr_engine

    eng = get_ocr_engine(ComputeManager("cpu"), ConfigManager())
    if isinstance(eng, NullOCREngine):
        pytest.skip("PaddleOCR 不可用")
    return eng


@pytest.mark.parametrize("pdf", SAMPLES, ids=lambda p: p.name[:30])
def test_real_paper_pipeline(tmp_path, engine, pdf):
    import yaml

    from app.core.config_manager import ConfigManager
    from app.core.pipeline import Pipeline
    from app.core.task_manager import TaskManager, TaskState

    config_file = tmp_path / "default.yaml"
    config_file.write_text(yaml.safe_dump({
        "app": {"name": "t"}, "compute": {"mode": "cpu"}, "parallel": {"cpu_workers": 2},
        "logging": {"level": "WARNING"}, "tasks": {"work_root": str(tmp_path / "tasks")},
        "preprocessing": {"target_dpi": 150, "max_page_pixels": 8_000_000},
        "ocr": {"lang": "en"},
        "cache": {"enabled": False},
    }), encoding="utf-8")
    config = ConfigManager(default_path=config_file)

    manager = TaskManager(config, pipeline_factory=lambda _m: Pipeline(
        services={"ocr_provider": lambda: engine, "config": config}
    ))
    try:
        task = manager.submit([pdf])
        deadline = time.time() + 600  # 真实论文多页，给足时间
        while time.time() < deadline and not task.state.is_terminal:
            time.sleep(0.2)
        assert task.state == TaskState.COMPLETED, f"{task.state}: {task.error}"

        stats = task.stats
        assert stats["files_ok"] == 1
        assert stats["files_failed"] == 0
        # 产物齐备（第八节）
        for sub in ("pages", "ocr", "regions", "final", "debug", "input"):
            assert (task.work_dir / sub).exists(), f"缺少 {sub}/"
        manifest = json.loads((task.work_dir / "input" / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["files"][0]["file_hash"]

        finals = list((task.work_dir / "final").glob("results_*.json"))
        assert finals
        final = json.loads(finals[0].read_text(encoding="utf-8"))
        # 无论检出多少图，字段结构必须完备；低置信度必须进入审核统计
        for record in final["records"]:
            assert record["confidence"] >= 0
            assert record["source_file"]
            assert "figure_id" in record and "page" in record
        assert "validation" in final and "stats" in final
        print(f"\n[{pdf.name}] pages={len(stats.get('pages', []))} "
              f"figures={len(stats.get('figures', []))} "
              f"records={final['stats']['records']} "
              f"tables={final['stats']['tables']} "
              f"low_conf={final['stats']['low_confidence']} "
              f"failures={stats.get('figure_failures', [])}")
    finally:
        manager.shutdown(wait=True)
