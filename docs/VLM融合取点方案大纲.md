# VLM 融合取点方案大纲（供新窗口完善）

> 2026-10-14 定稿方向：VLM 从"精度的来源"改为"候选的来源+质检员"，精度由 CV 几何保证。
> 铁律精确化：VLM 不得直接产出最终数值；VLM 可产出候选像素位置，但必须经 CV 墨点质心吸附才成为数据点像素，且携带 `LLM_PROPOSED` 徽标进低置信复核。

## 一、两条路径总览

```
┌─ A 路径（确定性取点成功时）─┐    ┌─ B 路径（确定性取点失败时）─┐
│  矢量/CV 取点（不动）        │    │  VLM 视觉提点（粗位置）      │
│  ↓                           │    │  ↓                           │
│  渲染叠加图（点+编号圆圈）   │    │  CV ROI 吸附（亚像素质心）  │
│  ↓                           │    │  ↓                           │
│  VLM 验证（异构模型）        │    │  渲染叠加图 → 异构 VLM 验证 │
│  ↓                           │    │  ↓                           │
│  可疑点打 REVIEW 徽标        │    │  三结局：质心=点/AMBIGUOUS/丢弃│
└──────────────────────────────┘    └──────────────────────────────┘
```

## 二、Phase 0：原型门（半天，硬前置——不测不建）

**用真 Key（deepseek-flash）实测三个问题，全过才进 Phase 1**：

| # | 实验内容 | 材料 | 验收线 |
|---|---|---|---|
| P0-1 | DeepSeek 图片输入的指点精度 | Jothi p13 位图裁条（12 根柱、CV 取 8 根）→ 问 VLM 每个数据标记的归一化坐标 | 误差 ≤8% 图宽；>8% 则 B 路径换专用指点模型（Florence-2/Molmo） |
| P0-2 | 叠加图验证有效性 | Alonso Fig2 已知 6 假点坐标（存档有）+ 正确点混合 → 问 VLM 哪些圆圈不在数据上 | 假点捕获 ≥80%、好点误标 ≤20% |
| P0-3 | JSON 坐标输出稳定性 | 多轮调用看输出截断/格式漂移 | 可解析率 ≥90%（分批 8 点/请求兜底） |

## 三、Phase 1：A 路径——确定性取点 + VLM 验证（1 天）

### 3.1 多模态消息扩展
- **复用**：`app/semantics/llm_resolver.py` 的 `_chat` 方法
- **改动**：加 `image_content` 参数 → OpenAI 格式 `content: [{type:"image_url"}, {type:"text"}]`
- 不新建类，在现有方法上加分支

### 3.2 渲染叠加图
- **复用**：`app/debug/overlay_renderer.py`（已有叠加渲染）或新建 `app/vlm/overlay.py`
- **输入**：分析图 + DataPoint 列表 → 每点画编号圆圈（cv2.circle + putText）
- **输出**：PNG bytes（base64 后嵌消息）

### 3.3 验证任务
- **复用**：`app/semantics/semantic_layer.py` 的 `@semantic_task` 注册
- 新任务 `vlm_point_verify`：输入叠加图 → 输出 `{suspects: [编号], reason}`（纯语义无数值）
- **复用**：`SemanticReport` 差异报告 + `semantic_warning` 失败可见

### 3.4 后台接线
- **复用**：`app/gui/workbench_window.py` 的 `_start_bg_semantics` 后台线程（206s 冻结事故修复后的架构）
- 分析完成后：panel 有点 → 自动跑叠加验证 → 可疑点打 `VLM_SUSPECT` 到 `DataPoint.extra`
- **复用**：`app/gui/widgets/problem_center.py` 显示"VLM 验证发现 N 个可疑点"

### 3.5 验收
- 构造假点样本（历史 bug 复现）：注入 3 个已知假点 → VLM 捕获 ≥2 个
- 正常图：好点误标率 ≤20%
- 全量 pytest + 探针零回归

## 四、Phase 2：B 路径——VLM 提点 + CV 吸附（1 天）

### 4.1 视觉提点任务
- **复用**：`semantic_layer.py` 注册 + `_chat` 多模态扩展（Phase 1 已做）
- 新任务 `vlm_point_propose`：输入分析图裁条 → 输出 `{points: [{x: 0~1, y: 0~1}]}` 归一化坐标
- **注意**：输出白名单需含坐标字段——这是铁律精确化的落点，加 `is_coordinate=True` 标记区分

### 4.2 CV ROI 吸附
- **复用**：`app/markers/marker_detector.py` 的 `non_background_mask` + 连通域质心逻辑
- 新函数 `snap_to_ink(image, x, y, radius)` → 在 (x±4% 宽, y±4% 高) ROI 内找最大墨点 → 返回质心或 None
- 三结局：单墨点=吸附成功 / 多墨点=取最近+AMBIGUOUS / 零墨点=丢弃（幻觉保险丝）

