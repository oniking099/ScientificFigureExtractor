from pathlib import Path
from zipfile import ZipFile

import pymupdf
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QGraphicsRectItem

from app.gui.pages.document_page import DocumentPage
from app.io.document import Document


@pytest.fixture
def reader(tmp_path):
    archive = Path(__file__).resolve().parents[1] / '测试产物/开发回归/20261101_T23/原始工程'
    project = next(archive.glob('*.sfeproj'), None)
    if project is None:
        pytest.skip('需要工程 5 的内嵌原文')
    with ZipFile(project) as saved:
        path = Path(saved.extract('source.pdf', tmp_path))
    doc = Document(path)
    app = QApplication.instance() or QApplication([])
    page = DocumentPage(None)
    page.resize(1040, 620)
    page.show()
    app.processEvents()
    page.load_document(doc)
    yield page, path
    page.close()
    doc.close()


def choose_result(page, index):
    combo = page.search_combo
    combo.showPopup()
    view = combo.view()
    model_index = combo.model().index(index, 0)
    view.scrollTo(model_index)
    QApplication.processEvents()
    QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=view.visualRect(model_index).center())
    assert combo.currentIndex() == index


def check_highlight(page, expected):
    rect = page._search_rect.rect()
    assert rect.getCoords() == pytest.approx([v * page._view_dpi / 72 for v in expected])
    assert page.viewer.viewport().rect().contains(page.viewer.mapFromScene(rect.center()))
    assert [i for i in page.viewer.scene().items() if isinstance(i, QGraphicsRectItem)] == [page._search_rect]


def test_real_click_same_page_and_past_twentieth_result(reader):
    page, path = reader
    with pymupdf.open(path) as pdf:
        hits = [(p.number + 1, tuple(r)) for p in pdf for r in p.search_for('ozone')][:200]
    assert len(hits) > 20 and hits[0][0] == hits[1][0] and hits[0][1] != hits[1][1]
    QTest.keyClicks(page.search_box, 'ozone')
    QTest.keyClick(page.search_box, Qt.Key_Return)
    assert page.search_combo.count() == len(hits)
    check_highlight(page, hits[0][1])
    page.zoom_combo.setCurrentText('200%')
    zoom = page.viewer.current_zoom()
    for i in (1, 20, 0):
        choose_result(page, i)
        assert page._current_page == hits[i][0]
        check_highlight(page, hits[i][1])
        assert page.search_box.text() == 'ozone' and page.viewer.current_zoom() == zoom


def test_replacing_search_or_document_discards_old_results(reader, tmp_path):
    page, path = reader
    page.search_box.setText('ozone')
    QTest.mouseClick(page.btn_search, Qt.LeftButton)
    page.search_box.setText('doesnotoccurxyz')
    QTest.mouseClick(page.btn_search, Qt.LeftButton)
    assert not page.search_combo.count() and page._search_rect is None and '未找到' in page.hint.text()
    page.search_box.setText('ozone')
    QTest.mouseClick(page.btn_search, Qt.LeftButton)
    assert page._search_rect
    rotated = tmp_path / 'rotated.pdf'
    with pymupdf.open(path) as original, pymupdf.open() as extract:
        extract.insert_pdf(original, from_page=0, to_page=0)
        p = extract[0]
        assert not p.rotation
        height = p.rect.height
        x0, y0, x1, y1 = p.search_for('ozone')[1]
        p.set_rotation(90)
        extract.save(rotated)
    new_doc = Document(rotated)
    try:
        page.load_document(new_doc)
        assert page.search_box.text() == '' and page.search_combo.count() == 0
        assert not page.search_combo.isVisible() and page._search_rect is None
        page.search_box.setText('ozone')
        QTest.mouseClick(page.btn_search, Qt.LeftButton)
        choose_result(page, 1)
        check_highlight(page, (height - y1, x0, height - y0, x1))
    finally:
        new_doc.close()
