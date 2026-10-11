# PROJECT_SPEC — 项目规格说明书

> 科研论文图表数据自动提取系统（ScientificFigureExtractor）
> 版本 0.1.0 · 本文档是开发与验收的权威依据

## 1. 项目目标

从科研论文 PDF / JPG / JPEG / PNG / TIFF / BMP 中自动识别并提取图表与表格中的定量数据，导出 Excel / CSV / JSON，并提供人工审核界面。目标不是 Demo，而是可长期维护、可处理不同论文图表、最终打包为 Windows EXE 的完整工程。

支持范围：折线图、柱状图、散点图、箱线图、多系列图、多子图、组合图（bar+line）、误差棒、普通表格、无边框表格、多级表头、合并单元格、跨页表格。

## 2. 核心技术原则（不可违反）

| 原则 | 说明 |
|---|---|
| 职责分离 | OCR 只识别文字+位置；OpenCV/NumPy/SciPy 做图形结构；数学模型做像素→数据映射；LLM 只做语义理解 |
| LLM 禁区 | LLM 不得直接从图片猜数据值/像素位置，不得替代 OCR、CV、坐标标定；LLM 不可用时基础功能必须完整可用 |
| 统一设备管理 | 所有模块只能经 ComputeManager 获取计算设备 |
| 通用算法 | 禁止按文件名/图号/特定坐标硬编码；禁止为通过测试写特判 |
| 数据不删除 | 异常数据只标记 WARNING/ERROR，不丢弃；识别失败保留 candidate/score/reason |
| GUI 不阻塞 | 主线程绝不执行 OCR/解析/推理/大批量写入 |
| 错误恢复 | 单页失败不停任务；单图/单表失败不影响其他；GPU 失败自动回退 CPU |

## 3. 处理流程（第七节）

```
输入文件 → 文件解析 → PDF 页面生成 → 图像预处理 → OCR → 页面区域检测
→ 图表/表格分类 → 图表类型分类 → 坐标轴检测 → 坐标刻度识别 → 坐标系建立
→ 图表元素检测 → 数据点/柱/箱线/误差棒识别 → 图例识别 → 单位识别
→ 语义解析 → 数据重建 → 数值校验 → 置信度计算 → 人工审核 → 导出
```

各阶段有明确数据结构与接口；模块不得直接修改其他模块内部状态。

## 4. 功能需求摘要

- **输入**：PDF（优先文本层/矢量线，失败才 OCR）、图片；页面含多 Figure/Table 时分别建区
- **OCR**：结果含 text/confidence/bbox(x1,y1,x2,y2)/page/rotation/line_id/block_id；支持英文、数字、小数、负数、月份、年份、单位、±/%/×/μ/°/希腊字母；标准化需上下文判断（如 O↔0）
- **坐标轴**：综合 OCR 空间关系、Hough、Edge、Morphology、Tick、Grid 确定轴线；支持无轴线/仅刻度/旋转刻度/网格线；模型拟合（Linear/Log10/Ln/Exp/Category/DateTime）用 R²/RMSE/单调性选型；≥3 刻度必须比较模型；2 刻度只用两点模型并降 confidence；残差断点→检查 broken axis
- **时间轴**：1999-03 / 1999/03 / Mar-1999 / Mar 1999 / 1999 / Jan… / Q1 / Day 1；多级时间轴（年份行+月份行）按 bbox 空间关系归属，不得当成独立数据点
- **Marker**：先由 X AxisModel 得理论 X → 局部 ROI（半径按分辨率/点距/marker 大小自适应）→ 候选评分（circularity、aspect、polygon、对称性、filled/open、颜色、面积、距理论 X 距离、邻点关系）；支持 circle/square/triangle/diamond/star/cross/plus 及 open/filled 变体；允许 line 与 errorbar 穿过 marker；禁止全图找黑点、禁止"删线找点"
- **多系列**：优先 Legend 建立 SeriesStyle（marker+line+color），无 Legend 则按形状/颜色/线型/空间连续性聚类；不确定 → Unknown Series
- **误差棒**：独立检测（垂直/水平、对称/非对称），先像素再经 AxisModel 转数据；误差类型（SD/SE/SEM/CI/95%CI/Range/IQR/Min-Max/Unknown）由 caption/footnote/正文判断，无依据必须 Unknown
- **图表类型**：line/bar/scatter/boxplot/composite/multipanel/unknown；bar+line → composite 分别解析后合并；禁止万能算法
- **箱线图**：Q1/Median/Q3/whisker/端帽/outlier
- **表格**：Table→Row→Column→Cell 结构；无边框表用 OCR 空间分布推断；合并单元格/多级表头/footnote/上标/显著性；跨页表格用 TableFingerprint（table_title、table_number、column_count、column_names、column_order、normalized_column_x_positions、header_similarity、page_number、continued_keyword）合并，去重表头，保留 page/row_bbox/source_page
- **显著性**：*/**/***/ns/a/b/c → SignificanceAnnotation 关联到数据点/柱/组
- **LLM**：只处理图表语义、Legend/Caption 解释、单位、误差类型、多级时间轴语义、复杂表头、OCR 歧义；输入必须是结构化信息（OCR 文本+CV 结果+候选结构）

