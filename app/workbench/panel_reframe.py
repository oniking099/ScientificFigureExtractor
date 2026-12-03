"""Review scope-dependent evidence without editing the observations it describes."""
from copy import deepcopy

from ..models.schemas import BBox, Point
from .vertical_error import error_location


_SCOPE_EVIDENCE = (
    'point_region_evidence', 'reading_bbox', 'coordinate_system_id', 'calibration_layout',
    'smart_layout', 'smart_calibration_v1', 'model_calibration', 'calibration_candidates_v1',
    'raster_bar_chart', 'last_point_extraction', 'printed_panel_identity', 'shared_scale_sources',
    'legend_units', 'semantic_report', 'needs_region', 'unresolved_multi_panel',
)
_SCOPE_WARNINGS = {
    'MULTI_PANEL_LAYOUT_PENDING', 'MANUAL_POINTS_OUTSIDE_PANEL', 'RANGE_POINTS_RETAINED',
    'VLM_BAR_CANDIDATES', 'SMART_BAR_POINT_CONFLICT', 'REEXTRACT_MANUAL_SERIES_PRESERVED',
    'VLM_SUGGEST_DELETE', 'VLM_REVIEW_STATUS',
}


def region_owner(target, panel, image_size):
    transform = target.transform
    return dict(target_id=target.target_id, panel_id=panel.panel_id, page=target.page_no,
                crop=list(target.bbox_pt), clip=list(transform.clip_pt or transform.bbox_pt) if transform else None,
                dpi=target.analysis_dpi, image_size=list(image_size), origin_box=list(panel.bbox_analysis))


def panel_reframe_owner(project, target, panel, image_size):
    owner = region_owner(target, panel, image_size)
    owner.update(document_hash=getattr(project, 'document_hash', ''),
                 project_created_at=getattr(project, 'created_at', None),
                 isolation=list(panel.isolation_bbox) if panel.isolation_bbox is not None else None,
                 revision=panel.collection.get('panel_reframe', {}).get('revision', 0))
    transform = target.transform
    if transform and (tuple(transform.sub_origin) != (0, 0) or transform.sub_scale != 1):
        owner.update(sub_origin=list(transform.sub_origin), sub_scale=transform.sub_scale)
    return owner


def pending_reframe_scope(project, engine):
    """Only a restorable draft may defer the selected panel's automatic open-time repairs."""
    state = project.view_state
    draft = state.get('pending_reframe') if state.get('stage') == 'axis' else None
    owner = draft.get('owner') if isinstance(draft, dict) else None
    if (not isinstance(owner, dict) or not owner.get('target_id') or not owner.get('panel_id')
            or owner['target_id'] != state.get('target_id')
            or owner.get('panel_id') != state.get('panel_id') or not project.document_hash
            or getattr(engine.document, 'file_hash', None) != project.document_hash):
        return None
    matches = [(t, p) for t in project.targets if t.kind == 'chart' and t.target_id == owner['target_id']
               for p in t.panels if p.panel_id == owner['panel_id']]
    if len(matches) != 1:
        return None
    target, panel = matches[0]
    transform = target.transform
    size = owner.get('image_size')
    if (not isinstance(size, list) or len(size) != 2 or not transform
            or (transform.page_no, tuple(transform.bbox_pt), transform.dpi) != (
                target.page_no, tuple(target.bbox_pt), target.analysis_dpi)
            or owner != panel_reframe_owner(project, target, panel, size)):
        return None
    try:
        image = engine.get_analysis_image(target)
        if image is None or size != [image.shape[1], image.shape[0]]:
            return None
        engine._manual_panel_bounds(target, draft.get('rect'))
    except (IndexError, OSError, RuntimeError, TypeError, ValueError):
        return None
    return target.target_id, panel.panel_id


def defer_open_repair(project, target, panel):
    return bool(panel.collection.get('panel_reframe')
                or getattr(project, '_opening_reframe_scope', None) == (target.target_id, panel.panel_id))


