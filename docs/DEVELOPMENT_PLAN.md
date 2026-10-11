# DEVELOPMENT_PLAN — 开发计划

> 16 个 Phase 严格串行；每 Phase 测试通过才进入下一 Phase（第四十九节）。

## 状态总览

| Phase | 内容 | 状态 | 测试基线 |
|---|---|---|---|
| 1 | 骨架 / GUI / 配置 / 日志 / ComputeManager / TaskManager / GPU 检测 / CPU fallback | ✅ 完成 | 37 unit + 1 GUI smoke |
| 2 | PDF/图片输入、页面拆分、图像预处理、OCR、OCR JSON、双击启动器 | ✅ 完成 | 45 新增（含真实 PaddleOCR 集成） |
| 3 | Figure/Table/Caption/区域检测 | ✅ 完成 | 7 unit（含一页多图/页眉页脚过滤/无边框推断） |
| 4 | 坐标轴全套（模型拟合选型/broken axis/时间轴） | ✅ 完成 | 10 unit + 2 真实 OCR 端到端（误差≤2%） |
| 5 | 折线图全链路（ROI marker/多系列图例/误差棒数值） | ✅ 完成 | 5 集成（12/12 点、误差值≤5%） |
| 6 | Bar（grouped/stacked）/Scatter/Boxplot | ✅ 完成 | 5 集成（箱线离群点为已知限制） |
| 7 | Multi-panel（空白切割+独立轴）、Composite（柱色抑制分层） | ✅ 完成 | 2 集成 |
| 8 | 表格四模块（网格/无边框/多级表头/合并/扫描 OCR） | ✅ 完成 | 4 集成 |
| 9 | TableFingerprint + 跨页合并去重表头 | ✅ 完成 | 7 unit |
| 10 | 语义五模块（LLM 可选、禁用即降级） | ✅ 完成 | 15 unit（含 mock LLM） |
| 11 | Validator/AnomalyDetector（MAD 稳健离群）/Confidence | ✅ 完成 | 9 unit |
| 12 | 三联审核视图 + 修正留痕（original/corrected/reason） | ✅ 完成 | 5 unit + 窗口冒烟 |
| 13 | 三格式导出（低置信度高亮/表格 sheet/校验 sheet） | ✅ 完成 | 5 unit |
| 14 | OCR 磁盘缓存（五要素 key）+ 页面级并行 + 引擎锁 | ✅ 完成 | 4 unit + 端到端复跑 |
| 15 | 合成矩阵 + 真实论文回归（22 页/19 页论文全流程通过） | ✅ 完成 | 真实 PDF：7 图/209 记录/0 失败 |
| 16 | onedir EXE + 双击启动器 | ✅ 完成 | dist + 启动.exe 实测 |

## Phase 1（已完成，2026-10-04）

交付：
- `app/main.py`（GUI 入口 + `--check-env` 自检）、`app/gui/main_window.py`（设备面板/任务表/日志/进度，TaskBridge 跨线程）
- `app/core/`：exceptions（AppError 体系）、logger（contextvars 上下文 + 滚动文件 + stage_timer）、config_manager（深合并 + config_hash）、compute_manager（探测/回退/OOM 恢复/batch 建议）、task_manager（14 态状态机 + 工作目录布局 + 取消 + 失败隔离）、pipeline（Phase1 输入校验 + manifest）、context（AppContext 容器）
- `app/models/schemas.py`（BBox/Point/ConfidenceLevel）、`app/utils/geometry.py`
- 31 个包骨架、config/default.yaml、requirements*.txt、README、pytest.ini、scripts/build_exe.py、五份 docs
- 测试：tests/unit 37 通过；tests/integration GUI offscreen smoke 1 通过

退出标准（均已满足）：GPU 模式无 GPU → 回退 CPU + 界面提示；Auto 无 GPU 正常 CPU；配置/日志/任务状态机有单测覆盖；GUI 主线程零耗时任务。

## Phase 2（已完成，2026-10-04）