## 5. 数据结构要求

- 统一数据记录（第三十四节）：source_file、page、figure_id、panel_id、table_id、chart_type、series、category、x、x_value、x_unit、y、y_unit、mean、error、error_upper、error_lower、error_type、q1、median、q3、lower、upper、outliers、significance、confidence、source_bbox、raw_value、normalized_value
- 可追溯性：任何数据值可回溯到原始文件、页码、Figure/Table、Panel、Series、bbox、marker/bar、坐标轴刻度、AxisModel、映射过程
- 置信度：OCR/Axis/Marker/Mapping/Errorbar/Semantic/Final 分级；低于阈值进入人工审核

## 6. 非功能需求

- **并行**：页面/文件/独立区域并行；CPU worker 按核数自动算；GPU batch 按显存定并支持 OOM 自动降；不重复创建模型实例；GUI 用后台任务机制
- **缓存**：file_hash、page_hash、model_version、algorithm_version、config_hash 任一变化即失效
- **日志**：时间、task_id、文件、页面、模块、耗时、CPU/GPU、warning、error、exception（完整 stack trace）
- **任务状态**：WAITING/LOADING/PREPROCESSING/OCR/DETECTING/CLASSIFYING/CALIBRATING/PARSING/RECONSTRUCTING/VALIDATING/REVIEW/COMPLETED/FAILED/CANCELLED；GUI 显示状态与进度
- **Debug Overlay**：OCR 框/坐标轴/tick/plot_bbox/marker/line/errorbar/bar/box/legend/table cells/数据值；可保存图片；开发与发布版均保留
- **工作目录**：task/{input,pages,ocr,regions,axes,charts,tables,reconstructed,debug,final,logs}

## 7. 技术栈

Python 3.11 · PySide6 · PyMuPDF · OpenCV/NumPy/SciPy/Pillow · PaddleOCR+PaddlePaddle · PyTorch · Pandas/OpenPyXL · OpenAI 兼容 API（LLM，可选）· PyInstaller（onedir）

## 8. 验收标准（第五十二节）

可运行的 Windows EXE，具备全部功能：输入、OCR、坐标识别（Linear/Log/Date/Category）、五类图表、多 Panel、组合图、Marker/Errorbar/Legend、单位、误差类型、显著性、普通/跨页表格、LLM 可选语义、自动验证、Confidence、人工审核、Debug Overlay、三格式导出、缓存、日志、GPU 自动检测与加速、CPU fallback、CPU/GPU 并行、完整测试。所有数字可追溯到原始位置与计算过程。
