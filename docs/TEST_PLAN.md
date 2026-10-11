# TEST_PLAN — 测试计划

> 测试是进入下一 Phase 的门禁：`python -m pytest tests -q` 全绿才算完成。

## 1. 分层结构

```
tests/
  fixtures/      # 合成数据生成器输出 + 真实样本索引（Phase 15）
  unit/          # 模块级，隔离 IO 与模型（mock/probe 注入）
  integration/   # 多模块串联（pipeline 阶段、GUI smoke）
  regression/    # papers/ 真实 PDF + 历史失败案例快照
```

- 运行：`python -m pytest tests -q`（pytest.ini 已设 basetemp，规避系统 Temp 权限问题）
- GUI 测试统一 `QT_QPA_PLATFORM=offscreen`
- GPU 相关单测一律注入探测函数（不依赖真实 GPU 存在）

## 2. 指标定义（合成数据，Phase 15 起）

| 指标 | 定义 | 目标 |
|---|---|---|
| X/Y 数值误差 | abs(extracted − gt) / (轴值域) | ≤2% |
| error 误差 | abs(extracted_err − gt_err) / gt_err | ≤5% |
| marker 检测准确率 | TP / (TP+FN+FP) | ≥95% |
| OCR 准确率 | 编辑距离归一 | ≥98%（刻度数字） |
| 表格识别准确率 | cell 级 exact match | ≥95% |

## 3. 场景矩阵（第四十三节，随 Phase 逐步点亮）

| # | 场景 | 级别 | Phase |
|---|---|---|---|
| 1 | 简单折线图 | unit+synthetic | 5 |
| 2 | 多系列折线图 | synthetic | 5 |
| 3 | 带误差棒折线图 | synthetic | 5 |
| 4 | marker 与 line 重叠 | synthetic | 5 |
| 5 | marker 与 errorbar 重叠 | synthetic | 5 |
| 6 | 不同 marker 类型（10 种） | synthetic | 5 |
| 7-10 | Linear / Log / 时间轴 / 分类轴 | unit | 4 |
| 11 | 多级时间轴（年+月） | unit | 4 |
| 12-14 | 柱状图 / Grouped / Stacked | synthetic | 6 |
| 15 | Scatter（含回归线） | synthetic | 6 |
| 16 | Boxplot | synthetic | 6 |
| 17 | 多 Panel | synthetic | 7 |
| 18 | Bar + Line 组合 | synthetic | 7 |
| 19-22 | 普通表 / 无边框表 / 多级表头 / 合并单元格 | unit | 8 |
| 23 | 跨页表格（含 continued 关键词与无关键词） | unit | 9 |
| 24 | 扫描 PDF | regression | 15 |
| 25 | 高清 PDF / 低分辨率图片 | synthetic | 15 |
| 26 | OCR 错误（O↔0 等）注入 | unit | 2 |
| 27-30 | CPU 模式 / GPU 模式 / GPU 不可用 / GPU OOM | unit（probe 注入） | 1✅/14 |
| 31 | 批量多页 PDF | integration | 14 |

## 4. 当前覆盖（Phase 1，37+1 用例）

- **config_manager**（6）：默认加载点路径、user 深合并、hash 稳定/敏感、非法 mode 拒绝、cpu_workers auto/固定、deep_merge 语义
- **compute_manager**（13）：auto 无 GPU→CPU、auto 有 CUDA→GPU、强制 GPU 无 GPU→回退+通知、allow_fallback=false→抛错、显存不足→回退、describe 面板字段、运行时切模式、探测优先级（CUDA>Paddle>DML>无）、OOM batch 减半重试序列、OOM 耗尽抛 GPUOOMError、非 OOM 异常透传、OOM 判定模式（内存语义×GPU 上下文，防误判）、batch 分档
- **task_manager**（9）：工作目录 11 子目录 + 输入复制 + hash + manifest、不支持后缀拒绝、缺文件拒绝、单文件失败不影响任务（stats 记账）、全部失败→FAILED 带原因、运行中取消→CANCELLED、终态不可再取消、stats_summary、回调在工作线程触发（GUI 不阻塞机制）
- **logger**（5）：contextvars 字段注入与清空、文件输出、stage_timer 成功/异常耗时、异常完整堆栈、上下文快照不可变
- **schemas/geometry**（2+）：BBox 归一化/包含/IoU、ConfidenceLevel 分级、几何工具
- **GUI smoke**（1）：offscreen 主窗口构建 + 后台任务完成 + 设备面板/任务表刷新

## 5. 缺陷管理

- 每个失败场景修复后进入 `regression/` 固化为用例
- 禁止为通过测试写特判（第四十五节）；CI 中 grep 禁止模式：`filename ==`、硬编码像素坐标常量进算法模块

## 6. 环境矩阵（Phase 16 前）

| 环境 | 验证点 |
|---|---|
| sfe conda (CPU, 无 torch/paddle) | 全部单测 + CPU 回退路径 |
| sfe + paddlepaddle CPU | OCR 真跑通 |
| sfe + torch cu121 | CUDA 探测 + GPU batch + OOM 恢复 |
| 干净 Windows（无 Python） | EXE 自检 + CPU 模式 |
