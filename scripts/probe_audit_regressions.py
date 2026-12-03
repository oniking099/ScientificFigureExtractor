"""Offline acceptance of the real paper failures audited on 2026-10-19."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import socket
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _offline_connect(*args, **kwargs):
    raise RuntimeError("This acceptance probe is offline; use locally cached OCR models")


def make_engine():
    # Never spend a user's API credits or fetch a model from a regression probe.
    socket.socket.connect = _offline_connect
    from app.core.compute_manager import ComputeManager
    from app.ocr.ocr_engine import PaddleOCREngine
    from app.workbench.engine import WorkbenchEngine

    ocr = PaddleOCREngine(ComputeManager("cpu"))
    return WorkbenchEngine(ocr_provider=lambda: ocr)


def _paper(name):
    paths = sorted((ROOT / "数据汇总20250606").glob(f"*{name}*/*.pdf"))
    if not paths:
        raise FileNotFoundError(f"Missing local {name} PDF in 数据汇总20250606")
    return paths[0]


def _points(panel):
    return [point for series in panel.series for point in series.points]


def check_f2(eng):
    eng.load_document(_paper("Alonso"))
    targets = []
    for bbox in ((263, 265, 557, 465), (263, 265, 557, 515)):
        target = eng.create_manual_target(5, bbox)
        eng.analyze_target(target)
        assert len(target.panels) == 4, f"F2 panel count: {len(target.panels)}"
        assert all(len(_points(p)) == 21 for p in target.panels)
        targets.append(target)
    first, second = (target.panels[-1] for target in targets)
    assert first.group("x").model_type == second.group("x").model_type
    assert [t.text for t in first.group("x").ticks] == [t.text for t in second.group("x").ticks]
    # Use the raw point position as an independent match, not merely model self-consistency.
    original = {(round(p.pixel_x, 4), round(p.pixel_y, 4)): p for p in _points(first)}
    paired = [(original[key], p) for p in _points(second)
              if (key := (round(p.pixel_x, 4), round(p.pixel_y, 4))) in original]
    assert len(paired) >= 20, f"Only {len(paired)} matching original points"
    max_dx = max(abs(a.x_value - b.x_value) for a, b in paired)
    max_dy = max(abs(a.y_value - b.y_value) for a, b in paired)
    assert max_dx < 0.02 and max_dy < 0.02, (max_dx, max_dy)
    print(f"F1/F2 PASS: 4 panels x 21 points; matched={len(paired)} max_dx={max_dx:.6f} max_dy={max_dy:.6f}")


def check_p7(eng):
    eng.load_document(_paper("Alonso"))
    target = eng.create_manual_target(7, (140, 170, 302, 274))
    target.no_split = True
    eng.analyze_target(target)
    assert len(target.panels) == 1, f"no_split produced {len(target.panels)} panels"
    panel = target.panels[0]
    group = panel.group("x")
    assert group is not None and group.model_type == "category"
    texts = [tick.text.upper() for tick in group.ticks]
    assert texts == ["WW", "DS", "MDS"], texts
    points = _points(panel)
    assert len(points) == 9, f"Expected nine bar tops, got {len(points)}"
    # Independent source-PDF measurements: reject hatch fragments inside the bars.
    tops_pt = [(186.115, 197.103), (195.2602, 199.198), (204.8678, 223.312),
               (228.75975, 225.368), (238.26455, 213.034), (247.76995, 222.799),
               (271.147, 242.328), (280.74799, 241.993), (290.15745, 242.841)]
    expected = sorted(target.transform.page_to_analysis(x, y) for x, y in tops_pt)
    actual = sorted((p.pixel_x, p.pixel_y) for p in points)
    assert all(max(abs(a - b) for a, b in zip(got, want)) < 0.04 * target.transform.scale
               for got, want in zip(actual, expected)), actual
    assert all(p.extra.get("layer") == "bar" for p in points)
    print(f"p7 PASS: single panel; X={texts}; points={len(_points(panel))}")


def check_chaudhary(eng):
    eng.load_document(_paper("Chaudhary"))
    for bbox, count in (((195, 178, 560, 440), 6), ((195, 40, 560, 440), 9)):
        target = eng.create_manual_target(9, bbox)
        eng.analyze_target(target)
        assert len(target.panels) == count, (count, len(target.panels))
        assert all(_points(panel) for panel in target.panels)
        assert all(panel.group("x") and len(panel.group("x").ticks) >= 2
                   for panel in target.panels)
        print(f"Chaudhary PASS: panels={count}; points={sum(len(_points(p)) for p in target.panels)}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", choices=("all", "f2", "p7", "chaudhary"), default="all")
    args = parser.parse_args()
    eng = make_engine()
    for name, fn in (("f2", check_f2), ("p7", check_p7), ("chaudhary", check_chaudhary)):
        if args.case in ("all", name):
            fn(eng)
    print("Offline audit regressions PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
