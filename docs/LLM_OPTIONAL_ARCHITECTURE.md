# LLM_OPTIONAL_ARCHITECTURE — LLM 可选增强架构

## 三层能力（第十七节）

1. **Core Extraction Engine**（无 LLM，独立可运行）：文档解析/渲染/框选/
   OCR/图表识别/Panel/轴/定标/映射/Marker/线/柱/散点/箱线/误差棒/图例/
   系列归属/表格/重建/校验/Overlay/导出
2. **Workflow Engine**：GUI/CLI 共用编排
3. **LLM Enhancement（可选）**：仅语义类任务

## 依赖声明（第二十一节，代码即事实）

`app/workbench/llm_audit.py::LLM_DEPENDENCIES`：27 个核心模块全部 `NO`，
8 个语义任务 `OPTIONAL`。`core_llm_free()` 每次测试断言核心零依赖。

## 硬性禁止（第十九/五十四节，已实现为架构事实）

- LLM 不参与 Pixel→Value（数值全部来自 Axis Calibration 数学换算）
- LLM 不做 OCR/轴检测/marker 检测的前置
- 输入只收结构化文本（OCR 文本/候选/上下文），不收图片猜数
- 规则引擎优先；规则有结论不调 LLM（"不为用而用"，第二十二节）

## 审计（第四十八节）

LLMAudit.audit() 包装每次调用：provider/model/timestamp/purpose/
input/output/success/latency → summary()（enabled_steps/failed_calls）。
导出与 UI 可见"哪些步骤用了 LLM"。

## 失败降级（第四十九节）

网络/Key/超时/5xx → 记 Warning → 返回 None → 规则结果继续。核心链路
无一处因 LLM 异常中断（测试覆盖 Broken resolver 场景）。

## 无 LLM 模式 UI（第二十节）

顶栏常驻状态：**「当前使用纯算法模式（LLM 未启用，核心流程完整）」**；
启用后显示已增强的步骤列表。端到端测试 `test_manual_selection_to_points`
与 CLI 测试全程 LLM 关闭跑通（验收场景 7）。
