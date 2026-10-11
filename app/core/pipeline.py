"""任务处理流水线（Phase 2-13 全链路）。

阶段：LOADING → PREPROCESSING → OCR → DETECTING → PARSING → VALIDATING → REVIEW。
- 每个文件独立处理、单文件/单图/单表失败只降级不中断（第四十二节）
- 原生 PDF 优先矢量线 + 文本层（第二十九节）
- 图表经 FigureOrchestrator 分类分发到各解析器
- 最终结果（records/tables/validation）落盘 final/ 供审核与导出
"""

from __future__ import annotations

import json
from pathlib import Path

import cv2

from ..core.exceptions import InputError, TaskError
from ..core.logger import get_logger, set_context, stage_timer
from ..core.task_manager import TaskController, TaskState, compute_file_hash
from ..detection.page_analyzer import PageAnalyzer
from ..io.image_loader import ImageLoader
from ..io.pdf_loader import PDFLoader, PageImage, page_image_to_meta
from ..models.schemas import BBox, Region, RegionKind
from ..ocr.ocr_result import OCRItem, OCRPageResult
from ..preprocessing.image_preprocessor import ImagePreprocessor

logger = get_logger("core.pipeline")

figure_kind, table_kind = RegionKind.FIGURE, RegionKind.TABLE


def path_name(controller, page_no: int) -> str:
    """无 file_hash 时的缓存退路：任务目录名 + 页码。"""
    return f"{controller.task.task_id}-p{page_no}"


