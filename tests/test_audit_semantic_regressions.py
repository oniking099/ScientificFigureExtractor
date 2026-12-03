"""Offline regressions for the normal GUI background semantic path."""

from __future__ import annotations

import json
import threading
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from app.detection.caption_detector import TextItem
from app.gui.workbench_window import WorkbenchWindow
from app.models.schemas import BBox
from app.ocr.ocr_result import OCRItem, OCRPageResult
from app.semantics.llm_resolver import LLMResolver
from app.workbench.engine import WorkbenchEngine, _items_to_text
from app.workbench.models import (
    AxisGroup, AxisTick, DataPoint, ExtractionTarget, Panel, ReviewState,
    Series, WorkbenchProject,
)


class _Engine(WorkbenchEngine):
    """Replace OCR/rendering and extraction, keeping semantic filters real."""

    def __init__(self, controls):
        super().__init__()
        self.controls = controls
        self.document = object()

    def get_analysis_image(self, target):
        return np.zeros((200, 240, 3), dtype=np.uint8)

    def _pdf_text_items(self, *args):
        return self.controls.pdf_words

    def _ocr_page(self, image, page_no):
        return self.controls.ocr

    def analyze_target(self, target, semantic_filter=None, layout_hint=None):
        if self.controls.during_analysis:
            self.controls.during_analysis()
        words = _items_to_text(self.controls.ocr)
        if semantic_filter:
            words = semantic_filter(words)
        # This output exposes the word stream received by extraction.
        panel = (deepcopy(self.controls.panel_template)
                 if self.controls.panel_template else Panel())
        panel.title = " ".join(w.text for w in words)
        target.panels = [panel]
        if self.controls.analysis_fails:
            raise RuntimeError("extraction failed after rebuilding panels")
        return target

    def _metric_domain_filter(self, panel, target):
        return None

    def apply_error_form_guard(self, target):
        return None


@pytest.fixture
def semantic_gui(monkeypatch):
    app = QApplication.instance() or QApplication([])
    cfg = {"enabled": True, "base_url": "https://offline.invalid",
           "api_key": "offline-test", "model": "offline-test"}
    window = WorkbenchWindow(SimpleNamespace(config={"llm": cfg}))
    tick = AxisTick(pixel=10, value=1, text="1")
    point = DataPoint(pixel_x=20, pixel_y=30, y_value=7)
    target = ExtractionTarget(panels=[Panel(
        title="original", axis_groups=[AxisGroup(role="x", ticks=[tick])],
        series=[Series(points=[point])])])
    window.project.targets = [target]
    window._active_target = target
    controls = SimpleNamespace(
        cfg=cfg, pdf_words=None, during_analysis=None, during_chat=None,
        analysis_fails=False, chat_fails=False, dirty=False, calls=[],
        panel_template=None,
        ocr=OCRPageResult(page=1, items=[
            OCRItem(text=text, raw_text=text, confidence=.9,
                    bbox=BBox(x, y, x + width, y + 10), page=1)
            for text, x, y, width in [
                ("PM130e03eC02", 20, 150, 160),
                ("1", 0, 10, 8), ("2", 0, 50, 8), ("3", 0, 90, 8),
            ]]),
    )
    window._engine = _Engine(controls)
    window._document = window._engine.document
    # Rendering already has independent GUI tests; retain the real result slot.
    monkeypatch.setattr(window, "_enter_panel_stage", lambda: None)
    monkeypatch.setattr(window, "_refresh_problems", lambda: None)

    def chat(self, prompt):
        controls.calls.append((threading.get_ident(), prompt))
        if controls.during_chat:
            hook, controls.during_chat = controls.during_chat, None
            hook()
        if controls.chat_fails:
            raise TimeoutError("offline failure")
        if "OCR 纠错" in prompt:
            return {"text": "PM1+30e O3 eCO2", "confidence": .95}
        if "角色" in prompt:
            rows = json.loads(prompt.rsplit("\n", 1)[-1])
            return {"rows": [
                {"i": row["i"], "role": "caption" if
                 controls.dirty and "caption" in row["words"] else "tick"}
                for row in rows]}
        raise AssertionError("unexpected semantic task")

    monkeypatch.setattr(LLMResolver, "_chat_json", chat)
    pending = []
    real_thread = threading.Thread

    class QueuedThread:
        def __init__(self, target, args=(), kwargs=None, **options):
            self.target = lambda: target(*args, **(kwargs or {}))

        def start(self):
            pending.append(self.target)

    monkeypatch.setattr(threading, "Thread", QueuedThread)

    def finish(deliver=True):
        for worker in pending[:]:
            pending.remove(worker)
            thread = real_thread(target=worker)
            thread.start()
            thread.join(timeout=5)
            assert not thread.is_alive()
        if deliver:
            app.processEvents()

    yield SimpleNamespace(window=window, target=target, controls=controls,
                          pending=pending, finish=finish, tick=tick, point=point,
                          series=target.panels[0].series[0], app=app,
                          real_thread=real_thread)
    finish()
    window._document = None
    window.close()
    window.deleteLater()
    # processEvents alone does not deliver DeferredDelete outside app.exec().
    # Destroy this fixture's window while preserving the shared QApplication.
    QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
    app.processEvents()


