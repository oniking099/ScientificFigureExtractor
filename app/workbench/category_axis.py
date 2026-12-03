"""Category labels at their measured positions, shared by editing and export."""
from math import floor, isfinite
from statistics import median_low

from ..utils.dates import parse_time


def is_category_axis(axis):
    return bool(axis and (axis.model_type == "category" or (
        not axis.manual_model_type and any(t.kind == "category" for t in axis.ticks))))


def _positioned_ticks(axis):
    return sorted((t for t in axis.ticks if t.pixel is not None and isfinite(t.pixel)),
                  key=lambda tick: tick.pixel)


def category_tick(axis, point):
    return category_tick_at_pixel(axis, point.extra.get("bar_group_x_pixel", point.pixel_x))


def category_tick_at_pixel(axis, anchor):
    ticks = _positioned_ticks(axis)
    if not ticks:
        return None
    ordered = sorted(ticks, key=lambda tick: abs(tick.pixel - anchor))
    distance = abs(ordered[0].pixel - anchor)
    if len(ordered) > 1 and abs(ordered[1].pixel - anchor) <= distance:
        return None
    gaps = [right.pixel - left.pixel for left, right in zip(ticks, ticks[1:])
            if right.pixel > left.pixel]
    # Half the usual pitch bounds each label's support, including at both ends.
    if distance > (median_low(gaps) / 2 if gaps else 0):
        return None
    return ordered[0]


def bound_tick(axis, point):
    binding = point.extra.get("category_binding")
    if not binding:
        return category_tick(axis, point)
    if axis.group_id != binding["axis_id"]:
        return None
    return next((t for t in axis.ticks if t.tick_id == binding["tick_id"]), None)


def remember_deleted_category_ticks(panel, axis, removed):
    """Resolve each existing observation against the original, still complete axis."""
    if axis.role != 'x' or not is_category_axis(axis) or not removed:
        return 0
    from .models import DataPoint, ReviewState
    affected = 0
    observations = [p for s in panel.series for p in s.points]
    drafts = [(entry, DataPoint.from_dict(entry['point'])) for entry in panel.point_table.get('draft_rows', {}).values()]
    for point in [*observations, *(p for _, p in drafts)]:
        if 'manual_x_value' in point.extra:
            continue
        binding = point.extra.get('category_binding')
        if binding and binding['axis_id'] != axis.group_id:
            continue
        if not binding and point.x_value is None:
            continue
        tick = bound_tick(axis, point)
        if tick is None or not tick.text:
            continue
        shown = displayed_x(axis, point)
        if binding is None:
            binding = point.extra['category_binding'] = {
                'axis_id': axis.group_id, 'tick_id': tick.tick_id,
                'text': shown, 'from_structural_delete': True}
        if tick.tick_id in removed:
            binding['text'] = shown
            binding['deleted_tick'] = True
            point.extra['calibration_pending'] = sorted(set(point.extra.get('calibration_pending', ())) | {'X'})
            point.extra['preserved_calibration_roles'] = sorted(set(point.extra.get('preserved_calibration_roles', ())) | {'X'})
            point.review_state = ReviewState.FORCED_REVIEW
            affected += 1
    for entry, point in drafts:
        entry['point'] = point.to_dict()
    return affected


def category_tick_needs_review(axis, point):
    binding = point.extra.get('category_binding', {})
    return bool(binding.get('deleted_tick') and axis and axis.group_id == binding['axis_id']
                and bound_tick(axis, point) is None)


def apply_explicit_category_calibration(panel, axis):
    """Only an explicit new fit can release an observation protected by a structural deletion."""
    if axis.role != 'x':
        return
    extras = [p.extra for s in panel.series for p in s.points]
    extras.extend(entry['point'].get('extra', {}) for entry in panel.point_table.get('draft_rows', {}).values())
    for extra in extras:
        binding = extra.get('category_binding', {})
        if binding.get('axis_id') != axis.group_id:
            continue
        if binding.get('deleted_tick') and is_category_axis(axis):
            matches = [t for t in axis.ticks if t.pixel is not None and t.text == binding.get('text')]
            if len(matches) == 1:
                binding['tick_id'] = matches[0].tick_id
                binding.pop('deleted_tick')
        elif binding.get('from_structural_delete'):
            extra.pop('category_binding')


