# REFACTOR_AUDIT — 产品级重构架构审查（重构 Phase 1）

> 2026-10-04 · 对照《人工校核工作台》规格第五十一节 18 项逐条审查

## 审查结论总览

| # | 模块 | 现状 | 可复用 | 需修改 | 缺失 |
|---|---|---|---|---|---|
| 1 | PDF/DOCX 输入 | PDFLoader 完整（渲染/文本层/矢量证据） | ✅ 全量 | — | **DOCX 输入完全缺失** |
| 2 | 文档渲染 | 有 target_dpi 渲染，但显示与分析同图 | 部分 | 需 Source/Analysis/Display 三图分离 | — |
| 3 | GUI | 任务列表式（自动批量导向） | 组件级 | **主界面需重构为工作台** | 原文阅读器/框选/定标 UI/核验 UI |
| 4 | OCR | 文本层优先 + PaddleOCR + 区域级兜底 | ✅ 全量 | — | — |
| 5 | Figure Detection | caption 锚定 + 图形证据 + 一页多图 | ✅ 全量 | — | — |
| 6 | Panel Detection | 空白切割 + (a)(b) 标签 | ✅ | 接入用户选择工作流 | — |
| 7 | Axis Detection | Hough + 刻度带双证据 | ✅ | 需扩展**右侧 Y 轴**刻度识别 | — |
| 8 | Axis Calibration | 六模型数学拟合 + broken axis（核心资产） | ✅ | **缺可视化编辑/人工修 Tick/重拟合闭环** | 定标 UI |
| 9 | Marker Detection | ROI+评分（合规：不删线/不全图找点） | ✅ 全量 | — | — |
| 10 | Errorbar | 独立检测+像素转值 | ✅ 全量 | — | — |
| 11 | Table Detection | 网格/无边框/跨页指纹 | ✅ 全量 | — | — |
| 12 | Reconstruction | DataRecord + CoordinateMapper | ✅ | 扩展多 AxisGroup 映射 | 双 Y 轴结构 |
| 13 | Validation | 异常检测/置信度 | ✅ 全量 | 接 Problem Center | — |
| 14 | Export | xlsx/csv/json | ✅ | 需 Raw/Final/Corrections/Warnings/Traceability 分离 | — |
| 15 | LLM | 已是可选（禁用即降级、9 厂商预设） | ✅ | 加**调用审计**与依赖声明 | 审计日志 |
| 16 | 数据模型 | DataRecord 扁平记录 | 部分 | **缺层次模型**（Target/Panel/AxisGroup/Series/Point） | 全新 |
| 17 | 任务状态 | 14 态状态机 + 失败隔离 | ✅ | 加工作台阶段 | — |
| 18 | 缓存 | 五要素 key OCR 缓存 | ✅ 全量 | — | — |

## 关键判断

1. **算法层资产完整可复用**：OCR/检测/定标数学/取点/表格/校验/导出全部无需推倒，重构集中在"工作台交互层 + 数据模型 + 重算引擎 + 持久化"。
2. **无 LLM 错误依赖**：现架构 LLM 仅语义兜底（规则优先），核心链路 0 依赖——符合第十七节要求，只需补审计与声明表。
3. **最大缺口**（按优先序）：
   - 文档阅读器（含 DOCX→PDF 通道、搜索、缩放、框选坐标回传）
   - 三图像分离与坐标变换体系（第六/七/三十六节）
   - 层次数据模型与局部重算（第九/三十三节）
   - 定标/核验两块核心 UI（第十/二十七节）
4. **GUI 与算法解耦**：现有审核窗口直接调 exporter——需经 Workflow Engine 层（新 `app/workbench/` 包），GUI 只操作模型与引擎。

## 重构架构（新增包布局）

```
app/
  io/document.py          # Document：PDF 打开/渲染(任意dpi)/搜索/DOCX→PDF
  workbench/
    models.py             # 层次数据模型 + 六坐标系变换（P4）
    project_store.py      # 工程保存/恢复（P10）
    recalc.py             # 局部重算引擎（P9）
    engine.py             # Workflow Engine：GUI↔算法唯一通道（P5-P7 编排）
    llm_audit.py          # LLM 依赖声明 + 调用审计（P11）
  gui/workbench_window.py # 工作台主窗（顶部10步流程/左缩略图/中工作区/右面板/底部问题）
  gui/pages/              # 各阶段页面（viewer/target/axis/points/confirm/export）
  cli.py                  # 无界面运行（第四十六节）
```

## 三种运行模式映射（第四十七节）

| 模式 | 实现 |
|---|---|
| AUTO | 现有 Pipeline 全自动 + 低置信度进问题中心（保留） |
| SEMI_AUTO | 工作台：机器识别目标/轴，用户确认（默认） |
| MANUAL_ASSISTED | 工作台：人工框选/加删点，机器 OCR/换算/验证 |
