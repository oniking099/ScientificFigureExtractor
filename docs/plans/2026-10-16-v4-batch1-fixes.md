---
title: V4 批次1 修复：A7 图上交互全灭 + A8 verify 卡死（用户实测两阻断级）
date: 2026-10-16
project: ACP / ScientificFigureExtractor
status: DONE   # 2026-10-16 收口：真鼠标 9 项 RED→GREEN；预算单测 3 项；全量 363 exit 0；AVL 自测 PASS 8.1s
---

# 1. 目标 Objective

- 交付：修掉用户 2026-10-16 实测暴露的两个阻断级问题——A7（定标/取点页图上
  内容无法选中/拖动）与 A8（多篇文献卡死在"正在验证数据点…"）——并把
  "真鼠标路径"补进 AVL 自测断言（交互盲区封堵）。
- 可观测结果：
  1. 定标页：真鼠标可拖动刻度圈（拖→重拟合→数值重算）；真鼠标可拖/缩放
     裁剪框；表格改刻度值→图上圈移动；
  2. 取点页：真鼠标可拖动数据点圈（拖→重算→表格行选中）；表格改值→图上
     圈移动；
  3. 框选分析**先进定标页**，VLM 增强（轴救援/B 路径/自动修正）在后台跑，
     单目标墙钟 ≤90s 超时自动跳过，状态栏显示"第 N/M 批"；
  4. AVL 自测含真鼠标事件断言 + 截图落 `logs/avl_selftest/` 供用户过目。

# 2. 范围与非目标 Scope / Non-goals

In scope：
- `app/gui/widgets/chart_image_view.py`（拖动模式三分 + 中键平移）
- `app/vlm/autofix.py`（deadline 参数 + verify/relocate 循环预算检查 + progress_cb）
- `app/gui/workbench_window.py`（worker 拆两段：注册先行 + 增强后台线程；
  增强预算常量）
- `app/gui/automation.py`（mouse_click / mouse_drag 真事件命令）
- `scripts/gui_selftest.py`（真鼠标拖动步骤 + 截图目录）
- `tests/`（真鼠标事件集成测试 + autofix 预算单测 + 表格→图联动场景断言）

Out of scope（明确排除）：
- 布局改 B（三栏）——用户未拍板，维持 A 四栏不动
- requirements 钉版本（等原开发机版本号）；B6 系列名连读（批次 2）；
  Chaudhary 轴救援实测（批次 2）；engine 主链；prompt 文本

# 3. 上下文与起点 Context

- 真源：V4 方案 §一 A7/A8 行（根因与修法已记录）；§5.5 预算分账。
- 锚点：
  - `chart_image_view.py:189`（默认 ScrollHandDrag）、`:240-245`
    （set_rubber_mode(False) 恢复也为 ScrollHandDrag）——两模式均吞鼠标按下，
    图元收不到事件（QGraphicsView 行为）
  - `autofix.py` verify_panel（:38 起）每 VERIFY_BATCH=8 点循环调 P5、
    循环内零预算检查；autofix_target 无 deadline
  - `workbench_window.py` `_v4_analysis_worker`（:544-670）：VLM 增强段在
    finally emit 之前（注册关键路径上）
- 约束：非模态铁律；人工锁定永不碰；LLM 关=全跳过不受影响；现有
  test_v4_analysis_worker_registers_and_post_processes 直调 worker 的测试
  不能破。

# 4. 模块拆解 Modules

| 模块 | 职责 | 交付文件 |
|---|---|---|
| M1 交互修复 | 拖动模式三分（NoDrag 默认/RubberBand 框选/中键平移） | chart_image_view.py |
| M2 增强后置+预算 | worker 拆两段 + autofix deadline/progress | workbench_window.py、autofix.py |
| M3 AVL 补盲 | mouse_click/mouse_drag 真事件命令 | automation.py |
| M4 自测升级 | 真鼠标步骤 + 截图目录 | gui_selftest.py |
| M5 测试 | 真事件集成测试 + 预算单测 + 联动场景断言 | tests/ |

# 5. 实施任务 Tasks

- [ ] **T1: 拖动模式三分**（激活节点: 交互修复完成）
  文件: chart_image_view.py
  动作: 默认构造 NoDrag；set_rubber_mode(False)→NoDrag；新增中键按下/移动/
  释放平移（覆盖 mousePress/Move/Release，保留 super() 链——clicked 等
  既有信号路径不动）。先写真鼠标事件 RED 测试（当前 ScrollHandDrag 下
  拖不动 marker）再修。
  完成: RED→GREEN；文档页框选模式仍工作（rubber_selected 不破）。
