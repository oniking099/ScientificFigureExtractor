---
title: V4 批次7：取点页分步聚焦（子图窄表→确认→汇总大表）+ exe 自动注册 + 一键重打
date: 2026-10-17
project: ACP / ScientificFigureExtractor
status: APPROVED   # 2026-10-17 用户拍板：按 panel 确认；确认后只人工改；误差=自动 sd
---

# 1. 目标

①取点页双视图：**聚焦模式**（当前子图窄表：系列|X|Y|误差-sd 三列可编辑+图，
其他列不显示）→ 逐子图"✓ 确认本子图"→ 全部确认后自动切**汇总大表**（现有
全列视图）；②确认后自动流程永不碰（已有 manual_locked），人工仍可编辑
（改即 MANUAL_CORRECTED 绿色）；③exe 模式首次启动自动注册 .sfeproj 关联
（开发模式跳过）；④`重打exe.bat` 一键构建。

# 2. 设计

## 聚焦模式（默认进入）
- 表列：**系列 | X | Y | 误差(-sd)**——系列/因子列只读（当前 panel 内系列名），
  X/Y/误差可编辑（复用 _on_table_item_edit 反向吸附链）
- 顶部：子图下拉（已有）+ "✓ 确认本子图，下一个"按钮 + "查看汇总表"按钮
- 图上拖点/十字线/颜色标记照常（_redraw/_select/guides 不动）
- 确认动作：panel 全系列 review_state=CONFIRMED → 自动切下一未确认子图
  （无未确认 → 自动进汇总大表 + 状态栏"全部子图已确认"）

## 汇总模式
- 即现有全列表（_populate_table 不动），顶部按钮变"← 返回逐子图核对"
- 确认过的子图在下拉里标 ✓；从汇总可随时回聚焦（选子图即回）
- 单元格编辑/行选中/联动全部保留（两模式共用同一套表格与信号链）

## 实现要点
- `_focus_mode: bool` 状态位 + `_rebuild_for_mode()` 切换表格列数/按钮文案
- 聚焦表列数固定 4（系列 0/X 1/Y 2/误差 3），payload/edit 联动按固定列号
  （不与 _factor_count 混——聚焦表独立渲染函数 `_populate_focus_table`）
- 汇总模式沿用 `_apply_schema_headers + _populate_table`（零改动）

## 3+4. exe 自动注册 + 一键重打
- `app/main.py`：`getattr(sys, 'frozen', False)` 时启动后台调
  register_sfeproj_association(exe_path=sys.executable)（一次性，失败静默）
- `重打exe.bat`：cd 项目 → venv python build_exe.py → 完成提示

# 3. 范围

- `app/gui/pages/points_page.py`（双视图/聚焦渲染/确认流转/切换按钮）
- `app/gui/workbench_window.py`（确认后自动切子图接线——panel_switch 信号复用）
- `app/main.py`（frozen 自动注册）；`重打exe.bat`（新）
- 测试：聚焦表渲染/编辑联动/确认流转/汇总回切/自动注册 frozen 分支

# 4. [TEST]（冻结）

| 激活节点 | 命令 | 通过定义 |
|---|---|---|
| 双视图完成 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/integration/test_focus_mode.py tests/integration/test_mouse_interaction.py tests/integration/test_v4_phase1_gui.py -q -p no:warnings` | exit 0 且收集>0 |
| 批次7收口 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/ -q --tb=no -p no:warnings && QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe scripts/gui_selftest.py` | 两条 exit 0 |

# 5. 风险与回滚

- 双模式表格信号错接（聚焦表编辑写错列）→ 独立渲染+固定列号 + 编辑链单测
  断言（改 X 列 → point.x_value 变）；回滚=_focus_mode 默认 False 即回旧视图。
