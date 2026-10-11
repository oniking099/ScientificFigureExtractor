"""工程保存/恢复（P10，第三十四节）：关闭重开后继续校核，不丢人工工作。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from ..core.logger import get_logger
from .models import WorkbenchProject

logger = get_logger("workbench.store")

PROJECT_EXTENSION = ".sfeproj"


def save_project(project: WorkbenchProject, path: Path) -> Path:
    path = Path(path).with_suffix(PROJECT_EXTENSION)
    path.parent.mkdir(parents=True, exist_ok=True)
    project.updated_at = __import__("time").time()
    path.write_text(
        json.dumps(project.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    logger.info("工程已保存: %s（%d 个目标）", path.name, len(project.targets))
    return path


def load_project(path: Path) -> WorkbenchProject:
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    project = WorkbenchProject.from_dict(data)
    logger.info("工程已恢复: %s（%d 个目标）", path.name, len(project.targets))
    return project


def default_project_path(work_root: Path, document_path: str) -> Path:
    stem = Path(document_path).stem if document_path else "untitled"
    return work_root / f"{stem}{PROJECT_EXTENSION}"


def verify_document(project: WorkbenchProject, document: "Document") -> tuple[bool, str]:
    """恢复时校验文档一致性（hash 变化则提示重新分析）。"""
    if project.document_hash and project.document_hash != document.file_hash:
        return False, "文档内容已变化（与工程保存时不一致），建议重新分析目标"
    return True, ""
