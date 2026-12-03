import pytest

from app.workbench.models import ExtractionTarget, WorkbenchProject
from app.workbench.project_store import load_project, save_project_pair


def test_failed_table_export_keeps_new_edit_and_previous_workbook(tmp_path, monkeypatch):
    from app.workbench.project_store import WorkbookPendingError
    from openpyxl import load_workbook

    target = ExtractionTarget(kind='table', figure_no='Table 1', table_header_rows=1,
        table_cells=[{'row': 0, 'col': 0, 'text': 'gs', 'table_role': 'value', 'pair_id': 'a'},
                     {'row': 0, 'col': 1, 'text': 'gs-error', 'table_role': 'error', 'pair_id': 'a'},
                     {'row': 1, 'col': 0, 'text': 8.42},
                     {'row': 1, 'col': 1, 'text': 0.0}])
    project = WorkbenchProject(targets=[target])
    path, xlsx = save_project_pair(project, tmp_path/'table.sfeproj')
    previous = xlsx.read_bytes()
    cell = target.table_cells[2]
    cell.update(text=None, input_invalid=True, input_text='8.?2')
    # An actual I/O failure can delay the workbook; a visible OCR token cannot.
    def locked_destination(*args, **kwargs):
        raise PermissionError("工作簿正由其他程序占用")
    with monkeypatch.context() as patch:
        patch.setattr("app.io.exporter.export_paper_workbook", locked_destination)
        with pytest.raises(WorkbookPendingError) as err:
            save_project_pair(project, path)
    assert err.value.project_path == path
    assert xlsx.read_bytes() == previous
    assert load_project(path).targets[0].table_cells[2] == cell
    cell.update(text=8.52, input_text='8.52')
    cell.pop('input_invalid')
    save_project_pair(project, path)
    book = load_workbook(xlsx)
    try:
        assert book.sheetnames == ['Sheet1']
        assert (book.active['D5'].value, book.active['E5'].value) == (8.52, 0)
    finally:
        book.close()


def test_screenshot_opens_as_a_source_and_restores_from_embedded_pixels(tmp_path):
    import cv2
    import numpy as np
    from app.io.document import Document
    from app.workbench.project_store import materialize_project_source, save_project

    image = np.full((90, 280, 3), 255, dtype=np.uint8)
    cv2.putText(image, 'SE 0.00', (12, 57), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 0), 2)
    source = tmp_path/'table.png'
    source.write_bytes(cv2.imencode('.png', image)[1].tobytes())
    doc = Document(source)
    first = doc.render_page(1, 144)
    doc.close()
    project = WorkbenchProject(document_path=str(source))
    saved = save_project(project, tmp_path/'screen.sfeproj')
    source.unlink()
    restored = load_project(saved)
    doc = Document(materialize_project_source(restored, tmp_path/'cache'))
    assert doc.page_count == 1 and np.array_equal(first, doc.render_page(1, 144))
    doc.close()