@pytest.mark.parametrize("pdf_caption", [False, True])
def test_normal_background_repairs_ocr_without_dirty_caption(semantic_gui, pdf_caption):
    gui = semantic_gui
    if pdf_caption:
        # Some bitmap figures expose only their caption as PDF words.
        gui.controls.pdf_words = [TextItem("caption", BBox(0, 180, 60, 190))]
    gui.window._start_bg_semantics(gui.target)
    assert gui.controls.calls == []  # no synchronous LLM on the GUI thread
    assert gui.target.panels[0].title == "original"
    gui.finish()
    assert gui.target.panels[0].title == "1 2 3 PM1+30e O3 eCO2"
    assert all(tid != threading.get_ident() for tid, _ in gui.controls.calls)
    assert any("OCR 纠错" in prompt for _, prompt in gui.controls.calls)


def test_frozen_pdf_words_repair_through_normal_background(semantic_gui):
    gui = semantic_gui
    gui.controls.pdf_words = _items_to_text(gui.controls.ocr)
    original = gui.controls.pdf_words[0]
    gui.window._start_bg_semantics(gui.target)
    gui.finish()
    assert original.text == "PM130e03eC02"
    assert "PM1+30e O3 eCO2" in gui.target.panels[0].title


def test_caption_only_change_reanalyzes_and_reuses_same_word_stream(semantic_gui):
    gui = semantic_gui
    gui.controls.ocr.items[0] = replace(
        gui.controls.ocr.items[0], text="caption", raw_text="caption")
    gui.controls.pdf_words = _items_to_text(gui.controls.ocr)
    gui.controls.dirty = True
    gui.window._start_bg_semantics(gui.target)
    gui.finish()
    assert gui.target.panels[0].title == "1 2 3"
    # Probe, matching PDF words and extraction reuse the same semantic decision.
    assert len(gui.controls.calls) == 1


def test_clean_words_do_not_rebuild_panels_due_to_row_sorting(semantic_gui):
    gui = semantic_gui
    gui.controls.ocr.items[0] = replace(
        gui.controls.ocr.items[0], text="PM1", raw_text="PM1")
    before = deepcopy(gui.target.to_dict())
    panels = gui.target.panels
    gui.window._start_bg_semantics(gui.target)
    gui.finish()
    assert gui.target.to_dict() == before
    assert gui.target.panels is panels


