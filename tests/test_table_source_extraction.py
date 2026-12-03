"""Independent transcription of the user's page 9 Table 1, including the ANOVA block."""
import json
from pathlib import Path
import zipfile

import numpy as np
import pymupdf
import pytest


PROJECTS = Path(r'D:\project\ACP文献\工程文件\高亮标记邓')
VALUES = [
    [0,0,14.68,1.03,.20,.03,44.40,1.15,.75,0],
    [0,0,13.08,.75,.14,.01,43.77,1.37,.73,.01],
    [0,0,12.85,.91,.17,.01,40.43,3.17,.75,.01],
    [.44,.12,8.05,.22,.07,0,52.10,.64,.73,.01],
    [2.03,1.11,7.47,1.13,.10,.01,39.90,3.55,.71,.02],
    [2.12,1.41,7.92,1.02,.10,.01,41.27,5.78,.64,.01],
    [1.29,.71,8.62,.32,.09,.01,54.77,2.54,.74,.01],
    [1.31,.62,6.68,.65,.10,.01,42.97,5.49,.75,.02],
    [9.06,3.24,3.73,.60,.08,.02,46.77,5.20,.72,.01],
]
STATS = [['*','**','–','*','**'],['**','***','***','–','**'],['*','–','–','–','**']]


@pytest.fixture
def real_table():
    source = next(PROJECTS.glob('2026-8 Marra*.sfeproj'), None)
    if source is None:
        pytest.skip('The original project is not installed')
    with zipfile.ZipFile(source) as bundle:
        target = json.loads(bundle.read('manifest.json'))['targets'][0]
        with pymupdf.open(stream=bundle.read('source.pdf')) as document:
            page = document[target['page_no'] - 1]
            bounds = target['bbox_pt']
            pix = page.get_pixmap(clip=bounds, dpi=300)
            image = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
            yield page, bounds, image


def test_page_table_source_grid(real_table,tmp_path):
    from app.workbench.engine import WorkbenchEngine
    from app.workbench.models import ExtractionTarget
    page,bounds,_ = real_table
    path = tmp_path/'source.pdf'
    page.parent.save(path)
    engine = WorkbenchEngine()
    engine.load_document(path)
    target = ExtractionTarget(kind='table',page_no=page.number+1,bbox_pt=tuple(bounds),figure_no='Table1')
    try:
        engine.analyze_target(target)
        cells = target.table_cells
        assert target.table_header_rows==1 and target.chart_type=='table' and target.panels==[]
        # Normal analysis of a materialized target must preserve the user's grid.
        assert engine.analyze_target(target).table_cells is cells
    finally:
        engine.document.close()
    grid = {(c['row'], c['col']): c for c in cells}
    assert grid[0,0]['text'] == 'O3×Time' and grid[0,0]['colspan'] == 2
    assert grid[0,4]['text'] == 'Asat(umol.m-2.s-1)' and grid[0,5]['text'] == 'Asat-error'
    assert grid[0,4]['source_unit'] == grid[0,5]['source_unit']
    assert all(grid[0,c]['statistic_type'] == 'SE' for c in range(2,12))
    for r, expected in enumerate(VALUES, 1):
        for c, number in enumerate(expected, 2):
            cell = grid[r,c]
            assert cell['text'] == number and not cell.get('input_invalid'), (r,c,cell)
            assert len(cell['source_bbox']) == 4
    for r, expected in enumerate(STATS, 10):
        for c, symbol in enumerate(expected):
            cell = grid[r,c*2+2]
            assert (cell['text'], cell['row_role'], cell['colspan']) == (symbol,'statistic',2)
    assert [grid[r,1]['text'] for r in range(1,10)] == ['AA','1.5×','2.0×']*3
    assert [grid[r,0]['text'] for r in (1,4,7)] == ['T0','T1','T2']
    assert grid[2,2]['identifier_source_rows']=={'0':1,'1':2}
    assert grid[5,2]['identifier_source_rows']=={'0':4,'1':5}


