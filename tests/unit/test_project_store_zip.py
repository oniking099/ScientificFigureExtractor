"""【V4 批次5/Phase4】zip 单文件工程测试。

方案 §八 验收：zip 往返（vlm_cache/裁剪框全还原）；source.pdf ZIP_STORED；
旧 JSON 自动迁移；原文缺失解出兜底；20MB 保存重写 <1.5s。
"""

from __future__ import annotations

import json
import sys
import time
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.workbench.models import (AxisGroup, AxisTick, CropTransform,
                                  DataPoint, ExtractionTarget, Panel, Series,
                                  WorkbenchProject)
from app.workbench.project_store import (extract_source_pdf, load_project,
                                         save_project)


def make_project(doc_path: str = "", with_state: bool = True) -> WorkbenchProject:
    project = WorkbenchProject(mode="SEMI_AUTO")
    project.document_path = doc_path
    project.vlm_cache = {"k1": {"response": 1}}
    if with_state:
        target = ExtractionTarget(page_no=1, bbox_pt=(0, 0, 100, 100),
                                  kind="chart")
        panel = Panel(label="a", bbox_analysis=(0, 0, 1000, 800))
        panel.isolation_bbox = (50.0, 50.0, 650.0, 650.0)     # 裁剪框随工程
        xg = AxisGroup(role="x")
        xg.ticks = [AxisTick(pixel=100, value=1.0)]
        panel.axis_groups = [xg]
        s = Series(name="S1")
        s.points = [DataPoint(pixel_x=296, pixel_y=300)]
        panel.series = [s]
        target.panels = [panel]
        project.targets = [target]
    return project


def test_zip_roundtrip_full_state(tmp_path):
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    project = make_project(str(pdf))
    path = save_project(project, tmp_path / "p")
    assert path.suffix == ".sfeproj"
    assert zipfile.is_zipfile(path), "应为 zip 单文件工程"

    loaded = load_project(path)
    assert loaded.vlm_cache == {"k1": {"response": 1}}
    panel = loaded.targets[0].panels[0]
    assert panel.isolation_bbox == (50.0, 50.0, 650.0, 650.0), "裁剪框须还原"
    assert len(panel.series[0].points) == 1


def test_source_pdf_stored_verbatim(tmp_path):
    pdf = tmp_path / "paper.pdf"
    payload = b"%PDF-1.4 " + bytes(range(256)) * 40
    pdf.write_bytes(payload)
    save_project(make_project(str(pdf)), tmp_path / "p")
    with zipfile.ZipFile(tmp_path / "p.sfeproj") as zf:
        info = zf.getinfo("source.pdf")
        assert info.compress_type == zipfile.ZIP_STORED, "§八 防写放大"
        assert zf.read("source.pdf") == payload, "字节原样转录"


def test_old_json_project_auto_migrates(tmp_path):
    """旧 JSON 明文工程（无 PK magic）直接打开；再保存即升级 zip。"""
    legacy = tmp_path / "old.sfeproj"
    legacy.write_text(json.dumps(make_project(with_state=False).to_dict()),
                      encoding="utf-8")
    loaded = load_project(legacy)
    assert loaded.vlm_cache == {"k1": {"response": 1}}
    # 升级保存 → zip
    save_project(loaded, legacy)
    assert zipfile.is_zipfile(legacy)


def test_extract_source_pdf_fallback(tmp_path):
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4 xyz")
    path = save_project(make_project(str(pdf)), tmp_path / "p")
    out = extract_source_pdf(path, tmp_path / "out")
    assert out is not None and out.read_bytes() == b"%PDF-1.4 xyz"
    assert extract_source_pdf(tmp_path / "不存在.sfeproj", tmp_path) is None


def test_save_20mb_within_budget(tmp_path):
    """§八 验收：20MB PDF 保存重写 <1.5s（ZIP_STORED 免重压缩）。"""
    pdf = tmp_path / "big.pdf"
    pdf.write_bytes(b"%PDF-1.4 " + b"0" * (20 * 1024 * 1024))
    project = make_project(str(pdf), with_state=False)
    save_project(project, tmp_path / "big")      # 预热（目录/页缓存）
    t0 = time.monotonic()
    save_project(project, tmp_path / "big")
    elapsed = time.monotonic() - t0
    assert elapsed < 1.5, f"20MB 保存重写 {elapsed:.2f}s 超预算"
