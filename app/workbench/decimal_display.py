"""Presentation precision for selected cells. Measurements and fits keep their source values."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from math import isfinite
import re


_NUMBER = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?')
_LABEL_COLUMN = re.compile(r'\b(?:dates?|treatments?|categor(?:y|ies)|series|groups?|class(?:es)?|types?)\b'
                           r'|日期|处理|类别|系列|组别|分组|组号', re.I)


def decimal_text(value):
    """Return three decimal places, omitting just the third place when it is zero."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        return None
    spelling = str(value).strip().replace('−', '-')
    if not _NUMBER.fullmatch(spelling):
        return None
    if isinstance(value, str) and re.fullmatch(r'[+-]?(?:0[0-9]+|[0-9]{16,})', spelling):
        return None  # Keep padded codes and long textual identifiers verbatim.
    try:
        number = Decimal(spelling)
        if number.adjusted() > 308 or not isfinite(float(number)):
            return None
        with localcontext() as ctx:
            ctx.prec = max(ctx.prec, number.adjusted() + 5)
            rounded = number.quantize(Decimal('0.001'), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return None
    text = format(abs(rounded) if rounded.is_zero() else rounded, 'f')
    return text[:-1] if text.endswith('0') else text


def is_decimal_cell(panel, object_id, field):
    return field in panel.point_table.get('decimal_display_cells', {}).get(object_id, ())


def mark_decimal_cell(panel, object_id, field):
    settings = panel.point_table.setdefault('decimal_display_cells', {})
    fields = settings.setdefault(object_id, [])
    if field not in fields:
        fields.append(field)


def numeric_condition_text(value, title):
    from app.io.paper_sheet import _TEXT_DIMENSION, _condition_value

    label = str(title or '').strip().replace('_', ' ').replace('-', ' ')
    if (_TEXT_DIMENSION.search(label) or _LABEL_COLUMN.search(label)
            or label.casefold() in ('year', '年份')):
        return None
    numeric, mask = _condition_value(label, value)
    if mask:
        return None
    if isinstance(numeric, str) and not re.fullmatch(r'[+-]?(?:0|[1-9][0-9]*)?\.[0-9]+(?:[eE][+-]?[0-9]+)?',
                                                    numeric.strip()):
        return None
    return decimal_text(value)


def point_decimal_text(panel, point, field, shown, title=''):
    from .category_axis import displayed_x, is_category_axis
    from .point_cells import NUMERIC_FIELDS
    from .visible_cells import point_workbook_value

    if field in point.extra.get('invalid_cells', {}):
        return None
    if field in NUMERIC_FIELDS:
        if field == 'x_value':
            axis = panel.group('x')
            if (is_category_axis(axis) or (axis and axis.model_type == 'datetime')
                    or isinstance(displayed_x(axis, point), str)):
                return None
        return decimal_text(point_workbook_value(panel, point, field, shown))
    if field.startswith(('factor:', 'custom:')):
        return numeric_condition_text(shown, title)
    return None


def formatted_point_decimal(panel, point, field, shown, title=''):
    if is_decimal_cell(panel, point.point_id, field):
        return point_decimal_text(panel, point, field, shown, title)
    return None
