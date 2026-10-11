# AGENTS.md — 换机/新会话恢复指南（ZCode 自动读取）

> 本文件是项目的**上下文入口**：新电脑、新会话，读完这份 + 两份文档即可无缝继续开发。

## 一、这是什么项目

科研论文图表数据提取软件（ScientificFigureExtractor）：用户框选 PDF 里的图/表 →
XY 定标 → 取点（含误差）→ 导出 Excel 长表。当前处于 **V3 通用化重构**
（此前 V2 因"单论文特化补丁"模式被用户叫停废弃；V1 已封存在原作者电脑
`G:\project\ACP\版本备份\`，不在本仓库）。

## 二、必读文档（按序）

1. `docs/V3重构方案-20261006.md` — 50 条纲领、架构设计（Candidate/Evidence/
   控制点定标）、M1-M8 里程碑节点计划、遗留清单
2. `AGENTS.md`（本文件）— 环境与命令速查

## 三、环境

```bash
conda create -n sfe python=3.11
conda activate sfe
pip install -r requirements-gpu.txt   # 或 requirements-cpu.txt
```

- OCR 用 paddleocr（首次运行自动下模型，需联网）
- GUI：`python -m app.main`；无头测试：`QT_QPA_PLATFORM=offscreen`

## 四、命令速查（改动后必跑的回归三件套）

```bash
# 1. 真实文献探针（主路径必须全 PASS；Chaudhary 全图框 7/9 为已知非确定抖动）
python scripts/acceptance_probes.py

# 2. 单元+集成测试（213 项，基线全绿）
python -m pytest tests/ -q --tb=no -p no:warnings

# 3. 合成集能力雷达（519 例，v3test/tier1/；对比 radar_baseline.json 看升降）
python scripts/v3_radar.py v3test/tier1 --tag <本次改动名>
```

## 五、文献数据（不在仓库，需单独拷贝）

`数据汇总20250606/`（76 篇 PDF，含 Alonso/Chaudhary/Lyu/Jothi 等锚点文献）。
换机后放到任意路径，测试脚本中的绝对路径需相应替换。

## 六、开发纪律（用户钦定铁律，违反=返工）

1. **禁止单论文特化**：新失败案例先归类形态 → 找 Evidence 缺口 → 通用修法，
   禁止"if 这篇论文"；任何阈值必须尺度归一化（相对 text_height/plot 宽）。
2. **能力回归门（v3_gate）**：任何改动跑全量 suite，能力项下降 >1% 阻止合并。
   （已有实战案例：结构化分割器两次接线两次回滚，见方案文档 M4 记录。）
3. **同一问题连续 2 次无实质进展 → 停手汇报**，不许深潜。
4. **LLM 边界**：除"像素→数值换算"外全环节可用（图理解/treatment 结构/系列
   语义/单位/复杂标签）；数值提取 100% 禁止 LLM。
5. **里程碑节奏**：每个 M 节点达成 → 停 → 用户人工测试 → 确认后才进下一节点。
6. 用户界面原则：双击 exe 零命令行；说人话的报错+建议操作；人工修改永远
   优先且不被自动结果覆盖。

## 七、当前进度快照（2026-10-06）

- **已交付**：M1 测试基线（基线雷达：panel 25.3%/轴 48.5%/点 28.9%/误差 18.6%）；
  M2 框架骨架（app/v3/）；M3 控制点定标+无轴救援（轴建组 48.5%→69.2%，失败案例
  A 解决）；M5 阶段一（位图轴联调：日期跨度宽词补采）；M4-2 标签网格强证据位
  （Jothi 左列回归）；图例带排除；系列 per-panel LLM 命名
- **进行中/待办**：M5 续（位图柱检测：暗通道+低饱和自适应门需分位数方案）；
  M7（LLM 语义层全量+布局判断 Provider+OCR 连读修复）；M6/M8 按节点计划
- **遗留**：p7 类别词采集失败（X 组只剩右轴垃圾数字）；F2 含图名框右下 panel；
  合成集 r3x3 档（Tier1 生成器需加 panel 标签选项）；Chaudhary 全图框非确定抖动
- **探针基线**：主路径全 PASS；pytest 213 绿

## 八、架构地图（速查）

```
app/workbench/engine.py     # 主分析链（框选→切分→轴→取点；M3 救援链挂点在
                            # x_group/y_left is None 的占位分支前）
app/v3/                     # V3 新架构：candidates(9类候选+控制点)/evidence(
                            # Provider注册+加权融合)/scale(局部尺度)/calibration(
                            # 四模型竞争)/axis_providers(标签行列一维聚类)/
                            # panel_seg(结构化分割+标签网格，强证据位接线)
app/markers/                # 矢量 marker/errorbars（'fs'带描边全认+'f'纯填充
                            # 严格判据+位置先验；碎片聚类已删——假点教训）
app/axes/  app/charts/      # 轴检测/定标模型；line/bar 解析器
app/gui/                    # 主窗/定标页/取点页（动态 treatment 列/字母X显示）
scripts/                    # 探针/合成生成器/雷达/构建
v3test/tier1/               # 519 合成例+GT+雷达基线
```

## 九、完整记忆恢复（agent-memory/）

`agent-memory/` 目录 = 原开发机 ZCode 的持久记忆快照（7 个文件：项目全史
`scientific-figure-extractor-project.md` + 用户偏好/纪律 5 篇 + 索引 MEMORY.md）。

**新机恢复步骤**：把 `agent-memory/` 里全部 `.md` 拷入 ZCode 记忆目录——
`C:\Users\<用户名>\.zcode\cli\memories\projects\<本项目新id>\memory\`
（新会话首次打开本项目后该目录自动创建），历史上下文即完整恢复。

## 十、git 注意

- 本仓库推送需代理：`git config http.proxy http://127.0.0.1:12000`（原开发机）；
  新机器按其网络环境配置
- gh 账号：oniking099
- 提交规范：中文，写明改了什么+为什么+验证结果
