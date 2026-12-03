from copy import deepcopy
from pathlib import Path

import pytest
import pymupdf
from app.io.document import _pixmap_to_bgr
from app.io.exporter import preview_user_sheet
from app.tables.paper_observations import table_observations
from app.tables.source_extraction import extract_source_table
from app.workbench.project_store import load_project


def project(number):
    root = Path(r"D:\project\ACP文献\工程文件\高亮标记邓")
    source = next(root.glob(f"2026-{number} *.sfeproj"), None)
    if source is None:
        pytest.skip(f"原工程 {number} 未安装")
    return load_project(source)


def reread(pr):
    from app.tables.scientific_ocr import get_table_ocr
    t = pr.targets[0]
    with pymupdf.open(stream=pr.source_document_bytes, filetype="pdf") as doc:
        page = doc[t.page_no - 1]
        image = _pixmap_to_bgr(page.get_pixmap(clip=pymupdf.Rect(t.bbox_pt), dpi=300))
        t.table_cells, t.table_header_rows = extract_source_table(
            image, page, t.bbox_pt, ocr=get_table_ocr(), figure_no=t.figure_no, caption=t.caption)


EXPECTED_40 = [
    ("15 May", None, 9.6, 1.5, 135, 49),
    ("21 July", "CF", 11.4, .5, 219, 35),
    ("21 July", "1.0 × O3", 10.8, 1.1, 213, 36),
    ("21 July", "1.5 × O3", 10.5, .8, 196, 19),
    ("30 Aug.", "CF", 7.4, .1, 188, 4),
    ("30 Aug.", "1.0 × O3", 6.8, .2, 165, 11),
    ("30 Aug.", "1.5 × O3", 6.4, .3, 163, 16),
    ("9 Oct.", "CF", 5.5, .4, 118, 11),
    ("9 Oct.", "1.0 × O3", 5.4, .3, 115, 10),
    ("9 Oct.", "1.5 × O3", 4.6, .3, 118, 12),
]


@pytest.mark.parametrize("fresh", [False, True])
def test_40_all_printed_pairs_and_sd(fresh):
    pr = project(40)
    if fresh:
        reread(pr)
    t = pr.targets[0]
    before = deepcopy(t.to_dict())
    obs = list(table_observations(pr, t))
    assert len(obs) == 20
    sheet = preview_user_sheet(pr)
    assert sheet["header"] == ["n(leaves)", "Date", "Gas", "An(umol.m-2.s-1)", "An-SD",
                               "gs(umol.m-2.s-1)", "gs-SD"]
    for row, (date, gas, av, ae, gv, ge) in zip(sheet["rows"], EXPECTED_40, strict=True):
        assert row == [None, date, gas, av, ae, gv*1000000, ge*1000000]
    assert all(o.source_key and o.error_source_key and o.statistic_type == "SD" for o in obs)
    assert t.to_dict() == before


def test_33_retains_corrected_header_and_values():
    pr = project(33)
    t = pr.targets[0]; before = deepcopy(t.to_dict())
    sheet = preview_user_sheet(pr)
    assert sheet["header"] == ["n(leaves)", "O3 level", "Gsw(umol.m-2.s-1)"]
    assert sheet["rows"] == [[None,"NF",381000],[None,"EO3",235000]]
    assert t.to_dict() == before


def test_33_fresh_header_excludes_cropped_caption_tail():
    pr = project(33)
    reread(pr)
    cells = pr.targets[0].table_cells
    assert cells[0]['text']=='O3 level' and 'apo' not in cells[0]['raw_text']
    assert [c['text'] for c in cells if c.get('cell_role')=='value'] == [.238,381,.187,235]


# Independently transcribed from Table 2. Within each section the ordering is
# WW/WS for each increasing printed ozone level; numbers are in paper units.
BLOCKS_35 = [
    ("2018", "Midsummer (August)", "Isohydric (P. angustifolia)",
     [9,2.9,8.8,3.3,7.3,3.7], [.9,.7,.6,.7,1.1,1], [.17,.03,.11,.04,.09,.04], [.02,.01,.01,.01,.01,.01]),
    ("2015", "Midsummer (July–August)", "Isohydric (Q. robur)",
     [11.4,4.3,9.4,4.2], [.3,.6,1.1,.9], [.25,.06,.16,.07], [.03,.01,.02,.02]),
    ("2015", "Midsummer (July–August)", "Intermediate (Q. pubescens)",
     [10.1,6.7,8.8,7.2], [.3,.4,.9,.8], [.27,.13,.18,.12], [.04,.01,.01,.01]),
    ("2015", "Midsummer (July–August)", "Anisohydric (Q. ilex)",
     [11.3,7.8,10.9,8.2], [1.4,.3,.5,.2], [.15,.09,.15,.08], [.03,.01,.02,.01]),
    ("2015", "Late summer (September)", "Isohydric (Q. robur)",
     [6,2.9,3,2.4], [.3,.2,.3,.1], [.11,.07,.10,.08], [.01,.01,.02,.01]),
    ("2015", "Late summer (September)", "Intermediate (Q. pubescens)",
     [8.9,5.3,6,3.2], [.8,.8,.5,1.1], [.13,.08,.10,.07], [.02,.01,.01,.02]),
]


@pytest.mark.parametrize("fresh", [False, True])
def test_35_every_year_species_treatment_and_se(fresh):
    pr = project(35)
    if fresh:
        reread(pr)
    t = pr.targets[0]
    before = deepcopy(t.to_dict())
    obs = list(table_observations(pr,t))
    assert len(obs)==52 and all(o.statistic_type=="SE" and o.n is None for o in obs)
    assert len({o.source_key for o in obs})==52
    sheet = preview_user_sheet(pr)
    assert sheet["header"][-4:] == ["Asat(umol.m-2.s-1)","Asat-SE","Gs(umol.m-2.s-1)","Gs-SE"]
    expected = []
    for year, season, species, a, ae, gs, ge in BLOCKS_35:
        levels = ["AA", "1.5 × AA", "2.0 × AA"] if year=="2018" else ["AA","1.4 × AA"]
        for i in range(len(a)):
            expected.append([None, int(year),season,species,levels[i//2],["WW","WS"][i%2],
                             a[i],ae[i], round(gs[i]*1e6),round(ge[i]*1e6)])
    assert sheet["rows"] == expected
    assert t.to_dict() == before
