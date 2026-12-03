"""Page 5 Fig. 2, measured against the printed plot borders and labelled ticks."""
from pathlib import Path
import json
import zipfile

import cv2
import numpy as np
import pymupdf
import pytest

from app.core.compute_manager import ComputeManager, GPUCapabilities
from app.ocr.ocr_engine import get_ocr_engine
from app.vlm.classify import apply_classification
from app.workbench.engine import WorkbenchEngine
from app.workbench.models import ExtractionTarget, Panel
from app.workbench.recalc import axis_model_of, validate_axis_group


@pytest.fixture(scope="module")
def pang(tmp_path_factory):
    sources = Path(__file__).resolve().parents[1] / "测试产物/人工验收/20261120_03_排序表头分图与图例/原始副本"
    project = next(sources.glob("2026-90*.sfeproj"), None)
    if project is None:
        pytest.skip("Requires the archived Pang Fig. 2 project")
    with zipfile.ZipFile(project) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        source = tmp_path_factory.mktemp("shared_grid") / "source.pdf"
        source.write_bytes(archive.read("source.pdf"))
    ocr = get_ocr_engine(ComputeManager("cpu", capabilities=GPUCapabilities()), {})
    assert ocr.name == "paddleocr", "Use the installed offline English OCR models"
    engine = WorkbenchEngine(ocr_provider=lambda: ocr)
    engine.load_document(source)
    yield engine, manifest
    engine.document.close()


@pytest.mark.parametrize("index", [0, 1])
def test_pang_saved_rectangle_has_eight_independently_calibrated_plots(pang, index):
    engine, manifest = pang
    saved = manifest["targets"][index]
    target = engine.create_manual_target(saved["page_no"], tuple(saved["bbox_pt"]))
    observation = [v for v in manifest["vlm_cache"].values() if "is_multi_panel" in v][index]
    apply_classification(target, dict(observation, source="vlm"))
    engine.analyze_target(target)
    assert len(target.panels) == 8
    from app.workbench.shared_bitmap_grid import verify_smart_raster_layout
    image = engine.get_analysis_image(target)
    scope = (0,0,image.shape[1],image.shape[0])
    verify_smart_raster_layout(image, scope, target.panels)
    with pytest.raises(ValueError, match="坐标系"):
        verify_smart_raster_layout(image, scope, [Panel(bbox_analysis=scope)])
    # Independent readings from the PDF, in the second 300 dpi crop.
    rows = (52, 564, 1076, 1587, 2100)
    offset = -15 if index == 0 else 0
    for i, panel in enumerate(target.panels):
        row, column = divmod(i, 2)
        x, y = panel.group("x"), panel.group("y")
        frame = ((212, 922, 1633)[column], rows[row] + offset,
                 (212, 922, 1633)[column + 1], rows[row + 1] + offset)
        assert panel.isolation_bbox == pytest.approx(frame, abs=3)
        assert panel.plot_bbox_analysis == pytest.approx(frame, abs=3)
        assert validate_axis_group(x)[0] and validate_axis_group(y)[0]
        xm, ym = axis_model_of(x), axis_model_of(y)
        for pixel, value in ([(252, 220), (800, 260)] if column == 0 else [(946, 230), (1623, 290)]):
            assert xm.pixel_to_value(pixel) == pytest.approx(value, abs=.3)
        # The Ci 300 tick at five sampled columns x=215..228 has matted ink
        # exclusively on rows 1183 and 1184 in the second crop.
        pixel, value, tolerance = [(52, 25, .12), (768, .6, .015),
                                   (1183.5, 300, 2), (1671, 10, .08)][row]
        assert ym.pixel_to_value(pixel + offset) == pytest.approx(value, abs=tolerance)
        assert all(frame[0]-3 <= p.pixel_x <= frame[2]+3 and frame[1]-3 <= p.pixel_y <= frame[3]+3
                   for series in panel.series for p in series.points)
        if row == 2:
            # Ci has no measurements below 100. Its bottom edge is tick ink.
            assert all(p.pixel_y < frame[3]-.02*(frame[3]-frame[1])
                       for series in panel.series for p in series.points)


def test_single_scatter_grid_has_no_independent_axes_even_with_multi_hint(tmp_path):
    img = np.full((560, 700, 3), 255, np.uint8)
    for x in (90, 340, 590):
        cv2.line(img, (x, 45), (x, 455), (0, 0, 0), 2)
    for y in (45, 250, 455):
        cv2.line(img, (90, y), (590, y), (0, 0, 0), 2)
    for x, y in [(130, 410), (260, 305), (395, 201), (535, 95)]:
        cv2.circle(img, (x, y), 6, (0, 0, 0), -1)
    path = tmp_path / "single.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=700, height=560)
        page.insert_image(page.rect, stream=cv2.imencode(".png", img)[1].tobytes())
        doc.save(path)
    engine = WorkbenchEngine()
    engine.load_document(path)
    try:
        target = engine.create_manual_target(1, (0, 0, 700, 560))
        target.analysis_dpi = 72
        engine.analyze_target(target)
        assert len(target.panels) == 1 and not target.panels[0].collection.get("unresolved_multi_panel")
        apply_classification(target, dict(kind="chart", chart_type="scatter", source="vlm",
                                         is_multi_panel=True, confidence=.95, reason="multiple axes"))
        engine.analyze_target(target)
        assert len(target.panels) == 1
        panel = target.panels[0]
        assert panel.collection.get("needs_region") and not any(s.points for s in panel.series)
        assert all(not g.model_params for g in panel.axis_groups)
        restored = ExtractionTarget.from_dict(target.to_dict())
        panel = restored.panels[0]
        from app.vlm.propose import axis_ticks_rescue, propose_for_panel
        assert not engine.resolve_point_region(restored,panel,img)
        assert axis_ticks_rescue(restored,panel,engine,{}, {}) is None
        assert "范围" in propose_for_panel(restored,panel,engine,{}, {})
        with pytest.raises(ValueError, match="坐标系"):
            engine.calibrate_added_panel(restored, panel)
    finally:
        engine.document.close()
