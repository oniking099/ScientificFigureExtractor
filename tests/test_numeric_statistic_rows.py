"""The actual table/export route must keep ANOVA probabilities dimensionless."""
import numpy as np
import pymupdf
import pytest
from openpyxl import Workbook

from app.io.exporter import build_user_sheet
from app.tables.scientific_ocr import get_table_ocr
from app.tables.source_extraction import extract_source_table
from app.workbench.models import ExtractionTarget, WorkbenchProject
from tests.test_table_source_extraction import real_table


def test_printed_probability_in_a_flux_column_stays_numeric_and_unscaled(real_table):
    source,bounds,_ = real_table
    # In-memory branch of the real rows. Vary one unit, two statistics and the
    # next group to exercise entry into and exit from the dimensionless block.
    with pymupdf.open() as copy:
        copy.insert_pdf(source.parent,from_page=source.number,to_page=source.number)
        page = copy[0]
        for box in [(324,212.5,329,218.5),(353.6,359,358.1,364),(350.2,371,361.1,376),
                    (25,379.2,570,392)]:
            page.add_redact_annot(pymupdf.Rect(box),fill=False)
        page.apply_redactions(images=0,graphics=0)
        page.insert_text((345,364.8),"0.031",fontsize=9,fontname="tiro")
        page.insert_text((345,376.8),"0.042",fontsize=9,fontname="tiro")
        page.insert_text((41,389),"Series B",fontsize=9,fontname="tiro")
        page.insert_text((335,389),"0.20 ± 0.03",fontsize=9,fontname="tiro")
        pix = page.get_pixmap(clip=bounds,dpi=300)
        image = np.frombuffer(pix.samples,np.uint8).reshape(pix.height,pix.width,3)
        cells,head = extract_source_table(image,page,bounds,ocr=get_table_ocr(),figure_no="Table 1")
    grid = {(c["row"],c["col"]):c for c in cells}
    assert grid[0,6]["source_unit"].startswith("mol")
    for row,value,y in [(10,.031,361),(11,.042,373)]:
        entry = grid[row,6]
        assert (entry["row_role"],entry["text"]) == ("statistic",value)
        x0,y0,x1,y1 = entry["source_bbox"]
        assert x0 < 355 < x1 and y0 < y < y1
        assert grid[row,7]["text"] is None and grid[row,2]["text"] in ("*","**")
    target = ExtractionTarget(kind="table",page_no=9,figure_no="Table 1",
                              table_cells=cells,table_header_rows=head)
    sheet = build_user_sheet(Workbook(),WorkbenchProject(targets=[target]))
    assert sheet["G2"].value == pytest.approx(.20*1_000_000)
    assert sheet["H2"].value == pytest.approx(.03*1_000_000)
    assert [(sheet[f"G{r}"].value,sheet[f"G{r}"].data_type) for r in (11,12)] == [(.031,"n"),(.042,"n")]
    assert grid[12,6]["row_role"] == "observation" and sheet["G13"].value == pytest.approx(200_000)
