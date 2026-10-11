# ALGORITHM_SPEC — 核心算法规格

> Phase 4-9 算法的权威设计；实现不得静默简化，无法按规格实现时必须先记录原因与替代方案。

## 1. 页面区域检测（Phase 3）

1. PyMuPDF 取文本块/图片块/绘图对象布局 + OCR 文字框两类证据
2. Caption 锚定：正则 `^(Figure|Fig\.?|Table)\s*S?\d+` 命中后，caption 与图体按"caption 上/下方最近的大空白区"配对
3. Figure/Table 区域候选：非正文文本密度低的连续区域 + 矢量图形聚集区 + 栅格图块
4. 过滤页眉（页面顶部 ~5%且横向跨页宽）、页脚/页码（底部 ~5%）、正文（高文本密度+行距规律）
5. 输出 `Region(kind, bbox, confidence, evidence[])`；证据冲突时保留候选并降置信度

## 2. 坐标轴检测（Phase 4）

综合证据（加权投票，不依赖单一线条）：
- OCR 文字行/列对齐（刻度标签的等间距排列）
- Hough Lines（长横/竖线）
- Edge + Morphology（轴线闭合膨胀）
- Tick Mark（轴线旁短小线段簇）
- Grid Line（平行细线族）

输出 plot_bbox、x_axis、y_axis。必须覆盖：完整轴 / 部分轴 / 无轴线有刻度 / 有无网格 / 旋转刻度 / 多级时间轴 / 分类轴。

## 3. 刻度识别与 X 轴语义（Phase 4）

候选刻度：OCR 结果按与 X 轴的空间关系（垂直邻近 + 排除 plot 内部）筛选。每个候选：raw_text、normalized_text、bbox、center、semantic_value、confidence。

语义解析顺序（dates.py 正则族）：
`1999-03` `1999/03` `Mar-1999` `Mar 1999` `1999` `Jan` `March` `Q1` `Day 1` → 日期/数值/类别三选一。

**多级时间轴**：年份行与月份行按 bbox 分层聚类（y 中心两簇），每个月份挂到左侧最近年份（或同行继承），组合成完整日期；禁止拆成独立数据点。

## 4. 坐标模型拟合（Phase 4）——数学拟合，禁止"看起来均匀"式判断

设刻度 (pixel_i, value_i)，候选模型：

| 模型 | 方程 | 约束 |
|---|---|---|
| Linear | value = a·pixel + b | 无 |
| Log10 | log10(value) = a·pixel + b | value>0 |
| Ln | ln(value) = a·pixel + b | value>0 |
| Exponential | ln(value) = a·pixel + b（a 与 Log10 区分底数语义） | value>0 |
| Category | 类别索引 = 等距序数 ↔ pixel 线性 | 刻度为非数值文本 |
| DateTime | timestamp = a·pixel + b | 语义值可转时间戳 |

- ≥3 可靠刻度：最小二乘拟合全部候选，比较 R²、RMSE（相对值域归一）、normalized error、monotonicity（符号一致性）；残差最小且满足约束者胜出；分差不显著（ΔRMSE<ε）时选简单模型
- 2 刻度：仅用两点可解模型（Linear/Log10/DateTime），confidence 上限 0.7
- 残差呈分段结构 → broken axis 检测：分段拟合，两段参数+断点位置入 AxisModel
- AxisModel 字段：axis_type、transform、parameters、ticks、fit_error{r2, rmse, monotonicity}、confidence

**Y 轴方向**：图像 y 向下、数据 y 向上。映射统一 `data = f(pixel)`，f 由拟合参数包含符号，禁止直接把 pixel_y 当 data_y。

## 5. 折线图 Marker 识别（Phase 5）——ROI + 评分，禁止全图找黑点/删线找点

流程：
1. X AxisModel → 每个 X 类别/刻度的理论 pixel_x
2. ROI：radius = clamp(k · min_point_gap/2, min=marker_size·1.5, max=自适应上限)；k、上限由分辨率与局部密度（ROI 内边缘密度）调整
3. ROI 内候选：contour + 几何评分

评分维度（加权和 0-1）：circularity(4πA/P²)、aspect ratio≈1、polygon approximation 顶点数（circle→∞/平滑、triangle=3、square/diamond=4、star>8、cross/plus 凹形）、双轴对称性、filled/open（内孔 vs 实心）、颜色（HSV 聚类与 Legend SeriesStyle 匹配）、面积与尺寸一致性、|center.x − theoretical_x|/radius、与相邻点关系（等距/单调趋势）。
- line 穿过 marker / errorbar 穿过 marker：候选阶段不删除线；评分时线像素是"背景先验"（细长低曲率结构降权），不做物理删除
- marker 中心：轮廓矩心（Hu moments 一阶）；空心 marker 用外轮廓
- 输出：marker_bbox、marker_center、marker_shape、marker_style、marker_color、confidence、candidates[]（全部候选+score+reason）

