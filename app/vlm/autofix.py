"""【V4 Phase 2】验证（P5 判别）+ 自动修正（挪点级）。

流程（V4 方案 §4.1/§4.3，Phase 2 挪点级）：
  verify（P5 point_validity，开思考——Phase 0 实测结论）→ 可疑点
  → relocate（P2 紧区间，关思考）→ snap_to_ink 落地 → 位移 ≤ 限值 → 挪点
  → 落地失败/零墨 → 只标 suggest_delete（Phase 3 双模型后才自动删）
铁律：VLM 只判别与给候选，最终像素=snap 质心，数值=轴模型换算；
人工锁定的点全程不碰；判别失败=降级不动数据。
"""

from __future__ import annotations

import time
from typing import Optional, Callable

from ..core.logger import get_logger
from ..debug.overlay_renderer import draw_points
from ..markers.snap import snap_to_ink
from ..workbench.crop_isolation import manual_locked
from .prompt_render import render_p2, render_p5
from .propose import PanelCrop, to_png
from .runtime import vlm_call

logger = get_logger("vlm.autofix")

VERIFY_BATCH = 8          # P5 每批对象数（Phase 0 分批纪律）
MAX_FIX_PER_PANEL = 8     # 每 panel 修正上限（方案 §4.3）
MOVE_LIMIT_RATIO = 0.04   # 位移限值：4% 裁剪宽（方案 §4.3）
MOVE_LIMIT_MIN_PX = 16

# 【Phase3 §4.4】三类删点证据：verdict → 证据类（映射自 P5 point_validity
# 词表；证据不齐只降置信不动作——§4.5）。图标=图例/刻度数值/显著性标记；
# 子图外=出绘图区/量程外；非目标系列=参考线/均值线/其他系列。
EVIDENCE_CLASSES = {
    "legend_icon": "icon", "axis_tick_mark": "icon",
    "significance_mark": "icon", "caption_text": "icon",
    "outside_plot": "outside", "out_of_range": "outside",
    "clipped": "outside", "outside_panel": "outside",
    "other_series": "not_target", "reference_line": "not_target",
    "mean_line": "not_target", "not_target_series": "not_target",
}


def _evidence_class(verdict: str) -> Optional[str]:
    return EVIDENCE_CLASSES.get(str(verdict or "").strip().lower())


def verify_panel(target, panel, engine, llm_cfg: dict,
                 project_cache: dict,
                 deadline: Optional[float] = None,
                 progress_cb: Optional[Callable[[str], None]] = None
                 ) -> list[dict]:
    """P5 判别：编号圈叠加图 → 可疑点列表 [{point, verdict, reason}]。

    自动点 only（人工锁定跳过）；回显校验（ref+x+y 三对齐）不过的判弃。
    【A8 修复】deadline（time.monotonic 绝对时刻）：每批判别前检查，超时
    跳出并留痕 VLM_VERIFY_BUDGET——旧版每 8 点一批无预算检查，670 点文献
    = 84 批×180s 必然"永远在验证数据点"。progress_cb 每批回报进度。
    """
    from ..workbench.models import ReviewState

    pairs = [(s, p) for s in panel.series for p in s.points
              if not manual_locked(p)]
    points = [p for _s, p in pairs]
    if not points:
        return []
    image = engine.get_analysis_image(target)
    if image is None:
        return []
    pc = PanelCrop(panel, image.shape)
    crop = pc.crop(image)
    if crop.size < 400:
        return []
    by_point = {p.point_id: s for s, p in pairs}
    suspects: list[dict] = []
    total_batches = (len(points) + VERIFY_BATCH - 1) // VERIFY_BATCH
    budget_hit = False
    for bi, start in enumerate(range(0, len(points), VERIFY_BATCH), 1):
        if deadline is not None and time.monotonic() > deadline:
            budget_hit = True
            break
        if progress_cb is not None:
            progress_cb(f"正在验证数据点（第 {bi}/{total_batches} 批）…")
        batch = points[start:start + VERIFY_BATCH]
        objects = []
        px_list = []
        for i, p in enumerate(batch, 1):
            nx, ny = pc.px_to_norm(p.pixel_x, p.pixel_y)
            objects.append((i, nx, ny))
            px_list.append((p.pixel_x - pc.x1, p.pixel_y - pc.y1))
        overlay = draw_points(crop.copy(), px_list, color=(20, 160, 20),
                              radius=16, labels=[str(i) for i in range(1, len(batch) + 1)])
        xml, version = render_p5("point_validity", objects, series=None)
        data = vlm_call("P5-verify", xml, version, to_png(overlay), llm_cfg,
                        project_cache=project_cache, thinking="enabled",
                        meta={"exp": "verify"})
        judgments = (data or {}).get("judgments") if isinstance(data, dict) else None
        if not isinstance(judgments, list):
            continue    # 本批判别失败 → 降级不动
        index = {i: p for i, p in enumerate(batch, 1)}
        for j in judgments:
            if not isinstance(j, dict):
                continue
            try:
                ref = int(j.get("ref", -1))
            except (TypeError, ValueError):
                continue
            point = index.get(ref)
            if point is None:
                continue
            # 回显三对齐：x/y 与输入一致（±0.01）才采信
            obj = next((o for o in objects if o[0] == ref), None)
            try:
                jx, jy = float(j.get("x")), float(j.get("y"))
            except (TypeError, ValueError):
                continue
            if obj and (abs(jx - obj[1]) > 0.01 or abs(jy - obj[2]) > 0.01):
                continue
            verdict = str(j.get("verdict", ""))
            if verdict and verdict != "data_marker":
                suspects.append({"point": point, "verdict": verdict,
                                 "reason": str(j.get("reason", ""))[:80],
                                 "series": by_point.get(point.point_id)})
    if budget_hit:
        panel.warnings.append({
            "code": "VLM_VERIFY_BUDGET", "level": "WARNING",
            "message": f"数据点验证在 {total_batches} 批中完成 {bi - 1} 批后"
                       f"因时间预算跳过（剩余点未验证——可用「VLM 补点」手动触发）"})
    return suspects