def _measured_frame(panel, region):
    frame = panel.plot_bbox_analysis
    if not frame or not all(region.contains(Point(*xy)) for xy in (frame[:2], frame[2:])):
        return None
    # Old manual groups and empty templates often set plot = ownership = ROI.
    # Only positive evidence of physical axes makes an old frame reusable.
    previous = panel.collection.get('panel_reframe', {})
    evidence = panel.collection.get('point_region_evidence', {})
    printed = panel.collection.get('printed_panel_identity', {})
    manual_outer = evidence.get('source') == 'manual' and frame == panel.bbox_analysis
    if (tuple(printed.get('frame') or ()) == frame
            or tuple(previous.get('retained_measured_frame') or ()) == frame
            or (evidence.get('source') in ('pdf_frame', 'image_frame', 'shared_raster_frame')
                and tuple(evidence.get('bbox') or ()) == frame)
            or (not manual_outer and any(w.get('code') == 'INDEPENDENT_XY_FRAME'
                                         for w in panel.warnings))):
        return frame
    return None


def _endpoint_pixels(point):
    observed = error_location(point)
    if observed is not None:
        yield '纵向误差端点', observed
    # A legacy double-end record can coexist with the user's selected endpoint.
    evidence = point.extra.get('error_endpoint_evidence') or {}
    for name, side, y in (('上端点', 'upper', point.error_pixel_upper),
                          ('下端点', 'lower', point.error_pixel_lower)):
        if y is not None and (observed is None or y != observed[1]):
            x = evidence.get('x', point.pixel_x) if evidence.get('side') == side else point.pixel_x
            yield name, (x, y)
    for name, x in zip(('左端点', '右端点'), point.extra.get('error_x_pixels') or ()):
        if x is not None:
            yield name, (x, point.pixel_y)


def _point_warnings(panel, region):
    from .calibration_recovery import tied_cap_warnings
    for series in panel.series:
        for point in series.points:
            owner = dict(point_id=point.point_id, series_id=series.series_id, level='WARNING')
            center = Point(point.pixel_x, point.pixel_y)
            outside = not region.contains(center)
            if outside:
                yield dict(owner, code='REFRAME_POINT_OUTSIDE', pixel=[center.x, center.y],
                           message=f'{series.name} 的点 ({center.x:.2f}, {center.y:.2f}) 在新框外，请核对归属。')
            for kind, (x, y) in _endpoint_pixels(point):
                endpoint_outside = not region.contains(Point(x, y))
                if outside or endpoint_outside:
                    where = '在新框外' if endpoint_outside else '对应的中心点在新框外'
                    yield dict(owner, code=('REFRAME_ENDPOINT_OUTSIDE' if endpoint_outside
                                            else 'REFRAME_ENDPOINT_OWNER_OUTSIDE'),
                               pixel=[x, y], endpoint=kind,
                               message=f'{series.name} 的{kind} ({x:.2f}, {y:.2f}) {where}，请核对。')
            yield from tied_cap_warnings(point, region)