def bind_manual_category(point, axis, text):
    matches = [t for t in axis.ticks if t.text == text and t.pixel is not None]
    tick = matches[0] if len(matches) == 1 else category_tick(axis, point)
    if tick is not None and tick.text != text:
        tick = None
    point.extra.pop("manual_x_value", None)
    point.extra.pop("x_before_rounding", None)
    from .recalc import set_off_plot
    set_off_plot(point, "X", False)
    point.extra["category_binding"] = {"axis_id": axis.group_id,
                                       "tick_id": tick.tick_id if tick else None,
                                       "text": text}
    point.x_value = float(_positioned_ticks(axis).index(tick)) if tick else None


def year_ticks(axis):
    """Year labels are stored as timestamps but print as whole years.

    Only a pure year axis is read this way. An axis that also prints months,
    dates or letters keeps its nearest-label reading.
    """
    if not axis:
        return []
    if any(t.kind in ("month", "full-date", "quarter", "category")
           or (len(t.text.strip()) == 1 and t.text.strip().isalpha()) for t in axis.ticks):
        return []
    return [t for t in axis.ticks if t.kind == "year" and t.value is not None]


def _tick_year(tick):
    text = str(tick.text or "").strip()
    return int(text) if text.isdigit() else None


def _seconds_per_year(ticks, base):
    """Neighbouring printed years give the axis its own scale, whatever clock zone saved it."""
    year = _tick_year(base)
    others = [(abs(t.value - base.value), t) for t in ticks
              if t is not base and _tick_year(t) not in (None, year)]
    if year is None or not others:
        return None
    distance, other = min(others, key=lambda item: item[0])
    return distance / abs(_tick_year(other) - year)


def year_label(axis, value):
    """The printed year nearest to a timestamp, spelled as this axis prints it."""
    ticks = year_ticks(axis)
    if not ticks or isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        return None
    base = min(ticks, key=lambda t: abs(t.value - value))
    step, year = _seconds_per_year(ticks, base), _tick_year(base)
    if step is None or year is None:
        return base.text.strip() if value == base.value else None
    nearest = year + floor((value - base.value) / step + 0.5)
    for tick in ticks:
        if _tick_year(tick) == nearest:
            return tick.text.strip()
    return str(nearest)


def x_scalar(point):
    """The stored X a label is derived from; a typed value outranks the measured one."""
    return point.extra["manual_x_value"] if "manual_x_value" in point.extra else point.x_value


def year_number(axis, point):
    """A year is a quantity the sheet can compute with, unlike other printed labels."""
    label = year_label(axis, x_scalar(point))
    return int(label) if label is not None and label.isdecimal() else None


def displayed_x(axis, point):
    if "manual_x_value" in point.extra:
        label = year_label(axis, point.extra["manual_x_value"])
        return label if label is not None else point.extra["manual_x_value"]
    binding = point.extra.get("category_binding")
    if binding and (is_category_axis(axis) or category_tick_needs_review(axis, point)
                    or (axis is None and binding.get('deleted_tick'))):
        tick = bound_tick(axis, point) if axis else None
        if tick and binding.get('from_structural_delete') and not tick.field_is_manual('value'):
            return tick.text.strip()
        return tick.text if tick else binding["text"]
    if point.x_value is None or not axis or not axis.ticks:
        return point.x_value
    if is_category_axis(axis):
        tick = category_tick(axis, point)
        if tick is None:
            return None
        if tick.text:
            return tick.text if tick.field_is_manual("value") else tick.text.strip()
        return point.x_value
    label = year_label(axis, point.x_value)
    if label is not None:
        return label
    ticks = _positioned_ticks(axis)
    if ticks and any(t.kind in ("month", "full-date") or
                     (len(t.text.strip()) == 1 and t.text.strip().isalpha()) for t in ticks):
        nearest = min(ticks, key=lambda t: abs(t.pixel - point.pixel_x))
        return nearest.text.strip() or point.x_value
    return point.x_value


