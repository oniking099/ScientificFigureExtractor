---
name: feedback-gui-contract-and-no-hardcoded-semantics
description: 用户对 GUI 交互与语义命名的两条硬规则：交互契约必须逐条做到（点击选中/单击即编辑/联动跟随）；语义字段必须读图上实际文本，禁止按类型枚举硬编码
metadata:
  node_type: memory
  type: feedback
  originSessionId: sess_02075093-d059-4293-996b-77943800d089
---

用户在 V2 统一 GUI 测试（2026-10-05）中提出并确认的两条规则：

1. **GUI 交互契约（用户默认预期，必须逐条实现并实测）**：图上点击圆圈=进入选中态（高亮+可修改）；直接点击表格数值=选中即可编辑（不是双击）；修改数值或拖动圆圈后深红虚线必须跟着变；取点页 X 列显示的必须是**定标换算值**（绝不能显示像素/索引）；系列名应来自 LLM 语义解读（无 LLM 时 Series N 要明示原因）。用户原话："可以说，你这一次的修改，几乎没有任何一个点做到了"——当全部条目落空时用户会整体否定，即使数据层探针全绿。
2. **语义字段禁止类型枚举硬编码**：X 列头我曾按刻度 kind 机械写"月份"，用户批："我下一篇文献是周，那你岂不是又错误？"——正确做法永远是**读图上实际写的文本**（轴标题/图例原文），读不到就留通用列头，不猜。

**Why:** 我连续两轮只做 engine 无头探针验收、未启动 GUI 实测，汇报与用户实际体验完全脱节；且把"语义化"理解成了类型标签而非读原文。
**How to apply:** 凡涉及 GUI 的改动，必须 `QT_QPA_PLATFORM=offscreen` 启动真实窗口走用户操作链复现（见 [[scientific-figure-extractor-project]] 的复现方法）；任何面向用户的名称/列头/标签，来源只能是"图上/文献里实际写的文字"或"LLM 语义（可撤销）"，不能是代码里的类型枚举。相关：[[user-double-click-exe-preference]] [[feedback-evidence-based-plan-review]]
