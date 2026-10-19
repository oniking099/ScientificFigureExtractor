---
title: V4 批次5：Phase 4 工程文件——zip 单文件 + 旧 JSON 迁移 + argv 双击直开 + HKCU 关联
date: 2026-10-17
project: ACP / ScientificFigureExtractor
status: DONE   # 2026-10-17 收口：385 收集 exit 0；selftest 双 PASS；zip 往返/STORED/迁移/兜底/20MB 预算全绿
---

# 1. 目标

①`.sfeproj` 升级为 **zip 单文件工程**：manifest.json（全部状态含 vlm_cache、
裁剪框）+ source.pdf 副本（ZIP_STORED 防写放大 + hash 记录）——工程自包含，
换机/原文移位仍可恢复；②旧 JSON 工程打开**自动迁移**（探测无 PK magic →
按 JSON 读）；③`python -m app.main 工程路径`（及双击 .sfeproj）直接恢复；
④launcher/installer_gui.py 增 HKCU 文件关联注册（dry_run 可测，真实注册
留给用户/发版）；⑤恢复时原文缺失 → 从 zip 解出 source.pdf 兜底。

# 2. 范围

- `app/workbench/project_store.py`（zip 读写 + 迁移 + extract_source_pdf + 性能）
- `app/main.py`（位置参数 project 直开）+ `workbench_window._load_project_from`
  （_resume_project 抽共用；原文缺失走 zip 兜底）
- `launcher/installer_gui.py`（register_sfeproj_association）
- `tests/unit/test_project_store_zip.py`（zip 往返/STORED/旧 JSON 迁移/
  vlm_cache+裁剪框还原/解出 pdf；20MB <1.5s）

# 3. [TEST]（冻结）

| 激活节点 | 命令 | 通过定义 |
|---|---|---|
| zip工程完成 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/unit/test_project_store_zip.py -q -p no:warnings` | exit 0 且收集>0 |
| 批次5收口 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/ -q --tb=no -p no:warnings && QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe scripts/gui_selftest.py` | 两条 exit 0 |

# 4. 风险与回滚

- zip 损坏 → load 抛明确错误（不吞）；回滚=格式探测兼容新旧双向（save 可
  退 JSON 由 flag 控制，默认 zip）。
- 双击注册指向解释器路径随环境变 → installer 记录注册值供检查，重复注册
  幂等。
