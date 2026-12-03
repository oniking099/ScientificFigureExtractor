"""Crop reanalysis against real PDF objects; GUI acceptance is separate."""
import json
from pathlib import Path

import pymupdf
import pytest
from PySide6.QtCore import QRectF
from PySide6.QtWidgets import QApplication

from app.gui.pages.axis_page import AxisPage
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import AxisGroup, AxisTick, DataPoint, ExtractionTarget, Panel, Series


def test_reextraction_uses_object_roi_without_moving_the_context_frame(tmp_path):
    path = tmp_path / "markers.pdf"
    positions = [(50, 70), (100, 90), (160, 110), (210, 140)]
    with pymupdf.open() as document:
        page = document.new_page(width=260, height=200)
        for x, y in positions:
            page.draw_circle((x, y), 3, color=(0, 0, 0), fill=(0, 0, 0))
        document.save(path)
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        target = ExtractionTarget(page_no=1, bbox_pt=(0, 0, 260, 200), analysis_dpi=300)
        image = engine._build_analysis_image(target)
        scale = target.transform.scale
        panel = Panel(bbox_analysis=(0, 0, image.shape[1], image.shape[0]),
                      isolation_bbox=tuple(v * scale for v in (120, 50, 240, 180)))
        for role, side in [("x", "bottom"), ("y", "left")]:
            group = AxisGroup(role=role, side=side, ticks=[
                AxisTick(pixel=0, value=0, text="0"),
                AxisTick(pixel=200 * scale, value=100, text="100")])
            engine.recalc.refit_axis_group(group)
            panel.axis_groups.append(group)
        before = panel.bbox_analysis
        assert engine._reextract_panel(target, panel, image)
        points = [p for s in panel.series for p in s.points]
        assert len(points) == 2
        actual = sorted(target.transform.analysis_to_page(p.pixel_x, p.pixel_y) for p in points)
        for got, wanted in zip(actual, positions[2:]):
            assert got == pytest.approx(wanted, abs=.03)
        assert panel.bbox_analysis == before
        saved = json.loads(json.dumps(panel.to_dict()))
        chart_type = target.chart_type
        with pytest.raises(ValueError, match="超出当前子图"):
            engine.apply_panel_crop(target, panel, (-1, 0, 100, 100))
        assert panel.to_dict() == saved
        assert target.chart_type == chart_type
        with pytest.raises(ValueError, match="已保留原范围和数据"):
            engine.apply_panel_crop(target, panel, tuple(v * scale for v in (121, 51, 139, 65)))
        assert panel.to_dict() == saved
        assert target.chart_type == chart_type
    finally:
        engine.document.close()


def test_crop_confirmation_preserves_existing_manual_values():
    root = Path(__file__).resolve().parents[1]
    paper = root / "数据汇总20250606/2025-7 Chaudhary et al.2013"
    raw = json.loads((root / "tests/fixtures/v4_review/chaudhary_initial_project.json").read_text(encoding="utf-8"))
    app = QApplication.instance() or QApplication([])
    engine = WorkbenchEngine()
    engine.load_document(paper / "2025-7 Chaudhary et al.2013.pdf")
    page = AxisPage(engine)
    try:
        target = ExtractionTarget.from_dict(raw["targets"][0])
        image = engine.get_analysis_image(target)
        panel = target.panels[0]
        manual = DataPoint(pixel_x=100, pixel_y=100, source="manual", x_value=123,
                           y_value=456, error=7, correction_reason="Manual measurement")
        panel.series = [Series(name="Manual series", points=[manual])]
        manual_before = manual.to_dict()
        page.load_panel(target, panel)
        # Loading the old project intentionally sorts X ticks (T1.1). Freeze
        # the visible calibration immediately before the crop operation.
        axes_before = json.loads(json.dumps([g.to_dict() for g in panel.axis_groups]))
        box = (230, 20, 620, 510)
        page.action_isolation.trigger()
        page._on_crop_edited(QRectF(box[0], box[1], box[2] - box[0], box[3] - box[1]))
        page.btn_confirm_secondary_region.click()
        points = [p for s in panel.series for p in s.points]
        assert [p.point_id for p in points] == [manual.point_id]
        assert next(p for p in points if p.point_id == manual.point_id).to_dict() == manual_before
        assert [g.to_dict() for g in panel.axis_groups] == axes_before
        assert panel.isolation_bbox == box
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()
        engine.document.close()