**多系列**：Legend 优先（marker+line_style+color → SeriesStyle 匹配）；无 Legend 按颜色/形状/线型聚类 + 空间连续性（同一系列相邻点距离约束）；不可判定 → "Unknown Series"。

## 6. 误差棒（Phase 5）

独立检测：在 marker/bar 的局部 ROI 内找垂直/水平细长线段（LSD 或 Hough），端帽（短横线）加分；与 marker center 对齐分组。
像素 → AxisModel → data：中心 y_c，上端 y_u，下端 y_d → mean=f(y_c)，upper=f(y_u)−mean，lower=mean−f(y_d)；|upper−lower|/mean<ε 判对称（error=均值），否则 error_upper/error_lower。误差类型仅由语义证据（caption/footnote/方法段正则：mean ± SD / SEM / 95% CI …）决定，无证据=Unknown。

## 7. 柱状图 / 散点图 / 箱线图（Phase 6）

- **Bar**：plot_bbox 内矩形检测（填充色一致性 + 底部对齐 x 轴基线）；Grouped 按 x 中心距离聚类分组；Stacked 识别色块边界栈；误差棒独立通道；排除 legend/网格/文字（面积、位置、颜色先验）
- **Scatter**：marker 检测同 §5 但无理论 X 锚，全 plot_bbox 内聚类；回归线（细长结构）不得计为点
- **Boxplot**：每组 x 邻域内识别箱体（矩形）、中位线（箱内横线）、whisker（箱外细线）、端帽、离群点（whisker 外孤立 marker）→ Q1/median/Q3/lower/upper/outliers

## 8. 多 Panel / 组合图（Phase 7）

- Panel：`(a)(b)(c)` 标签检测（OCR）+ 图区空白切割；每 panel 独立全流程（独立 OCR 区域子集、独立 AxisModel）
- Composite（bar+line）：图层分离（颜色聚类 + 结构类型）；分别走 Bar/Line parser；统一坐标系合并，figure_id/panel_id 贯穿

## 9. 表格（Phase 8-9）

- PDF 优先矢量线 + 文本层：横竖线交点 → cell 网格；文本落格
- 无边框表：OCR 文字 x/y 双向投影聚类 → 列切分/行切分；对齐方式推断
- Cell：row、column、bbox、text、confidence；合并单元格（跨网格空格）；多级表头（多行表头递归合并）；footnote（表体下方小字/上标符号）与显著性符号(*,†,a,b)不入数据
- **跨页合并**：TableFingerprint = {table_title, table_number, column_count, column_names, column_order, normalized_column_x_positions, header_similarity, page_number, continued_keyword}；"Table 1 (continued)" 等关键词直接命中；无关键词时综合表号一致 + 列结构相似度（列名集合 + 归一化列位置距离）+ 页面相邻 → 同表判定；合并时删除重复表头行；保留 page、row_bbox、source_page

## 10. 数据重建与校验（Phase 11）

- CoordinateMapper：pixel ↔ data（AxisModel 驱动）
- ValueReconstructor：marker/bar/box/errorbar + AxisModel → 统一 DataRecord（含 raw_value 与 normalized_value）
- Validator / AnomalyDetector 检查：X 重复、X 顺序异常、Y 超轴范围、marker 偏离理论 X、errorbar 异常长、series 异常点、表格列数变化、跨页表头不一致、OCR 异常字符、映射残差异常 → 标记 WARNING/ERROR（不删除）

## 11. 置信度合成（Phase 11）

final_confidence = w1·ocr + w2·axis + w3·marker + w4·mapping + w5·errorbar + w6·semantic（权重随记录类型缺省通道重归一）；低于 review.low_confidence_threshold(默认0.6) → 进入人工审核队列。

## 12. 合成测试数据生成器（Phase 15）

matplotlib 生成可控变量组合：分辨率(72-600dpi)、字体、marker 类型、线型、误差棒、噪声、颜色、坐标类型(Linear/Log/Date/Category)、多 Panel、图表类型全谱。每图存 Ground Truth JSON；指标：X/Y/error 数值误差、marker 检测准确率、OCR 准确率、表格识别准确率。
