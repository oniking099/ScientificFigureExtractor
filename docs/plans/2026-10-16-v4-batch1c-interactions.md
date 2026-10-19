---
title: V4 批次1c：用户二测 7 项（裁剪框被顶动/左键平移/拖圈表格联动/十字线全程/表格跳动/五栏方案/记录项）
date: 2026-10-16
project: ACP / ScientificFigureExtractor
status: DONE   # 2026-10-16 收口：交互套件 23 绿；全量 366 exit 0；selftest PASS
---

# 1. 目标 Objective

修掉用户二测 6 个当前步骤问题：②裁剪框被表格编辑顶动 ③左键空白平移
④拖刻度圈→表格像素联动 ⑤取点十字线全程跟随（选中/点击/拖动全程）
⑥表格不因编辑跳动（定点刷新）⑦五栏→核心区加宽（文献缩略栏隐藏+15:85）；
记录后期：①裁图框准确率优化；"LLM 关部分文献失败"=A6 三道分层既有项。

# 2. 范围 Scope

- `chart_image_view.py`：左键空白=平移（点中图元=拖图元；空白单击仍发 clicked）；
  MovableMarker 加 `position_changing` 信号（ItemPositionChange 实时发）
- `axis_page.py`：`_draw_isolation_rect(reset_pending)`——重画不丢未确认调整、
  有 pending 画 pending；`_refresh_tick_row` 定点刷新（拖圈→表格联动）
- `points_page.py`：`_update_point_row` 定点刷新替代全量重建（编辑/拖点后
  表格不跳、选中不清）；`_redraw` 末尾按选中重画十字线；拖动全程十字线
  实时跟随（position_changing→_set_guide_point/_move_guide_lines）
- `workbench_window.py`：文献缩略栏（doc_page.thumbnails）非原文阶段隐藏；
  阶段比例 18:82→15:85；doc 最小宽 200→180
- 测试：隔离框稳定性/左键平移/拖圈表格联动/十字线（点击+拖动中+编辑后）
  /布局断言更新

# 3. [TEST]（冻结）

| 激活节点 | 命令 | 通过定义 |
|---|---|---|
| 交互二批完成 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/integration/test_mouse_interaction.py tests/integration/test_v4_phase1_gui.py tests/integration/test_avl_automation.py -q -p no:warnings` | exit 0 且收集>0（新增断言含隔离框稳定/左键平移/十字线全程） |
| 批次1c收口 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/ -q --tb=no -p no:warnings && QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe scripts/gui_selftest.py` | 两条 exit 0；截图更新 |

# 4. 风险与回滚

- 定点刷新漏列 → 断言数值三列+状态列；回滚=恢复 _reload_table 调用。
- itemChange 高频信号性能 → 仅移动两条线+环，O(1)。
