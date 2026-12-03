"""【V4 Phase 2】B 路径提点（P2/P2b）+ VLM 轴刻度救援（P1）。

铁律：VLM 只产候选/初定——提点候选必须经 snap_to_ink 墨点吸附落地
（零墨=丢弃），刻度初定必须过 单调/真实短线锚定/R² 校验（统一处理契约
P1 条款：刻度必须归属本轴，真实短线优先、无短线时文字位置为带来源回退，
参考延长线上无数据墨迹不构成删刻度理由）；数值 100% 由像素×轴
模型换算（engine.recalc）。人工锁定的对象全程不碰。
坐标约定：P2/P2b 输入输出为隔离裁剪图的归一化坐标（PanelCrop 换算），
P1 输入为整幅 analysis 图、axis_pixel 为其像素坐标。
"""

from __future__ import annotations

from typing import Optional

import cv2
import numpy as np

from ..core.logger import get_logger
from ..markers.snap import snap_to_ink
from ..workbench.crop_isolation import manual_locked
from ..workbench.models import (AxisGroup, AxisTick, DataPoint, Panel,
                                ReviewState, Series)
from .prompt_render import render_p1, render_p2, render_p2b
from .runtime import vlm_call

logger = get_logger("vlm.propose")

B_PATH_MAX_POINTS = 30     # 密集散点不走 B 路径（VLM 漏点严重，方案边界）
TICK_R2_GATE = 0.98        # 核实②：拟合 R² 门槛，不达标整组弃用转人工


class PanelCrop:
    """panel 隔离裁剪框的坐标换算（§三 铁律的 panel 级落地：
    归一化 ↔ analysis 整幅像素，唯一入口，各处禁止手算）。"""

    def __init__(self, panel: Panel, image_shape: tuple):
        h, w = image_shape[:2]
        box = panel.isolation_bbox or panel.bbox_analysis
        self.x1 = max(0, int(box[0]))
        self.y1 = max(0, int(box[1]))
        self.x2 = min(w, int(box[2]))
        self.y2 = min(h, int(box[3]))
        self.w = max(1, self.x2 - self.x1)
        self.h = max(1, self.y2 - self.y1)

    def crop(self, image: np.ndarray) -> np.ndarray:
        return image[self.y1:self.y2, self.x1:self.x2]

    def norm_to_px(self, nx: float, ny: float) -> tuple[float, float]:
        return (nx * self.w + self.x1, ny * self.h + self.y1)

    def px_to_norm(self, px: float, py: float) -> tuple[float, float]:
        return ((px - self.x1) / self.w, (py - self.y1) / self.h)

    def width_px(self) -> int:
        return self.w


