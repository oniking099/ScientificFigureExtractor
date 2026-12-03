from copy import deepcopy
import hashlib
from pathlib import Path

from openpyxl import load_workbook

from app.workbench.history import verify_history
from app.workbench.models import ExtractionTarget, WorkbenchProject
from app.workbench.project_store import load_project, save_project_pair


def test_saved_marra_blank_target_leaves_no_header_and_full_table_starts_at_a1(tmp_path):
    folder = Path(__file__).resolve().parents[1]/'测试产物/人工验收/20261123_05_表格取数页编辑/原始副本'
    original = next(folder.glob('2026-8 *.sfeproj'))
    inputs = (original, original.with_suffix('.xlsx'))
    digests = [hashlib.sha256(p.read_bytes()).digest() for p in inputs]
    project = load_project(original)
    empty, full = project.targets
    assert empty.table_cells == [] and empty.empty_table_rows == 1
    before = deepcopy(full.to_dict())
    output, excel = save_project_pair(project, tmp_path/original.name)
    restored = load_project(output)
    assert verify_history(restored)['valid']
    assert restored.targets[0].table_cells == [] and restored.targets[1].to_dict() == before
    book = load_workbook(excel, read_only=True)
    rows = list(book.active.values)
    book.close()
    assert len(rows) == 13 and len(rows[0]) == 12
    assert rows[0][:4] == ('O3×Time', None, 'PII', 'PII-error')
    assert rows[1][:6] == ('T0', 'AA', 0, 0, 14.68, 1.03)
    assert [hashlib.sha256(p.read_bytes()).digest() for p in inputs] == digests


def test_save_and_export_header_only_and_zero_without_spacers(tmp_path):
    def target(title, value):
        return ExtractionTarget(kind='table', table_cells=[
            dict(row=0, col=0, text=title, table_role='custom'),
            dict(row=1, col=0, text=value, manual_edit=True)])

    blank, zero, last = target('只剩标题', ' '), target('实测零', 0), target('原文', '文字')
    project = WorkbenchProject(targets=[blank])
    _, excel = save_project_pair(project, tmp_path/'blank.sfeproj')
    book = load_workbook(excel, read_only=True)
    assert list(book.active.values) == []
    book.close()
    zero.table_cells[0]['text'] = ''
    project.targets = [zero, blank, last]
    path, excel = save_project_pair(project, tmp_path/'two.sfeproj')
    restored = load_project(path)
    assert restored.targets[0].table_cells[1]['text'] == 0
    assert restored.targets[1].table_cells == [] and restored.targets[1].empty_table_rows == 1
    book = load_workbook(excel, read_only=True)
    assert list(book.active.values) == [(0,), ('原文',), ('文字',)]
    book.close()
