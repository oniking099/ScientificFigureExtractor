---
title: V4 批次1d：三测三处（拖点表格回最左/参考栏默认收起可展开/图-表栏重叠）
date: 2026-10-16
project: ACP / ScientificFigureExtractor
status: DONE   # 2026-10-16 收口：三套件 26 绿；全量 369 exit 0；selftest PASS
---

# 1. 目标

①拖点后表格停在**数值列可见**（不回最左）；②定标/取点全环节"提取目标+文献"
两栏**默认收起、一键展开**（展开时比例 170+15%:85% 正常排版；原文阶段不受
影响）；③图-表内部分栏**不再重叠**（最小宽之和在小窗口可满足），且任何
宽度拖动**数值零变化**（回归断言锁死）。

# 2. 范围

- `points_page.py`：_select_point_row 改滚到 Y 数值列（scrollTo index，
  弃 scrollToItem(第0列)）
- `workbench_window.py`：`btn_toggle_refs` 开关（checkable）；axis/points
  进入默认收起（was_hidden 时）；axis↔points 互切保持用户选择；document
  阶段强制全显（开关禁用）；展开时强制外层[170,·]与阶段 15:85
- `axis_page.py`/`points_page.py`：内部分栏最小宽 360/280→**240/200**（防小
  窗口最小宽打架造成的视觉重叠）
- 测试：拖点后数值列可见（visualItemRect 相交）；参考栏三态（默认收起/
  展开比例/回原文全显）；分栏极端拖动不越最小宽、数值逐位不变

# 3. [TEST]（冻结）

| 激活节点 | 命令 | 通过定义 |
|---|---|---|
| 三测修复完成 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/integration/test_mouse_interaction.py tests/integration/test_v4_phase1_gui.py tests/integration/test_avl_automation.py -q -p no:warnings` | exit 0 且收集>0 |
| 批次1d收口 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/ -q --tb=no -p no:warnings && QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe scripts/gui_selftest.py` | 两条 exit 0 |

# 4. 风险与回滚

- 收起后回原文路径=流程条①②（btn_back_doc 随左栏隐藏）；回滚=还原开关
  默认 True。宽度-数值零变化由新断言守门。