### 4.3 后台编排
- **复用**：`_start_bg_semantics` 的后台线程架构
- 分支逻辑：panel 0 点 → 触发 B 路径（提点→吸附→验证→刷新 UI）
- **复用**：`_on_bg_semantics_ready` 信号回 GUI 刷新

### 4.4 触发条件（防滥用）
- 仅当：panel.series 全空（确定性全灭）且图型为 scatter/marker_line（非柱非线）
- 柱图不走 B 路径（柱有更好的 CV 路径）；密集散点（>30 点）不走（VLM 漏点严重）

### 4.5 验收
- Jothi p13 左上位图（12 柱 CV 取 8 根）→ B 路径补到 ≥10 根
- 合成集 scatter 档 point_recall 提升 ≥5pt
- 零幻觉：所有 VLM 提点经 CV 吸附后都有墨点质心支撑（零墨丢弃率有日志）

## 五、Phase 3：异构双模型验证（半天）

### 5.1 验证模型配置
- **复用**：`app/core/config_manager.py` 的 `save_user_section` + `user.yaml` 多段
- 新增 `llm_verify:` 段（base_url/api_key/model），GUI 设置页加第二个 Key 输入框
- 推荐验证模型：GLM-4.5V（**免费**）——与 DeepSeek（取点侧）异构

### 5.2 双模型调用
- **复用**：`LLMResolver` 实例化两次（取点 resolver + 验证 resolver）
- **复用**：`LLMAudit` 审计（分别记录 used_for="vlm_propose"/"vlm_verify"）

### 5.3 交叉验证逻辑
- 取点模型（DeepSeek）出的点 → 叠加图 → 验证模型（GLM-4.5V）审
- 双模型一致说 OK → 正常置信；验证模型说可疑 → 打 REVIEW；两个都说可疑 → 强标
- 同模型自验禁止（相关性错误——用户方案的核心洞察）

## 六、代码复用清单（新窗口对照用）

| 现有资产 | 文件 | 复用方式 |
|---|---|---|
| LLM 调用底座（含推理模型 max_tokens=4096） | `app/semantics/llm_resolver.py` | `_chat` 加 image_content 参数 |
| 语义任务注册+数值禁区+差异报告 | `app/semantics/semantic_layer.py` | `@semantic_task` 注册新任务 |
| 后台编排（零阻塞+用户手改保护） | `app/gui/workbench_window.py` `_start_bg_semantics` | 扩展分支逻辑 |
| 失败可见+问题中心 | `app/gui/widgets/problem_center.py` | 新警告码 VLM_SUSPECT/VLM_PROPOSED |
| marker 质心计算 | `app/markers/marker_detector.py` | 抽出 `snap_to_ink` 函数 |
| 叠加渲染 | `app/debug/overlay_renderer.py` | 扩展编号圆圈模式 |
| LLM 审计（每次调用留痕） | `app/workbench/llm_audit.py` | 双 resolver 分别审计 |
| 厂商预设（六家含免费 GLM） | `app/semantics/llm_providers.py` | 验证侧选 GLM-4.5V |
| 配置持久化 | `app/core/config_manager.py` | 新增 `llm_verify:` 段 |
| 设置对话框 | `app/gui/dialogs/llm_settings_dialog.py` | 加第二个 Key 输入框 |
| 数据点徽标系统 | `app/workbench/models.py` DataPoint.extra | 新 key: `vlm_proposed`/`vlm_suspect` |

## 七、不做的事（明确边界）

- ❌ LangGraph / 多 agent 框架——瓶颈是精度不是编排
- ❌ VLM 直接输出最终数值——铁律精确化后仍禁止
- ❌ 柱图走 B 路径——柱有更好的 CV 路径
- ❌ 密集散点（>30 点）走 B 路径——VLM 漏点
- ❌ 取点+验证用同一模型——相关性错误

## 八、新窗口开工时的上下文恢复

```bash
# 读记忆（含全部历史决策与教训）
# C:\Users\28308\.zcode\cli\memories\projects\acp-1438ca6f1c2dbeab\memory\

# 读项目入口文档
D:\project\ACP\AGENTS.md

# Phase 0 原型门靶子文献
D:\project\ACP\数据汇总20250606\20250508-6 Jothi et al.2024\  # 位图 12 柱
D:\project\ACP\数据汇总20250606\2025-1 Alonso et al.2014\     # 已知假点坐标存档

# LLM 连通测试
.venv/Scripts/python.exe scripts/llm_ping.py

# 回归四件套（改动后必跑）
.venv/Scripts/python.exe scripts/acceptance_probes.py
QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest tests/ -q --tb=no
.venv/Scripts/python.exe scripts/v3_radar.py v3test/tier1 --tag <名>
.venv/Scripts/python.exe scripts/probe_bhatia.py --with-filter
```
