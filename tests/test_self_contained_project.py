"""Project contents, rather than external files, define the saved session."""

import hashlib
from pathlib import Path

import pytest

from app.workbench.models import AxisGroup, AxisTick, CropTransform, DataPoint, ExtractionTarget, Panel, Series, WorkbenchProject
from app.workbench.project_store import load_project, save_project


def test_opening_another_project_reenables_personal_model_default(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from PySide6.QtWidgets import QApplication, QMessageBox
    from app.core.config_manager import ConfigManager
    from app.gui.workbench_window import WorkbenchWindow

    application = QApplication.instance() or QApplication([])
    monkeypatch.setitem(sys.modules, 'sfe_personal_model', SimpleNamespace(
        MODEL={'base_url':'https://example.invalid', 'model':'vision-fixture', 'api_key':'dummy'}))
    config = ConfigManager(default_path=Path(__file__).parents[1]/'config/default.yaml', user_path=tmp_path/'absent')
    config.set('tasks.work_root', str(tmp_path/'resources'))
    root = Path(__file__).parents[1]/'测试产物/人工验收/20261119_01_人工编辑联动与单误差/原始副本'
    window = WorkbenchWindow(SimpleNamespace(config=config, compute=None))
    monkeypatch.setattr(QMessageBox, 'critical', lambda *a: pytest.fail(str(a[-1])))
    first = next(root.glob('2026-83 *.sfeproj'))
    window.load_project_file(first)
    config.set('llm.enabled', False)
    window._refresh_ai_status()
    window.load_project_file(first)
    assert config.get('llm.enabled')
    other = next(root.glob('2026-84 *.sfeproj'))
    window.load_project_file(other)
    assert config.get('llm.enabled') and config.get('v4.enhance')
    assert window.project.document_hash == load_project(other).document_hash
    assert sum(len(s.points) for t in window.project.targets for p in t.panels for s in p.series) == 48
    window._document.close()
    window.deleteLater()


def full_project(pdf):
    x = AxisGroup(role="x", ticks=[AxisTick(pixel=10, value=1, source="manual")],
                  model_params={"a": 0.1, "b": 0}, pixel_to_value_cache={"10": 1})
    y = AxisGroup(role="y", label="Asat", unit="umol", model_params={"a": -0.1, "b": 10})
    point = DataPoint(pixel_x=20, pixel_y=30, x_value=2.123456789, y_value=7.25,
                      error=0.4, error_lower=0.3, error_upper=0.5,
                      error_pixel_upper=25, error_pixel_lower=33,
                      source="manual", review_state="MANUAL_CORRECTED",
                      original_y_value=7, extra={"manual_y_value": 7.25, "error_type": "SE"})
    series = Series(name="ambient", axis_group_id=y.group_id, points=[point])
    panel = Panel(label="a", bbox_analysis=(1, 2, 300, 400), isolation_bbox=(4, 5, 290, 390),
                  axis_groups=[x, y], series=[series], warnings=[{"code": "DELETED", "point_id": "old"}])
    project = WorkbenchProject(document_path=str(pdf),
                               document_hash=hashlib.sha256(pdf.read_bytes()).hexdigest(),
                               targets=[ExtractionTarget(page_no=1, bbox_pt=(1, 2, 100, 120),
                                                         panels=[panel], no_split=True)],
                               corrections_log=[{"field": "y_value", "original": 7, "corrected": 7.25}],
                               vlm_cache={"response": {"verified": True}})
    project.view_state = {"stage": "points", "page": 1, "target_id": project.targets[0].target_id}
    project.export_overrides = {"a1": "My confirmed figure title"}
    project.targets[0].transform = CropTransform(1, (1, 2, 100, 120), 300,
                                                clip_pt=(1, 2, 100, 120),
                                                sub_origin=(4, 5), sub_scale=2)
    return project


def test_embedded_source_and_every_result_survive_external_pdf_change_and_resave(tmp_path):
    from app.workbench.project_store import materialize_project_source

    pdf = tmp_path / "original.pdf"
    original = b"%PDF-1.4 original source\n"
    pdf.write_bytes(original)
    project = full_project(pdf)
    first = save_project(project, tmp_path / "first.sfeproj")
    pdf.write_bytes(b"%PDF-1.4 unrelated replacement\n")
    restored = load_project(first)
    assert restored.source_document_bytes == original
    assert restored.view_state == project.view_state
    assert restored.export_overrides == project.export_overrides
    assert restored.targets[0].to_dict() == project.targets[0].to_dict()
    assert restored.targets[0].panels[0].axis_groups[0].pixel_to_value_cache == {"10": 1}
    internal = materialize_project_source(restored, tmp_path / "private_cache")
    assert internal.read_bytes() == original
    second = save_project(restored, tmp_path / "second.sfeproj")
    pdf.unlink()
    internal.unlink()
    again = load_project(second)
    assert again.source_document_bytes == original
    assert again.targets[0].to_dict() == project.targets[0].to_dict()
    assert again.corrections_log == project.corrections_log


def test_one_save_writes_complete_pair_and_rolls_back_failed_excel(tmp_path, monkeypatch):
    from app.workbench.project_store import save_project_pair

    pdf = tmp_path / "source.pdf"
    pdf.write_bytes(b"%PDF-1.4 original\n")
    project = full_project(pdf)
    path = tmp_path / "output" / "paper.sfeproj"
    save_project_pair(project, path)
    assert sorted(p.name for p in path.parent.iterdir()) == ["paper.sfeproj", "paper.xlsx"]
    from openpyxl import load_workbook
    book = load_workbook(path.with_suffix(".xlsx"), read_only=True, data_only=True)
    sheet = book["Sheet1"]
    assert sheet["A1"].value == "My confirmed figure title"
    assert sheet["E5"].value == pytest.approx(2.123456789, abs=1e-12)
    assert sheet["G4"].value == "Asat-se (umol)"
    book.close()
    old_project = path.read_bytes()
    old_xlsx = path.with_suffix(".xlsx").read_bytes()
    project.targets[0].panels[0].series[0].points[0].y_value = 999

    def fail(*args, **kwargs):
        raise OSError("workbook locked")

    monkeypatch.setattr("app.io.exporter.export_paper_workbook", fail)
    with pytest.raises(OSError, match="workbook locked"):
        save_project_pair(project, path)
    assert path.read_bytes() == old_project
    assert path.with_suffix(".xlsx").read_bytes() == old_xlsx


def test_document_can_be_saved_before_any_points_exist(tmp_path):
    from app.workbench.project_store import save_project_pair
    pdf = tmp_path / "source.pdf"
    pdf.write_bytes(b"%PDF-1.4 source\n")
    project = WorkbenchProject(document_path=str(pdf))
    path, xlsx = save_project_pair(project, tmp_path / "output" / "paper.sfeproj")
    assert load_project(path).source_document_bytes == pdf.read_bytes()
    assert xlsx.exists()


def test_docx_reopens_the_saved_render_without_overwriting_another_layout(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import pymupdf
    from docx import Document as WordDocument
    from PySide6.QtWidgets import QApplication, QMessageBox
    from app.gui.workbench_window import WorkbenchWindow
    from app.io.document import _simple_docx_render

    app = QApplication.instance() or QApplication([])
    word = tmp_path / "原文.docx"
    docx = WordDocument()
    docx.add_paragraph("Saved layout")
    docx.save(word)
    original = word.read_bytes()
    cache = tmp_path / "work/.project_resources" / hashlib.sha256(original).hexdigest()
    cache.mkdir(parents=True)
    layout = _simple_docx_render(word, cache / "原文.sfe.pdf")
    saved_render = layout.read_bytes()
    config = SimpleNamespace(get={}.get, resolve_path=lambda _: tmp_path / "work")
    window = WorkbenchWindow(SimpleNamespace(config=config, compute=None))
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: pytest.fail(str(args[-1])))
    archive = tmp_path / "A机 工程.sfeproj"
    try:
        assert window.open_document(word)
        window._project_file_path = archive
        assert window._save_project()
        window._document.close()
        word.unlink()
        with pymupdf.open() as other:
            other.new_page(width=700, height=700)
            different_layout = other.tobytes()
        layout.write_bytes(different_layout)
        moved = archive.rename(tmp_path / "B机 副本.sfeproj")
        window.load_project_file(moved)
        assert window.project.source_document_bytes == original
        assert window._document.rendered_pdf_snapshot() == saved_render
        assert "Saved layout" in window._document.page_text(1)
        assert layout.read_bytes() == different_layout
    finally:
        if window._document:
            window._document.close()
        window.deleteLater()
        app.processEvents()


def test_gui_opens_embedded_pdf_and_restores_working_page_without_analysis(tmp_path, monkeypatch):
    import pymupdf
    from types import SimpleNamespace
    from PySide6.QtWidgets import QApplication, QMessageBox, QFileDialog
    from app.gui.workbench_window import WorkbenchWindow
    from app.workbench.engine import WorkbenchEngine

    app = QApplication.instance() or QApplication([])
    pdf = tmp_path / "original.pdf"
    document = pymupdf.open()
    document.new_page(width=200, height=200).insert_text((20, 20), "ORIGINAL")
    document.save(pdf)
    document.close()
    project = full_project(pdf)
    expected_targets = [t.to_dict() for t in project.targets]
    original_hash = project.document_hash
    archive = save_project(project, tmp_path / "saved.sfeproj")
    pdf.write_bytes(b"external PDF has been replaced and is invalid")

    class Config:
        def get(self, key, default=None):
            return default

        def resolve_path(self, value):
            return tmp_path / "private_work"

    monkeypatch.setattr(QMessageBox, "critical",
                        lambda *args: (_ for _ in ()).throw(AssertionError(str(args[-1]))))
    monkeypatch.setattr(WorkbenchEngine, "analyze_target",
                        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("恢复禁止重分析")))
    window = WorkbenchWindow(SimpleNamespace(config=Config(), compute=None))
    window.load_project_file(archive)
    assert window._document.file_hash == original_hash
    assert window._document.path != pdf
    assert window.project.source_document_bytes == project.source_document_bytes
    assert [t.to_dict() for t in window.project.targets] == expected_targets
    assert window._active_target.target_id == project.targets[0].target_id
    assert window.stack.currentWidget() is window.points_page
    assert window.points_page.table.rowCount() == 1
    replacement = tmp_path / "第二篇 论文.v2.pdf"
    with pymupdf.open() as document:
        document.new_page(width=200, height=200).insert_text((20, 20), "REPLACEMENT")
        document.save(replacement)
    assert window.open_document(replacement)
    assert window.project.targets == []
    assert window.project.corrections_log == []
    assert window.project.vlm_cache == {}
    assert window.project.export_overrides == {}
    assert window.project.source_document_name == replacement.name
    assert window.project.source_document_bytes == replacement.read_bytes()
    assert window._project_file_path is None
    output = tmp_path / "chosen_directory"
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(output))
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        lambda *args: (_ for _ in ()).throw(AssertionError("文件名应直接取PDF名")))
    assert window._save_project()
    assert sorted(p.name for p in output.iterdir()) == [
        "第二篇 论文.v2.sfeproj", "第二篇 论文.v2.xlsx"]
    saved = load_project(output / "第二篇 论文.v2.sfeproj")
    assert saved.source_document_bytes == replacement.read_bytes()
    assert saved.targets == []
    assert saved.corrections_log == []
    window._document.close()
    window.project.targets = []
    window.close()
    window.deleteLater()
    app.processEvents()