def to_png(image: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", image)
    if not ok:
        raise RuntimeError("PNG 编码失败")
    return buf.tobytes()


# ================================================================ B 路径提点

def should_trigger_b_path(panel: Panel) -> tuple[bool, str]:
    """触发判据（纯函数）：panel 无任何自动点（人工点不算——人工已介入）。"""
    has_points = any(s.points for s in panel.series)
    if has_points:
        return False, "panel 已有数据点"
    return True, "确定性取点全灭"


def _grid_hints(panel: Panel, pc: PanelCrop) -> tuple[Optional[list], str]:
    """从 X 组构造网格输入（归一化位置+刻度文本）。"""
    xg = panel.group("x")
    if not xg or not xg.ticks:
        return None, "无"
    lines = []
    for t in xg.ticks:
        if t.pixel is None:
            continue
        nx = (t.pixel - pc.x1) / pc.w
        if 0.0 <= nx <= 1.0:
            lines.append((nx, t.text or f"{t.value:g}"))
    if not lines:
        return None, "无"
    kinds = {(t.kind or "") for t in xg.ticks}
    if kinds & {"category", "month", "full-date"}:
        form = "类别"
    elif xg.model_type in ("log10", "ln"):
        form = "对数"
    else:
        form = "线性等距"
    return lines, form


def _series_hints(panel: Panel) -> Optional[list[dict]]:
    rows = []
    for i, s in enumerate(panel.series, 1):
        appearance = "未知外观"
        if s.color_bgr:
            b, g, r = s.color_bgr
            appearance = f"颜色({r},{g},{b})"
            if s.marker_shape:
                appearance += f"+{s.marker_shape}"
        name = (s.name if s.name and not s.name.startswith(("Series", "Unknown"))
                else appearance)
        rows.append({"序号": i, "外观": name, "大致数量": "未知"})
    return rows or None


def _validate_points(data: Optional[dict]) -> Optional[list[dict]]:
    """输出校验（数值禁区：坐标只能是归一化数值，其余字段忽略）。"""
    if not isinstance(data, dict):
        return None
    points = data.get("points")
    if not isinstance(points, list) or not points:
        return None
    clean = []
    for p in points:
        try:
            x, y = float(p["x"]), float(p["y"])
        except (KeyError, TypeError, ValueError):
            continue
        if 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0:
            clean.append({"x": x, "y": y})
    return clean or None


def propose_for_panel(target, panel: Panel, engine, llm_cfg: dict,
                      project_cache: dict, chart_hint: str = "", *, explicit=False) -> Optional[str]:
    """B 路径：VLM 提候选 → snap 墨点吸附 → vlm_proposed 点（FORCED_REVIEW）→
    重算。返回说人话摘要；未触发/失败返回 None。"""
    from app.workbench.manual_stages import is_manual
    from .bar_proposals import is_bar_panel
    if is_bar_panel(target, panel):
        chart_hint = 'bar'
    if panel.collection.get('needs_region'):
        if engine is None or not engine.resolve_point_region(target, panel, engine.get_analysis_image(target)):
            return "当前定标无法唯一确定绘图区，请在定标页确认本组裁剪范围后再智能补点。"
    if is_manual(target, panel, 'points') or (panel.collection.get('points_user_emptied') and not explicit):
        return None
    ok, reason = should_trigger_b_path(panel)
    if not ok and not (explicit and chart_hint == 'bar'):
        return None
    image = engine.get_analysis_image(target)
    if image is None:
        panel.warnings.append({"code": "VLM_BPATH_SKIP", "level": "INFO",
                               "message": "VLM 补点跳过：无分析图"})
        return None
    pc = PanelCrop(panel, image.shape)
    crop = pc.crop(image)
    if crop.size < 400:
        return None
    if chart_hint == 'bar' and explicit:
        from .bar_proposals import pending_bar_positions, saved_bar_proposals, supplement_bar_bodies
        saved = saved_bar_proposals(panel, (pc.x1, pc.y1, pc.x2, pc.y2))
        added, supported = supplement_bar_bodies(target, panel, engine, image, saved)
        conflicts = sum(w.get('code') == 'SMART_BAR_POINT_CONFLICT' for w in panel.warnings)
        if saved or supported or conflicts or not llm_cfg:
            pending = len(pending_bar_positions(saved))
            message = f'原图柱体支持 {supported} 个点，本次新增 {added} 个，已有 {supported-added} 个。'
            if conflicts:
                message += f'另有 {conflicts} 处与已有点归属冲突，可在问题中心定位。'
            if pending:
                return message + f'另有 {pending} 个模型位置未能唯一匹配柱顶，可展开核对。'
            if not supported and not llm_cfg and not saved:
                return message + '模型未启用。可在原图上补数据点。'
            return message
    gridlines, form = _grid_hints(panel, pc)
    series_hints = _series_hints(panel)
    if chart_hint == "bar":
        xml, version = render_p2b(gridlines=gridlines, grid_form=form,
                                  series=series_hints)
    else:
        xml, version = render_p2(gridlines=gridlines, grid_form=form,
                                 series=series_hints)
    data = vlm_call("P2-propose" if chart_hint != "bar" else "P2b-propose",
                    xml, version, to_png(crop), llm_cfg,
                    project_cache=project_cache, thinking="disabled",
                    meta={"exp": "bpath"})
    points = _validate_points(data)
    if points is None:
        panel.warnings.append({"code": "VLM_BPATH_FAIL", "level": "WARNING",
                               "message": "VLM 提点未生效（调用失败或输出为空）"
                                          "——请人工在取点页「图上添加点」"})
        return None
    if chart_hint != 'bar' and len(points) > B_PATH_MAX_POINTS:
        panel.warnings.append({"code": "VLM_BPATH_DENSE", "level": "WARNING",
                               "message": f"VLM 提出 {len(points)} 点超上限 "
                                          f"{B_PATH_MAX_POINTS}（密集散点 VLM 漏点"
                                          f"严重，方案边界）——不自动补，转人工"})
        return None
    if chart_hint == 'bar':
        from .bar_proposals import update_bar_notice
        warning = {'code': 'VLM_BAR_CANDIDATES',
            'candidates': points, 'response': data,
            'crop_bbox': [pc.x1, pc.y1, pc.x2, pc.y2]}
        panel.warnings.append(warning)
        update_bar_notice(warning)
        return warning['message']
    y_group = panel.group("y", "left") or panel.group("y")
    series = panel.series[0] if panel.series else None
    if series is None:
        series = Series(name="VLM 候选",
                        axis_group_id=y_group.group_id if y_group else "")
        panel.series.append(series)
    added = dropped = 0
    for cand in points:
        px, py = pc.norm_to_px(cand["x"], cand["y"])
        snap = snap_to_ink(crop, px - pc.x1, py - pc.y1, radius=26)
        if snap.status == "empty" or snap.centroid is None:
            dropped += 1        # 零墨丢弃=幻觉保险丝（100% 留痕）
            continue
        point = DataPoint(
            pixel_x=snap.centroid[0] + pc.x1, pixel_y=snap.centroid[1] + pc.y1,
            source="vlm_proposed",
            confidence=0.55, review_state=ReviewState.FORCED_REVIEW,
            extra={"vlm_proposed": True, "snap_status": snap.status})
        series.points.append(point)
        added += 1
    if added:
        engine.recalc.recompute_panel(panel)
        panel.warnings.append({
            "code": "VLM_BPATH_ADDED", "level": "INFO",
            "message": f"VLM 补点 {added} 个（候选经墨点吸附落地，强制审核，"
                       f"蓝色标记）"})
    if dropped:
        panel.warnings.append({
            "code": "VLM_ZERO_INK_DROPPED", "level": "INFO",
            "message": f"VLM 候选零墨丢弃 {dropped} 个（位置无墨迹支撑——"
                       f"幻觉保险丝，100% 留痕）"})
    if not added and dropped:
        return None
    return f"VLM 补点 {added} 个（丢弃零墨 {dropped}）"


# ================================================================ 轴刻度救援

def _grid_position(panel: Panel, target) -> str:
    """【A02】从 target.panels 的 bbox 几何推本图网格位置（无网格证据→
    "单图"）。只注入真实布局；共享关系无正向证据时不臆断（错误告知共享
    会把邻轴刻度读成本轴），保持"无共享"由模型按图内证据定位。"""
    me = panel.bbox_analysis
    if me[2] <= me[0] or me[3] <= me[1]:
        return "单图"
    boxes = [p.bbox_analysis for p in (getattr(target, "panels", None) or [])
             if p is not panel]
    if not boxes:
        return "单图"
    boxes.append(me)

    def _cluster(vals, tol):
        groups = []
        for v in sorted(vals):
            if groups and v - groups[-1][-1] <= tol:
                groups[-1].append(v)
            else:
                groups.append([v])
        return groups

    tol_y = float(np.median([b[3] - b[1] for b in boxes])) * 0.5
    tol_x = float(np.median([b[2] - b[0] for b in boxes])) * 0.5
    rows = _cluster([(b[1] + b[3]) / 2 for b in boxes], tol_y)
    cols = _cluster([(b[0] + b[2]) / 2 for b in boxes], tol_x)
    if len(rows) < 2 and len(cols) < 2:
        return "单图"          # 面板互不对齐成网格 → 不谎报网格布局
    my_y, my_x = (me[1] + me[3]) / 2, (me[0] + me[2]) / 2
    r = sum(1 for g in rows if g[-1] < my_y) + 1
    c = sum(1 for g in cols if g[-1] < my_x) + 1
    return f"共{len(rows)}行{len(cols)}列，本图在第{r}行第{c}列"


def _detect_axis_tick_lines(image: np.ndarray, panel: Panel, role: str,
                            side: str) -> Optional[list[float]]:
    """【A02·核实①三侧版】定位本 panel 指定侧的轴线，检测贴轴真实短线
    刻度，返回沿轴坐标升序的位置列表。

    契约：真实短线优先——找到轴线且 ≥2 根短线才返回；否则 None（=本轴
    缺短线证据，调用方按文字位置回退，不得因参考线上无墨删除刻度）。
    side：y 轴 "left"/"right"；x 轴固定底侧。"""
    x1, y1, x2, y2 = panel.bbox_analysis
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    dark = gray < 160
    if role == "y":
        if side == "right":
            xs = range(max(0, int(x2) - 60), min(image.shape[1], int(x2)))
        else:
            xs = range(max(0, int(x1)), min(image.shape[1], int(x1) + 60))
        best_x, best_sum = None, 0.0
        for x in xs:
            col_sum = float(dark[int(y1):int(y2), x].sum())
            if col_sum > best_sum:
                best_sum, best_x = col_sum, x
        if best_x is None or best_sum < (y2 - y1) * 0.5:
            return None
        if side == "right":
            band = dark[:, best_x + 2:best_x + 16]
        else:
            band = dark[:, max(0, best_x - 16):max(0, best_x - 2)]
        marks = []
        for y in range(max(0, int(y1) - 20), min(image.shape[0], int(y2) + 20)):
            if band[y].size and band[y].mean() >= 0.7:
                marks.append(float(y))
        merge_gap = 2
    else:       # x 轴：底侧
        best_y, best_sum = None, 0.0
        for y in range(max(0, int(y2) - 60), min(image.shape[0], int(y2))):
            row_sum = float(dark[y, int(x1):int(x2)].sum())
            if row_sum > best_sum:
                best_sum, best_y = row_sum, y
        if best_y is None or best_sum < (x2 - x1) * 0.5:
            return None
        band = dark[best_y + 2:best_y + 16, :]
        marks = []
        for x in range(max(0, int(x1) - 20), min(image.shape[1], int(x2) + 20)):
            if band[:, x].size and band[:, x].mean() >= 0.7:
                marks.append(float(x))
        merge_gap = 2
    merged: list[list[float]] = []
    for m in marks:
        if merged and m - merged[-1][-1] <= merge_gap:
            merged[-1].append(m)
        else:
            merged.append([m])
    lines = [sum(g) / len(g) for g in merged]
    return lines if len(lines) >= 2 else None


def _anchor_ticks_to_lines(parsed: list[tuple[float, float]],
                           lines: list[float]
                           ) -> tuple[list[tuple[float, float]], int]:
    """【A02·核实①锚定】真实短线优先：每根短线收编距它最近的一个估计，
    估计像素校正为短线位置；容差按相邻短线间距归一化（局部尺度）。

    本轴已有真实刻度线时，容差外/落选（重复争用同一短线）的估计无短线
    支撑——按防编造刻度/邻图数字混入拒绝（留痕由调用方），不得静默保留。
    """
    gaps = [b - a for a, b in zip(lines, lines[1:])]
    tol = min(40.0, max(5.0, 0.45 * float(np.median(gaps)))) if gaps else 40.0
    pool = list(parsed)
    anchored: list[tuple[float, float]] = []
    for line in lines:
        near = [(abs(p - line), i) for i, (p, _v) in enumerate(pool)
                if abs(p - line) <= tol]
        if not near:
            continue
        _, idx = min(near)
        anchored.append((line, pool[idx][1]))
        pool.pop(idx)
    return anchored, len(pool)


def _parse_tick_value(text: str):
    from ..axes.tick_ocr import parse_tick

    try:
        parsed = parse_tick(text)
    except Exception:
        return None
    if not parsed:
        return None
    _kind, value, _text = parsed
    if value is None or value != value:   # None/NaN
        return None
    return float(value)


def _longest_monotonic_run(parsed: list[tuple[float, float]]
                           ) -> list[tuple[float, float]]:
    """【批次2】双轴合并读对策：VLM 常把左/右 Y 轴刻度读成一串
    （0,2,4..12 + 0,5,10..20，整体非单调）。按像素排序后切最大单调游程，
    取最长者（=主轴刻度）；R² 门仍兜底。"""
    runs: list[list[tuple[float, float]]] = []

    def _push_run(run):
        if len(run) >= 2:
            runs.append(run)

    for direction in ("inc", "dec"):
        run: list[tuple[float, float]] = []
        for item in parsed:
            if not run:
                run = [item]
                continue
            last_v = run[-1][1]
            if (direction == "inc" and item[1] > last_v) or \
                    (direction == "dec" and item[1] < last_v):
                run.append(item)
            else:
                _push_run(run)
                run = [item]
        _push_run(run)
    if not runs:
        return parsed        # 单点/无法切分：原样交给后续门
    return max(runs, key=len)


def axis_ticks_rescue(target, panel: Panel, engine, llm_cfg: dict,
                      project_cache: dict) -> Optional[str]:
    """轴组缺失/刻度不足的轴 → P1 读刻度（整幅图；右 Y 轴按"右"提问、
    网格布局如实注入）→ 单调校验 → 真实短线锚定（无支撑拒绝/缺短线按
    文字位置回退）→ 建组/补刻度 → 重拟合（R² 门）→ 重取本 panel →
    重跑后处理。

    Chaudhary 型"cell 轴建不起来"的对症救援（V4 方案 §4.4）。
    【批次2】①双轴合并读→最长单调游程；②X 类别轴（值非数值）→ 类别组
    （value=序数、text=标签——LLM 只读语义标签不产数值）。
    【A02·统一契约 P1】③刻度归属本轴（左/右/底三侧提问与锚定）；
    ④真实短线优先、容差按短线间距归一化，无短线支撑的候选拒绝留痕，
    本轴缺短线时保留文字位置候选；⑤锚定后终集单调复验（同线双挂剔除）。
    """
    from app.workbench.manual_stages import is_manual
    if panel.collection.get('needs_region') or is_manual(target, panel, 'calibration'):
        return None
    image = engine.get_analysis_image(target)
    if image is None:
        return None
    rescued = []
    # Keep the tick-label margins from this panel, excluding adjoining panels.
    x1,y1,x2,y2 = panel.bbox_analysis
    left, top = max(0,int(x1)), max(0,int(y1))
    local_image = image[top:min(image.shape[0],int(y2)),left:min(image.shape[1],int(x2))]
    if not local_image.size:
        return None
    for role, side, axis_side in (("x", "", "下"), ("y", "left", "左"),
                                  ("y", "right", "右")):
        if role == "x":
            group = panel.group("x")
        elif side == "right":
            group = panel.group("y", "right")   # 只救援已有右轴证据的组
            if group is None:
                continue
        else:
            group = (panel.group("y", "left") or
                     next((g for g in panel.axis_groups
                           if g.role == "y" and g.side != "right"), None))
        valid = [t for t in (group.ticks if group else [])
                 if t.value is not None and t.value == t.value
                 and t.pixel is not None]
        if len(valid) >= 2:
            continue
        xml, version = render_p1(axis_side, role, grid_pos="单图",
                                 img_wh=(local_image.shape[1], local_image.shape[0]))
        data = vlm_call("P1-axis-ticks", xml, version, to_png(local_image), llm_cfg,
                        project_cache=project_cache, thinking="disabled",
                        meta={"exp": "axis-rescue", "role": role,
                              "side": side or axis_side})
        raw = (data or {}).get("ticks") if isinstance(data, dict) else None
        if not isinstance(raw, list):
            continue
        parsed: list[tuple[float, float]] = []   # (pixel, value)
        cat_items: list[tuple[float, str]] = []  # (pixel, 标签)——类别轴候选
        for t in raw:
            if not isinstance(t, dict):
                continue
            text = str(t.get("value", ""))
            if not text or text == "UNREADABLE":
                continue
            try:
                pixel = float(t.get("axis_pixel"))
                if not 0 <= pixel < local_image.shape[1 if role == 'x' else 0]:
                    continue
                pixel += left if role == 'x' else top
            except (TypeError, ValueError):
                continue
            value = _parse_tick_value(text)
            if value is None:
                cat_items.append((pixel, text))
            else:
                parsed.append((pixel, value))
        # 限定本 panel 范围（共享轴时只取本行/本列的刻度）
        x1, y1, x2, y2 = panel.bbox_analysis
        if role == "x":
            span, lo, hi = x2 - x1, x1, x2
        else:
            span, lo, hi = y2 - y1, y1, y2
        parsed = [(p, v) for p, v in parsed if lo - 0.1 * span <= p <= hi + 0.1 * span]
        cat_items = [(p, txt) for p, txt in cat_items
                     if lo - 0.1 * span <= p <= hi + 0.1 * span]
        if len(parsed) >= 2:
            # 双轴合并读：按模型原始输出序切最长单调游程（VLM 惯例左轴
            # 刻度输出完再输出右轴；按像素排序会把两轴同行刻度交错、
            # 毁掉游程）。发生切分（=确有合并读）时游程须 ≥3 且占比过半，
            # 否则视为乱序拒收——防随机读凑对。R² 门仍兜底。
            whole_mono = (all(a[1] < b[1] for a, b in zip(parsed, parsed[1:]))
                          or all(a[1] > b[1] for a, b in zip(parsed, parsed[1:])))
            if not whole_mono:
                run = _longest_monotonic_run(parsed)
                if len(run) < 3 or len(run) * 2 < len(parsed):
                    continue
                parsed = run
            parsed.sort(key=lambda t: t[0])
        if len(parsed) < 2:
            # 【批次2】X 类别轴分支：非数值标签且位置成行 → 类别组
            # （text=图上标签语义，value=序数锚定像素——数值换算仍走轴模型）
            if role != "x" or len(cat_items) < 2:
                continue
            cat_items.sort(key=lambda t: t[0])
            if group is None:
                group = AxisGroup(role="x", side="")
                panel.axis_groups.append(group)
            manual_ticks = [t for t in group.ticks if t.source == "manual"]
            group.ticks = manual_ticks + [
                AxisTick(pixel=p, value=float(i), text=txt, kind="category",
                         source="vlm", confidence=0.8)
                for i, (p, txt) in enumerate(cat_items)]
            # 【V4 修复】必须 refit——否则 model_params 留空 → x_value 全零
            engine.recalc.refit_axis_group(group)
            group.review_state = ReviewState.FORCED_REVIEW
            rescued.append(f"x 类别轴 {len(cat_items)} 标签")
            panel.warnings.append({
                "code": "VLM_AXIS_RESCUED", "level": "INFO",
                "message": f"VLM 救援 x 类别轴：{len(cat_items)} 个标签"
                           f"（来源 vlm，强制审核，橙色标记）"})
            continue
        # 【A02·核实①】真实短线锚定（刻度归属本轴）：本轴有真实刻度线时，
        # 无短线支撑的候选拒绝（防编造刻度/邻图数字混入，100% 留痕）；
        # 本轴缺短线证据时保留文字位置候选（带来源回退，不因无墨删除）。
        lines = _detect_axis_tick_lines(image, panel, role, side)
        if lines is not None:
            parsed, unanchored = _anchor_ticks_to_lines(parsed, lines)
            if unanchored:
                panel.warnings.append({
                    "code": "VLM_TICKS_UNANCHORED", "level": "WARNING",
                    "message": f"VLM {role} 轴 {unanchored} 个候选刻度无短线"
                               f"支撑被拒（本轴已检测到真实刻度线——防编造"
                               f"刻度/邻图数字混入）"})
            if len(parsed) < 2:
                continue
        else:
            panel.warnings.append({
                "code": "VLM_TICKS_TEXT_FALLBACK", "level": "INFO",
                "message": f"VLM {role} 轴未检测到刻度短线：{len(parsed)} 个"
                           f"刻度按文字位置候选采用（强制审核）"})
        parsed.sort(key=lambda t: t[0])
        pixels = [p for p, _ in parsed]
        values = [v for _, v in parsed]
        mono = (all(a < b for a, b in zip(values, values[1:]))
                or all(a > b for a, b in zip(values, values[1:])))
        if not mono:       # 锚定后终集单调复验（含去重后同值双挂）
            continue
        if group is None:
            group = AxisGroup(role=role, side="" if role == "x" else side)
            panel.axis_groups.append(group)
        manual_ticks = [t for t in group.ticks if t.source == "manual"]
        group.ticks = manual_ticks + [
            AxisTick(pixel=p, value=v, text=f"{v:g}", kind="numeric",
                     source="vlm", confidence=0.8)
            for p, v in zip(pixels, values)]
        engine.recalc.refit_axis_group(group)
        r2 = (group.fit_error or {}).get("r2", 1.0)
        if r2 < TICK_R2_GATE:
            group.ticks = manual_ticks           # 弃用 VLM 刻度，保留人工
            panel.warnings.append({
                "code": "VLM_TICKS_REJECTED", "level": "WARNING",
                "message": f"VLM {role} 轴刻度被核实②拒绝（R²={r2:.3f} < "
                           f"{TICK_R2_GATE}）——请人工定标"})
            continue
        group.review_state = ReviewState.FORCED_REVIEW
        axis_label = "y 右轴" if side == "right" else f"{role} 轴"
        rescued.append(f"{axis_label} {len(group.ticks)} 刻度（R²={r2:.3f}）")
        panel.warnings.append({
            "code": "VLM_AXIS_RESCUED", "level": "INFO",
            "message": f"VLM 救援 {axis_label}定标：{len(group.ticks)} 个刻度"
                       f"（来源 vlm，强制审核，橙色标记）"})
    if not rescued:
        return None
    from ..workbench.v4_pipeline import post_process_panel
    engine._reextract_panel(target, panel, image)
    post_process_panel(panel, engine=engine)
    return "VLM 轴救援：" + "，".join(rescued)