class Pipeline:
    """以 TaskController 为唯一交互界面的阶段式流水线。"""

    def __init__(self, services: "dict | None" = None) -> None:
        self.services = services or {}
        self._preprocessor = ImagePreprocessor()
        self._page_analyzer = PageAnalyzer()
        self._file_records: list[dict] = []
        self._ocr_engine = None
        self._orchestrator = None
        # 缓存（第三十九节）与页面级并行（第四节）
        from .cache_manager import ALGORITHM_VERSION, CacheManager, cache_key

        cache_dir = Path(str(self._cfg("cache.dir", ".cache")))
        if not cache_dir.is_absolute():
            config = self.services.get("config")
            cache_dir = config.resolve_path(str(self._cfg("cache.dir", ".cache"))) \
                if hasattr(config, "resolve_path") else cache_dir
        self._cache = CacheManager(cache_dir, enabled=bool(self._cfg("cache.enabled", True)))
        self._algo_version = ALGORITHM_VERSION
        self._cache_key = cache_key
        workers = self._cfg("parallel.cpu_workers", 1)
        self._page_workers = max(1, int(workers)) if isinstance(workers, (int, float)) else 1

    # ------------------------------------------------------------------ 入口

    def run(self, controller: TaskController) -> None:
        task = controller.task
        controller.set_state(TaskState.LOADING, 0.05, "校验输入文件")

        files_ok, files_failed = [], []
        total = len(task.input_files)
        for index, path in enumerate(task.input_files):
            controller.check_cancel()
            set_context(file=path.name)
            try:
                with stage_timer(logger, f"处理输入 {path.name}"):
                    file_hash = compute_file_hash(path)
                    self._file_records.append({
                        "file": path.name, "file_hash": file_hash,
                        "size_bytes": path.stat().st_size,
                    })
                    self._process_file(controller, path, index)
                files_ok.append(path.name)
            except Exception as exc:
                logger.exception("输入文件处理失败: %s", path.name)
                files_failed.append({"file": path.name, "error": str(exc)})
            controller.set_state(
                TaskState.LOADING,
                0.05 + 0.95 * (index + 1) / total,
                f"已处理 {index + 1}/{total}",
            )
            set_context(file="-")

        controller.check_cancel()
        task.stats.update({
            "files_total": total,
            "files_ok": len(files_ok),
            "files_failed": len(files_failed),
        })
        manifest = {
            "task_id": task.task_id,
            "files": self._file_records,
            "failed_files": files_failed,
            "pipeline_version": "phase13",
        }
        from ..utils.json_utils import dump_json as _dump
        _dump(manifest, task.work_dir / "input" / "manifest.json")
        if files_failed and not files_ok:
            reasons = "; ".join(f"{f['file']}: {f['error']}" for f in files_failed)
            raise TaskError(f"全部 {total} 个输入文件处理失败——{reasons}")
        controller.set_state(
            TaskState.COMPLETED, 1.0,
            f"完成：{len(files_ok)}/{total} 文件，{task.stats.get('records_total', 0)} 条数据记录",
        )

    # ------------------------------------------------------------------ 文件/页面

    def _cfg(self, key: str, default):
        config = self.services.get("config")
        return config.get(key, default) if config else default

    def _config_fingerprint(self) -> str:
        config = self.services.get("config")
        return getattr(config, "config_hash", "no-config") if config else "no-config"

    def _process_file(self, controller: TaskController, path: Path, file_index: int) -> None:
        suffix = path.suffix.lower()
        if suffix == ".pdf":
            pages = PDFLoader(
                target_dpi=self._cfg("preprocessing.target_dpi", 200.0),
                max_page_pixels=int(self._cfg("preprocessing.max_page_pixels", 40_000_000)),
            ).load(path)
        elif suffix in (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp"):
            pages = ImageLoader().load(path)
        else:
            raise InputError(f"不支持的文件类型: {suffix}")

        file_hash = next(
            (r["file_hash"] for r in self._file_records if r["file"] == path.name), ""
        )
        # 页面级并行（第四节）：页面相互独立；OCR 引擎内部有锁保证单实例串行推理
        if len(pages) >= 4 and self._page_workers > 1:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=self._page_workers) as executor:
                for page in executor.map(
                    lambda p: self._process_page(controller, p, file_index, file_hash),
                    pages,
                ):
                    controller.check_cancel()
        else:
            for page in pages:
                controller.check_cancel()
                self._process_page(controller, page, file_index, file_hash)

        self._finalize_file(controller, path, pages, file_index)

    def _process_page(self, controller: TaskController, page: PageImage, file_index: int,
                      file_hash: str = "") -> None:
        page_no = page.page_number
        tag = f"f{file_index + 1:02d}_p{page_no:03d}"

        controller.set_state(TaskState.PREPROCESSING, None, f"第 {page_no} 页预处理")
        result = self._preprocessor.process(page)
        page_path = controller.task.work_dir / "pages" / f"page_{tag}.png"
        cv2.imwrite(str(page_path), result.image)

        meta = page_image_to_meta(page, extra={"ops": result.ops, "image_file": page_path.name})
        meta_path = controller.task.work_dir / "pages" / f"page_{tag}.meta.json"
        from ..utils.json_utils import dump_json as _dump
        _dump(meta, meta_path)

        # OCR（带缓存，第三十九节）：key 含 file_hash/算法版本/配置指纹
        ocr_path = controller.task.work_dir / "ocr" / f"ocr_{tag}.json"
        cache_namespace = "ocr"
        ocr_cache_key = self._cache_key(
            file_hash or path_name(controller, page_no), page_no, round(page.dpi),
            self._algo_version, self._config_fingerprint(),
        )
        cached = self._cache.get(cache_namespace, ocr_cache_key)
        if cached is not None and (cached / "ocr.json").exists():
            ocr_path.parent.mkdir(parents=True, exist_ok=True)
            ocr_path.write_bytes((cached / "ocr.json").read_bytes())
            ocr_result = OCRPageResult.load(ocr_path)
            ocr_result.notes.append("cache-hit")
            logger.info("OCR 缓存命中 %s", tag)
        else:
            controller.set_state(TaskState.OCR, None, f"第 {page_no} 页 OCR")
            ocr_result = self._ocr_page(page, result.image)
            ocr_result.save(ocr_path)
            if self._cache.enabled and ocr_result.engine not in ("none",):
                try:
                    self._cache.put(
                        cache_namespace, ocr_cache_key,
                        files={"ocr.json": ocr_path},
                        meta={"page": page_no, "engine": ocr_result.engine},
                    )
                except Exception:
                    logger.debug("缓存写入失败（忽略）")
        logger.info(
            "OCR 完成 %s: items=%d mean_conf=%.3f engine=%s degraded=%s",
            tag, len(ocr_result.items), ocr_result.mean_confidence,
            ocr_result.engine, ocr_result.degraded,
        )

        controller.set_state(TaskState.DETECTING, None, f"第 {page_no} 页区域检测")
        analysis = self._page_analyzer.analyze(page, ocr_result)
        regions_path = controller.task.work_dir / "regions" / f"regions_{tag}.json"
        regions_path.parent.mkdir(parents=True, exist_ok=True)
        from ..utils.json_utils import dump_json as _dump
        _dump(analysis.to_dict(), regions_path)
        from ..debug.overlay_renderer import save_overlay

        save_overlay(
            result.image, analysis,
            controller.task.work_dir / "debug" / f"overlay_regions_{tag}.png",
        )

        task_stats = controller.task.stats.setdefault("pages", [])
        task_stats.append({
            "tag": tag, "items": len(ocr_result.items),
            "is_scanned": page.is_scanned, "degraded": ocr_result.degraded,
            "mean_confidence": ocr_result.mean_confidence,
            "figures": len(analysis.regions_of(figure_kind)),
            "tables": len(analysis.regions_of(table_kind)),
        })
        logger.info(
            "区域检测完成 %s: figures=%d tables=%d regions=%d",
            tag, task_stats[-1]["figures"], task_stats[-1]["tables"], len(analysis.regions),
        )

    # ------------------------------------------------------------------ 文件级汇总

    def _finalize_file(self, controller: TaskController, path: Path, pages, file_index: int) -> None:
        controller.set_state(TaskState.PARSING, None, f"{path.name} 图表解析")
        records: list = []
        tables: list = []
        try:
            orchestrator = self._get_orchestrator()
            for page in pages:
                tag = f"f{file_index + 1:02d}_p{page.page_number:03d}"
                regions_path = controller.task.work_dir / "regions" / f"regions_{tag}.json"
                if not regions_path.exists():
                    continue
                analysis_dict = json.loads(regions_path.read_text(encoding="utf-8"))
                ocr_result = None
                ocr_path = controller.task.work_dir / "ocr" / f"ocr_{tag}.json"
                if ocr_path.exists():
                    ocr_result = OCRPageResult.load(ocr_path)
                for region_data in analysis_dict["regions"]:
                    if region_data["kind"] not in ("figure", "table"):
                        continue
                    x1, y1, x2, y2 = region_data["bbox"]
                    region = Region(
                        kind=RegionKind(region_data["kind"]), bbox=BBox(x1, y1, x2, y2),
                        page=page.page_number, confidence=region_data["confidence"],
                        evidence=tuple(region_data["evidence"]),
                        region_id=region_data["region_id"],
                    )
                    if region.kind == RegionKind.FIGURE:
                        try:
                            outcome = orchestrator.parse_figure(
                                page, region, ocr_result, path.name,
                                ocr_engine=self._get_ocr_engine(),
                            )
                            records.extend(outcome.records)
                            controller.task.stats.setdefault("figures", []).append({
                                "figure_id": outcome.figure_id,
                                "chart_type": outcome.chart_type,
                                "records": len(outcome.records),
                                "notes": outcome.notes[:3],
                            })
                        except Exception as exc:
                            logger.exception("图表解析失败 %s", region.region_id)
                            controller.task.stats.setdefault("figure_failures", []).append(
                                {"figure_id": region.region_id, "error": str(exc)}
                            )
                    else:
                        tables.extend(
                            self._parse_table_region(controller, page, region, ocr_result, tag)
                        )
        except Exception as exc:
            logger.exception("文件级解析编排失败: %s", path.name)
            controller.task.stats.setdefault("pipeline_warnings", []).append(str(exc))

        try:
            from ..tables.multipage_table import group_continuations

            table_objects = [t for t in tables if hasattr(t, "cells")]
            tables = group_continuations(table_objects)
        except Exception:
            logger.exception("跨页表格合并失败（保留未合并结果）")

        records = self._attach_semantics(records, controller)

        controller.set_state(TaskState.VALIDATING, None, f"{path.name} 数值校验")
        validation_dict = {}
        try:
            from ..validation.validator import Validator

            validation = Validator(
                self._cfg("review.low_confidence_threshold", 0.6)
            ).validate(records, tables=[t for t in tables if hasattr(t, "cells")])
            validation_dict = validation.to_dict()
        except Exception:
            logger.exception("校验失败（跳过）")

        controller.set_state(TaskState.REVIEW, None, f"{path.name} 生成最终结果")
        final = {
            "source_file": path.name,
            "records": [r.to_dict() for r in records],
            "tables": [t.to_dict() for t in tables if hasattr(t, "to_dict")],
            "validation": validation_dict,
            "stats": {
                "records": len(records),
                "tables": len(tables),
                "low_confidence": len(validation_dict.get("low_confidence_indices", [])),
            },
        }
        final_path = controller.task.work_dir / "final" / f"results_{path.stem}.json"
        final_path.parent.mkdir(parents=True, exist_ok=True)
        from ..utils.json_utils import dump_json as _dump
        _dump(final, final_path)
        controller.task.stats["records_total"] = controller.task.stats.get("records_total", 0) + len(records)
        controller.task.stats["low_confidence"] = final["stats"]["low_confidence"]

    def _get_orchestrator(self):
        if self._orchestrator is None:
            from .figure_orchestrator import FigureOrchestrator

            self._orchestrator = FigureOrchestrator(
                value_threshold=self._cfg("review.low_confidence_threshold", 0.6)
            )
        return self._orchestrator

    def _parse_table_region(self, controller, page, region, ocr_result, tag: str):
        from ..detection.caption_detector import TextItem, to_text_items
        from ..tables.table_parser import TableParser

        items = to_text_items(page.text_blocks, ocr_result.items if ocr_result else [])
        engine = self._get_ocr_engine()
        result = TableParser(ocr_engine=engine).parse(
            region.bbox, page.graphics, items, image=page.image,
            page=page.page_number, table_id=region.region_id,
        )
        for table in result.tables:
            table_path = controller.task.work_dir / "tables" / f"table_{tag}_{table.table_id}.json"
            table_path.parent.mkdir(parents=True, exist_ok=True)
            from ..utils.json_utils import dump_json as _dump
            _dump(table.to_dict(), table_path)
        return result.tables

    def _attach_semantics(self, records, controller) -> list:
        """按 figure 匹配 caption，补 error_type/单位（第二十一/三十三节）。

        规则引擎优先；规则无结论（Unknown）且 LLM 已启用时由 LLM 语义兜底。
        """
        from dataclasses import replace as dc_replace

        from ..semantics.caption_parser import parse_caption
        from ..semantics.error_type_parser import resolve_error_type

        captions: list[str] = []
        ocr_dir = controller.task.work_dir / "ocr"
        if ocr_dir.exists():
            for ocr_file in ocr_dir.glob("ocr_*.json"):
                try:
                    data = json.loads(ocr_file.read_text(encoding="utf-8"))
                    for item in data.get("items", []):
                        text = item.get("text", "")
                        if text.lower().startswith(("figure", "fig.", "fig ", "table")):
                            captions.append(text)
                except Exception:
                    continue

        caption_by_number: dict[str, str] = {}
        for caption in captions:
            info = parse_caption(caption)
            if info.number:
                caption_by_number.setdefault(info.number.lower(), caption)

        # LLM 兜底（可选）：每个 caption 一次语义判定
        llm_error_type: dict[str, str] = {}
        llm_resolver = self._get_llm_resolver()
        if llm_resolver is not None and llm_resolver.enabled and captions:
            for number, caption in caption_by_number.items():
                try:
                    result = llm_resolver.resolve_error_type([caption])
                    if result and result != "Unknown":
                        llm_error_type[number] = result
                except Exception:
                    logger.warning("LLM 误差类型判定失败（规则结果继续使用）")

        updated = []
        for record in records:
            digits = "".join(ch for ch in record.figure_id if ch.isdigit())
            caption = caption_by_number.get(digits, "")
            error_type = resolve_error_type(caption) if caption else "Unknown"
            if error_type == "Unknown" and digits in llm_error_type:
                error_type = llm_error_type[digits]
            updates = {"error_type": error_type}
            if caption:
                info = parse_caption(caption)
                if info.units and not record.y_unit:
                    updates["y_unit"] = info.units[0]
            updated.append(dc_replace(record, **updates))
        return updated

    def _get_llm_resolver(self):
        """每次构造（工厂读当下配置，设置保存后即时生效）；失败降级规则模式。"""
        factory = self.services.get("llm_provider")
        if factory is None:
            return None
        try:
            return factory()
        except Exception:
            logger.exception("LLM 初始化失败（语义功能保持规则模式）")
            return None

    # ------------------------------------------------------------------ OCR

    def _ocr_page(self, page: PageImage, preprocessed_image) -> OCRPageResult:
        if not page.is_scanned and page.text_blocks:
            items = [
                OCRItem(
                    text=block.text, raw_text=block.text, confidence=1.0,
                    bbox=block.bbox, page=page.page_number,
                    line_id=block.line_no, block_id=block.block_no,
                    source="pdf-text",
                )
                for block in page.text_blocks
            ]
            return OCRPageResult(
                page=page.page_number, engine="pdf-text-layer",
                device="none", items=items,
                notes=["使用 PDF 原生文本层，未做图像 OCR"],
            )
        engine = self._get_ocr_engine()
        if engine is None:
            return OCRPageResult(
                page=page.page_number, engine="none", degraded=True,
                notes=["Pipeline 未注入 OCR 引擎"],
            )
        return engine.process_page(preprocessed_image, page.page_number)

    def _get_ocr_engine(self):
        if self._ocr_engine is None and "ocr_provider" in self.services:
            with stage_timer(logger, "初始化 OCR 引擎"):
                self._ocr_engine = self.services["ocr_provider"]()
        return self._ocr_engine
