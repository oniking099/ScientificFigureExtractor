from pathlib import Path
from copy import deepcopy

import pytest
from openpyxl import Workbook, load_workbook

from app.io.exporter import build_user_sheet
from app.workbench.models import ExtractionTarget, WorkbenchProject
from app.workbench.project_store import load_project, save_project_pair


# Transcribed from the two printed measurement columns of page 9, not from the exporter.
PAIRS = [(14.68,1.03,.20,.03),(13.08,.75,.14,.01),(12.85,.91,.17,.01),
         (8.05,.22,.07,0),(7.47,1.13,.10,.01),(7.92,1.02,.10,.01),
         (8.62,.32,.09,.01),(6.68,.65,.10,.01),(3.73,.60,.08,.02)]
PII = [(0,0),(0,0),(0,0),(.44,.12),(2.03,1.11),(2.12,1.41),(1.29,.71),(1.31,.62),(9.06,3.24)]


def test_real_saved_pair_preserves_source_and_exports_both_table_selections(tmp_path):
    archive = Path(__file__).resolve().parents[1]/'测试产物/开发回归/20261031_T1_R11'
    files = list(archive.glob('2026-8 *.sfeproj'))
    if not files:
        pytest.skip('Requires archived real project 8')
    project = load_project(files[0])
    before = deepcopy([t.to_dict() for t in project.targets])
    path, workbook = save_project_pair(project, tmp_path/'8.sfeproj')
    assert [t.to_dict() for t in load_project(path).targets] == before
    book = load_workbook(workbook,read_only=True,data_only=True)
    rows = list(book.active.values)
    book.close()
    # Each block has its own compact headers and numeric records under them.
    headers = [(i,r) for i,r in enumerate(rows) if r[0]=='O3×Time' or r[0]=='Asat(umol.m-2.s-1)']
    assert len(headers)==2
    for block,(i,h) in enumerate(headers):
        indices = [h.index(n+'(umol.m-2.s-1)')+offset for n in ('Asat','gs') for offset in (0,1)]
        assert [h[c] for c in indices[1::2]] == ['Asat-error','gs-error']
        data = rows[i+1:i+10]
        for row,(av,ae,gv,ge) in zip(data,PAIRS):
            assert [row[c] for c in indices] == pytest.approx([av,ae,gv,ge])
        if block == 0:
            c=h.index('PII')
            assert [(r[c],r[c+1]) for r in data]==PII
            assert [next(v for v in r if v in ('AA','1.5×','2.0×')) for r in data] == ['AA','1.5×','2.0×']*3
            assert [r[0] for r in data] == ['T0',None,None,'T1',None,None,'T2',None,None]
    assert not any(isinstance(v,str) and ('±' in v or v in ('Aa','ABa','Ba','a','b','α','β')) for r in rows for v in r)


def export_rows(grid, nheaders=1):
    target=ExtractionTarget(kind='table',table_header_rows=nheaders,
        table_cells=[dict(row=r,col=c,text=t) for r,row in enumerate(grid) for c,t in enumerate(row)])
    book=Workbook()
    return list(build_user_sheet(book,WorkbenchProject(targets=[target])).values)


def test_missing_error_and_real_zero_with_significance_are_distinct():
    rows=export_rows([['Treatment','Growth'],['AA','−2.50ᵃ ± 0.0**'],['1.5×','3.0 ABb'],['T2','1.25e-3*']])
    assert [row[:3] for row in rows] == [('Treatment','Growth','Growth-error'),
                                           ('AA',-2.5,0),('1.5×',3,None),('T2',.00125,None)]


def test_value_only_table_drops_empty_error_column_and_preserves_ids():
    rows=export_rows([['Time','Sample','Growth'],['T0','a','12.5'],['T1','b','0']], nheaders=2)
    assert rows == [('Time','Sample','Growth'), ('T0','a',12.5), ('T1','b',0)]


def test_explicit_se_uses_one_error_column():
    rows=export_rows([['Treatment','Height (mm)','SE'],['AA','4.5a','0.3*'],['BB','5.0','—']])
    assert [row[:3] for row in rows] == [('Treatment','Height(mm)','Height-error'),
                                         ('AA',4.5,.3),('BB',5,None)]


def test_adjacent_measurements_do_not_share_errors_or_lose_scientific_exponents():
    rows = export_rows([['Growth (mean ± SD)', 'Rate'], ['2±', '1.2 × 10⁻³ᵃ'],
                        ['4±0.2', '3.0*']])
    assert rows == [('Growth','Growth-error','Rate'), (2,None,.0012),(4,.2,3)]
