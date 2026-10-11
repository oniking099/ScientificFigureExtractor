# ARCHITECTURE — 架构设计

> 科研论文图表数据自动提取系统 · 版本 0.1.0

## 1. 分层总览

```
┌────────────────────────────────────────────────────────┐
│ GUI 层  PySide6（app/gui）                              │
│  MainWindow · 设备面板 · 任务表 · 日志面板 ·             │
│  Review 三联视图（原图+Overlay+数据）· 预览              │
│  ※ 主线程只做展示，跨线程经 TaskBridge 信号              │
├────────────────────────────────────────────────────────┤
│ 编排层  core/                                            │
│  AppContext（服务容器）                                  │
│  TaskManager（状态机 14 态 + 工作目录 + 线程池）          │
│  Pipeline（阶段式流水线，逐阶段接入）                     │
│  ComputeManager（唯一设备出口：auto/cpu/gpu + OOM 恢复）  │
│  ConfigManager（default.yaml ⊕ user.yaml 深合并+指纹）   │
├────────────────────────────────────────────────────────┤
│ 处理层  按第七节流程排布                                  │
│  io → preprocessing → ocr → detection → classification  │
│  → axes → charts(+markers/lines/errorbars/legends)      │
│  → tables → semantics → reconstruction → validation      │
├────────────────────────────────────────────────────────┤
│ 支撑层  models/schemas（共享结构）· utils · debug · review │
└────────────────────────────────────────────────────────┘
```

## 2. 关键设计决策

### 2.1 模块交互契约（第四十七节）

模块只通过明确数据结构交互，禁止修改其他模块内部状态：

```
PageAnalyzer.analyze(page) → PageAnalysisResult
OCRService.process(image) → OCRResult
AxisDetector.detect(...)  → AxisDetectionResult
AxisCalibrator.fit(...)   → AxisModel
ChartClassifier.classify(...) → ChartTypeResult
LineChartParser.parse(...)    → RawChartResult
TableParser.parse(...)        → RawTableResult
ValueReconstructor.reconstruct(...) → StructuredData
Validator.validate(...)       → ValidationResult
```

共享结构集中在 `app/models/schemas.py`，frozen dataclass 优先，避免可变共享。

### 2.2 线程模型

| 线程 | 职责 |
|---|---|
| Qt 主线程 | 界面绘制、信号槽；绝不执行耗时任务 |
| sfe-task-N（ThreadPoolExecutor） | TaskManager 工作线程，跑 Pipeline |
| Pipeline 内部并行 | 页面级/区域级并行（Phase 2+，ThreadPoolExecutor 按 cpu_workers） |
| GPU 串行化 | OCR/推理模型单实例 + 显式 batch，多 worker 复用同一模型（ComputeManager 分发设备与 batch 上限） |

跨线程回 GUI：工作线程 `TaskManager._emit(task)` → `TaskBridge.task_updated`（Qt 信号，自动 queued 到主线程）。

### 2.3 ComputeManager 单一出口

- 启动探测：torch CUDA → paddle CUDA → DirectML；同时用 WMI/PowerShell 列物理 GPU（仅展示）
- auto：可用 GPU（显存≥min_vram_gb）→ GPU，否则 CPU；gpu 强制但不可用 → 回退 CPU + `on_fallback` 广播（GUI 弹提示），`allow_fallback=false` 才抛 GPUUnavailableError
- OOM：`with_oom_recovery(fn, batch)` 捕获 OOM → `release_gpu_cache()` → batch 减半重试 → 降到 1 仍失败抛 GPUOOMError → 调用方切 CPU 重跑
- batch 建议：显存 ≥8GB→16，≥4GB→8，其他→4；CPU→2

### 2.4 任务与工作目录

- 任务 ID：`YYYYmmdd-HHMMSS-<uuid8>`；工作目录 `tasks/<task_id>/{input,pages,ocr,regions,axes,charts,tables,reconstructed,debug,final,logs}`
- 输入文件复制到 `input/`（可追溯 + 防外部篡改），manifest.json 记录 file_hash
- 状态机：WAITING→LOADING→…→REVIEW→COMPLETED/FAILED/CANCELLED；阶段边界 `check_cancel()` 抛 TaskCancelledError
- 失败隔离：Pipeline 内 per-file try/except；全部失败才 FAILED；单文件失败记入 stats.files_failed

### 2.5 配置与缓存

- `ConfigManager`：default.yaml ⊕ user.yaml 深合并（dict 递归、list 整体替换）；`config_hash` 参与缓存 key
- 缓存 key = (file_hash, page_hash, model_version, algorithm_version, config_hash)；任一变化自动失效（Phase 14 完整实现）

### 2.6 日志

根 logger `sfe`；contextvars 注入 task_id/file/page/device（多线程任务互不串扰）；控制台+滚动文件；stage_timer 记录各阶段耗时；异常记录完整 stack trace。

## 3. 数据流（Phase 完成后的目标形态）

```
File →[io] PageImage(dpi) →[preprocessing] ProcessedImage
  →[ocr] OCRResult[](text/conf/bbox/…) →JSON: task/ocr/
  →[detection] Region[](figure/table/caption/legend/…)
  →[classification] ChartTypeResult →[axes] AxisModel(x,y)
  →[charts/tables] RawChartResult|RawTableResult（含候选与评分）
  →[semantics] SemanticInfo(unit/error_type/significance)
  →[reconstruction] StructuredData（统一记录 schema）
  →[validation] ValidationResult（异常标记，不删除）
  → review → exporter → xlsx/csv/json
```

每阶段产物落盘对应工作目录子目录，任何数值可沿 JSON 链路回溯。

## 4. 异常体系

`AppError` 基类（message+detail）→ ConfigError / ComputeError（GPUUnavailableError、GPUOOMError）/ InputError / TaskError（TaskCancelledError、PageProcessingError）/ ExportError / LLMError。单页/单图/单表级失败用 PageProcessingError 类粒度隔离，不冒泡终止任务。

## 5. GUI 结构

- `main_window.py`：设备面板（计算模式下拉 / 计算设备 / GPU / 显存 / 加速状态 / CPU 并行）+ 任务表（ID/文件/状态/进度/说明）+ 进度条 + 日志面板 + 状态栏统计
- `review/`（Phase 12）：三联视图 + 修正记录（original/corrected/reason）
- `preview/`（Phase 3+）：页面/区域/Debug Overlay 显示
- `dialogs/`：设置、导出、关于

## 6. 打包

PyInstaller onedir + windowed；config/models/resources 显式复制到 dist 根；`scripts/build_exe.py` 一键打包；首次启动自动检测 CPU/GPU/显存/OCR 模型并回退。
