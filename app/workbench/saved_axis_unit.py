"""Recover an unlabelled molar flux unit from a saved, independently named axis."""
import re
import string
import unicodedata

import cv2

from .frame_titles import _vertical_lines
from .history import undone_event_ids
from .metric_units import axis_unit_is_manual
from .printed_axis_title import _glyphs, _match, _micro_length


def _read_flux(line, label):
    from ..tables.scientific_ocr import get_table_ocr

    glyphs = _glyphs(cv2.cvtColor(line, cv2.COLOR_BGR2GRAY))
    # Read the amount, gas subscript, length and time powers individually.
    # Other unit grammars retain their original uncertainty.
    if len(glyphs) < 16:
        return None
    opening, *body, closing = glyphs[-15:]
    if _match(opening[2], "(")[0] > .30 or _match(closing[2], ")")[0] > .30:
        return None
    if _micro_length(body[:2]) != 1:
        return None
    symbols = {1:"m", 2:"o", 3:"l", 4:"C", 5:"O", 6:"2", 7:"m", 10:"sS"}
    if any(_match(body[pos][2], choices)[0] > .30 for pos, choices in symbols.items()):
        return None
    _, oy, oxygen = body[5]
    _, sub_y, sub = body[6]
    if sub.shape[0] >= .85*oxygen.shape[0] or sub_y+sub.shape[0] < oy+1.13*oxygen.shape[0]:
        return None
    boxes = [(0,0,line.shape[1],line.shape[0])]
    digits = []
    for pos in (8,11):
        (_,base_y,base), (x,y,sign), (u,v,digit) = body[pos-1:pos+2]
        if (sign.shape[1] < 1.6*sign.shape[0] or _match(sign,"-")[0] > .28
                or y+sign.shape[0]/2 >= base_y+.20*base.shape[0]
                or v+digit.shape[0]/2 >= base_y+.20*base.shape[0]):
            return None
        ratings = sorted(_match(digit, c) for c in string.digits)
        if ratings[0][0] > .46 or ratings[1][0]-ratings[0][0] < .025:
            return None
        digits.append(ratings[0][1])
        boxes.append((max(0,x-2),max(0,min(y,v)-2),u+digit.shape[1]+2,
                      max(y+sign.shape[0],v+digit.shape[0])+2))
    readings = get_table_ocr().read_cells(line,boxes)
    if len(readings)!=3 or min(r["confidence"] for r in readings) < .85:
        return None
    text, area, time = [unicodedata.normalize("NFKC",r["text"]).replace("−","-").replace(" ","")
                        for r in readings]
    if (area,time) != tuple("-"+digit for digit in digits):
        return None
    name = re.escape(label.replace(" ",""))
    if not re.fullmatch(name+r"\([μu]molCO2m-?"+digits[0]+r"[sS]-?"+digits[1]+r"\)",text):
        return None
    return "µmol CO2 m-"+digits[0]+" s-"+digits[1], [r["text"] for r in readings]


def recover_printed_axis_units(engine, project, target):
    """Adopt only missing units. An explicit blank entered by the user stays blank."""
    from .panel_reframe import defer_open_repair
    if target.kind != "chart" or not target.transform or not target.caption:
        return 0
    history = project.operation_history or {}
    undone = undone_event_ids(history)
    edited = {event.get("details",{}).get("axis_id") for event in history.get("events",())
              if event.get("action")=="axis.unit.edit" and event.get("event_id") not in undone}
    changed = 0
    for panel in target.panels:
        if defer_open_repair(project, target, panel):
            continue
        axes = [g for g in panel.axis_groups if g.role=="y"]
        if len(axes)!=1 or not panel.plot_bbox_analysis:
            continue
        axis = axes[0]
        if (axis.side!="left" or axis.unit or not axis.label or axis.group_id in edited
                or axis_unit_is_manual(target,panel,axis) or not re.search(
                    r"(?<!\w)"+re.escape(axis.label)+r"(?!\w)",target.caption)
                or not any(w.get("code")=="AXIS_TITLE_UNCERTAIN" for w in panel.warnings)):
            continue
        image = engine.get_analysis_image(target)
        if image is None:
            continue
        matches = [(reading,box) for line,box in _vertical_lines(image,panel.plot_bbox_analysis)
                   if (reading := _read_flux(line,axis.label))]
        if len(matches) != 1:
            continue
        (axis.unit, reads), box = matches[0]
        panel.warnings.append(dict(code="RESTORED_PRINTED_AXIS_UNIT",level="INFO",
            message=f"已按原图纵轴标题核对单位 {axis.unit}，分别复读了两个上标。",
            axis_group_id=axis.group_id,bbox=box,unit=axis.unit,readings=reads))
        changed += 1
    return changed
