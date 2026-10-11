"""多文献模拟测试 v2：模拟用户「打开文档→目视框选单张图→自动分析」链路。

升级点（相对 v1）：
- drawing 空间聚类分图（v1 用整页 bbox，多图/表格混页导致 AXIS_NOT_FOUND 泛滥）
- 记录 PANEL_ANALYSIS_FAILED 的异常详情
- 扫描件页面检测（大位图 → 矢量路径不适用，标注走 CV 链路）
- 已知真值用例（Alonso Fig5 2×2 = 4 panel × 21 点）作为基准回归

输出：docs/sim-test-records-*.json（详细机器记录）
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

DATA_DIR = Path(r"G:\project\ACP\数据汇总20250606")
SAMPLES = [
    "2025-1 Alonso et al.2014/2025-1 Alonso et al.2014.pdf",
    "2025-13 Feng et al.2011/2025-13 Feng et al.2011.pdf",
    "2025-18 Gao et al.2017/2025-18 Gao et al.2017.pdf",
    "2025-24 Hoshika et al.2013/2025-24 Hoshika et al.2013.pdf",
    "2025-27 Kinose et al.2020/2025-27 Kinose et al.2020.pdf",
    "2025-28 Li et al.2016/2025-28 Li et al.2016.pdf",
    "20250507-2 Lyu Y et al.2024/20250507-2 Lyu Y et al.2024.pdf",
    "20250508-1 Modelski et al.2024/20250508-1 Modelski et al.2024.pdf",
]
# 已知真值：Alonso Fig5（2×2，4 panel × 21 点）
KNOWN_CASES = [{
    "paper": SAMPLES[0], "page": 5, "bbox": (240, 258, 560, 475),
    "expect": "4 panel × 21 点（3 系列 × 7 测量日）",
}]


def is_scanned_page(page) -> bool:
    """页面主体是大位图 → 扫描件。"""
    try:
        for img in page.get_images(full=True):
            xref = img[0]
            pix = page.get_image_rects(xref)
            for rect in pix or []:
                if rect.width > page.rect.width * 0.6 and rect.height > page.rect.height * 0.5:
                    return True
    except Exception:
        pass
    return False


def cluster_figures(page, page_rect):
    """drawing 空间聚类 → 每张图的 bbox（模拟用户目视框单图）。

    距离 <28pt 的形状并为一簇；取形状数 ≥12 的簇，按簇内形状极值定界，
    四周扩 20pt 容纳刻度文字。
    """
    try:
        draws = page.get_drawings()
    except Exception:
        return []
    rects = []
    for d in draws:
        r = d["rect"]
        if r.width > page_rect.width * 0.85 or r.height > page_rect.height * 0.85:
            continue  # 页面边框/全页底
        if r.width < 0.5 and r.height < 0.5:
            continue
        rects.append(r)
    if len(rects) < 12:
        return []
    # 并查集聚类（近似：迭代合并重叠/邻近 bbox）
    boxes = [[r.x0, r.y0, r.x1, r.y1] for r in rects]
    gap = 28.0
    merged = True
    while merged:
        merged = False
        out = []
        for b in boxes:
            hit = None
            for o in out:
                if not (b[2] + gap < o[0] or o[2] + gap < b[0] or
                        b[3] + gap < o[1] or o[3] + gap < b[1]):
                    hit = o
                    break
            if hit is None:
                out.append(b)
            else:
                hit[0] = min(hit[0], b[0]); hit[1] = min(hit[1], b[1])
                hit[2] = max(hit[2], b[2]); hit[3] = max(hit[3], b[3])
                merged = True
        boxes = out
    out_boxes = []
    for b in boxes:
        count = sum(1 for r in rects if not (r.x1 < b[0] or r.x0 > b[2] or r.y1 < b[1] or r.y0 > b[3]))
        if count >= 12:
            x1 = max(0, b[0] - 20); y1 = max(0, b[1] - 20)
            x2 = min(page_rect.width, b[2] + 20); y2 = min(page_rect.height, b[3] + 20)
            out_boxes.append(((x1, y1, x2, y2), count))
    out_boxes.sort(key=lambda t: -t[1])
    return [b for b, _c in out_boxes[:3]]


def count_vector_markers(page, bbox_pt):
    n = 0
    try:
        draws = page.get_drawings()
    except Exception:
        return 0
    for d in draws:
        if "s" not in d.get("type", ""):
            continue
        r = d["rect"]
        w, h = r.width, r.height
        if not (1.2 <= w <= 8 and 1.2 <= h <= 8):
            continue
        cx, cy = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
        if bbox_pt[0] - 2 <= cx <= bbox_pt[2] + 2 and bbox_pt[1] - 2 <= cy <= bbox_pt[3] + 2:
            n += 1
    return n


def analyze_one(engine, pdf_path, page_no, bbox, truth, scanned=False):
    rec = {"page": page_no, "bbox": [round(v) for v in bbox],
           "truth_markers": truth, "scanned": scanned, "panels": []}
    t0 = time.time()
    try:
        tgt = engine.create_manual_target(page_no=page_no, bbox_pt=bbox)
        engine.analyze_target(tgt)
    except Exception as exc:
        import traceback
        rec["error"] = f"{type(exc).__name__}: {exc}"
        rec["traceback"] = traceback.format_exc()[-1500:]
        return rec
    rec["elapsed_s"] = round(time.time() - t0, 1)
    for panel in tgt.panels:
        p_rec = {
            "label": panel.label,
            "axes": [{"role": g.role, "side": g.side, "model": g.model_type,
                      "n_ticks": len(g.ticks),
                      "texts": [str(t.text) for t in g.ticks[:8]]} for g in panel.axis_groups],
            "series": [{"name": s.name, "n": len(s.points)} for s in panel.series],
            "n_points": sum(len(s.points) for s in panel.series),
            "sample": [[(round(p.x_value, 2) if p.x_value is not None else None),
                        (round(p.y_value, 2) if p.y_value is not None else None)]
                       for s in panel.series for p in s.points[:3]],
            "warnings": [{"code": w["code"], "msg": w["message"]} for w in panel.warnings],
        }
        rec["panels"].append(p_rec)
    return rec


def main() -> None:
    from app.core.context import AppContext
    from app.workbench.engine import WorkbenchEngine
    from app.gui.workbench_window import _ocr_provider_factory
    import fitz

    ctx = AppContext.build(log_to_console=False)
    engine = WorkbenchEngine(ocr_provider=_ocr_provider_factory(ctx))
    records = []

    # ① 已知真值基准
    for case in KNOWN_CASES:
        pdf = DATA_DIR / case["paper"]
        engine.load_document(str(pdf))
        rec = analyze_one(engine, str(pdf), case["page"], case["bbox"], -1)
        rec["known_expect"] = case["expect"]
        rec["paper"] = case["paper"]
        records.append(rec)
        print(f"[known] {case['paper']} p{case['page']}: "
              f"{[p['n_points'] for p in rec.get('panels', [])]}", flush=True)

    # ② 采样文献：逐页聚类分图分析
    for rel in SAMPLES:
        pdf = DATA_DIR / rel
        if not pdf.exists():
            records.append({"paper": rel, "error": "文件不存在"})
            continue
        try:
            engine.load_document(str(pdf))
        except Exception as exc:
            records.append({"paper": rel, "error": f"加载失败: {exc}"})
            continue
        fitz_doc = fitz.open(str(pdf))
        paper_rec = {"paper": rel, "targets": []}
        # 找含矢量图形的页（前 12 页内），每篇至多 2 页 3 图
        cand_pages = []
        for pno in range(min(len(fitz_doc), 12)):
            try:
                n = len(fitz_doc[pno].get_drawings())
            except Exception:
                n = 0
            if n >= 25:
                cand_pages.append((n, pno))
        cand_pages.sort(reverse=True)
        n_targets = 0
        for _n, pno in cand_pages[:2]:
            page = fitz_doc[pno]
            scanned = is_scanned_page(page)
            figs = cluster_figures(page, page.rect)
            for bbox in figs:
                if n_targets >= 3:
                    break
                truth = count_vector_markers(page, bbox)
                rec = analyze_one(engine, str(pdf), pno + 1, bbox, truth, scanned)
                rec["paper"] = rel
                paper_rec["targets"].append(rec)
                n_targets += 1
                print(f"  {rel.split('/')[-1]} p{pno+1} bbox={[round(v) for v in bbox]} "
                      f"truth={truth} scanned={scanned} -> "
                      f"{[(p['label'], p['n_points']) for p in rec.get('panels', [])]}", flush=True)
        if not paper_rec["targets"]:
            paper_rec["note"] = "未找到矢量图页（可能为扫描件或纯文本）"
        fitz_doc.close()
        records.append(paper_rec)

    out = ROOT / "docs" / f"sim-test-records-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps(records, ensure_ascii=False, indent=1), encoding="utf-8")
    print("records ->", out)


if __name__ == "__main__":
    main()
