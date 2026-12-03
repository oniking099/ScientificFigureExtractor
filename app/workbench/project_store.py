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
    from .history import _digest, _remember_tail, checkpoint, replay_history, state_of, verify_history
    from ..core.task_feedback import check_stop, interruptible_call

    journal = project.operation_history
    verified = None
    if journal:
        # Checked here; the final check below only has to cover events added after this point.
        _remember_tail(project, replay_history(journal), journal)
        verified = len(journal["events"])
    path = Path(path).with_suffix(PROJECT_EXTENSION)
    path.parent.mkdir(parents=True, exist_ok=True)
    project.updated_at = time.time()
    _capture_source(project)
    if Path(project.source_document_name).suffix.lower() == ".docx" and not project.rendered_pdf_bytes:
        raise ValueError("缺少 DOCX 取点页面快照，请先在工作台打开原文并核对版面，再保存工程。")
    _normalize_saved_measurements(project)
    checkpoint(project, "project.save", "system")
    if verified is None or len(project.operation_history["events"]) != verified:
        verify_history(project)
    elif _digest(state_of(project)) != _digest(project._history_head):
        # No event was added since the journal was verified above: only the state has to match its tail.
        raise ValueError("历史重放结果与工程最终状态不一致")
    manifest = project.to_dict()
    payload = project.source_document_bytes
    if payload is not None:
        manifest["_snapshot_version"] = 1
        entry = "source" + (Path(project.source_document_name).suffix.lower() or ".pdf")
        manifest["_source"] = {
            "name": project.source_document_name,
            "entry": entry,
            "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
    rendered = project.rendered_pdf_bytes
    if rendered is not None:
        manifest["_rendered_pdf_sha256"] = hashlib.sha256(rendered).hexdigest()
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.sfe-', suffix='.tmp', delete=False) as staged:
        tmp = Path(staged.name)
    try:
        interruptible_call(_write_archive, tmp, manifest, manifest.get('_source', {}).get('entry'), payload, rendered)
        check_stop()
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    logger.info("工程已保存: %s（%d 个目标%s）", path.name, len(project.targets),
                "，含完整原文" if payload is not None else "")
    return path


def _write_archive(staged, manifest, source_name, source_bytes, rendered):
    with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        if source_bytes is not None:
            zf.writestr(source_name, source_bytes, compress_type=zipfile.ZIP_STORED)
        if rendered is not None:
            zf.writestr("rendered.pdf", rendered, compress_type=zipfile.ZIP_STORED)


def _write_workbook(project, staged, chart_evidence):
    from ..io.exporter import export_paper_workbook
    return export_paper_workbook(project, staged, user_overrides=project.export_overrides, chart_evidence=chart_evidence)


def _capture_source(project: WorkbenchProject, replacement: Optional[Path] = None) -> None:
    """只在首次导入/迁移时读取外部原文，此后工程持有自己的原文字节。"""
    if project.source_document_bytes is None and (replacement or project.document_path):
        source = replacement or Path(project.document_path)
        payload = source.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        if project.document_hash and digest != project.document_hash:
            raise ValueError("所选原文的 SHA256 与工程记录不符，请选择保存工程时使用的文件。")
        project.source_document_bytes = payload
        project.document_hash = digest
        project.source_document_name = project.source_document_name or Path(project.document_path).name or source.name
        if not project.document_path:
            project.document_path = str(source)
    if project.source_document_bytes is not None and not project.source_document_name:
        project.source_document_name = Path(project.document_path).name or "source.pdf"


def materialize_project_source(project: WorkbenchProject, cache_root: Path,
                               replacement: Optional[Path] = None) -> Path:
    """为渲染器提供包内原文的私有工作副本；外部原文路径不参与恢复。"""
    _capture_source(project, replacement)
    if project.source_document_bytes is None:
        raise ValueError("工程没有原文内容，无法打开")
    payload = project.source_document_bytes
    digest = hashlib.sha256(payload).hexdigest()
    directory = Path(cache_root) / digest
    rendered = project.rendered_pdf_bytes
    if rendered is not None:
        # Two computers can render the same DOCX differently. Their snapshots
        # must never replace each other or a PDF currently open in a renderer.
        render_digest = hashlib.sha256(rendered).hexdigest()
        directory = directory / render_digest
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / Path(project.source_document_name).name
    if not destination.exists() or hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
        destination.write_bytes(payload)
    if rendered is not None:
        sidecar = destination.with_suffix(".sfe.pdf")
        if not sidecar.exists() or hashlib.sha256(sidecar.read_bytes()).hexdigest() != render_digest:
            sidecar.write_bytes(rendered)
    return destination


class WorkbookPendingError(Exception):
    """The editable project reached disk; its workbook still needs an export."""

    def __init__(self, project_path, error):
        self.project_path = Path(project_path)
        super().__init__(str(error))


def save_project_pair(project: WorkbenchProject, path: Path, *, chart_evidence=None) -> tuple[Path, Path]:
    """保存同名工程与汇总表。含表格时，待核数据可先保存为工程。"""
    from ..core.task_feedback import begin_commit, check_stop, interruptible_call, TaskCancelled

    path = Path(path).with_suffix(PROJECT_EXTENSION)
    path.parent.mkdir(parents=True, exist_ok=True)
    xlsx = path.with_suffix(".xlsx")
    parent = path.parent.resolve()
    if any(target.kind == 'table' for target in project.targets):
        check_stop()
        save_project(project, path)
        try:
            check_stop()
            with tempfile.TemporaryDirectory(prefix=".sfe-save-", dir=parent) as directory:
                workbook = interruptible_call(_write_workbook, project, Path(directory)/"next.xlsx", chart_evidence)
                begin_commit()
                workbook.replace(xlsx)
        except TaskCancelled as exc:
            raise WorkbookPendingError(path, '已按 Esc 中止汇总，原 Excel 保留。') from exc
        except Exception as exc:
            raise WorkbookPendingError(path, exc) from exc
        return path, xlsx
    stage = Path(tempfile.mkdtemp(prefix=".sfe-save-", dir=parent)).resolve()
    if not stage.is_relative_to(parent):
        raise ValueError("工程暂存路径不在保存目录内")
    old_xlsx = stage / "previous.xlsx"
    replaced_xlsx = False
    try:
        staged_project = save_project(project, stage / "next.sfeproj")
        staged_xlsx = interruptible_call(_write_workbook, project, stage / "next.xlsx", chart_evidence)
        if xlsx.exists():
            shutil.copyfile(xlsx, old_xlsx)
        begin_commit()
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


def _normalize_saved_measurements(project):
    from .history import checkpoint, start_history
    from .vertical_error import normalize_project_errors
    from .point_rows import restore_empty_slots
    start_history(project)
    if any(t.kind == 'table' for t in project.targets):
        from ..tables.blank_dimensions import compact_project_tables
        compact_project_tables(project)
    legacy_errors = normalize_project_errors(project)
    if legacy_errors:
        checkpoint(project, "error.select_single_endpoint", "system", {
            "prior_double_ends": {k: v for k, v in legacy_errors.items() if v is not None}})
    count = restore_empty_slots(project)
    if count:
        checkpoint(project, 'point.table.empty_rows.recover', 'system', {'rows': count})
    from .category_axis import restore_year_values
    repaired = restore_year_values(project)
    if repaired:
        checkpoint(project, 'point.x_year_values.recover', 'system', {'points': repaired})


def _share_twin_axis_headers(project):
    """刻度、名称、单位完全相同的两个 Y 轴是同一根轴：未命名的那个沿用已有的人工列名，不动刻度和绑定。"""
    from .history import checkpoint
    from .point_table import share_twin_axis_headers
    shared = share_twin_axis_headers(project)
    if shared:
        checkpoint(project, 'point.table.header.twin.recover', 'system', {'axes': [list(pair) for pair in shared]})


def load_project(path: Path) -> WorkbenchProject:
    from ..core.task_feedback import current_control, interruptible_call
    if current_control() is not None:
        return interruptible_call(load_project, path)
    path = Path(path)
    zipped = _is_zip(path)
    if zipped:
        with zipfile.ZipFile(path, "r") as zf:
            data = json.loads(zf.read("manifest.json").decode("utf-8"))
            version = data.get("_snapshot_version", 0)
            if version not in (0, 1):
                raise ValueError("此工程由较新版本保存，请升级软件后再打开。")
            source = data.get("_source") or {}
            entry = source.get("entry") or next(
                (n for n in zf.namelist() if n.startswith("source.") and not n.endswith("/")), None)
            payload = zf.read(entry) if entry and entry in zf.namelist() else None
            if version and payload is None:
                raise ValueError("工程缺少内嵌原文，不能完成自包含核验")
            expected = source.get("sha256")
            if payload is not None and expected and hashlib.sha256(payload).hexdigest() != expected:
                raise ValueError("工程内原文校验失败，文件可能损坏")
            render_digest = data.get("_rendered_pdf_sha256")
            rendered = None
            if version and Path(entry).suffix.lower() == ".docx":
                if not render_digest or "rendered.pdf" not in zf.namelist():
                    raise ValueError("DOCX 工程缺少取点页面快照。请使用完整的工程副本。")
                rendered = zf.read("rendered.pdf")
                if hashlib.sha256(rendered).hexdigest() != render_digest:
                    raise ValueError("DOCX 取点页面快照校验失败，请使用完整的工程副本。")
        project = WorkbenchProject.from_dict(data)
        project.snapshot_version = version
        project.source_document_bytes = payload
        project.rendered_pdf_bytes = rendered
        project.source_document_name = source.get("name") or project.source_document_name or Path(project.document_path).name
        if payload is None and expected and not project.document_hash:
            project.document_hash = expected
    else:
        project = WorkbenchProject.from_dict(json.loads(path.read_text(encoding="utf-8")))
    from .history import _remember_tail, start_history, verified_tail, checkpoint
    if project.operation_history:
        _remember_tail(project, *verified_tail(project))
    else:
        start_history(project, "legacy_import")
    if not project.snapshot_version:
        from .collection_history import restore_collections
        restore_collections(project)
    from .caption_registry import recover_table_identities
    recover_table_identities(project)
    _normalize_saved_measurements(project)
    _share_twin_axis_headers(project)
    prior = {}
    for event in project.operation_history["events"]:
        if event["action"] == "error.select_single_endpoint":
            prior.update(event["details"].get("prior_double_ends", {}))
    if prior:
        for target in project.targets:
            for panel in target.panels:
                for series in panel.series:
                    for point in series.points:
                        if point.point_id in prior:
                            point._historical_error = prior[point.point_id]
    if project.snapshot_version:
        return project
    from .recalc import guard_loaded_project
    guarded = guard_loaded_project(project)
    if guarded:
        checkpoint(project, "calibration.invalid_saved_values", "system", {"masked_points": guarded})
    if zipped:
        from .metric_units import enrich_project_units
        enrich_project_units(project)
        checkpoint(project, "metadata.units.enrich", "system")
    logger.info("工程已恢复(旧格式): %s（%d 个目标）",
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