- [ ] **T2: AVL 真事件命令**（激活节点: AVL真事件完成）
  文件: automation.py
  动作: mouse_click{x,y}/mouse_drag{x1,y1,x2,y2,steps}——scene 坐标映射
  viewport，QMouseEvent 经 QApplication.sendEvent 直击视图（不走槽直调）。
  完成: 集成测试用真事件拖动 points 页 marker 断言 pixel 变化+行选中。
- [ ] **T3: 增强后置+预算总帽**（激活节点: 增强后置完成）
  文件: workbench_window.py、autofix.py
  动作: worker 尾段改为：post_process 后立即 emit ready（注册进页）→
  另起增强线程（轴救援→B 路径→autofix，墙钟总帽 _VLM_ENHANCE_BUDGET_S=90，
  完成后 _vlm_enhance_done 信号刷新当前页/问题中心）；verify/relocate 循环
  每批查 deadline（autofix_target 新增 deadline/progress_cb 参数，None=不限
  探针用）；每批 emit "正在验证数据点（第 N/M 批）…"。
  完成: LLM 关=零变化；mock verify 大批量场景在 deadline 处及时跳出留痕。
- [ ] **T4: 表格→图联动场景断言**（激活节点: 联动断言完成）
  文件: tests/integration/test_v4_phase1_gui.py（+2 断言块）
  动作: axis：改刻度值→_tick_markers 位置变化；points：edit_cell 路径改值
  →场景中 marker 场景坐标==新像素。
  完成: 断言进套件全绿。
- [ ] **T5: selftest 升级**（激活节点: 自测升级完成）
  文件: scripts/gui_selftest.py
  动作: 取点页 mouse_drag 真事件步骤（拖 row0 点→pixel 变化+get_points 回读）
  + 截图固定存 `logs/avl_selftest/`（覆盖写）。
  完成: 真跑 PASS。
- [ ] **T6: 收口**（激活节点: 批次1修复收口）
  动作: 全量 pytest + selftest 真跑 + V4 方案 A7/A8 处置列更新为"已修待用户
  复测" + 交付报告（附截图链接+用户手测步骤清单）。

# 6. [TEST] 测试验证计划（冻结）

| 激活节点 | 测试命令 | 被测项目/模块 | 通过定义 |
|---|---|---|---|
| 交互修复完成 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/integration/test_mouse_interaction.py tests/integration/test_v4_phase1_gui.py -q -p no:warnings` | chart_image_view | exit 0 且收集>0；RED 留痕（ScrollHandDrag 下真事件拖不动） |
| AVL真事件完成 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/integration/test_avl_automation.py tests/integration/test_mouse_interaction.py -q -p no:warnings` | automation mouse 命令 | exit 0 且收集>0 |
| 增强后置完成 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/unit/test_vlm_propose.py tests/unit/test_vlm_runtime_timeouts.py tests/integration/test_v4_phase1_gui.py -q -p no:warnings` | autofix/worker | exit 0 且收集>0（含新 deadline 单测） |
| 联动断言完成 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/integration/test_v4_phase1_gui.py -q -p no:warnings` | axis/points 联动 | exit 0 且收集>0 |
| 自测升级完成 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe scripts/gui_selftest.py` | 全链含真鼠标 | exit 0 且输出 PASS；logs/avl_selftest/ 两张截图存在 |
| 批次1修复收口 | `QT_QPA_PLATFORM=offscreen D:/project/ACP/.venv/Scripts/python.exe -m pytest tests/ -q --tb=no -p no:warnings` | 全量 | exit 0 且收集数 ≥351 |

# 7. 风险与缓解 Risks

| 风险 | 影响 | 缓解 |
|---|---|---|
| NoDrag 后用户失去左键平移习惯 | 观感 | 中键平移+滚轮缩放（业界标准）；交付说明写明 |
| 后置增强与人工操作竞态（用户已改数据后增强回写） | 覆盖人工修改 | 增强前重查人工锁定；刷新仅重载页面不改 CONFIRMED/MANUAL_CORRECTED 对象（autofix/propose 已有锁定跳过）；增强完成提示留痕 |
| 真鼠标事件 offscreen 平台差异 | 测试脆弱 | 事件直发 viewport（不依赖窗口管理器）；AVL 同机制双保险 |
| worker 拆段后既有直调测试破 | 回归 | 保持 _v4_analysis_worker 注册段行为不变（LLM 关时增强线程直接 return） |

# 8. 回滚与恢复 Rollback

- git checkout 三文件即回滚；autofix deadline 参数向后兼容（None=旧行为）；
- 增强后置若引发注册时序问题，回滚 = 恢复 worker 单段结构（代码保留拆分
  函数便于一键回接）。

# 9. 待确认问题 Open Questions

- [ ] 布局 A/B（用户未拍板，本批维持 A）
- [ ] 原开发机 pip freeze 版本号（钉版本用）

# 10. 审批 Approval

- [x] 用户已批准（2026-10-16 "按照计划进行修复"；布局维持现状）
