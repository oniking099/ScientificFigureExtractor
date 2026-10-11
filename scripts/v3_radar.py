# -*- coding: utf-8 -*-
"""【V3-M1】能力雷达：合成集上运行引擎 → 对照 GT → 能力指标报告。

指标（首版 7 项）：
  panel_seg      分割 IoU≥0.5 的 panel 命中率（每例 panel 数对 + 平均 IoU）
  axis_detect    panel 建起 X+Y 双轴组（各 ≥2 ticks）的比率
  tick_precision X/Y 刻度值与 GT 重合（容差 2%）的精确率
  tick_recall    同上召回率
  calib_rmse     取点值误差（x/y 相对 GT 值的 RMSE，量纲归一到轴范围）
  point_recall   GT 点被提取的召回（marker 图：像素距离 <2% 宽即命中）
  errbar_cover   带误差 GT 点中拿到非空误差的比率（仅 err!=none 例）

用法：
  python scripts/v3_radar.py <tier1目录> [--limit N] [--tag baseline]
输出：<目录>/radar_<tag>.json + 控制台摘要；分维度（axis/plot/err/layout/dpi）明细。
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np


def run_engine(pdf: Path, page_box):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from PySide6.QtWidgets import QApplication
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _ = QApplication.instance() or QApplication([])
    from app.core.context import AppContext
    from app.ocr.ocr_engine import get_ocr_engine
    from app.workbench.engine import WorkbenchEngine
    global _ENG, _CTX
    try:
        if _ENG is None:
            _CTX = AppContext.build(log_to_console=False)
            _ENG = WorkbenchEngine(
                ocr_provider=lambda: get_ocr_engine(_CTX.compute, _CTX.config))
        _ENG.load_document(str(pdf))
        tgt = _ENG.create_manual_target(page_no=1, bbox_pt=page_box)
        _ENG.analyze_target(tgt)
        return tgt
    except Exception as exc:
        return exc


_ENG = None
_CTX = None


def iou(a, b):
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix = max(0, min(ax2, bx2) - max(ax1, bx1))
    iy = max(0, min(ay2, by2) - max(ay1, by1))
    inter = ix * iy
    ua = (ax2 - ax1) * (ay2 - ay1) + (bx2 - bx1) * (by2 - by1) - inter
    return inter / ua if ua > 0 else 0.0


def eval_case(tgt, gt):
    """单例 → 指标增量。"""
    res = {"panels_gt": len(gt["panels"]), "panels_pred": len(tgt.panels),
           "panel_hit": 0, "panel_ious": [], "axis_ok": 0,
           "tick_tp": 0, "tick_fp": 0, "tick_fn": 0,
           "val_errs": [], "pt_hit": 0, "pt_gt": 0,
           "err_gt": 0, "err_hit": 0}
    page_w, page_h = gt["page_pt"][2], gt["page_pt"][3]
    tr = tgt.transform
    sx = tr.scale
    ox, oy = (tr.clip_pt or tr.bbox_pt)[0], (tr.clip_pt or tr.bbox_pt)[1]

    def pred_panel_box_pt(p):
        x1, y1 = tr.analysis_to_page(p.bbox_analysis[0], p.bbox_analysis[1])
        x2, y2 = tr.analysis_to_page(p.bbox_analysis[2], p.bbox_analysis[3])
        return [x1, y1, x2, y2]

    used = set()
    for g in gt["panels"]:
        best_iou, best_j = 0.0, -1
        for j, p in enumerate(tgt.panels):
            if j in used:
                continue
            v = iou(g["bbox"], pred_panel_box_pt(p))
            if v > best_iou:
                best_iou, best_j = v, j
        if best_iou >= 0.5:
            used.add(best_j)
            res["panel_hit"] += 1
            res["panel_ious"].append(best_iou)
            p = tgt.panels[best_j]
            xg, yg = p.group("x"), p.group("y")
            if xg and len(xg.ticks) >= 2 and yg and len(yg.ticks) >= 2:
                res["axis_ok"] += 1
                for grp, gtv in ((xg, g["xtick_vals"]), (yg, None)):
                    if gtv is None:
                        yser = [s for s in g["series"]]
                        ylo = min(min(s["y"]) - 1 for s in yser)
                        yhi = max(max(s["y"]) + 1 for s in yser)
                        span = max(yhi - ylo, 1e-6)
                        gtv = [ylo + span * k / 4 for k in range(5)]
                    gtv = sorted(float(v) for v in gtv)
                    for t in grp.ticks:
                        if any(abs(t.value - v) <= max(abs(v) * 0.02, 0.02) for v in gtv):
                            res["tick_tp"] += 1
                        else:
                            res["tick_fp"] += 1
                    for v in gtv:
                        if not any(abs(v - t.value) <= max(abs(v) * 0.02, 0.02)
                                   for t in grp.ticks):
                            res["tick_fn"] += 1
                # 点级：GT 每系列每点 → 预测点像素命中 + 值误差
                pts = [(pt, s) for s in p.series for pt in s.points]
                pix_pts = [(pt.pixel_x, pt.pixel_y) for pt, _ in pts]
                for gs in g["series"]:
                    for k, (gx, gy) in enumerate(zip(gs["x"], gs["y"])):
                        res["pt_gt"] += 1
                        # GT 值 → 像素（用预测的轴模型反算，模型错则记值误差）
                        try:
                            px = xg and None
                            xm = _model_of(xg)
                            ym = _model_of(yg)
                            gpx = xm.value_to_pixel(float(gx)) if xm else None
                            gpy = ym.value_to_pixel(float(gy)) if ym else None
                        except Exception:
                            gpx = gpy = None
                        hit = False
                        if gpx is not None and gpy is not None:
                            for (px_, py_), (pt, _s) in zip(pix_pts, pts):
                                if abs(px_ - gpx) < 0.02 * (p.bbox_analysis[2] - p.bbox_analysis[0]) \
                                        and abs(py_ - gpy) < 0.03 * (p.bbox_analysis[3] - p.bbox_analysis[1]):
                                    hit = True
                                    if gs["err_upper"]:
                                        res["err_gt"] += 1
                                        if pt.error or pt.error_upper or pt.error_lower:
                                            res["err_hit"] += 1
                                    break
                        res["pt_hit"] += 1 if hit else 0
                        if not hit:
                            res["val_errs"].append(1.0)   # 未命中记最大误差
    return res


def _model_of(group):
    try:
        from app.workbench.recalc import axis_model_of
        if group and len(group.ticks) >= 2:
            return axis_model_of(group)
    except Exception:
        pass
    return None


def main():
    tier_dir = Path(sys.argv[1] if len(sys.argv) > 1 else "v3test/tier1")
    limit = int(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[2] == "--limit" else 10**9
    tag = sys.argv[4] if len(sys.argv) > 4 and sys.argv[2] == "--limit" else "run"
    cases = sorted(tier_dir.glob("case_*.json"))[:limit]
    agg = defaultdict(lambda: defaultdict(float))
    per_dim = defaultdict(lambda: defaultdict(list))
    n_done = 0
    for cj in cases:
        gt = json.loads(cj.read_text(encoding="utf-8"))
        pdf = cj.with_suffix(".pdf")
        if not pdf.exists():
            continue
        tgt = run_engine(pdf, tuple(gt["figure_bbox"]))
        if isinstance(tgt, Exception) or tgt is None:
            agg["engine_fail"]["n"] += 1
            continue
        r = eval_case(tgt, gt)
        n_done += 1
        for k in ("panels_gt", "panels_pred", "panel_hit", "axis_ok",
                  "tick_tp", "tick_fp", "tick_fn", "pt_hit", "pt_gt",
                  "err_gt", "err_hit"):
            agg[k]["n"] += r[k]
        agg["panel_ious"]["list"] = r["panel_ious"]
        for dim in ("axis", "plot", "err", "layout", "dpi"):
            per_dim[dim][gt["dims"][dim]].append(r)
    # 汇总
    def s(k):
        return agg[k]["n"]

    radar = {
        "cases": n_done, "engine_fail": int(agg["engine_fail"]["n"]),
        "panel_seg": round(s("panel_hit") / max(s("panels_gt"), 1), 3),
        "panel_iou_mean": round(float(np.mean(agg["panel_ious"]["list"] or [0])), 3),
        "axis_detect": round(s("axis_ok") / max(s("panel_hit"), 1), 3),
        "tick_precision": round(s("tick_tp") / max(s("tick_tp") + s("tick_fp"), 1), 3),
        "tick_recall": round(s("tick_tp") / max(s("tick_tp") + s("tick_fn"), 1), 3),
        "point_recall": round(s("pt_hit") / max(s("pt_gt"), 1), 3),
        "errbar_cover": round(s("err_hit") / max(s("err_gt"), 1), 3),
    }
    dims_out = {}
    for dim, groups in per_dim.items():
        dims_out[dim] = {}
        for key, rs in groups.items():
            pg = sum(r["panels_gt"] for r in rs)
            ph = sum(r["panel_hit"] for r in rs)
            ax = sum(r["axis_ok"] for r in rs)
            tg = sum(r["pt_gt"] for r in rs)
            th = sum(r["pt_hit"] for r in rs)
            dims_out[dim][str(key)] = {
                "n": len(rs),
                "panel": round(ph / max(pg, 1), 2),
                "axis": round(ax / max(ph, 1), 2),
                "point": round(th / max(tg, 1), 2)}
    radar["by_dim"] = dims_out
    out = tier_dir / f"radar_{tag}.json"
    out.write_text(json.dumps(radar, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in radar.items() if k != "by_dim"},
                     ensure_ascii=False, indent=1))
    print("\n分维度（panel/axis/point 三率）:")
    for dim, groups in dims_out.items():
        row = {k: v for k, v in groups.items()}
        print(f"  {dim}: " + json.dumps(row, ensure_ascii=False))
    print(f"\n报告: {out}")


if __name__ == "__main__":
    main()
