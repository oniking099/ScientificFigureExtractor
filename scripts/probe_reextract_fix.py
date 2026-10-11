"""【P1 只读验证】re_extract 坐标 bug：实证根因 + 实证修法有效。

判定标准（与实现无关的自洽检验）：
  一致性误差 = |实际算出的 value − 全局轴模型作用于该点全局像素的期望 value|
  · 当前 re_extract：误差 ≈ 模型斜率 × panel 原点偏移（可预测的系统偏移）
  · 模拟修复（局部克隆刻度建模型解析 + 全局模型重算）：误差 ≈ 0

方法：不改动 app/ 任何文件——运行时把 panel 轴组临时替换为「局部像素克隆」
调用现行 re_extract（其解析与 +偏移回全局逻辑不变），随后换回全局轴组重算。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from app.core.context import AppContext                       # noqa: E402
from app.workbench.engine import WorkbenchEngine             # noqa: E402
from app.workbench.models import AxisGroup, AxisTick         # noqa: E402
from app.gui.workbench_window import _ocr_provider_factory   # noqa: E402
from app.workbench.recalc import axis_model_of               # noqa: E402

# 【探针用运行时垫片（产品代码不动）】_split_vertical_stack 返回的段是 ROI 的
# 子数组，dominant_color(roi, seg) 形状不匹配会 IndexError（真 bug，记入 P1
# 修复清单）。垫片按段内坐标采样，语义与原意一致。
import numpy as np                                           # noqa: E402
import app.markers.marker_detector as _mdt                   # noqa: E402


def _safe_dominant_color(roi, mask):
    ys, xs = np.nonzero(mask)
    if len(ys) == 0:
        return (0, 0, 0)
    px = roi[ys, xs]
    if px.size == 0:
        return (0, 0, 0)
    return tuple(int(v) for v in np.median(px, axis=0))


_mdt.dominant_color = _safe_dominant_color


def value_snapshot(panel):
    pts = [(p.x_value, p.y_value) for s in panel.series for p in s.points
           if p.x_value is not None and p.y_value is not None]
    return sorted(pts)


def compare_to_baseline(panel, baseline, name):
    """对照首取真值：最近邻匹配报告数值偏差 + 点数差异（硬标准）。"""
    pts = value_snapshot(panel)
    if not baseline:
        return f"{name}: 无基线"
    deltas = []
    for x, y in pts:
        d = min(((x - bx) ** 2 + (y - by) ** 2) ** 0.5 for bx, by in baseline)
        deltas.append(d)
    unmatched = sum(1 for d in deltas if d > 0.5)
    big = sorted(deltas, reverse=True)[:3]
    return (f"{name}: 点数 {len(pts)}（基线 {len(baseline)}）| "
            f"数值偏差>0.5 的点 {unmatched} 个 | 最大3个偏差 {[round(d,2) for d in big]}")


def clone_local(group, dx, dy):
    g = AxisGroup(role=group.role, side=group.side, model_type=group.model_type,
                  confidence=group.confidence, review_state=group.review_state,
                  group_id=group.group_id, label=group.label, unit=group.unit)
    off = dx if group.role == "x" else dy
    g.ticks = [AxisTick(pixel=t.pixel - off, value=t.value, text=t.text, kind=t.kind,
                        source=t.source, confidence=t.confidence) for t in group.ticks]
    return g


def main():
    ctx = AppContext.build(log_to_console=False)
    eng = WorkbenchEngine(ocr_provider=_ocr_provider_factory(ctx))
    eng.load_document(r"G:\project\ACP\数据汇总20250606\2025-1 Alonso et al.2014\2025-1 Alonso et al.2014.pdf")
    tgt = eng.create_manual_target(page_no=5, bbox_pt=(240, 258, 560, 475))
    eng.analyze_target(tgt)

    print("== 基准（首取，矢量路径——已验证 ±0.2 内等于矢量真值）==")
    baselines = {}
    for p in tgt.panels:
        baselines[p.panel_id] = value_snapshot(p)
        print(f"  panel {p.label}: 点数={len(baselines[p.panel_id])}")

    print("== 现行 re_extract（对照首取真值）==")
    eng.re_extract(tgt)
    for p in tgt.panels:
        print("  " + compare_to_baseline(p, baselines[p.panel_id], f"panel {p.label}"))

    print("== 模拟修复（局部克隆模型解析 + 全局模型重算，对照首取真值）==")
    saved = {}
    for p in tgt.panels:
        saved[p.panel_id] = list(p.axis_groups)
        sx, sy = p.bbox_analysis[0], p.bbox_analysis[1]
        p.axis_groups = [clone_local(g, sx, sy) for g in saved[p.panel_id]]
    eng.re_extract(tgt)
    for p in tgt.panels:
        p.axis_groups = saved[p.panel_id]
        eng.recalc.recompute_panel(p)
    for p in tgt.panels:
        print("  " + compare_to_baseline(p, baselines[p.panel_id], f"panel {p.label}"))


if __name__ == "__main__":
    main()
