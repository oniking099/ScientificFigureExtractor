"""Rebuild old word grids only when their saved automatic result proves their origin."""
import hashlib
import json
from pathlib import Path

import pymupdf

from app.io.document import IMAGE_SUFFIXES, _pixmap_to_bgr
from app.core.logger import get_logger
from app.workbench.history import transaction
from .numeric_export import numeric_table_view


logger = get_logger('tables.recovery')


def table_result_digest(cells):
    fields = ('row', 'col', 'text', 'row_role', 'table_role', 'pair_id', 'source_unit',
              'statistic_type', 'source_identifiers', 'source_bbox', 'colspan', 'rowspan',
              'input_invalid', 'needs_review', 'pending_identifier_cols')
    readings = [[c.get(key) for key in fields] for c in sorted(cells, key=lambda c:(c['row'], c['col']))]
    return hashlib.sha256(json.dumps(readings, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()


def _pristine_targets(project):
    snapshots = {}
    edited = set()
    for event in project.operation_history.get('events', ()):
        details = event.get('details') or {}
        key = details.get('target_id')
        if event.get('action') == 'analysis.complete' and key:
            snapshots[key] = details.get('automatic_result') or {}
        elif key and event.get('actor') == 'human' and event.get('action', '').startswith('table.'):
            edited.add(key)
    for target in project.targets:
        cells = target.table_cells
        if (target.kind != 'table' or target.target_id in edited or not cells
                or target.extraction_mode == 'manual' or target.merged_into or target.continue_table_from):
            continue
        if any('x' not in c or 'y' not in c or 'input_text' in c or 'table_role' in c for c in cells):
            continue
        original = snapshots.get(target.target_id, {})
        if (original.get('table_cells') == cells and original.get('page_no') == target.page_no
                and tuple(original.get('bbox_pt') or ()) == tuple(target.bbox_pt)):
            # The legacy numeric view still supports earlier, usable selections.
            # Only replace a proven automatic grid which the old interpretation rejects.
            try:
                numeric_table_view(target)
            except ValueError:
                yield target


def has_recoverable_tables(project):
    return next(_pristine_targets(project), None) is not None


def recover_table_snapshot(project):
    """Return validated edits for an unopened project from its isolated worker."""
    errors = restore_verified_tables(project)
    tables = {t.target_id: (t.table_cells, t.table_header_rows) for t in project.targets if t.kind == 'table'}
    return errors, tables, project.operation_history


def restore_verified_tables(project):
    targets = list(_pristine_targets(project))
    if not targets:
        return []
    payload = project.rendered_pdf_bytes or project.source_document_bytes
    if not payload:
        return ['旧表待核：工程缺少可复读的原文']
    from .source_extraction import extract_source_table
    from .scientific_ocr import get_table_ocr

    suffix = Path(project.source_document_name or project.document_path).suffix.lower()
    errors = []
    try:
        if not project.rendered_pdf_bytes and suffix in IMAGE_SUFFIXES:
            with pymupdf.open(stream=payload, filetype=suffix.lstrip('.')) as raster:
                payload = raster.convert_to_pdf()
        with pymupdf.open(stream=payload, filetype='pdf') as pdf:
            for target in targets:
                try:
                    page = pdf[target.page_no-1]
                    bounds = pymupdf.Rect(target.bbox_pt) & page.rect
                    if bounds.is_empty:
                        raise ValueError('选框与页面没有重叠')
                    pix = page.get_pixmap(clip=bounds, dpi=int(round(target.analysis_dpi)))
                    cells, header_rows = extract_source_table(
                        _pixmap_to_bgr(pix), page, tuple(bounds), ocr=get_table_ocr(),
                        caption=target.caption, figure_no=target.figure_no)
                    measure_cols = {c['col'] for c in cells if c.get('source_layout_version')
                                    and c.get('table_role') == 'value'}
                    if not any(c['col'] in measure_cols and c['row'] >= header_rows and c.get('source_bbox')
                               and type(c.get('text')) in (int, float) and not c.get('input_invalid') for c in cells):
                        raise ValueError('框内未恢复可核对的单元格')
                    with transaction(project, 'table.source.recover', 'system', {'target_id': target.target_id}):
                        target.table_cells = cells
                        target.table_header_rows = header_rows
                    logger.info("表格原文复核 target=%s cells=%d result_sha256=%s", target.target_id,
                                len(cells), table_result_digest(cells))
                except Exception as exc:
                    errors.append(f'第 {target.page_no} 页 {target.figure_no or "表格"} 保留原稿：{exc}')
                    logger.warning("%s", errors[-1])
    except Exception as exc:
        errors.append(f'旧表原文未能复读：{exc}')
    return errors
