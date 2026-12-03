"""Rotate a real Table 1 raster; require the measured values at their original pixels."""
import json
import re

import numpy as np
import pymupdf

from app.tables.scientific_ocr import get_table_ocr
from app.tables.source_extraction import extract_source_table
from tests.test_table_source_extraction import VALUES, real_table


def test_rotated_real_table_preserves_numbers_and_boxes(real_table,tmp_path):
    page,bounds,image = real_table
    height,width = image.shape[:2]
    ocr = get_table_ocr()
    rotation_checks = {}
    for k in (1,2,3):
        turned = np.ascontiguousarray(np.rot90(image,k))
        correction,_ = ocr.table_orientation(turned)
        rotation_checks[k*90] = correction*90 if correction is not None else None
        assert correction == (-k)%4
    # After a clockwise 90° image rotation, the crop occupies swapped page extents.
    bx,by,X,Y = bounds
    rotated_bounds = (bx,by,bx+Y-by,by+X-bx)
    cells,_ = extract_source_table(turned,None,rotated_bounds,ocr=ocr)
    grid = {(c["row"],c["col"]):c for c in cells}
    # Independent physical evidence: native glyph boxes for each printed mean±error.
    groups = []
    for block in page.get_text("dict",clip=pymupdf.Rect(bounds),flags=0)["blocks"]:
        for line in block.get("lines",()):
            text = "".join(s["text"] for s in line["spans"])
            if re.match(r"^\s*\d+\.\d+\s*±\s*\d+",text):
                groups.append(line["bbox"])
    groups.sort(key=lambda b:(b[1]+b[3])/2)
    assert len(groups)==45
    results = []
    for row,values in enumerate(VALUES):
        boxes = sorted(groups[row*5:(row+1)*5],key=lambda b:b[0])
        for col,box in enumerate(boxes):
            x,y,X,Y = box
            expected = (bx+bounds[3]-Y,by+x-bx,bx+bounds[3]-y,by+X-bx)
            for j in (0,1):
                cell = grid[row+1,2+2*col+j]
                a,b,c,d = cell["source_bbox"]
                assert expected[0] <= (a+c)/2 <= expected[2] and expected[1] <= (b+d)/2 <= expected[3]
                assert cell["source_rotation_ccw"] == 90
                if not cell.get("input_invalid"):
                    assert cell["text"] == values[col*2+j]
                results.append(dict(row=row+1,physical_column=col+1,role=("mean","error")[j],
                                    expected=values[col*2+j],actual=cell["text"],
                                    pending=bool(cell.get("input_invalid")),bbox=cell["source_bbox"],
                                    independently_rotated_pdf_box=expected))
    assert sum(not v["pending"] for v in results)>=60
    (tmp_path/"方向核验.json").write_text(json.dumps(
        dict(project="2026-8 Marra",page=9,source_bounds=bounds,source_pixels=[width,height],
             observed_ccw_correction=rotation_checks,rotated_bounds=rotated_bounds,objects=results),
        ensure_ascii=False,indent=2),encoding="utf-8")


def test_isolated_sideways_label_needs_positive_evidence():
    with pymupdf.open() as doc:
        page = doc.new_page(width=125,height=25)
        page.insert_text((3,18),"Transpiration",fontname="tiro",fontsize=16)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(4,4),alpha=False)
        word = np.frombuffer(pix.samples,np.uint8).reshape(pix.height,pix.width,3)
    ocr = get_table_ocr()
    for k in (1,3):
        image = np.ascontiguousarray(np.rot90(word,k))
        box = (0,0,image.shape[1],image.shape[0])
        item, = ocr.read_cells(image,[box])
        assert item["text"] == "Transpiration" and item["quarter_turns"] == (-k)%4
