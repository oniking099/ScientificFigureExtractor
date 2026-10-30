"""工程保存/恢复（P10 + 【V4 Phase4 §八】zip 单文件工程）。

格式（2026-10-17 起）：
    工程.sfeproj（zip）
      ├── manifest.json   # 全部状态（targets/定标/取点/警告/vlm_cache/裁剪框）
      └── source.pdf      # 原始文献副本（ZIP_STORED 防写放大；hash 在 manifest）

关键设计（§八）：
- 防写放大：PDF 按存储式转录（零重压缩 CPU），zip 整体重写不可避免——
  验收 = 20MB PDF 保存重写 <1.5s；
- 向后兼容：无 zip magic（PK\x03\x04）→ 按旧 JSON 明文读（自动迁移）；
- 包内原文是工程自身内容；打开时始终使用包内原文，外部路径仅作来源记录。
"""

from __future__ import annotations

import json
import hashlib
import shutil
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Optional

from ..core.logger import get_logger
from .models import WorkbenchProject

logger = get_logger("workbench.store")

PROJECT_EXTENSION = ".sfeproj"
_ZIP_MAGIC = b"PK\x03\x04"


def save_project(project: WorkbenchProject, path: Path) -> Path:
    from .history import checkpoint, replay_history, verify_history

    if project.operation_history:
        replay_history(project.operation_history)
    path = Path(path).with_suffix(PROJECT_EXTENSION)
    path.parent.mkdir(parents=True, exist_ok=True)
    project.updated_at = time.time()
    _capture_source(project)
    checkpoint(project, "project.save", "system")
    verify_history(project)
    manifest = project.to_dict()
    payload = project.source_document_bytes
    if payload is not None:
        entry = "source" + (Path(project.source_document_name).suffix.lower() or ".pdf")
        manifest["_source"] = {
            "name": project.source_document_name,
            "entry": entry,
            "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
    tmp = path.with_suffix(path.suffix + ".tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json",
                    json.dumps(manifest, ensure_ascii=False, indent=2))
        if payload is not None:
            zf.writestr(entry, payload, compress_type=zipfile.ZIP_STORED)
    tmp.replace(path)
    logger.info("工程已保存: %s（%d 个目标%s）", path.name, len(project.targets),
                "，含完整原文" if payload is not None else "")
    return path


def _capture_source(project: WorkbenchProject) -> None:
    """只在首次导入/迁移时读取外部原文，此后工程持有自己的原文字节。"""
    if project.source_document_bytes is None and project.document_path:
        source = Path(project.document_path)
        project.source_document_bytes = source.read_bytes()
        project.source_document_name = source.name
    if project.source_document_bytes is not None and not project.source_document_name:
        project.source_document_name = Path(project.document_path).name or "source.pdf"


def materialize_project_source(project: WorkbenchProject, cache_root: Path) -> Path:
    """为渲染器提供包内原文的私有工作副本；外部原文路径不参与恢复。"""
    _capture_source(project)   # 兼容旧 JSON 工程的一次性导入
    if project.source_document_bytes is None:
        raise ValueError("工程没有原文内容，无法打开")
    payload = project.source_document_bytes
    digest = hashlib.sha256(payload).hexdigest()
    directory = Path(cache_root) / digest
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / Path(project.source_document_name).name
    if not destination.exists() or hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
        destination.write_bytes(payload)
    return destination


def save_project_pair(project: WorkbenchProject, path: Path) -> tuple[Path, Path]:
    """一次保存同名工程和汇总表；任一生成失败不覆盖已保存的那一对文件。"""
    from ..io.exporter import export_paper_workbook

    path = Path(path).with_suffix(PROJECT_EXTENSION)
    path.parent.mkdir(parents=True, exist_ok=True)
    xlsx = path.with_suffix(".xlsx")
    parent = path.parent.resolve()
    stage = Path(tempfile.mkdtemp(prefix=".sfe-save-", dir=parent)).resolve()
    if not stage.is_relative_to(parent):
        raise ValueError("工程暂存路径不在保存目录内")
    old_xlsx = stage / "previous.xlsx"
    replaced_xlsx = False
    try:
        staged_project = save_project(project, stage / "next.sfeproj")
        staged_xlsx = export_paper_workbook(
            project, stage / "next.xlsx", user_overrides=project.export_overrides)
        if xlsx.exists():
            shutil.copyfile(xlsx, old_xlsx)
        staged_xlsx.replace(xlsx)
        replaced_xlsx = True
        staged_project.replace(path)
        return path, xlsx
    except Exception:
        if replaced_xlsx:
            if old_xlsx.exists():
                old_xlsx.replace(xlsx)
            else:
                xlsx.unlink(missing_ok=True)
        raise
    finally:
        for temporary in stage.iterdir():
            temporary.unlink(missing_ok=True)
        stage.rmdir()


def _is_zip(path: Path) -> bool:
    with open(path, "rb") as f:
        return f.read(4) == _ZIP_MAGIC


def load_project(path: Path) -> WorkbenchProject:
    path = Path(path)
    if _is_zip(path):
        with zipfile.ZipFile(path, "r") as zf:
            data = json.loads(zf.read("manifest.json").decode("utf-8"))
            source = data.get("_source") or {}
            entry = source.get("entry") or next(
                (n for n in zf.namelist() if n.startswith("source.") and not n.endswith("/")), None)
            payload = zf.read(entry) if entry else None
            if data.get("operation_history", {}).get("origin") == "new_document" and payload is None:
                raise ValueError("工程缺少内嵌原文，不能完成自包含核验")
            expected = source.get("sha256")
            if expected and (payload is None or hashlib.sha256(payload).hexdigest() != expected):
                raise ValueError("工程内原文校验失败，文件可能损坏")
        project = WorkbenchProject.from_dict(data)
        project.source_document_bytes = payload
        project.source_document_name = source.get("name") or project.source_document_name or Path(project.document_path).name
        from .history import start_history, verify_history, checkpoint
        if project.operation_history:
            verify_history(project)
        else:
            start_history(project, "legacy_import")
        from .recalc import guard_loaded_project
        guarded = guard_loaded_project(project)
        if guarded:
            checkpoint(project, "calibration.invalid_saved_values", "system", {"masked_points": guarded})
        from .metric_units import enrich_project_units
        enrich_project_units(project)
        checkpoint(project, "metadata.units.enrich", "system")
        logger.info("工程已恢复(zip): %s（%d 个目标）",
                    path.name, len(project.targets))
        return project
    # 旧 JSON 明文工程（自动迁移——下次保存即升级为 zip）
    data = json.loads(path.read_text(encoding="utf-8"))
    project = WorkbenchProject.from_dict(data)
    from .history import start_history, verify_history, checkpoint
    if project.operation_history:
        verify_history(project)
    else:
        start_history(project, "legacy_import")
    from .recalc import guard_loaded_project
    guarded = guard_loaded_project(project)
    if guarded:
        checkpoint(project, "calibration.invalid_saved_values", "system", {"masked_points": guarded})
    logger.info("工程已恢复(旧JSON自动迁移): %s（%d 个目标）",
                path.name, len(project.targets))
    return project


def extract_source_pdf(path: Path, dest_dir: Path) -> Optional[Path]:
    """从 zip 工程解出原文副本（恢复时原文路径失效的兜底）。非 zip/无副本
    返回 None。"""
    path = Path(path)
    if not path.exists() or not _is_zip(path):
        return None
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = [n for n in zf.namelist()
                     if n.startswith("source.") and not n.endswith("/")]
            if not names:
                return None
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / Path(names[0]).name
            dest.write_bytes(zf.read(names[0]))
            return dest
    except Exception as exc:
        logger.warning("解出工程原文副本失败：%s", exc)
        return None


def default_project_path(work_root: Path, document_path: str) -> Path:
    stem = Path(document_path).stem if document_path else "untitled"
    return work_root / f"{stem}{PROJECT_EXTENSION}"


def verify_document(project: WorkbenchProject, document: "Document") -> tuple[bool, str]:
    """恢复时校验文档一致性（hash 变化则提示重新分析）。"""
    if project.document_hash and project.document_hash != document.file_hash:
        return False, "文档内容已变化（与工程保存时不一致），建议重新分析目标"
    return True, ""
