"""Check the frozen reference against original PDF strokes, independently of app."""
import json
from copy import deepcopy
from pathlib import Path

import pymupdf


ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "tests/fixtures/v4_review/chaudhary_fig5_lower2.json"


def visible_error_caps_match(bar, drawings):
    """Both caps and connected half stems must support the annotated endpoints."""
    provenance = bar.get("error_pdf_paths", {})
    stems = provenance.get("stems", [])
    caps = provenance.get("caps", [])
    if len(stems) != 2 or len(caps) != 2:
        return False
    x, top = bar["x_pt"], bar["y_pt"]
    endpoints = bar["error_endpoint_y_pt"]
    if not endpoints[0] < top < endpoints[1]:
        return False
    for endpoint, stem_id, cap_id in zip(endpoints, stems, caps):
        stem_items = drawings[stem_id]["items"]
        cap_items = drawings[cap_id]["items"]
        if len(stem_items) != 1 or len(cap_items) != 1:
            return False
        kind_s, a, b = stem_items[0]
        kind_c, c, d = cap_items[0]
        if (kind_s != "l" or kind_c != "l" or abs(a.x - b.x) > .01
                or abs(a.x - x) > .08 or abs(c.y - d.y) > .01
                or abs(c.y - endpoint) > .01
                or not min(c.x, d.x) < x < max(c.x, d.x)
                or min(abs(a.y - top), abs(b.y - top)) > .01
                or min(abs(a.y - endpoint), abs(b.y - endpoint)) > .01):
            return False
    return True


def test_error_reference_has_both_visible_pdf_caps():
    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))
    with pymupdf.open(ROOT / reference["paper_relative"]) as pdf:
        drawings = pdf[reference["page_no"] - 1].get_drawings()
    failures = [(p, b) for p, panel in enumerate(reference["panels"])
                for b, bar in enumerate(panel["bars"])
                if not visible_error_caps_match(bar, drawings)]
    assert not failures, f"Missing/unsupported full error endpoint reference: {failures}"


def test_reference_check_rejects_either_half_stem_as_full_error():
    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))
    with pymupdf.open(ROOT / reference["paper_relative"]) as pdf:
        drawings = pdf[reference["page_no"] - 1].get_drawings()
    original = reference["panels"][0]["bars"][0]
    for end in (0, 1):
        half = deepcopy(original)
        half["error_endpoint_y_pt"][end] = half["y_pt"]
        assert not visible_error_caps_match(half, drawings)