def _tick_warnings(target, panel, bounds):
    for axis in panel.axis_groups:
        dimension = 0 if axis.role == 'x' else 1
        for tick in (*axis.ticks, *axis.draft_ticks):
            if tick.pixel is None:
                continue
            pos = tick.image_position
            ref = axis.reference_page_ticks.get(tick.tick_id)
            reference_pixel = target.transform.page_to_analysis(*ref) if ref and target.transform else None
            # External labels can be on another row/column on the same page.
            # They remain legitimate while their receiver lies on the new axis span.
            shared = (ref is not None or (tick.source or '').startswith('inherited:')
                      or axis.calibration_evidence.get('shared_source_id')
                      or panel.collection.get('shared_scale_sources', {}).get(axis.role))
            lo, hi = bounds[dimension], bounds[dimension + 2]
            projected = ref is None or (reference_pixel is not None and lo <= reference_pixel[dimension] <= hi)
            local = pos is None or shared or (bounds[0] <= pos[0] <= bounds[2] and bounds[1] <= pos[1] <= bounds[3])
            if lo <= tick.pixel <= hi and projected and local:
                continue
            location = (f'({pos[0]:.2f}, {pos[1]:.2f})' if pos is not None
                        else f'{axis.role.upper()}={tick.pixel:.2f}')
            item = dict(code='REFRAME_TICK_OUTSIDE', level='WARNING', axis_group_id=axis.group_id,
                        tick_id=tick.tick_id, axis_pixel=tick.pixel,
                        message=f'{axis.role.upper()} 轴刻度「{tick.text}」在原图 {location}，请核对与新框的对应。')
            if pos is not None:
                item['pixel'] = list(pos)
            if ref is not None:
                item.update(reference_page=target.page_no, reference_page_pt=list(ref))
                item['message'] += f' 引用位于原文第 {target.page_no} 页 ({ref[0]:.2f}, {ref[1]:.2f} pt)。'
                if reference_pixel is not None:
                    item['reference_pixel'] = list(reference_pixel)
            yield item


def prepare_reframe(target, panel, bounds):
    """Stage every change before publishing any part of the new scope."""
    region = BBox(*bounds)
    frame = _measured_frame(panel, region)
    collection = deepcopy(panel.collection)
    old = {key: list(value) if value is not None else None for key, value in (
        ('bbox_analysis', panel.bbox_analysis), ('isolation_bbox', panel.isolation_bbox),
        ('plot_bbox_analysis', panel.plot_bbox_analysis))}
    previous = collection.pop('panel_reframe', {})
    archive = {key: collection.pop(key) for key in _SCOPE_EVIDENCE if key in collection}
    # Adopted axis IDs, their manual provenance and explicit shared-source choices
    # still belong to these measurements. Review of the old region does not.
    state = collection.get('calibration_state_v1', {})
    if state:
        archive['calibration_state_v1'] = deepcopy(state)
        state.pop('review', None)
        for adopted in state.get('axes', {}).values():
            adopted['review_current'] = False

    warnings = []
    for warning in panel.warnings:
        code = warning.get('code', '')
        if code.startswith('REFRAME_'):
            continue
        if (code in _SCOPE_WARNINGS or warning.get('crop_bbox') or warning.get('calibration_choices')
                or (code == 'INDEPENDENT_XY_FRAME' and frame is None)):
            archive.setdefault('warnings', []).append(deepcopy(warning))
        else:
            warnings.append(warning)
    if frame is None:
        reason = '旧绘图区的轴线不能在新框内确认' if panel.plot_bbox_analysis else '当前缺少实测绘图区'
        warnings.append(dict(code='REFRAME_PLOT_UNVERIFIED', level='WARNING',
                             message=f'{reason}。已有刻度、定标和数值已保留，请在原图核对。'))
    elif state:
        warnings.append(dict(code='REFRAME_CALIBRATION_REVIEW', level='WARNING',
                             message='已保留实测绘图区和已有刻度。旧范围的定标复核记录已归档，请核对。'))
    warnings.extend(_point_warnings(panel, region))
    warnings.extend(_tick_warnings(target, panel, bounds))
    for other in target.panels:
        if other is not panel and region.iou(BBox(*other.bbox_analysis)) > 0:
            warnings.append(dict(code='REFRAME_OVERLAP', level='INFO', other_panel_id=other.panel_id,
                                 message=f'新范围与子图「{other.label}」重叠，各组数据仍归原组。'))
    collection['panel_reframe'] = dict(revision=previous.get('revision', 0) + 1, previous_geometry=old,
                                       previous_evidence=archive,
                                       retained_measured_frame=list(frame) if frame else None)
    collection['point_region_evidence'] = dict(source='manual', bbox=list(bounds))
    collection['range_reextract_pending'] = True
    return frame, collection, warnings
