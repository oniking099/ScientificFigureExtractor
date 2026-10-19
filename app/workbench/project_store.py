"""工程保存/恢复（P10 + 【V4 Phase4 §八】zip 单文件工程）。

格式（2026-10-17 起）：
    工程.sfeproj（zip）
      ├── manifest.json   # 全部状态（targets/定标/取点/警告/vlm_cache/裁剪框）
      └── source.pdf      # 原始文献副本（ZIP_STORED 防写放大；hash 在 manifest）

关键设计（§八）：
- 防写放大：PDF 按存储式转录（零重压缩 CPU），zip 整体重写不可避免——
  验收 = 20MB PDF 保存重写 <1.5s；
- 向后兼容：无 zip magic（PK\x03\x04）→ 按旧 JSON 明文读（自动迁移）；
- 恢复兜底：原文路径失效时 extract_source_pdf 解出副本。
"""

from __future__ import annotations

import json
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
    path = Path(path).with_suffix(PROJECT_EXTENSION)
    path.parent.mkdir(parents=True, exist_ok=True)
    project.updated_at = time.time()
    manifest = project.to_dict()

    src_pdf = None
    if project.document_path and Path(project.document_path).exists():
        src_pdf = Path(project.document_path)
        manifest["_source"] = {
            "name": src_pdf.name,
            "size": src_pdf.stat().st_size,
            # 原文一致性以 WorkbenchProject.document_hash 为准（保存时已带）
        }
    tmp = path.with_suffix(path.suffix + ".tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json",
                    json.dumps(manifest, ensure_ascii=False, indent=2))
        if src_pdf is not None:
            # ZIP_STORED：内容不变时免重压缩（字节原样转录，磁盘写 <1.5s）
            zf.write(src_pdf, arcname=f"source{src_pdf.suffix}",
                     compress_type=zipfile.ZIP_STORED)
    tmp.replace(path)
    logger.info("工程已保存: %s（%d 个目标%s）", path.name, len(project.targets),
                "，含原文副本" if src_pdf is not None else "")
    return path


def _is_zip(path: Path) -> bool:
    with open(path, "rb") as f:
        return f.read(4) == _ZIP_MAGIC


def load_project(path: Path) -> WorkbenchProject:
    path = Path(path)
    if _is_zip(path):
        with zipfile.ZipFile(path, "r") as zf:
            data = json.loads(zf.read("manifest.json").decode("utf-8"))
        project = WorkbenchProject.from_dict(data)
        logger.info("工程已恢复(zip): %s（%d 个目标）",
                    path.name, len(project.targets))
        return project
    # 旧 JSON 明文工程（自动迁移——下次保存即升级为 zip）
    data = json.loads(path.read_text(encoding="utf-8"))
    project = WorkbenchProject.from_dict(data)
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