@pytest.mark.parametrize("failure", ["disabled", "chat", "extraction"])
def test_background_failure_preserves_original_result(semantic_gui, failure):
    gui = semantic_gui
    gui.controls.pdf_words = _items_to_text(gui.controls.ocr)
    gui.controls.chat_fails = failure == "chat"
    gui.controls.analysis_fails = failure == "extraction"
    gui.controls.dirty = True
    gui.controls.pdf_words.append(TextItem("caption", BBox(0, 180, 60, 190)))
    gui.controls.cfg["enabled"] = failure != "disabled"
    before = deepcopy(gui.target.to_dict())
    panels = gui.target.panels
    gui.window._start_bg_semantics(gui.target)
    gui.finish()
    assert gui.target.to_dict() == before
    assert gui.target.panels is panels
    if failure == "disabled":
        assert not gui.controls.calls


@pytest.mark.parametrize("edit", ["tick_value", "tick_drag", "point_drag", "vlm_points"])
@pytest.mark.parametrize("phase", ["pending_worker", "chat", "extraction", "queued_result"])
def test_background_never_replaces_edits_made_during_work(semantic_gui, edit, phase):
    gui = semantic_gui
    gui.controls.pdf_words = _items_to_text(gui.controls.ocr)
    gui.controls.dirty = True
    gui.controls.pdf_words.append(TextItem("caption", BBox(0, 180, 60, 190)))

    def change():
        if edit == "tick_value":
            gui.tick.value = 42
        elif edit == "tick_drag":
            gui.tick.pixel = 43
        elif edit == "point_drag":
            gui.point.pixel_y = 44
        else:
            gui.series.points.append(DataPoint(pixel_x=55))

    if phase == "chat":
        gui.controls.during_chat = change
    elif phase == "extraction":
        gui.controls.during_analysis = change
    gui.window._start_bg_semantics(gui.target)
    if phase == "pending_worker":
        change()
    if phase == "queued_result":
        # Deliver the queued GUI signal only after the user has edited.
        gui.finish(deliver=False)
        change()
        gui.app.processEvents()
    else:
        gui.finish()
    assert gui.target.panels[0].title == "original"
    assert gui.target.panels[0].axis_groups[0].ticks[0] is gui.tick
    assert gui.target.panels[0].series[0].points[0] is gui.point
    if edit == "tick_value":
        assert gui.tick.value == 42
    elif edit == "tick_drag":
        assert gui.tick.pixel == 43
    elif edit == "point_drag":
        assert gui.point.pixel_y == 44
    else:
        assert len(gui.target.panels[0].series[0].points) == 2


@pytest.mark.parametrize("protected", ["confirmed_axis", "manual_tick", "confirmed_point", "manual_point"])
def test_existing_manual_results_are_never_reanalyzed(semantic_gui, protected):
    gui = semantic_gui
    gui.controls.pdf_words = _items_to_text(gui.controls.ocr)
    gui.controls.dirty = True
    gui.controls.pdf_words.append(TextItem("caption", BBox(0, 180, 60, 190)))
    if protected == "confirmed_axis":
        gui.target.panels[0].axis_groups[0].review_state = ReviewState.CONFIRMED
    elif protected == "manual_tick":
        gui.tick.source = "manual"
    elif protected == "confirmed_point":
        gui.point.review_state = ReviewState.CONFIRMED
    else:
        gui.point.review_state = ReviewState.MANUAL_CORRECTED
    before = deepcopy(gui.target.to_dict())
    gui.window._start_bg_semantics(gui.target)
    gui.finish()
    assert gui.target.to_dict() == before


@pytest.mark.parametrize("change", ["project", "deleted", "active_target", "document"])
def test_stale_background_result_is_discarded(semantic_gui, change):
    gui = semantic_gui
    gui.controls.pdf_words = _items_to_text(gui.controls.ocr)
    gui.controls.dirty = True
    gui.controls.pdf_words.append(TextItem("caption", BBox(0, 180, 60, 190)))
    before = deepcopy(gui.target.to_dict())
    gui.window._start_bg_semantics(gui.target)
    if change == "project":
        gui.window.project = WorkbenchProject(targets=[gui.target])
    elif change == "deleted":
        gui.window.project.targets.clear()
    elif change == "active_target":
        gui.window._active_target = ExtractionTarget()
    else:
        gui.window._document = object()
    gui.finish()
    assert gui.target.to_dict() == before


