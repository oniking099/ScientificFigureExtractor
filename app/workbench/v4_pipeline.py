"""取点后处理编排：隔离 → 数量校验 → 排序 → 必要时重算。

由 workbench 后台线程在 analyze_target 之后调用。参考刻度不能改变真实
对象的像素坐标；纯折线的指定X采样由对应提取器完成，不在这里挪动点。

隔离剔除点进 panel.warnings 留痕；同X区间多点仅作数量提示，
不能生成删除建议。人工锁死的点全程不动。
"""

from __future__ import annotations

from typing import Optional

from .cardinality import cardinality_warnings
from .crop_isolation import (compute_isolation_bbox, manual_locked,
                             sort_series_points_by_x, split_outside_isolation)
from .models import Panel


EDGE_GUARD_RATIO = 0.40   # 剔除比例安全线：单 panel 剔除 >40% 视为切分/定标
                            # 异常（panel 实为多子图拼块等），不剔除只告警——
                            # 宁漏勿杀（Chaudhary 全图实测：切分不完整时隔离框
                            # 只覆盖一行量程，误杀 599 点的事故防线，2026-10-15）


def _apply_isolation(panel: Panel) -> int:
    """框外自动点剔除（删点证据#3：物理在子图外——CV 几何事实，可执行），
    每点留痕进 panel.warnings。人工锁定的框外点保留并单独提示。返回剔除数。

    安全线：剔除比例超过 EDGE_GUARD_RATIO 时不执行（说明 panel 边界/量程
    判定不可信——典型为上游切分不完整，panel 实为多个子图拼块）。
    """
    inside, outside = split_outside_isolation(panel)
    if not outside:
        return 0
    removed = [p for p in outside if not manual_locked(p)]
    kept_manual = [p for p in outside if manual_locked(p)]
    total = len(inside) + len(outside)
    if total and len(removed) / total > EDGE_GUARD_RATIO:
        panel.warnings.append({
            "code": "ISOLATION_SUSPENDED", "level": "WARNING",
            "message": f"隔离剔除已暂停：{len(removed)}/{total} 点（"
                       f"{len(removed)/total:.0%}）落在隔离框外——疑似切分不完整"
                       f"（本 panel 或为多个子图拼块）或定标量程异常，请人工核对"
                       f"裁剪框（定标页可拖调整）"})
        if kept_manual:
            panel.warnings.append({
                "code": "MANUAL_POINT_OUTSIDE", "level": "WARNING",
                "message": f"{len(kept_manual)} 个人工点在隔离框外——人工优先，"
                           f"已保留不剔除，请人工确认"})
        return 0
    for series in panel.series:
        drop_ids = {id(p) for p in removed}
        series.points = [p for p in series.points if id(p) not in drop_ids]
    if removed:
        detail = "；".join(
            f"({p.pixel_x:.0f},{p.pixel_y:.0f})" for p in removed[:3])
        panel.warnings.append({
            "code": "POINT_REMOVED_OUTSIDE", "level": "INFO",
            "message": f"裁剪隔离剔除 {len(removed)} 个子图外污染点"
                       f"（邻图溢入/图外标注，示例：{detail}）——完整记录见"
                       f"工程 warnings，数据可追溯"})
        for p in removed:
            panel.warnings.append({
                "code": "POINT_REMOVED_OUTSIDE_DETAIL", "level": "INFO",
                "message": f"剔除点像素({p.pixel_x:.1f},{p.pixel_y:.1f}) "
                           f"值({p.x_value},{p.y_value}) 系列={p.point_id}"})
    if kept_manual:
        panel.warnings.append({
            "code": "MANUAL_POINT_OUTSIDE", "level": "WARNING",
            "message": f"{len(kept_manual)} 个人工点在隔离框外——人工优先，"
                       f"已保留不剔除，请人工确认"})
    return len(removed)


def _switch(name: str, default: bool = True) -> bool:
    """【批次6 开关总收】读 config v4.<name>（配置读取失败/缺省=默认值）。"""
    try:
        from ..core.config_manager import ConfigManager
        cfg = ConfigManager()
        return bool(cfg.get(f"v4.{name}", default))
    except Exception:
        return default


def post_process_panel(panel: Panel, engine=None) -> dict:
    """单 panel 后处理（保留实际位置，重复调用不重复剔除）。

    v4.crop_isolation=false 时跳过隔离剔除（风险表1 回滚路径：
    关裁剪=退回现有整 panel 分析）。
    """
    stats: dict = {"removed": 0, "snapped": 0, "dups": 0, "multiple_slots": 0}
    if panel.isolation_bbox is None and _switch("crop_isolation"):
        panel.isolation_bbox = compute_isolation_bbox(panel)
    stats["removed"] = _apply_isolation(panel) if _switch("crop_isolation") else 0
    before = len(panel.warnings)
    panel.warnings.extend(cardinality_warnings(panel))
    stats["multiple_slots"] = sum(w.get("count", 0) for w in panel.warnings[before:]
                                  if w.get("code") == "POINT_SLOT_MULTIPLE")
    sort_series_points_by_x(panel)
    if engine is not None and (stats["snapped"] or stats["removed"]):
        engine.recalc.recompute_panel(panel)
    return stats


def post_process_target(target, engine=None) -> str:
    """整目标后处理，返回说人话摘要（状态栏/日志用）。"""
    total = {"removed": 0, "snapped": 0, "dups": 0, "multiple_slots": 0}
    for panel in target.panels:
        stats = post_process_panel(panel, engine=engine)
        for key in total:
            total[key] += stats[key]
    parts = []
    if total["removed"]:
        parts.append(f"隔离剔除污染点 {total['removed']} 个")
    if total["snapped"]:
        parts.append(f"延长线吸附 {total['snapped']} 点（x 锁定刻度）")
    if total["multiple_slots"]:
        parts.append(f"{total['multiple_slots']} 处X参考区间有多个点（已保留，按实际对象核对）")
    if parts:
        return "V4 后处理：" + "，".join(parts)
    return "V4 后处理：无需修正"
