# Memory Index

- [ScientificFigureExtractor 项目状态](scientific-figure-extractor-project.md) — V2 全批次+六轮实测修复；取点回退裁定（V1 严格判据+位置先验）；误差"半根棒"结构缺陷实证；通用性弱点清单已交底（验收即标定/阈值硬编码/覆盖矩阵仅4格）待用户拍板通用化路线；conda sfe 环境、架构与踩坑
- [严禁单文献特化适配](feedback-no-single-paper-overfitting.md) — 每次改动必须通用（阈值自适应或配置层+降级提示）；验收=多样化回归集（10-20篇覆盖形态矩阵）；方案必须声明适用域
- [用户偏好：双击 EXE 零命令行 + 界面自引导](user-double-click-exe-preference.md) — 功能全进 GUI 且必须带流程步骤条/向导/说人话的报错，LLM 厂商预设填 Key 即用
- [回应方案质疑的方式：承认现象+只读实验硬证据](feedback-evidence-based-plan-review.md) — 用户质疑=现状 bug 的精确描述，用探针脚本验证方案假设后回复；LLM 禁止取值铁律；界面数值优先不露像素
- [用户版本控制哲学：只认大版本、更迭由用户拍板](user-major-version-only.md) — 无小版本/不逐批快照，定稿才封存；V1 已封板一个字节不许动
- [GUI 交互契约+禁止语义硬编码](feedback-gui-contract-and-no-hardcoded-semantics.md) — 点击圈/值=选中即改、虚线联动、X=定标值；列头等语义字段只能读图上实际文本或 LLM（可撤销），不能按类型枚举硬编码；GUI 改动必须 offscreen 实测