交付：
- **双击启动器**：`launcher/bootstrap.py` → 打包为根目录 `启动.exe`（onefile 8.5MB，仅标准库）。双击自动：定位 conda（常见路径+PATH）→ 检查/创建 sfe 环境（Python 3.11）→ 依赖指纹检查/自动安装（`.deps_stamp`）→ 启动 GUI。`--check` 子命令自检。依赖要求：requirements 变化后下次双击自动补装。
- **io**：`pdf_loader.py`（PyMuPDF 页拆分、目标 DPI 渲染、超大页自动降 dpi、文本层→像素坐标转换、is_scanned 判定）；`image_loader.py`（PNG/JPG/BMP/TIFF 多帧、EXIF 方向、DPI 元数据）
- **preprocessing**：`image_preprocessor.py`（编排+操作记录可追溯）、`resolution.py`（低 dpi 放大/超大图降采样）、`denoise.py`（中值差噪声检测+修复）、`deskew.py`（Hough 倾斜检测 0.3°-10° 自动纠偏）
- **ocr**：`ocr_engine.py`（PaddleOCR 2.8.1 封装：懒加载单实例、ComputeManager 设备下发、OOM→CPU 引擎重建、缺 paddle → NullOCREngine 降级）；`ocr_result.py`（第九节七字段结构+JSON 序列化+行/块空间分组）；`text_normalizer.py`（上下文感知标准化：O↔0/l→1/±/μ/°/×/全角）
- **pipeline v2**：LOADING→PREPROCESSING→OCR；页面图+meta JSON 落盘 task/pages/，OCR JSON 落盘 task/ocr/；原生页走 PDF 文本层（第二十九节，confidence=1.0），扫描页走引擎
- 依赖：paddleocr 2.8.1 + paddlepaddle 2.6.2（CPU）实测配对可用；opencv 固定 4.11；torch 延至 Phase 5

退出标准（均已满足）：PDF/图片端到端产出页面图+OCR JSON；真实 PaddleOCR 集成测试通过（合成扫描页识别 conf>0.8）；引擎不可用时降级不失败；83/83 全部通过。

## Phase 3（下一步）：区域检测

`detection/` 五模块；PDF 布局证据 + OCR 证据融合；页眉页脚过滤；Region JSON 落盘；GUI preview 面板显示区域。
退出标准：合成多图页 fixture 检出全部 Figure/Table/Caption；papers/ 真实 PDF 抽检。

## Phase 4：坐标轴与标定

`axes/` 六模块；六模型拟合选型；多级时间轴；broken axis；AxisModel JSON；`reconstruction/coordinate_mapper.py` 像素↔数据。
退出标准：ALGORITHM_SPEC §4 全部场景单测通过（≥3 刻度模型比较、2 刻度降置信、log/date/category/broken 各 fixture）。

## Phase 5：折线图全链路

`markers/ lines/ legends/ errorbars/ charts/line_chart_parser.py`；ROI 自适应；候选评分；多系列；误差棒对称/非对称；重建含置信度。
退出标准：合成多系列+误差棒折线图 X/Y/error 误差 ≤2%（数值型），marker 检测率 ≥95%。

## Phase 6-9、10-13：见上表，逐 Phase 同格式补充细节。

## Phase 14：性能与缓存

页面/区域级并行；OCR batch 实测调优；缓存五要素 key + 失效；性能回归（大 PDF 基线）。

## Phase 15：测试完备

合成数据生成器（ALGORITHM_SPEC §12）+ 第四十三节全场景矩阵 + regression 数据集（papers/ 真实样本 + 合成基线）。

## Phase 16：打包

onedir EXE；首次启动自检；dist 目录结构符合第五十一节；干净机器（无 Python/GPU）冒烟。

## 风险与对策

| 风险 | 对策 |
|---|---|
| PaddleOCR Win/Py3.11 GPU 版安装困难 | 先 CPU 版跑通（Phase 2），GPU paddle 可选；torch CUDA 独立验证 |
| 真实论文图表长尾 | 候选机制 + 人工审核兜底；regression 集持续积累 |
| EXE 体积过大 | onedir + 依赖裁剪（--exclude 非必需模块）|
| LLM API 不稳定 | LLM 全部可选；超时/重试/降级到规则 |

## 交付时已知限制（诚实记录）

| 限制 | 影响 | 计划 |
|---|---|---|
| 箱线图离群点：与须帽间距 <5px 时未检出（tests 显式 skip 并注明） | 极端压缩坐标下的箱线图少检离群点 | 行剖面加入尺度自适应间隙阈值 |
| GPU 加速未启用（sfe 环境为 paddlepaddle CPU 版；torch 未安装） | OCR 为 CPU 推理（合成图约 0.5-1s/页） | 装 paddlepaddle-gpu 2.6.2 后 ComputeManager 自动启用（无需改代码） |
| LLM 语义解析默认关闭（llm.enabled=false） | 误差类型/单位仅用规则引擎判断 | config/user.yaml 配置 base_url/api_key/model 后启用 |
| 纯黑/白图例色块无法配对系列名（灰度判据排除） | 该类系列名为 Series N | 人工审核界面改名（全程留痕） |