def _raw_panel():
    return Panel(bbox_analysis=(0, 0, 240, 200), axis_groups=[
        AxisGroup(role="x", side="bottom", ticks=[
            AxisTick(pixel=x, value=i, text=str(i))
            for i, x in enumerate([50, 100, 150])],
            model_params={"a": .02, "b": -1}),
        AxisGroup(role="y", ticks=[
            AxisTick(pixel=50, value=2, text="2"),
            AxisTick(pixel=150, value=0, text="0")],
            model_params={"a": -.02, "b": 3}),
    ], series=[Series(points=[DataPoint(pixel_x=x, pixel_y=100)
                              for x in [52, 102, 148, 210]])])


@pytest.mark.parametrize("manual_crop", [False, True])
def test_semantic_reanalysis_keeps_v4_postprocessing(semantic_gui, monkeypatch, manual_crop):
    from app.workbench import v4_pipeline

    monkeypatch.setattr(v4_pipeline, "_switch", lambda *args: True)
    gui = semantic_gui
    gui.controls.panel_template = _raw_panel()
    original = deepcopy(gui.controls.panel_template)
    v4_pipeline.post_process_panel(original, engine=gui.window._engine)
    gui.target.panels = [original]
    if manual_crop:
        original.isolation_bbox = (40, 30, 175, 165)
    gui.window._start_bg_semantics(gui.target)
    gui.finish()
    panel = gui.target.panels[0]
    # Semantic reanalysis must retain physical centers while still isolating
    # the out-of-range point; a nearby tick is not an object location.
    assert [p.pixel_x for p in panel.series[0].points] == [52, 102, 148]
    assert not any(p.extra.get("cv_snapped") for p in panel.series[0].points)
    assert panel.isolation_bbox == (
        (40, 30, 175, 165) if manual_crop else (45.2, 45.2, 154.8, 154.8))


@pytest.mark.parametrize("vlm_finishes_first", [False, True])
def test_manual_vlm_and_semantic_results_never_orphan_panels(
        semantic_gui, monkeypatch, vlm_finishes_first):
    from app.vlm import propose

    gui = semantic_gui
    panel = _raw_panel()
    panel.series[0].points = []
    gui.target.panels = [panel]
    entered, release = threading.Event(), threading.Event()

    def paused_call(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=5)
        return {"points": [{"x": .5, "y": .5}]}

    monkeypatch.setattr(propose, "vlm_call", paused_call)
    monkeypatch.setattr(gui.window.points_page, "load_panel", lambda *args: None)
    gui.window._start_bg_semantics(gui.target)
    gui.window._on_vlm_propose_requested(gui.target, panel)
    vlm_worker = gui.pending.pop()
    thread = gui.real_thread(target=vlm_worker)
    thread.start()
    try:
        assert entered.wait(timeout=5)
        if vlm_finishes_first:
            release.set()
            thread.join(timeout=5)
            gui.app.processEvents()
        gui.finish()
        assert gui.target.panels[0] is panel
    finally:
        release.set()
        thread.join(timeout=5)
        gui.app.processEvents()
    assert not thread.is_alive()
    points = gui.target.panels[0].series[0].points
    assert len(points) == 1
    assert points[0].source == "vlm_proposed"


def test_failed_manual_vlm_releases_semantic_exclusion(semantic_gui, monkeypatch):
    from app.vlm import propose

    gui = semantic_gui
    panel = _raw_panel()
    panel.series[0].points = []
    gui.target.panels = [panel]

    def failed_call(*args, **kwargs):
        raise TimeoutError("offline VLM failed")

    monkeypatch.setattr(propose, "vlm_call", failed_call)
    monkeypatch.setattr(gui.window.points_page, "load_panel", lambda *args: None)
    gui.window._on_vlm_propose_requested(gui.target, panel)
    gui.finish()
    gui.window._start_bg_semantics(gui.target)
    gui.finish()
    assert "PM1+30e O3 eCO2" in gui.target.panels[0].title


