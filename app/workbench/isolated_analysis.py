"""Execute native chart/table operations on a detached crop in a stoppable process."""
from app.core.task_feedback import check_stop, current_control, interruptible_call


def _compute_crop(source, snapshot, pixels, axis_context, panel_id, operation, config, verify_config, ocr_options,
                  review_table, allow_emptied):
    from app.io.document import Document
    from app.workbench.engine import NoPointCandidates, PointExtractionUnavailable, WorkbenchEngine
    from app.workbench.models import ExtractionTarget
    from app.tables.structure_review import review_structure

    def local_ocr():
        from app.core.compute_manager import ComputeManager
        from app.ocr.ocr_engine import get_ocr_engine
        compute_settings, ocr_settings = ocr_options
        return get_ocr_engine(ComputeManager(**compute_settings), ocr_settings)

    engine = WorkbenchEngine(ocr_provider=local_ocr if ocr_options else None)
    engine._llm_config_provider = lambda: config
    engine._verify_config_provider = lambda: verify_config
    if review_table:
        engine.table_structure_reviewer = lambda image, tokens, issues: review_structure(image, tokens, issues, config)
    target = ExtractionTarget.from_dict(snapshot)
    if axis_context is not None:
        target._model_axis_context = axis_context
    if pixels is not None:
        target._analysis_image = pixels
    engine.document = Document(source)
    try:
        panel = next((p for p in target.panels if p.panel_id == panel_id), None)
        if operation == 'analysis':
            engine.analyze_target(target)
            result = True
        elif operation == 'table':
            result = engine._extract_table_cells(target)
        elif operation == 'layout':
            from app.vlm.calibration_layout import recognize_layout
            result = recognize_layout(target, engine, config)
        elif operation == 'calibrate':
            engine.calibrate_added_panel(target, panel)
            result = True
        elif operation == 'extract_range':
            try:
                engine.extract_panel_range(target, panel)
                result = True
            except PointExtractionUnavailable as exc:
                result = {'start_reason': str(exc)}
            except NoPointCandidates:
                result = False
        elif operation == 'extract':
            result = engine._reextract_panel(target, panel, engine.get_analysis_image(target),
                                             allow_emptied=allow_emptied)
        else:
            raise ValueError(f'未知的取数任务 {operation}')
        return result, target.to_dict()
    finally:
        engine.document.close()


def isolated_crop(engine, target, operation, panel=None, *, allow_emptied=False):
    """Return (used_process, result). Keep injected engines available to offline callers."""
    from app.workbench.models import ExtractionTarget
    source = getattr(engine.document, 'path', None)
    provider = getattr(engine, '_ocr_provider', None)
    options = getattr(provider, 'process_options', None)
    if current_control() is None or not source or (operation != 'table' and options is None):
        return False, None
    config = getattr(engine, '_llm_config_provider', None)
    verify = getattr(engine, '_verify_config_provider', None)
    result, fields = interruptible_call(
        _compute_crop, source, target.to_dict(), getattr(target, '_analysis_image', None),
        getattr(target, '_model_axis_context', None),
        panel.panel_id if panel else None, operation, config() if config else None, verify() if verify else None,
        options() if options else None, callable(getattr(engine, 'table_structure_reviewer', None)), allow_emptied)
    check_stop()
    incoming = ExtractionTarget.from_dict(fields)
    if panel is not None:
        incoming_panel = next(p for p in incoming.panels if p.panel_id == panel.panel_id)
        panel.__dict__.update(vars(incoming_panel))
        incoming.panels[incoming.panels.index(incoming_panel)] = panel
    target.__dict__.update(vars(incoming))
    return True, result
