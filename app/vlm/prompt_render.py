"""【V4 Phase 2】生产 prompt 装配（docs/prompts 正本 → 填槽）。

与探针（scripts/vlm_phase0_probe.py）同一套装配约定；本模块是生产侧
唯一装配入口（propose/verify 复用），保证缓存 key 的 prompt 文本稳定。
"""

from __future__ import annotations

from .prompt_loader import fill_scalar, load_prompt, replace_block


def render_p1(axis_side: str, axis_role: str,
              grid_pos: str = "单图", shared: str = "无共享",
              img_wh: tuple[int, int] | None = None) -> tuple[str, str]:
    """img_wh=(宽,高)：注入图像实际像素尺寸——【批次2 尾巴实证】模型
    axis_pixel 习惯输出 ~0-1000 量纲，与实际图宽（如 1522px）错位致
    轴救援范围过滤误杀右列 cell；明示坐标系后按实际像素输出。
    纯数据注入（prompt 正文零改动），版本 +size 后缀自动失效旧缓存。"""
    xml, version = load_prompt("P1-定标-读轴刻度.md")
    xml = fill_scalar(xml, "轴方位", axis_side)
    xml = fill_scalar(xml, "轴角色", axis_role)
    xml = fill_scalar(xml, "子图位置", grid_pos)
    xml = fill_scalar(xml, "共享轴", shared)
    if img_wh is not None:
        xml += (f"\n<图像尺寸>宽 {img_wh[0]} 像素，高 {img_wh[1]} 像素。"
                "axis_pixel/gridline_positions_px 必须使用该图像像素坐标系"
                f"（左上角为原点，x 向右最大 {img_wh[0]}，y 向下最大 {img_wh[1]}）"
                "</图像尺寸>")
        version = f"{version}+size"
    return xml, version


def render_p2(scope: str = "全图", gridlines: list[tuple[float, str]] | None = None,
              grid_form: str = "无",
              series: list[dict] | None = None) -> tuple[str, str]:
    """series: [{序号, 外观, 大致数量}]；gridlines: [(归一化位置, 刻度值)]。"""
    xml, version = load_prompt("P2-取点-marker中心.md")
    xml = replace_block(xml, "提取范围", f"<提取范围>{scope}</提取范围>")
    if gridlines:
        lines = "\n".join(f'      <参考线 位置="{p:.3f}" 刻度值="{v}" />'
                          for p, v in gridlines)
        grid = f'<网格 形态="{grid_form}" 说明="来自定标阶段的X方向参考线。">{lines}\n    </网格>'
    else:
        grid = '<网格 形态="无"></网格>'
    xml = replace_block(xml, "网格", grid)
    if series:
        rows = "\n".join(
            f'      <系列 序号="{s["序号"]}" 外观="{s["外观"]}" 大致数量="{s.get("大致数量", "未知")}" />'
            for s in series)
        block = f"<系列清单>\n{rows}\n    </系列清单>"
    else:
        block = None
    xml = replace_block(xml, "系列清单", block)
    return xml, version


def render_p2b(scope: str = "全图",
               gridlines: list[tuple[float, str]] | None = None,
               grid_form: str = "类别",
               series: list[dict] | None = None) -> tuple[str, str]:
    xml, version = load_prompt("P2b-取点-柱顶中心.md")
    xml = replace_block(xml, "提取范围", f"<提取范围>{scope}</提取范围>")
    if gridlines:
        lines = "\n".join(f'      <参考线 位置="{p:.3f}" 刻度值="{v}" />'
                          for p, v in gridlines)
        grid = f'<网格 形态="{grid_form}" 说明="来自定标阶段的X方向参考线（类别轴即类别中心）。">{lines}\n    </网格>'
    else:
        grid = '<网格 形态="无"></网格>'
    xml = replace_block(xml, "网格", grid)
    if series:
        rows = "\n".join(
            f'      <系列 序号="{s["序号"]}" 外观="{s["外观"]}" 大致数量="{s.get("大致数量", "未知")}" />'
            for s in series)
        block = f"<系列清单>\n{rows}\n    </系列清单>"
    else:
        block = None
    xml = replace_block(xml, "系列清单", block)
    return xml, version


def render_p5(judge_type: str, objects: list[tuple[int, float, float]],
              series: list[dict] | None = None,
              object_metadata: dict | None = None) -> tuple[str, str]:
    """objects: [(ref, 归一化x, 归一化y)]，定位无遮挡原图中的对象。"""
    from html import escape
    metadata = object_metadata or {}
    xml, version = load_prompt("P5-verify判别仲裁.md")
    xml = fill_scalar(xml, "判别类型", judge_type)
    xml = replace_block(xml, "网格", '<网格 形态="无"></网格>')
    if series:
        rows = "\n".join(
            f'      <系列 序号="{s["序号"]}" 外观="{s["外观"]}" />'
            for s in series)
        block = f"<系列清单>\n{rows}\n    </系列清单>"
    else:
        block = None
    xml = replace_block(xml, "系列清单", block)
    lines = "\n".join(
        f'      <对象 序号="{ref}" x="{x:.3f}" y="{y:.3f}" '
        f'类型="{escape(str(metadata.get(ref, {}).get("kind", "unknown")), quote=True)}" '
        f'系列序号="{escape(str(metadata.get(ref, {}).get("series_index", "无")), quote=True)}" />'
        for ref, x, y in objects)
    xml = replace_block(xml, "判别对象清单",
                        f"<判别对象清单>\n{lines}\n    </判别对象清单>")
    return xml, version