def category_ordinal(axis, point):
    tick = bound_tick(axis, point)
    binding = point.extra.get("category_binding")
    if tick is None and binding and binding["axis_id"] == axis.group_id and binding["tick_id"] is None:
        nearby = category_tick(axis, point)
        if nearby and nearby.text == binding["text"]:
            tick = nearby
            binding["tick_id"] = tick.tick_id
    if tick is None or tick.pixel is None:
        return None
    return float(_positioned_ticks(axis).index(tick))


def pdf_category_changes(page, transform, panel, axis):
    """Propose a single printed row with two matching labels and measured objects."""
    box = panel.plot_bbox_analysis
    ticks = _positioned_ticks(axis)
    if not box or not is_category_axis(axis) or len(ticks) < 2 or transform is None:
        return []
    top_axis = axis.side == "top"
    words = []
    for x0,y0,x1,y1,label,*_ in page.get_text("words"):
        x, y = transform.page_to_analysis((x0+x1)/2, (y0+y1)/2)
        height = abs(transform.page_to_analysis(x0,y1)[1] - transform.page_to_analysis(x0,y0)[1])
        distance = box[1]-y if top_axis else y-box[3]
        if box[0] <= x <= box[2] and 0 < distance <= 2.5*height:
            words.append((x,y,height,label))
    anchor_rows = []
    for tick in ticks:
        matches = [w for w in words if w[3] == tick.text and abs(w[0]-tick.pixel) <= w[2]/2]
        if len(matches) == 1:
            anchor_rows.append(matches[0])
    if len(anchor_rows) < 2:
        return []
    row_y = median_low(w[1] for w in anchor_rows)
    height = median_low(w[2] for w in anchor_rows)
    if any(abs(w[1]-row_y) > height/2 for w in anchor_rows):
        return []
    words = sorted(w for w in words if abs(w[1]-row_y) <= height/2)
    pitch = median_low(b.pixel-a.pixel for a,b in zip(ticks,ticks[1:]))
    changes = []
    points = [p for s in panel.series for p in s.points]
    for x,y,h,text in words:
        # Multiword labels and duplicate text layers require manual review.
        if sum(abs(other[0]-x) < min(pitch/2, height) for other in words) != 1:
            continue
        nearby = [t for t in ticks if abs(t.pixel-x) < min(h, pitch/3)]
        if len(nearby) == 1:
            tick = nearby[0]
            if tick.text != text and not tick.field_is_manual("value"):
                changes.append((tick, x, y, text))
        elif not nearby and all(abs(t.pixel-x) > pitch/2 for t in ticks):
            if any(abs(p.pixel_x-x) < pitch/2 and category_tick(axis,p) is None for p in points):
                changes.append((None, x, y, label))
    return changes


def restore_year_values(project):
    """Older builds kept a typed year as a bare number on a timestamp axis, which cannot be located."""
    from .models import DataPoint
    from .recalc import axis_model_of, locate_manual_value, validate_axis_group
    repaired = 0
    for target in project.targets:
        for panel in target.panels:
            axis = panel.group("x")
            years = year_ticks(axis)
            if not years:
                continue
            model = axis_model_of(axis) if validate_axis_group(axis)[0] else None
            bounds = panel.plot_bbox_analysis or panel.bbox_analysis
            entries = [(p, p) for s in panel.series for p in s.points]
            entries += [(DataPoint.from_dict(e["point"]), e)
                        for e in panel.point_table.get("draft_rows", {}).values()]
            for point, holder in entries:
                value = point.extra.get("manual_x_value")
                # A year from 1500 to 2200 is never a timestamp this small, except around 1970.
                if (isinstance(value, bool) or not isinstance(value, (int, float))
                        or not isfinite(value) or abs(value) >= 10 ** 8):
                    continue
                text = str(int(value)) if float(value).is_integer() else str(value)
                matches = [t.value for t in years if str(t.text or "").strip() == text]
                if len(matches) == 1:
                    stamp = float(matches[0])
                else:
                    parsed = parse_time(text)
                    if not parsed or parsed.kind != "year" or not isfinite(parsed.sortable):
                        continue
                    stamp = float(parsed.sortable)
                point.extra["manual_x_value"] = point.x_value = stamp
                locate_manual_value(point, "x", model, bounds)
                if holder is not point:
                    holder["point"] = point.to_dict()
                repaired += 1
    return repaired