def _relocate(image, pc: PanelCrop, px: float, py: float,
              llm_cfg: dict, project_cache: dict):
    """可疑点重定位：P2 紧区间 → 归一化候选 → 像素候选。"""
    nx, ny = pc.px_to_norm(px, py)
    scope = f"{max(0.0, nx - 0.07):.3f}~{min(1.0, nx + 0.07):.3f}"
    xml, version = render_p2(scope=scope)
    crop = pc.crop(image)
    data = vlm_call("P2-relocate", xml, version, to_png(crop), llm_cfg,
                    project_cache=project_cache, thinking="disabled",
                    meta={"exp": "relocate"})
    pts = (data or {}).get("points") if isinstance(data, dict) else None
    if not isinstance(pts, list):
        return None
    best, best_d = None, 1e9
    for p in pts:
        try:
            x, y = float(p["x"]), float(p["y"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            continue
        if not (nx - 0.07 <= x <= nx + 0.07):
            continue
        d = (x - nx) ** 2 + (y - ny) ** 2
        if d < best_d:
            best_d, best = d, (x, y)
    if best is None:
        return None
    return pc.norm_to_px(best[0], best[1])


def autofix_panel(target, panel, engine, llm_cfg: dict,
                  project_cache: dict,
                  deadline: Optional[float] = None,
                  progress_cb: Optional[Callable[[str], None]] = None,
                  verify_cfg: Optional[dict] = None,
                  auto_fix_enabled: bool = True) -> Optional[str]:
    """自动修正（挪点级 + Phase3 删点级）。

    挪点：verify → relocate → snap → 位移限值内挪（留痕橙色）。
    删点【Phase3 §4.5】：零墨/超限候选命中三类证据（§4.4）且 **双模型一致**
    （主 P5 + llm_verify 第二票 crosscheck）→ 真删（VLM_AUTO_DELETED 逐点
    留痕，导出 Corrections 收录）；证据不齐/单票/无验证配置/auto_fix 关
    → 只标 suggest_delete。"""
    suspects = verify_panel(target, panel, engine, llm_cfg, project_cache,
                            deadline=deadline, progress_cb=progress_cb)
    if not suspects:
        return None
    image = engine.get_analysis_image(target)
    if image is None:
        return None
    # 【Phase3】第二票：验证模型对同一 panel 独立 P5 判别（双票交集才可删）
    cross_ids: Optional[set] = None
    if verify_cfg is not None:
        try:
            cc = verify_panel(target, panel, engine, verify_cfg, project_cache,
                              deadline=deadline)
            cross_ids = {s["point"].point_id for s in cc}
        except Exception:
            cross_ids = None      # 验证模型失败=单票，只标不删
    pc = PanelCrop(panel, image.shape)
    limit = max(MOVE_LIMIT_MIN_PX, MOVE_LIMIT_RATIO * pc.width_px())
    moved = suggested = deleted = 0
    import datetime as _dt
    for s in suspects[:MAX_FIX_PER_PANEL]:
        if deadline is not None and time.monotonic() > deadline:
            panel.warnings.append({
                "code": "VLM_VERIFY_BUDGET", "level": "WARNING",
                "message": "自动修正因时间预算跳过剩余可疑点"
                           f"（已完成 {moved + suggested + deleted}/"
                           f"{len(suspects[:MAX_FIX_PER_PANEL])}）"})
            break
        point = s["point"]
        cand = _relocate(image, pc, point.pixel_x, point.pixel_y,
                         llm_cfg, project_cache)
        snap = snap_to_ink(image, *cand, radius=26) if cand else None
        if snap and snap.status != "empty" and snap.centroid is not None:
            dist = ((snap.centroid[0] - point.pixel_x) ** 2
                    + (snap.centroid[1] - point.pixel_y) ** 2) ** 0.5
            if dist <= limit:
                point.extra["vlm_auto_fix"] = {
                    "from": [point.pixel_x, point.pixel_y],
                    "to": [snap.centroid[0], snap.centroid[1]],
                    "reason": f"{s['verdict']}: {s['reason']}"}
                point.pixel_x, point.pixel_y = snap.centroid
                moved += 1
                continue
        # 落地失败/零墨/超限 → Phase3 删点门：双票一致+三类证据 → 真删；
        # 否则只标 suggest_delete（证据不齐零动作——§4.5）
        ev = _evidence_class(s["verdict"])
        if (auto_fix_enabled and ev is not None
                and cross_ids is not None and point.point_id in cross_ids):
            series = s.get("series") or next(
                (sr for sr in panel.series if point in sr.points), None)
            if series is not None:
                panel.warnings.append({
                    "code": "VLM_AUTO_DELETED", "level": "WARNING",
                    "series": series.name, "point_id": point.point_id,
                    "original": (f"pixel=({point.pixel_x:.1f},{point.pixel_y:.1f})"
                                 f" x={point.x_value} y={point.y_value}"),
                    "reason": (f"双模型一致删点：主P5={s['verdict']}"
                               f"（证据类={ev}）+验证P5同意；{s['reason']}"),
                    "timestamp": _dt.datetime.now().isoformat(timespec="seconds"),
                    "message": (f"VLM 自动删除 1 点（series={series.name} "
                                f"pixel=({point.pixel_x:.0f},{point.pixel_y:.0f}) "
                                f"理由={s['verdict']}；双票+证据，明细见 Corrections）")})
                try:
                    series.points.remove(point)
                    deleted += 1
                    continue
                except ValueError:
                    pass          # 移除失败退回只标
        point.extra["suggest_delete"] = True
        point.extra.setdefault(
            "suggest_reason",
            f"VLM 判 {s['verdict']} 且重定位无墨支撑（零墨=幻觉保险丝）")
        suggested += 1
    if moved or deleted:
        engine.recalc.recompute_panel(panel)
    if moved:
        panel.warnings.append({
            "code": "VLM_AUTOFIX_MOVED", "level": "INFO",
            "message": f"VLM 自动修正挪点 {moved} 个（snap 墨点落地+位移限值，"
                       f"橙色标记，原位置留痕 extra）"})
    if deleted:
        panel.warnings.append({
            "code": "VLM_AUTO_DELETED_SUMMARY", "level": "WARNING",
            "message": f"VLM 自动删除 {deleted} 个点（双模型一致+三类证据；"
                       f"逐点明细在 Corrections sheet——§九-3 对账）"})
    if suggested:
        panel.warnings.append({
            "code": "VLM_SUGGEST_DELETE", "level": "WARNING",
            "message": f"VLM 建议删除 {suggested} 个点（证据不齐/单票/未配验证"
                       f"模型——仅标记不删，人工可在取点页核后删）"})
    if not moved and not suggested and not deleted:
        return None
    return f"VLM 修正：挪点 {moved}、自动删 {deleted}、建议删 {suggested}"


def autofix_target(target, engine, llm_cfg: dict,
                   project_cache: dict,
                   deadline: Optional[float] = None,
                   progress_cb: Optional[Callable[[str], None]] = None,
                   verify_cfg: Optional[dict] = None,
                   auto_fix_enabled: bool = True) -> Optional[str]:
    if target.kind != "chart":
        return None
    notes = [autofix_panel(target, p, engine, llm_cfg, project_cache,
                           deadline=deadline, progress_cb=progress_cb,
                           verify_cfg=verify_cfg,
                           auto_fix_enabled=auto_fix_enabled)
             for p in target.panels]
    notes = [n for n in notes if n]
    return "；".join(notes) if notes else None