def test_raster_only_does_not_accept_incorrect_measurements(real_table):
    from app.tables.scientific_ocr import get_table_ocr
    from app.tables.source_extraction import extract_source_table
    _, bounds, image = real_table
    cells, _ = extract_source_table(image, None, bounds, ocr=get_table_ocr())
    grid = {(c['row'], c['col']): c for c in cells}
    verified = 0
    for r, expected in enumerate(VALUES, 1):
        for c, number in enumerate(expected, 2):
            cell = grid[r,c]
            if cell.get('input_invalid'):
                assert 'input_text' in cell and cell.get('source_bbox')
            else:
                assert cell['text'] == number, (r,c,cell)
                verified += 1
    assert verified >= 60
    for r in range(1,10):
        for c,truth in ((0,('T0','T1','T2')[(r-1)//3] if r in (1,4,7) else None),
                        (1,('AA','1.5×','2.0×')[(r-1)%3])):
            entry = grid[r,c]
            assert entry['cell_role']=='identifier'
            assert entry.get('input_invalid') or entry['text']==truth, (r,c,entry)
    for r,expected in enumerate(STATS,10):
        assert [grid[r,2*c+2]['text'] for c in range(5)] == expected


def test_headerless_continuation_uses_source_bands(real_table,tmp_path):
    from copy import deepcopy
    from app.tables.scientific_ocr import get_table_ocr
    from app.tables.source_extraction import extract_source_table
    from app.tables.table_merge import merge_table_targets
    page,bounds,_ = real_table
    def read(top,bottom):
        clip = (bounds[0],top,bounds[2],bottom)
        pix = page.get_pixmap(clip=clip,dpi=300)
        image = np.frombuffer(pix.samples,np.uint8).reshape(pix.height,pix.width,3)
        return extract_source_table(image,page,clip,ocr=get_table_ocr(),figure_no='Table1')
    main,nh = read(bounds[1],267)
    cont,ch = read(268,351)
    saved = deepcopy(cont)
    merged,_ = merge_table_targets(main,nh,cont,ch)
    assert max(c['row'] for c in merged)==9 and cont==saved
    grid = {(c['row'],c['col']):c for c in merged}
    assert not any(c.get('input_invalid') for c in merged)
    assert [grid[r,0]['text'] for r in (1,4,7)]==['T0','T1','T2']
    assert [grid[r,2]['text'] for r in range(1,10)]==[v[0] for v in VALUES]
    assert grid[5,2]['identifier_source_rows']=={'0':4,'1':5}
    assert grid[4,2]['source_page']==9 and grid[4,2]['source_segment_row']==1
    altered = deepcopy(main)
    next(c for c in altered if c['row']==0 and c['col']==2).update(text='人工指标',manual_edit=True)
    with pytest.raises(ValueError):
        merge_table_targets(altered,nh,cont,ch)
    with pytest.raises(ValueError):
        merge_table_targets(main,nh,[c for c in cont if c['col']!=2],ch)
    assert cont==saved
    from app.workbench.models import ExtractionTarget,WorkbenchProject
    from app.workbench.project_store import save_project_pair,load_project
    from openpyxl import load_workbook
    top = ExtractionTarget(kind='table',page_no=9,table_cells=merged)
    bottom = ExtractionTarget(kind='table',page_no=9,table_cells=cont,merged_into=top.target_id)
    project = WorkbenchProject(targets=[top,bottom],source_document_bytes=page.parent.tobytes(),
                               source_document_name='source.pdf')
    archive,spreadsheet = save_project_pair(project,tmp_path/'continued.sfeproj')
    loaded = load_project(archive)
    assert loaded.targets[0].table_cells==merged and loaded.targets[1].table_cells==saved
    with spreadsheet.open('rb') as stream:
        book = load_workbook(stream,read_only=True)
        try:
            rows = list(book.active.values)
            assert len(rows)==4+len(VALUES) and rows[3][2]=='n(leaves)'
            assert [r[3] for r in rows[4:]]==['T0']*3+['T1']*3+['T2']*3
            assert [list(r[5:9]) for r in rows[4:]]==[v[2:6] for v in VALUES]
        finally:
            book.close()
