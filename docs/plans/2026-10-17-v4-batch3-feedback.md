---
title: V4 批次3：耗时操作进度提示补全（§十一-3）+ 批次2 尾巴（f 子图 x 轴）
date: 2026-10-17
project: ACP / ScientificFigureExtractor
status: DONE   # 2026-10-17 收口：反馈 7 处接入+3 测试；f 子图一击修复（P1 尺寸注入→Chaudhary 3/3 全救）；全量 375 exit 0；selftest 双 PASS
---

# 1. 目标

①所有 >1s 同步 GUI 操作补反馈（繁忙光标+状态栏"⏳ …"）：自动发现/导出/
保存工程/恢复工程/图例框选应用/重算全部数据/裁剪确认后处理——分析流程与
重新取点已有反馈不动；②f 子图 x 轴救援一击诊断（时间盒一次，无果则记
遗留不深钻——纪律）。

# 2. 范围

- `workbench_window.py`：新增 `_busy` 上下文（光标+状态栏+processEvents）
  并接入 5 处；`axis_page.py`：`_recompute_all`/`_confirm_crop_rect` 接入
  同款（页面级 `_page_status` + 光标）
- 测试：`tests/integration/test_feedback.py`（_busy 光标/文案/恢复断言）
- f 诊断脚本（临时，不入库）

# 3. [TEST]（冻结）

| 激活节点 | 命令 | 通过定义 |
|---|---|---|
| 反馈补全完成 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/integration/test_feedback.py tests/integration/ -q -p no:warnings` | exit 0 且收集>0 |
| 批次3收口 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/ -q --tb=no -p no:warnings && QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe scripts/gui_selftest.py` | 两条 exit 0 |

# 4. 风险与回滚

- _busy 内异常必须 finally 恢复光标（不恢复=永久沙漏）；回滚=删装饰处调用。
