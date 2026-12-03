import json
from pathlib import Path

from openpyxl import load_workbook
from PySide6.QtCore import QPoint, QTimer
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtWidgets import QApplication

from app.gui.dialogs.reference_x_dialog import ReferenceXDialog
from app.gui.pages.axis_page import AxisPage
from app.gui.review.review_window import ReviewWindow, review_columns
from app.io.document import Document
from app.io.exporter import export_xlsx
from app.review.correction_model import ReviewSession
from app.workbench.axis_type import AXIS_TYPES
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import ExtractionTarget
from app.workbench.project_store import load_project, materialize_project_source


def use_decimal_menu(grid):
    found = []

    def choose():
        menu = QApplication.activePopupWidget()
        for action in menu.actions():
            if action.text() == "保留小数" and action.isEnabled():
                action.trigger()
                found.append(True)
                break
        menu.close()

    QTimer.singleShot(0, choose)
    grid.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Mouse, QPoint(), QPoint()))
    assert found, "Right-clicking a selected numeric cell must offer 保留小数"


def test_reference_axis_keeps_full_precision_into_numeric_batch_review(tmp_path):
    fixture = Path(__file__).resolve().parents[1] / "测试产物/开发回归/20261101_T19/原始工程"
    project = load_project(next(fixture.glob("*.sfeproj")))
    target = project.targets[0]
    panel = target.panels[0]
    app = QApplication.instance() or QApplication([])
    engine = WorkbenchEngine()
    engine.document = Document(materialize_project_source(project, tmp_path / "paper"))
    try:
        dialog = ReferenceXDialog(engine, target, panel, AXIS_TYPES)
        dialog.axis_type.setCurrentText("linear")
        dialog._add(118.1254, 484.7515, "1.2345")
        dialog._add(168.6253, 484.7515, "2.60041")
        grid = dialog.values
        grid.selectAll()
        use_decimal_menu(grid)
        grid.copy_selection()
        assert app.clipboard().text().splitlines() == ["118.125, 484.752\t1.235", "168.625, 484.752\t2.60"]
        dialog._prepare()
        axis = dialog.candidate
        assert [tick.value for tick in axis.ticks] == [1.2345, 2.60041]
        assert list(axis.reference_page_ticks.values()) == [(118.1254, 484.7515), (168.6253, 484.7515)]
        page = AxisPage(engine)
        page.load_panel(target, panel)
        page._apply_reference_x(axis, dialog.decimal_cells)
        reopened = ExtractionTarget.from_dict(target.to_dict())
        again = ReferenceXDialog(engine, reopened, reopened.panels[0], AXIS_TYPES)
        assert (again.values.item(0, 0).text(), again.values.item(0, 1).text()) == ("118.125, 484.752", "1.235")
        again._prepare()
        assert again.candidate.ticks[0].value == 1.2345

        record = dict(figure_id="Fig. 1", series="A", x_value=axis.ticks[0].value, y_value=5.12009, error=0.0005)
        saved = tmp_path / "results.json"
        saved.write_text(json.dumps({"records": [record]}), encoding="utf-8")
        session = ReviewSession.load(saved)
        review = ReviewWindow(session)
        review.table.selectAll()
        use_decimal_menu(review.table)
        keys = [key for key, _ in review.columns]
        assert [review.table.item(0, keys.index(k)).text() for k in ("x_value", "y_value", "error")] == [
            "1.235", "5.12", "0.001"]
        session.save()
        restored = ReviewSession.load(saved)
        assert restored.records == [record] and not restored.corrections
        rows = restored.export_records()
        path = export_xlsx(rows, [], tmp_path / "review.xlsx", columns=dict(review_columns(restored, rows)))
        book = load_workbook(path)
        try:
            sheet = book.active
            data = {cell.value: sheet.cell(5, cell.column) for cell in sheet[4] if cell.value}
            for title, expected, mask in (("x", 1.235, "0.000"), ("A", 5.12, "0.00"), ("A-error", 0.001, "0.000")):
                assert (data[title].value, data[title].number_format) == (expected, mask)
        finally:
            book.close()
            review.close()
            page.close()
    finally:
        engine.document.close()
