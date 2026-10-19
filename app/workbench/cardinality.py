"""【V4 Phase 1】数量校验（延长线尺）：重复取 / 漏点候选。纯诊断，不动数据。

用户实测三类数量问题的对策（V4 方案 §4.3）：
- 多取（重复）：等间隔图同一延长线上同系列 ≥2 点 → 建议删除候选（只标不删）
- 少取（漏点）：系列在"两端被占的内部延长线槽位"无点 → 疑似漏点（B 路径
  补点归 Phase 2）；两端缺 / 隔一漏一单独标注（用户指出的三类难处理形态）
- 乱序：由 crop_isolation.sort_series_points_by_x 根治（不在此模块）
非等间隔图（散点连续 X）不适用延长线尺 → 返回空（VLM 计数归 Phase 2）。
"""

from __future__ import annotations

from typing import Optional

from .crop_isolation import gridline_positions, manual_locked, x_axis_uniform
from .models import Panel


def _slots_with_points(panel: Panel) -> Optional[dict[float, dict[str, list]]]:
    """等间隔图：{延长线位置: {series_id: [点]}}；不适用返回 None。"""
    xg = panel.group("x")
    lines = gridline_positions(xg)
    if len(lines) < 3 or not x_axis_uniform(xg):
        return None
    gaps = [b - a for a, b in zip(lines, lines[1:])]
    median_gap = sorted(gaps)[len(gaps) // 2]
    tol = 0.35 * median_gap
    table: dict[float, dict[str, list]] = {lx: {} for lx in lines}
    for series in panel.series:
        for point in series.points:
            if point.pixel_x is None:
                continue
            nearest = min(lines, key=lambda lx: abs(lx - point.pixel_x))
            if abs(nearest - point.pixel_x) <= tol:
                table[nearest].setdefault(series.series_id, []).append(point)
    return table


def find_duplicate_points(panel: Panel) -> list[dict]:
    """同一延长线槽位上同系列 ≥2 自动点 → 重复取候选（建议删除，只标不删）。"""
    table = _slots_with_points(panel)
    if table is None:
        return []
    dups = []
    for lx, per_series in table.items():
        for series_id, points in per_series.items():
            auto_pts = [p for p in points if not manual_locked(p)]
            if len(auto_pts) >= 2:
                for p in auto_pts:
                    p.extra["suggest_delete"] = True
                    p.extra.setdefault("suggest_reason", "同一刻度位重复取点")
                dups.append({"slot_x": lx, "series_id": series_id,
                             "count": len(auto_pts)})
    return dups


def find_missing_slots(panel: Panel) -> tuple[list[dict], list[dict]]:
    """内部槽位缺点候选 + 端点/隔一漏一标注。返回 (interior, edge_notes)。"""
    table = _slots_with_points(panel)
    if table is None:
        return [], []
    lines = sorted(table.keys())
    interior: list[dict] = []
    edge_notes: list[dict] = []
    for series in panel.series:
        occupied = [i for i, lx in enumerate(lines)
                    if series.series_id in table[lx]]
        if len(occupied) < 2:
            continue  # 系列只出现 ≤1 处：无从谈"缺"（可能本来只有这些采样）
        lo, hi = min(occupied), max(occupied)
        missing = [i for i in range(lo, hi + 1) if i not in occupied]
        # 端点缺（系列占据区间之外还有槽位）→ 只标注不进内部候选
        # （"最左漏/端点漏"是用户点名的难处理形态，INFO 级提示人工核对）
        before = [lines[i] for i in range(0, lo) if i not in occupied]
        after = [lines[i] for i in range(hi + 1, len(lines)) if i not in occupied]
        if before or after:
            edge_notes.append({"series": series.name, "before": len(before),
                               "after": len(after)})
        if not missing:
            continue
        for i in missing:
            interior.append({"slot_x": lines[i], "series": series.name,
                             "series_id": series.series_id})
        # 隔一漏一模式（缺失槽位与占据槽位交替）→ 单独标注（均匀漏，难处理形态）
        if len(missing) >= 2:
            pattern_alt = all(
                (i - 1) in occupied and (i + 1) in occupied
                for i in missing if 0 < i < len(lines) - 1)
            if pattern_alt:
                edge_notes.append({"series": series.name,
                                   "alternating": True,
                                   "missing": len(missing)})
    return interior, edge_notes


def cardinality_warnings(panel: Panel) -> list[dict]:
    """数量校验结论 → panel.warnings 条目（问题中心可见）。"""
    warnings: list[dict] = []
    dups = find_duplicate_points(panel)
    if dups:
        warnings.append({
            "code": "POINT_DUPLICATE_SUSPECT", "level": "WARNING",
            "message": f"疑似重复取点 {len(dups)} 处（同一刻度位同系列多点，"
                       f"已标'建议删除'——双模型确认后自动删，Phase 3 前"
                       f"不会真删）"})
    interior, edges = find_missing_slots(panel)
    if interior:
        by_series: dict[str, int] = {}
        for m in interior:
            by_series[m["series"]] = by_series.get(m["series"], 0) + 1
        brief = "、".join(f"{name} 缺 {n} 处" for name, n in by_series.items())
        warnings.append({
            "code": "POINT_MISSING_SUSPECT", "level": "WARNING",
            "message": f"疑似漏点（内部刻度位空档）：{brief}——可用「VLM 补点」"
                       f"或取点页图上添加（Phase 2 起支持自动补）"})
    for note in edges:
        if note.get("alternating"):
            warnings.append({
                "code": "POINT_MISSING_ALTERNATING", "level": "INFO",
                "message": f"系列 {note['series']} 疑似隔一漏一（缺 {note['missing']} 处"
                           f"交替分布）——均匀漏形态，建议人工核对"})
        elif note.get("before") or note.get("after"):
            warnings.append({
                "code": "POINT_MISSING_EDGE", "level": "INFO",
                "message": f"系列 {note['series']} 端部刻度位无点"
                           f"（前 {note.get('before', 0)} / 后 {note.get('after', 0)}）"
                           f"——可能是数据未采样，也可能是端点漏取，建议人工核对"})
    return warnings
