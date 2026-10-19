---
title: V4 批次1b：布局重排（用户钦定"重要的放宽、不重要的弄窄"，工作图优先）
date: 2026-10-16
project: ACP / ScientificFigureExtractor
status: DONE   # 1920 实测：目标 170｜文献 305(18%)｜工作图 930(48%)｜表格 437(32%)；全量绿+selftest PASS
---

# 1. 目标 Objective

- 定标/取点阶段四栏按重要性重排：**工作图最大、表格够用、文献预览级、
  目标列表最窄**。1500px 窗口下工作图 ~573px → ~690px（+21%）；1920 最大
  化下 ~920px。图像装载已有自适应缩放（reset_zoom 齐备），瓶颈纯在宽度。
- 可观测：AVL 截图更新（logs/avl_selftest/），布局断言更新后全绿。

# 2. 范围 Scope

- `workbench_window.py`（目标列表宽 260→170、外层/阶段 splitter 参数、最小宽）
- `axis_page.py` / `points_page.py`（内部分栏 66:34→68:32 + 最小宽 + 不可折叠）
- `tests/integration/test_avl_automation.py`（§六 断言同步：doc≥200、stack≥520、
  目标列表 ≤200）

# 3. 设计（1500px 窗口演算）

| 栏 | 重要性 | 旧 | 新 | 依据 |
|---|---|---|---|---|
| 提取目标列表 | 低（定标/取点时只用于切换） | 260px | **170px** | 只需看类型+页码 |
| 文献参考 | 中（对照图号/上下文，预览即可） | 30% ≈372px | **18% ≈222px** | 缩略对照够用，可随时拖宽 |
| 工作图 | **最高**（拖圈/拖点/裁剪框全在这） | ~573px | **~690px（68%）** | 精细操作主战场 |
| 数据表格 | 高（核对/改值） | ~295px | **~325px（32%）** | 8 列横向可滚 |

stretch：阶段 2:8（文献:工作区）；页内 17:8（图:表）；全部 setCollapsible(False)。
最小宽：文献 200 / 工作区 520 / 页内图 360 / 页内表 280。

# 4. [TEST]（冻结）

| 激活节点 | 命令 | 通过定义 |
|---|---|---|
| 布局重排完成 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/integration/test_avl_automation.py tests/integration/test_mouse_interaction.py tests/integration/test_v4_phase1_gui.py -q -p no:warnings` | exit 0 且收集>0 |
| 批次1b收口 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/ -q --tb=no -p no:warnings && QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe scripts/gui_selftest.py` | 两条 exit 0；截图两枚更新于 logs/avl_selftest/ |

# 5. 风险与回滚

- 表格 32% 窄→多因子列横向滚动（可接受，可拖）；回滚=还原各 setSizes/最小宽数值。
