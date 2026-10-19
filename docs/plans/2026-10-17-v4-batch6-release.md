---
title: V4 批次6：Phase 5 发版收口——开关总收+APP_VERSION V4+直接导出勾选+雷达基线+发版
date: 2026-10-17
project: ACP / ScientificFigureExtractor
status: DONE   # 2026-10-17 收口：385 exit 0；selftest 双 PASS；v3_gate 7 项 +0.000；commit fc3e11f + tag V4（push 阻于本机网络/代理不可达——本地留存待推）
---

# 1. 目标

①开关总收：config `v4:` 段（crop_isolation/bpath/enhance 三开关默认开，
关=对应能力跳过，风险表回滚路径）；②导出预览加"以后直接导出（跳过预览）"
勾选 → 存 user.yaml（写 export.require_review_with_autofix=false）；③
APP_VERSION "V3"→"V4" + BUILD_DATE 刷新（标题栏自验）；④全量回归+selftest+
雷达 519 例跑分+gate（V4 未动 engine 主链，预期 ±0；基线按节点纪律刷新）；
⑤git 提交发版（中文：改了什么+为什么+验证结果；push 视网络）。

# 2. 范围

- `config/default.yaml`（v4 三开关）；`v4_pipeline.py`/`workbench_window.py`
  （开关读取）；预览对话框勾选；`app/__init__.py` 版本
- `scripts/v3_radar.py` 跑分 + `radar_baseline.json` 刷新 + `v3_gate.py`
- git commit（+tag v4？——用户版本哲学只认大版本，tag "V4" 由用户宣布？方案
  §七 Phase5 说 APP_VERSION 升 V4 即发版本。tag 打 V4）

# 3. [TEST]（冻结）

| 激活节点 | 命令 | 通过定义 |
|---|---|---|
| 开关/版本完成 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/ -q --tb=no -p no:warnings` | exit 0 且收集 ≥385 |
| 雷达完成 | `D:/project/ACP/.venv/Scripts/python.exe scripts/v3_radar.py v3test/tier1 --tag V4发版 && D:/project/ACP/.venv/Scripts/python.exe scripts/v3_gate.py --run v3test/tier1/radar_run.json` | 雷达跑完出 7 项；gate 相对旧基线能力项不降（-1% 容差内） |
| 批次6收口 | selftest + git log 检查 | selftest exit 0；commit 含验证结果 |

# 4. 风险与回滚

- 雷达若个别项抖动：v4 未动主链，先重跑一次确认非确定性；真回归 → 回滚
  本批 config/开关改动再查。
- push 失败（网络/代理）→ 本地 commit 留存并告知用户。