@pytest.mark.parametrize("semantic_outcome", ["success", "failure", "skip", "no_image", "disabled"])
def test_automatic_enhancement_runs_after_semantic_completion(
        semantic_gui, monkeypatch, semantic_outcome):
    gui = semantic_gui
    gui.window.project.targets = []
    gui.window._active_target = None
    if semantic_outcome == "failure":
        gui.controls.analysis_fails = True
    elif semantic_outcome == "skip":
        gui.tick.source = "manual"
    elif semantic_outcome == "no_image":
        monkeypatch.setattr(gui.window._engine, "get_analysis_image", lambda *args: None)
    elif semantic_outcome == "disabled":
        gui.controls.cfg["enabled"] = False
    observed = []

    def enhance(target, cfg):
        observed.append(target.panels[0].title)
        gui.window._vlm_enhance_done.emit(target, "", False)

    monkeypatch.setattr(gui.window, "_v4_enhance_worker", enhance)
    monkeypatch.setattr(gui.window, "_dismiss_analysis_banner", lambda: None)
    monkeypatch.setattr(gui.window, "_refresh_target_list", lambda: None)
    monkeypatch.setattr(gui.window, "_ask_figure_identity", lambda *args: None)
    monkeypatch.setattr(gui.window, "_maybe_prompt_manual_calibration", lambda *args: None)
    monkeypatch.setattr(gui.window, "_build_target_schema", lambda *args: None)
    gui.window._on_v4_analysis_ready(gui.target, False, "ready")
    assert observed == []
    gui.finish()
    if semantic_outcome not in ("skip", "disabled"):
        assert observed == []  # enhancement is dispatched after the GUI commit
        gui.finish()
    if semantic_outcome == "disabled":
        assert observed == []
        assert gui.controls.calls == []
    else:
        assert observed == [
            "1 2 3 PM1+30e O3 eCO2" if semantic_outcome == "success" else "original"]


def test_normal_analysis_worker_dispatches_one_enhancement_after_semantics(
        semantic_gui, monkeypatch):
    from app.vlm import classify

    gui = semantic_gui
    gui.window.project.targets.clear()
    gui.window._active_target = None
    monkeypatch.setattr(gui.window, "_render_classify_image", lambda *args: b"")
    monkeypatch.setattr(classify, "classify_target", lambda *args, **kwargs: {
        "kind": "chart", "chart_type": "scatter", "source": "test",
        "confidence": .9, "is_multi_panel": False, "no_split": False,
        "table_truncated": "na", "evidence": [], "reason": "offline test"})
    monkeypatch.setattr(gui.window, "_maybe_retype_once", lambda *args: None)
    monkeypatch.setattr(gui.window, "_dismiss_analysis_banner", lambda: None)
    monkeypatch.setattr(gui.window, "_refresh_target_list", lambda: None)
    monkeypatch.setattr(gui.window, "_maybe_prompt_manual_calibration", lambda *args: None)
    monkeypatch.setattr(gui.window, "_build_target_schema", lambda *args: None)
    observed = []

    def enhance(target, cfg):
        observed.append(target.panels[0].title)
        gui.window._vlm_enhance_done.emit(target, "", False)

    monkeypatch.setattr(gui.window, "_v4_enhance_worker", enhance)
    thread = gui.real_thread(target=gui.window._v4_analysis_worker,
                             args=(gui.target, False))
    thread.start()
    thread.join(timeout=5)
    assert not thread.is_alive()
    gui.app.processEvents()
    assert observed == []
    gui.finish()
    assert observed == []
    gui.finish()
    assert observed == ["1 2 3 PM1+30e O3 eCO2"]
