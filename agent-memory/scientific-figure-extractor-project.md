---
name: scientific-figure-extractor-project
description: ACP 科研论文图表数据提取软件（ScientificFigureExtractor）的项目状态、环境、架构与调试经验
metadata:
  node_type: memory
  type: project
  originSessionId: sess_c8f66511-f092-4b3e-881b-baa4b990694c
---

用户主项目 `G:\project\ACP`（臭氧-光合科研数据 + `数据汇总20250606/` 76 篇真实 PDF）下开发 ScientificFigureExtractor（`G:\project\ACP\ScientificFigureExtractor`）。2026-10-05 第五轮攻坚后：**212 测试通过 + 1 跳过**，Alonso Fig5 验收达成（4 panel × 21 点全中，数值误差 ≤0.2）。

- 运行环境：conda env `sfe`（Python 3.11.17，`D:\anaconda3\envs\sfe\python.exe`），paddleocr 2.8.1 + **paddlepaddle-gpu 2.6.2（已装 GPU 版）** + nvidia-cudnn-cu11 8.9.4/cublas/cufft/curand pip 包，opencv 固定 4.11（勿升）。**GPU 已启用**（RTX 4060 8GB，paddle-cuda）
- Windows paddle-gpu DLL 坑：`os.add_dll_directory` 对 paddle dynload **无效**，必须把 `site-packages/nvidia/*/bin` 前置注入 `os.environ["PATH"]`（`ocr_engine._ensure_nvidia_dlls`）
- 交付：① 根目录 `启动.exe`（bootstrap：找 conda/建环境/指纹装依赖/启动）；② `dist/ScientificFigureExtractor/`（**2.2GB onedir 含 GPU 库**，`scripts/build_exe.py` 重打）；改代码后 dist 需重打、启动器不用
- 架构：`app/workbench/`（models 层次模型+六坐标变换 / recalc 局部重算 / engine 工作流引擎 / project_store 持久化 / llm_audit）；`app/gui/workbench_window.py` 默认主窗（10 步流程条**可点击跳转**），`--batch` 旧批量模式；`app/io/document.py`；`app/cli.py`
- **【第 5 轮核心突破】矢量优先路径**（`app/markers/vector_markers.py` + `engine._try_vector_markers`）：矢量 PDF 里数据 marker=`fs`(填充+描边)或 `f+curve`(纯填充圆)，误差棒帽=`f+re`(纯填充矩形)——drawing 层面天然可分，**精确确定**，Alonso Fig5 因此 21/21 全中。`engine._pdf_text_items` 用 `get_text('words')` 的**精确文本层替换 OCR items**（OCR 近似位置+连写月字母拆分漂移是"时好时坏"根因）；`_ordinalize_month_sequence` 解决跨年月字母循环值压塌线性拟合（J..D..J → 1..21 序数）
- **Page_no 是 1-based**（`doc[page_no-1]`）——fitz 探针 0-based 与引擎 1-based 混用曾整轮调试错页
- CV marker 检测调参沉淀（`marker_detector.detect_in_roi`）：双档腐蚀并集（2 档实心+1 档空心）+ 去重；aspect [0.45,1.65] 杀虚线短划；bbox 填充率 ≥0.45 杀对角线残段；暗度比 <0.15 杀浅填充；`_split_vertical_stack` 行密度谷切分误差棒茎粘连的同列 marker；max_candidates 6→12（窄 ROI 会被排序截尾）；`line_chart_parser` 条带兜底扫描（数据点常在刻度之间，横向门限会漏）+ 尺寸复检必须带 near/score 门限（盲取 candidates[0] 造垃圾）+ 图例框向左扩 2.5×宽度（检测器只圈文字，glyph 在左侧）+ OCR 文本重叠过滤（显著性星号*）
- **LLM 语义增强已后台线程化**（`WorkbenchWindow._llm_semantics_ready` Signal；用户配 deepseek-reasoner 单次可跑数分钟，同步调用曾冻结 UI 5 分钟+）；resolver 默认 timeout 20s
- GUI 隐蔽 bug：`Qt.ItemFlag.ItemIsMovable` **不存在**（正确 `QGraphicsItem.GraphicsItemFlag.ItemIsMovable`）——取点页高亮环因此从未生效过，异常被 Qt 信号处理器吞掉
- 多文献模拟测试：`scripts/sim_multi_doc_test.py`（drawing 聚类分图模拟用户框选+矢量 marker 数作真值代理）→ `docs/EXE模拟测试报告-20261005.md` + `docs/sim-test-records-*.json`
- PyMuPDF 坑：零宽/零高 Rect 的 `is_empty=True`（恰是纯线条，不能据此跳过）；`get_pixmap(dpi=)` 要 int
- 用户实测修复的关键经验：**系统代理 http_proxy 指向失效端口（7890）→ LLM 必用 `session.trust_env=False`** + 可配 `llm.proxy`；**300DPI crop 实线 ~6px，固定腐蚀断不开 → set_resolution_scale 按图宽/960 自适应**；LLM 400 根因是部分网关必填 `max_tokens`
- **通用坑（未修，列入批次1）**：PDF 文本层用 Unicode 负号 '−'(U+2212)，`float('−0.01')` 失败——所有含负数刻度的图数值解析漏读，须统一归一化

## V1 快照与下轮方案（2026-10-05 第六轮定稿+只读验证完成，产品代码零改动）

- **版本基线**：`G:\project\ACP\版本备份\ScientificFigureExtractor_V1`（robocopy /MIR 排除 dist/build/.pytest_tmp/__pycache__/logs，11MB 源码；已 diff 核验 app/ 与当前逐字节一致）。Git Bash 调 robocopy 必须 `MSYS2_ARG_CONV_EXCL="*"`（否则 /MIR 被转义成路径 rc=16）
- 方案总文档：`docs/下轮方案-20261005.md`（P1-P5+E1-E3 全部含验证证据与最终批次表）
- **P1 re_extract 四缺陷（已实证修正诊断，探针 scripts/probe_reextract_fix.py）**：①重取不走矢量路径（主因：左列 panel 重取 25/26 点含 8-12 垃圾，偏差至 7.55——用户"重取几乎全错"主因）；②坐标不一致（右列 panel"理论 X 少于 2 个"解析空转）；③0 点静默保留旧数据（`if any(points)` 才替换——掩盖失败）；④`dominant_color(roi, seg)` 形状不匹配 IndexError（_split_vertical_stack 段是子数组）。修法=共享 `_parse_panel_points`（矢量优先/局部克隆刻度/统一偏移回全局/0 点明确提示）。**教训：自洽检验（value=模型(pixel)）测不出"局部像素存入+全局模型重算"类同向错误，须对照独立真值**
- **P2 值吸附联动（已验证数学可行）**：`AxisModel.value_to_pixel` 已存在（连断轴 segments 都支持）；线性往返 <1e-6、对数相对 <1e-4、吸附后一次再拟合收敛差 0.00px
- **P3 3×3 共享轴网格（Chaudhary p9，实验证实）**：连续网格（行边界横线 y=63/181/300/418 各仅跨单列宽、无空白谷；X=6 品种类别轴只在底行下方；Y 每行自己 顶0-1.2/中0-12/底0-20）。实验（`scripts/probe_grid_inheritance.py`）：1622 marker 切行顶663/中400/底559 **零混淆**；中排用"底行同列 X 像素+本行 Y"换算 140/143/117 点、品种梯度单调合理。Lyu p5 也是共享轴网格（X 只标底行 y=523），同机制 36/36 点落界内复验通过。用户曾误以为"XY 定标一套全局共用"，实际架构本就每 panel 一套 AxisGroup
- **P4 柱图（诊断修正）**：Alonso p7 的 X 实为**类别轴**（WW/DS/MDS 处理组，'1999/2000' 是图内注记、月份字母不在文本层），真病灶=**类别标签被 _infer_month_letters 劫持**（M/D/S→May/Dec/Sep）；Y 定标本就正常（0-14 8 刻度实测）。修=月份推断加门禁（≥5 字母且合法月序）+类别轴直通柱图；双层时间轴喂料保留给其他文献
- **P5 无框线（Lyu p5，数值实验通过）**：无轴线无刻度短线，只有文字标签+纯填充 marker。标签边推断（右对齐数字列右缘+6pt=轴位、词中心=刻度像素）+marker 云包络交叉验证；36/36 点落界内
- **E1 误差提取（矢量三签名实证）**：茎=细竖线 w≤1.5pt h≥4pt 或窄长 stroke 框 w≤5pt h≥12pt（Chaudhary 4×13~4×108pt，y0/y1 即上下端）；帽=2-6pt×≤1.5pt 矩形；**显著性符号=f 型 'llll' 矢量字形+OCR '*','**','ns' 词**（Alonso p5 实测 0 根误差棒、此前误当帽的全是星号字形）。DataPoint error/error_upper/lower 字段+recalc 链路已存在；CV 路径需虚线茎游程合并（间隙≤3px）
- **E2 Excel 用户格式（78 xlsx schema 已逐格锁定）**：Sheet1 布局=A1 图名（"A & Gs from Fig2"）→空2行→r4 表头 `[n(leaves)|treatment|treatment|<x变量>|<指标1名+单位>|<指标1>-sd|<指标2>|<指标2>-sd]`→数据行（treatment 组只写首行）。互洽发现：Alonso 人工 xlsx 取自 **Fig2**（有误差棒的图）故有 A-sd，Fig5 实测无误差棒。留空项：n(leaves) 图上无→人工填；x 列输出文本格式防 Excel 日期错乱（人工文件里 1999-05 被转成 1992-02）
- **E3 LLM（为什么"没起作用"诚实结论）**：已接线 3 点（定标兜底/误差类型/单位）全是可选增强且输出藏 point.extra 界面不可见——用户感知强的用途（系列命名/图题/表头/显著性）从未实现；连接本身通（pong）。新设计：①框选带图例→LegendParser **已能**提取系列名+颜色（OCR 文本+左侧色块采样，纯规则无 LLM 也工作）；②图例分离→「补充图例框选」第二框选步骤；③LLM 三新职责（图题→A1、轴标签+图例→Excel 表头、显著性图例→P 档位）；vision 非必需（文本 LLM 够用，复杂色块图例可选 GLM-4V 类）；④所有 LLM 产出 GUI 显式标注+可撤销
- **E4 图号身份（A1 的命门，caption 普查已实证）**：图号/Fig2/T1 **绝不数检测出的图**（用户警告期刊名会被当图致顺序错），从**文献 caption 读**：打开文档全文扫描 `^(Fig|Figure|Table|Tab)\.?\s*\d+` 候选 → **字号门控**（Alonso 真 caption 7.5pt AdvPSFT-B vs 正文引用 9.5pt——PDF 文本层自带 font/size，决定性判别）→ 序号单调性校验 → 登记表 `{Fig2: 页+位置+caption 全文}`；框选目标按空间匹配（图 caption 在下方、表在上方）获身份；匹配不上→GUI 下拉选择**绝不猜**。A1 两段分离：图号=登记表（事实），"A & Gs"前半段=LLM 从 caption 生成（语义），可编辑。**活证据：Alonso 全文只有 Fig1-4，用户口中"第 5 页 2×2 图"实为 Fig. 2，人工 xlsx A1 恰写 "A & Gs from Fig2"**；陷阱实证：p6 行首 "Table 5)." 是正文括号引用换行后行首，被字号+序号过滤正确排除。扫描件无字号→位置+序号+人工确认兜底
- **端到端连贯主线（第六轮终版，全需求闭环）**：①caption 普查[E4]→②框选匹配身份[E4]→③图例解析命名+E3 LLM 规范化→④轴定标[P3-P5]→⑤取点+误差显著性[E1]→⑥人工校核[P1/P2]→⑦Excel 用户格式导出（A1←②③、表头←③、-sd←⑤）[E2]。依赖：⑦需②③⑤；E1 的 P 档位需 E3 图例；无孤立项
- **E5 表格数值呈现（第十轮用户澄清定稿，推翻第九轮"全面去像素"）**：**有规律**——①定标页**保持** `序号|像素|值|来源|删除`（像素是定标本职，不去掉；上轮"定标页去像素"方案作废）②取点页纯数值/语义：**"#"列删除**（与表格竖行号重复=双序号困扰）；系列=LLM 语义名；**X=定标值**（代码本就填 x_value——用户看到"像素"实为 X 定标失败时值空/退化为索引，P1-P5 修复后即真值；未定标时显示引导语非空白）；Y/误差不变；列头语义化 X→"月份"、Y→"Asat (μmol m⁻² s⁻¹)"、误差→"A-sd"
- **E3↑ 图表语义结构提取（figure schema，第十一轮全量普查后定稿 7 字段——用户纠正过 5 字段版"少了"）**：LLM 从 caption全文+图例文本+轴标签+**panel 标题**（"subsp. ilex"等图内分组文字）+表头行提取 schema。**78 个 Sheet1 全量普查证据**：`treatment` **154 次/78 文件（平均 2 列）**，第 1 列=类型区别（subsp. ilex/ballota、基因型 R123/R331/S156、老幼叶 OL/YL、叶龄 early/late、生育期 40DAG/80DAG、施氮 N0/N100/N200、无性系 clone），第 2 列=熏气处理（CFA/NFA/NFA+40、NF/NF60、control/ozone、O₃ 浓度数值）；`n(leaves)` 78/78 有列 **43 已填**（多来自 caption "(n=…)"）；指标 10+ 种各配 -sd（Asat/gs/Ps/ps/npr/tr/sc/icc/Alow/Ahigh/gsc）；X 变量 12+ 种（month/year/days/weeks/time/ozone/leaf age/temperature/growing stage/Genotypes）含 **7 处 '?'（LLM 可提案）**；个别文件混入 ANOVA 统计行（不取值）。7 字段=①figure_identity（图号+A1 语义段）②**experiment_factors[]（每个 treatment 列一因子：因子名+水平值+值来源映射——图例 marker/panel 标题/X 轴类别）**③metrics[]{名+单位+对应轴}④x_var（未知→'?' 提案）⑤replication n(leaves)（caption 有则读出标注来源）⑥error_notation（SD/SE/CI+P 档位）⑦stats_rows（ANOVA 行识别）。schema 消费方：取点表列头/系列名、Excel 表头与**多列 treatment 行展开**（Alonso=ilex/ballota × CFA/NFA/NFA+ 组首行写法）、P 档位。全部预览可改+标注 LLM 来源；n 的数字若 caption 明写可读但标注"来自 caption"
- **最终批次（第五版，第十二轮审核收口+第十三轮三项用户拍板后）**：1 数值地基（P1+P2+负号+E5a 取点表整理：#列删除/X 未定标引导/序号规范）→2 图形态（P3 网格）→3 身份语义（E4 普查+E3a 图例命名+E3b 补充框选+figure schema **7 字段**提取+LLM 设置改进：/models 拉取模型列表、400 透出支持名、platform./chat. 域名纠错+E5b 列头与系列名语义化+**高亮优先读取**）→4 误差显著性（E1，P 档位用 E3 图例；P1 验收补"重取后误差一致"）→5 交付闭环（E2 Excel 格式+LLM 表头/A1+GUI 可见可撤销）→6 覆盖扩展（P4 类别柱图+P5 无框线）→**7 表格目标（T 系列，第十三轮用户拍板新增）**。每批 212 测试基线+固定探针清单（probe_reextract_fix/probe_grid_inheritance/新建 acceptance_probes/sim_multi_doc_test）；密集散点（Kinose p7）用户明确**不做**。第十二轮审核修复：删旧批次表（两套并存矛盾）、E3 三处版本统一以 7 字段表为权威。**普查脚本注意**：openpyxl 空单元格值可能是 `''`（空字符串）非 None，且表头行检测要扫描前 6 行找含 'treatment' 的行（个别文件偏移）
- **【LLM 职责边界=用户钦定铁律（第八轮写入方案；2026-10-06 用户重申扩展）】**：LLM **绝对禁止取值**——不读像素、不产生 x/y 数值、不碰 DataPoint.pixel/value；数值 100% 来自"矢量/CV 像素 × 人工确认轴定标"换算。**【2026-10-06 修订】用户明确：除取数值外 LLM 应介入"所有环节"**——图的整体理解、表格数值结构如何建立（多 treatment 列）、系列语义命名、单位、轴含义、复杂标签解读（旧"仅六环节"清单作废，属下限而非上限）；当前代码只有 resolve_series_names+schema 两处浅接入且用户实测未生效，M7 节点全量落地 LLM 语义层（失败可见/开关/差异报告），数值提取保持唯一禁区。
- **"官网填法反而不通"诊断（实测复现，用户 Key+代理 4 变体实验）**：根源=**厂商有两套名字**——产品名（DeepSeek-R1，官网页面展示给人看）vs API 模型 ID（deepseek-reasoner/deepseek-flash，接口认的）；`/models` 返回体自带 id+name 两字段实证。实测：/v1 与无 /v1 两种 base 都 200 通；产品名当模型→400 "supported API model names are deepseek-flash, deepseek-v4-pro"；platform.deepseek.com 当地址→429 HTML（控制台网页非 API）。**2026 年用户现有 DeepSeek Key 的模型已支持图片输入**（input_modalities 含 image）——E3 复杂图例可用现有厂商无需另配 vision
- **【第十三轮三项用户拍板，全有实证】**：①**表格也要提取**（人工框选的图和表都提）→批次 7 T 系列（T1 文本层词几何聚类还原表格/Word 直读/扫描件 OCR+线框；T2 表头行语义复用字号判别；T3 与图数据合并进同一 xlsx，"from Table1" 11+ 人工文件实证；验收=框选 Alonso Table 3 单元格矩阵 ≥95%）。②**一文献一文件**（纠正了我"一图一文件"的误判）：78/78 文件单行表头、无多块；9 个跨图文件（Fig1&2/Fig1&3/Fig3.1&2）是**合并成同一张长表**——因子维度全挤进 treatment 多列（Chakrabarti 三因子：品种×施氮×CO₂/O₃，year 列兼作第三维度）；Alonso 布局=2×2 图四 panel 合成长表（ilex/ballota×CFA/NFA/NFA+ 双 treatment 列、A 与 gs 两指标来自不同 panel 却并排成对列、L/M 无表头列为并排数据痕迹）；A1 跨图用 & 连接。③**LLM 优先读高亮底色**（用户读文献时的高亮=方法学关键信息）：12 篇实测 11 篇有高亮注释（每篇 5-13 处，PyMuPDF `page.annots()` Highlight+clip 取词，内容如 "ssp. ilex…"、"seven-year-old saplings"、"15 L pots"）；schema 输入优先级=**高亮 > caption/图例/轴标签 >（不做全文）**，找不到留空（用户明确允许）。另：n(leaves) 值可为区间（Diaz 文件 "7-9"）
- **【第十四轮终审收口+分发定案】**：方案重审无遗留冲突（补：定标页需**加"序号"列**凑齐五列——当前仅 像素/值/来源/删除 四列；A1 78/78 全为 **"A & Gs from {图号}" 固定句式**可模板化，LLM 仅校验指标组合；schema 随工程持久化）。**分发/版本共存（已执行）**：①`启动.exe`(8.5MB) 是引导器——以**自身所在目录**为根跑旁边源码（`python -m app.main`），需对方电脑有 conda+首次联网装依赖，**单发 exe 文件不可用**；②`dist/`（2.2GB onedir）自包含无依赖，**分发给别人=发绿色版 zip**（对方解压双击即用，仅首次联网下 OCR 模型，无 GPU 落 CPU）；③V1 双保险已封存并校验：`版本备份\ScientificFigureExtractor_V1\`（源码+已复制启动.exe，双击它=永远 V1）+ `版本备份\ScientificFigureExtractor_V1_绿色版.zip`（**597MB**、1204 条目含主 exe，当前 dist 即 V1 代码所打）；④V2=主目录开发后重打 dist+根目录 `启动V2.exe`；**V1/V2 引导器共用 conda env `sfe`——V2 不改 requirements 则零冲突，若必须升级依赖则 V2 切 env `sfe2`**；⑤批次 1 附带 GUI 标题栏版本号（V1.x/V2.x+日期）。Compress-Archive/robocopy 在 Git Bash 均需 `MSYS2_ARG_CONV_EXCL="*"`

- **【第十五~十九轮收尾：P6 多 Y 轴 + 批次 4 措辞澄清】**：①用户抓漏批次 2 只写 n×m 网格没写多 Y 轴 → 补 **P6 多 Y 轴强化**（并入批次 2）。现状盘点：引擎已支持每 panel 双 Y（plot 右侧 ≥3 数字刻度自动建 Y2 组）、定标页已是 X/Y1/Y2 三 tab、但系列挂轴是"第 2+ 系列挂 Y2"的**顺序启发式（三系列会挂错）**；强化三点=网格×多 Y 组合（行切开后每 panel 独立检测左右 Y）、系列→Y 轴改按**样式匹配**（颜色/形状对图例）、Y 占位组人工补刻度（与 X 同机制）；验收=左 A 右 gs 双 Y 图两轴各定标、三系列各归各轴。②批次 4 措辞教训："星号不当数据"简写被用户误读为"误差不是数据"——必须拆开表述：**误差棒→提取为 ±sd 数值进 -sd 列（误差数据本身）；星号→统计标注**（防三重混淆：被当数据点/被当误差棒/丢失）。③方案最终简述格式获认可：每批次"问题是什么→怎么改→改完能实现什么"三段式
- **【第二十轮：版本控制纪律写入方案（用户要求补全）】**：方案 md 新增"版本控制纪律（V1/V2 完整规则）"节（docs/下轮方案-20261005.md ~387 行，顶部加文档导航行）：①**版本号 V2.N=批次号即小版本号**（批次1完成=V2.1 … 批次7=V2.7 定稿），唯一出处 `app/__init__.py` 的 `APP_VERSION` 常量+构建日期，GUI 标题栏/xlsx Traceability sheet/工程文件均读它（产出可追溯版本）；②**批次级快照**：每批验收后 robocopy → `版本备份\V2_批次N\`（+一行说明文件），三层回滚=单批回退/整体回 V1/重发绿色 zip；③**V2 定稿双保险封存**（与 V1 同款：源码+启动V2.exe + 绿色版 zip 校验）；④**数据兼容**：V1 的 .sfeproj.json 在 V2 必须可打开可继续（project_store 向后兼容、未知字段忽略；涉及存储改动的批次探针加"V1 工程打开"用例）；⑤**共享环境红线**：V2 各批不升级 requirements，确需升级单独成批切 env `sfe2`
- **【会话交接（2026-10-05 规划收口）】**：方案定稿（20/20 需求机检全落点、零冲突，486 行），用户将**新开窗口执行**——开场白=给 `docs/下轮方案-20261005.md` 绝对路径 + "从批次 1 开始" + **每批完成→跑 212 基线 pytest+探针→汇报→用户确认再进下一批**（逐批确认优先；用户若改口"全部完成后一并汇报"则遵从）。规划会话使命已完成，执行会话的唯一上游=方案文档（含版本控制节）+本记忆；V1 双保险已封存可随时回滚

## 批次 1 已完成（数值地基，2026-10-05 执行会话，用户已确认）

- **改动**：engine.py 抽共享 `_parse_panel_points`（首取=重取同管线：矢量优先→CV 局部克隆刻度→全局偏移存储→`_postprocess_points` 统一后处理）；re_extract 重写（PDF 文本层优先/0 点写 REEXTRACT_NO_POINTS 警告保留旧数据）；`_shift_axis_groups_to_global`（ticks 偏移后**重拟合**）；marker_detector `_segment_dominant_color`（按段内坐标采样修 IndexError）；axis_page P2 值吸附（值编辑→refit→value_to_pixel→>2px 吸附→再 refit 一次→_draw_ticks 重画圆圈）+定标页五列（序号只读）；points_page 删#列+X 空值橙色斜体引导语；tick_ocr 新增 `normalize_minus()`（U+2212/破折号/全角）接入 engine._is_numeric 与 cell_detector；`app/__init__.py` APP_VERSION="V2"+APP_BUILD_DATE="2026-10-05" 双窗口标题栏
- **【P1 第五缺陷（实验新发现，比方案诊断更深）】**：首取多 panel 值本身就系统性错——`_build_axis_group` 用局部 ticks 拟合 params 后 ticks 偏移全局但 **params 未重拟合**（Alonso Fig5 整图框选实测 panel b/c/d 值错 24~184，如 panel d y=-365.9 vs 真值 167.8；panel a 因 offset=(0,0) 恰好对）。探针实证：copy 组用全局 ticks refit 后 a/b 与存量 params 明显不同。修法 `_shift_axis_groups_to_global` 同时顺带修了 bar 兜底路径同类错误
- **架构关键事实（设计管线时必须记得）**：`line_chart_parser` 对 ctx.x_model **只用 ticks.pixel**（理论 X 锚定 `_theoretical_xs`），不用 a/b——所以空 params 克隆（a=b=0）line 解析也能工作，但 `bar_chart_parser` 用 `y_model.pixel_to_value`（a/b）→ 克隆组必须 `refit_axis_group(clone, force_type=group.model_type)`；`value_reconstructor/mapper` 只被旧批量模式（figure_orchestrator）消费，workbench 链路只构造不消费
- **P2 吸附语义（勿被"不收敛"误导）**：单次编辑只吸附一次（方案设计）；3 点精确拟合场景二次稳定（验证过），8 点最小二乘残差场景重复同值编辑步长递减有界（50→15.6→10.2）不收敛到不动点属**预期**；撞值编辑（如月轴 1→2 撞下一刻度）会拉歪拟合——用户输入错误，非吸附缺陷
- **验收记录**：全量 pytest 212+1 skipped 与基线一致；acceptance_probes.py（新建入库，四项：alonso 门槛/chaudhary 基线/lyu/p7 占位）alonso PASS（4×21 点、轴组自洽、重取 0.000 偏差、误差一致、改刻度生效 15/21）；probe_reextract 现行=0.000 偏差；sim 16 区域 14 SAME + Kinose p7 81→82（密集散点不做，CV 噪声）；chaudhary 基线 3 panel 0 点（P3 诊断吻合，批次 2 目标 6 panel）
- **探针写法教训**：验收判定阈值要贴合方案语义——"改 2 个刻度后重取按新模型变化"用 0.5 硬阈值误判 FAIL（21 点最小二乘+断轴回退把变化摊薄到 0.24），改 0.1 才对；打印 f-string 中变量在后续编辑后再求值会误读"吸附不到位"

## 批次 2 已完成（图形态：P3 网格+P6 多 Y，2026-10-05 执行会话，用户已确认）

- **`_split_grid_by_spines`（engine 模块级，连续共享轴网格切分）**：行边界=长横线（≥22% 框宽）y 聚类（tol 10px），判据是"簇 x 覆盖 ≥60% 框宽"——**矢量层"每列一条"的边界横线在像素层被 Canny/Hough 连成一条全宽线**，方案设想的"簇内 ≥2 条分散线段"判据在像素层不成立；列边界=竖线 x 聚类（tol 12px），三重判据：y 覆盖 ≥60% 框高 + 严格跨行边界（两侧各 20px 余量）+ **段端点连续（最大段间隙 <60px）**——柱底恰在底轴线的柱边、三行对齐的茎列分别被后两个判据排除；贴近框边（<20% 宽）的边界线是首列 Y 轴线/末列右框线不作分隔（首列吃 Y 标签带、底行吃 X 标签带）；**相邻行 band 在共享边界处各扩 4px**（否则上一行 crop 不含自己底轴线 → AxisDetector 在 X 线缺失时早退连已检出的 Y 轴也丢 → 整 panel 空手——顶行 0 点的根因）
- **`_inherit_shared_axis(panels, role)`（双向继承）**：Chaudhary 是双向共享网格（列内共享 X 标签在底行、行内共享 Y 标签在首列）——方案只写 X 继承，Y 同行继承（优先左方）是"6 panel 全可取"的必要补全；继承组 ticks[0].source="inherited:donor" 不做二次 donor（防链式）；继承后无点 panel 立即 `_reextract_panel`（re_extract 循环体抽出的单 panel 内核）
- **批次 2 途中修的通用坑（都有实证）**：①竖排（旋转 90°）品种词 30×103px 被 `_is_short` 旋转分支 0.35×limit(26px) 误杀——**不动共享组件**（放宽会挂 3 个 bar 合成测试，A/B 验证后放弃），在 engine 加 `_vertical_tick_row`（窄高 h>1.8w+顶对齐成行+轴线下带内）补采；②strip 采集把显著性星号 '**' 建成垃圾 X 组→排除纯星点词；③Chaudhary 1626 个数据符号=**单线段短划 marker（2.7pt）**，`_classify_vector_shape` 判 unknown 全弃→补 "dash" 分类（矢量路径不走 CV 腐蚀，短划线 CV 检不出）
- **P6**：双 Y 检测修复（300dpi 下 10pt 词高 71px 超 `_is_short` 横排高度上限 0.6×limit=57.5，右轴数字词全滤→右侧数字词 engine 层直采绕过 _is_short）；系列挂轴**数据驱动（越界比例）判据原理性失效**——双 Y 两轴共享同一绘图区像素、任何系列在两轴模型下都不越界，改**样式匹配**：右轴刻度词颜色（PDF dict spans 中心最近匹配附加，words 词切分语义保持——直接换 dict spans 曾破坏 Alonso 月份连写字母词已回退）vs 系列 marker 主色（BGR→RGB）≤60 距离，无色退回顺序启发式；AxisGroup 加 tick_color 字段（向后兼容）；Y 占位组（ticks=0 FORCED_REVIEW，定标页可人工补）
- **验收**：Chaudhary 框(195,178,560,440)=6 panel 1016 点、框全图=9 panel 1668 点（真值 1622，2.8% 边界双取）；P6 合成双 Y 双场景探针（染色样式匹配/无色顺序兜底）PASS；pytest 曾挂 3 个 bar 测试（`_is_short` 放宽+柱边假脊）均已修回全绿；sim 与批次 1 持平
- **重要工作模式（用户已确认两次）**：共享组件（tick_detector/_is_short 等）改动前先 A/B 验证——放宽阈值伤合成测试链时，改在 workbench 层补采（engine 内），共享组件零改动


## 批次 4-7 已完成（2026-10-05 执行会话"全部批次做完统一测试"模式，V2 全批次收官）

- **批次 4（E1 误差显著性）**：新 `vector_errorbars.py`（茎签名 w≤5pt/h≥4pt/h:w≥2.5，帽只作置信标注端点取茎 y0/y1）+ engine 矢量路径 `attach_errorbars`（marker↔茎 ±3pt 最近配对一对一）→ error_pixel → recalc 自动换算 ±sd；`_mark_significance`（文本层 */**/ns 词→SIGNIFICANCE_MARKS 警告+schema.significance_marks；矢量星号字形在 extract_pdf_markers 天然被曲线/矩形条件排除）。验收：Chaudhary 1016 点中 87 点带 ±sd（样例 y=0.24 sd 上 2.52/下 0.17 量级合理）、Alonso p5 误差 0 点+17 处 '*' 标注（防三重混淆达成）。CV 虚线茎合并=gap_tolerance 已有实现确认覆盖。
- **批次 5（E2 交付闭环）**：exporter `build_user_sheet`（Sheet1 必须第一：A1=语义段 from 图号&连接 / r2-3 空 / r4 表头 [n(leaves)|treatment×k|x|指标名(单位)|指标-sd 并排对] / r5+ 长表（treatment 组首行写法、x 字符串写入防 Excel 日期错乱、跨 panel 双指标各占一对列）；`collect_user_columns`（因子=LLM schema.experiment_factors，无则单列 treatment=系列名；指标=schema.metrics→Y 轴 label→兜底 "value"——预览可改名）；`preview_user_sheet`+window `_preview_export_headers`（导出预览对话框 A1/表头可改可取消=LLM 产出可见可撤销）；panel 内黑白图例词序命名 `SERIES_NAMED_BY_LEGEND_ORDER`（词数==系列数时对齐+INFO 可撤销——Alonso 图例在 panel 外不触发，完整命名仍欠）。验证：模拟 LLM schema 导出 Sheet1 与人工文件同构。
- **批次 6（P4+P5）**：P4 门禁 `_infer_month_letters`（≥5 字母+月序校验**必须允许跨年回绕 d<1→d+12**——初版拒绝回绕曾把 Alonso Fig5 打回 category 索引轴、全图值偏 -1、探针 [1d] 抓到）；类别直通（X=[WW/DS/MDS] category 组 ✓）；`_try_vector_bars` 矢量柱（f 型矩形 3-15pt 宽/高≥5pt/高瘦，按填充色+宽度聚类归系列，Alonso p7 实测 371 柱）+ line<2 点时无条件 bar 兜底；**遗留：p7 单框被切分误切 5-6 碎片**（柱间隙当空白谷）——柱值部分出（紧框 7 柱 y=149.7/195.5/72.2），完整 9 柱闭环待 GUI 实测定夺。P5 `_infer_axes_from_label_edges`（右对齐数值列 x2 聚类+底行 y1 聚类，词中心=刻度像素，注入 detection.tick_items 走正常建组链，双轴都成才触发）：Lyu p5 单列框 143 点 X=[−0.01..0.05]（负号归一化实战）/Y=[0..0.4] 全落界内 ✓。
- **批次 7（T 系列）**：engine `_extract_table_cells`（kind="table" 走专用路径不走图表链：行=y 中心聚类 tol3.5pt、列=词中心 x 聚类 **tol=10pt**（15 并列成 4 列、6 碎裂成 35 列）、单元格=同格词 x 序拼接）+ T2 表头行（连续非数值行比例）+ T3 导出合并（exporter 对 table target 矩阵块追加进同一 Sheet1，表头粗体——与人工"表列并进长表"简化为矩阵追加，数据完整结构清晰）；models ExtractionTarget.table_cells/table_header_rows（向后兼容）。验收：Alonso Table 3 框选→身份 'Table 3'（表 caption 上方匹配）+ 词覆盖 210/210=100%（≥95% 达标）、15 行×18 列。
- **收官回归**：pytest 212+1 全绿；acceptance_probes 6/6 PASS（gate=alonso/e4/p6/chaudhary；alonso [1d] 曾在批次 6 后退化由回绕修复恢复——它是月轴敏感回归项）；sim 真值 [21,21,21,21] 保持。

## 批次 3 已完成（身份语义：E4+E3+schema+LLM 设置+E5b，2026-10-05 执行会话，已汇报待确认进批次 4）

- **E4 `caption_registry.py`（完整验收 PASS）**：**行级**扫描（块级首行匹配会丢——Alonso Fig. 2 caption 与图例星号行同 block 首行是"*"）；字号门控（caption 7.5pt<正文 9.5pt 的 90%，p6 "Table 5)." 正文引用陷阱正确排除）+序号单调性；空间匹配（图下方/表上方最近 + **框含 caption 允许 gap 负值取绝对距离最近** + 跨栏排版兜底：图横跨 x240-560 而 caption 缩左栏 x54-221 时同页同 kind 唯一候选放行）；匹配不上空身份 GUI 下拉（`_ask_figure_identity`）绝不猜。验收：登记表 Fig1-4+Table1-5 共 9 条置信度 1.0、p5 框选身份='Fig. 2'+caption 全文、p3 正文区空身份
- **E3a**：矢量路径接图例样式（`_panel_legend_styles`，伪轴构造已前移到管线最前因 LegendDetector 需要 plot_bbox）；LegendParser 黑白增强（近黑<90 是有效墨色不再排除 + `_shape_left` 左侧 marker 形状采样）；tracker 形状匹配=**优先级制非硬门**（形状相符优先胜出、不符作兜底按颜色——硬门曾挂合成彩色图例测试 A/B→Unknown）。**Alonso 图例特例未达成**：其图例是"线样本在词上方"的黑白排版（词左侧无 marker 色块，字符画实证），LegendParser 左侧采样窗口天然不适用，E3b 返回明确提示用户手动改名兜底——**列入批次 5 LLM 图例规范化解决**（图例词已知按词序提案+确认）
- **E3b**：document_page `enter_legend_mode`+专用 `legend_selected` 信号（不与 target_created 混淆）；engine `apply_legend_selection`（第二次框选→LegendParser→点按颜色重归属重建系列，manual 点不动）；window「补充图例框选」按钮
- **schema（`figure_schema.py`）**：7 字段+sources 来源标注（llm/rule/caption/highlight——批次 5 徽标依据）；`extract_highlights`（annots type 8 + get_textbox）；`build_rule_schema` 规则即时（图号←登记表/x_var/metrics←轴标签/n=()与 P 档位←caption 正则，LLM 字段留空不猜）；LLM 版 `resolver.resolve_figure_schema` 后台线程；挂 ExtractionTarget.figure_schema（to_dict/from_dict 向后兼容，随工程持久化）
- **LLM 设置**：「获取模型列表」按钮（resolver.fetch_models GET /models，下拉显示"产品名 (API ID)"存 API ID）；base_url editingFinished 域名纠错（//platform./chat./console. → 提示 api.）；400 body 透出已有确认
- **E5b**：points_page `_apply_schema_headers`（X→x_var 名、Y→指标(单位)、误差→"-sd"，缺字段保持通用列头）
- **审核反馈处理（用户用其他 LLM 审核方案 md 后确认采纳，批次 1/2 零返工）**：审核称"APP_VERSION 早已存在"是**事实错误**（那是批次 1 刚写的，开工前 grep 零命中）但结论无影响；方案新增红线"新增报错码必须注册 problem_center"——核查 collect_problems 全量透传 panel.warnings（41-47 行不筛码表）天然满足；批次 6 P4 与批次 1 无硬依赖；probe_grid_inheritance 带硬编码期望值
- **验收**：pytest 212+1 全绿（形状硬门曾挂 test_multi_series_with_legend 已改优先级制修复）；探针 6/6 PASS（新增 e4 门槛）；sim 持平

## 用户 GUI 实测暴雷与修复（2026-10-05 傍晚，批次全部完成后用户统一测试）

- **教训（最重要）**：批次 1-7 我只做 engine 无头探针验收，**从未启动 GUI 实测界面层**——汇报与用户体验完全脱节，用户判"全部错误"。此后凡涉及 GUI 的改动必须 `QT_QPA_PLATFORM=offscreen` + QApplication 自动化复现（monkeypatch QInputDialog.getItem 返回 (items[0], True) 防 offscreen 阻塞）。
- **真 bug ①（已修）**：含图例的 2×2 框选 → 图例带被切分当独立行 → 6 panel 含 2 个空碎片（无轴组无点）→ 定标卡死。修：analyze_target 尾部过滤"无点且所有轴组 0 ticks"的碎片 panel（真失败子图至少有带 ticks 的组或占位警告）。
- **真 bug ②（已修）**：深红虚线只画"表格选中行"——用户不先点表格行虚线永远不存在，感受为"改值/拖圈虚线不动"。修：`_select_tick`（编辑值/像素/拖圈后自动选中该行+滚动+虚线重画+圈高亮）；MovableMarker 加 `clicked_marker` 信号（单击=选中不移动，加粗+半透明高亮）与 `_press_center` 位移判定；表格 EditTrigger 加 CurrentChanged（单击即编辑）。**顺带发现 chart_image_view.py 原来没 import QPointF 却在使用（V1 隐藏 NameError，Qt 事件层吞异常）已补**。
- **复现不出的 2 条（与 dist 旧包症状吻合，待用户确认测试的是根目录启动.exe 而非 dist）**：X 列"还是像素"——新代码 offscreen 实测首行 X=2.448（月份序数真值，pixel=196.9）且列头"月份"；Chaudhary"误差无法取点"——GUI 链路 offscreen 实测 6 panel 1016 点 87 点±sd。
- **系列名 Series N（设计预期+LLM 链路已加）**：无 LLM 时保持 Series N；LLM 启用后 `resolve_series_names`（图例词+系列名→映射，"CFA (■)"→"CFA"）在 schema worker 里应用。规则层图例词命名对 Alonso 半图框选不可靠（图例分左右两半各 1 次，"重复出现≥2"判据失效；LegendDetector 全框选簇被轴标签干扰）——按铁律停在第 2 次，LLM 是正解。
- **X 列头规则兜底（已被用户否决并替换）**：曾按 X 刻度 kind 硬编码"月份/日期/类别"列头——用户明确批评"机械化改月份，下一篇文献是周就错了"→ 已删，改为读图上实际轴标题文本（`_axis_title_text`，见第二轮修复节）。
- 修复后：pytest 212+1 绿、探针 6/6 PASS、offscreen GUI 验证 5/6 PASS（系列名项需 LLM Key）。

## 第二轮 GUI 实测修复（2026-10-05 晚：4子图+图名框选 X 无法定标等）

- **根因链（用户实测"只能定标Y1无法定标X"）**：含图例/图名的框选第一轮切分全空 → fallback 全谷切分切出正确 4 panel → **共享轴继承只在第一轮后跑**（fallback 批从未继承）→ 下排 X 空（Alonso Fig2 的 X 月字母标在中缝=下排标签在自己上方，本该继承上排）。修：抽 `_inherit_and_refill`，两轮切分后都跑"碎片过滤→继承→重取"。
- **顺序纪律（三个互相牵制的修复）**：必须先 `_drop_fragment_panels` 再继承（先继承会给碎片灌刻度导致滤不掉）；碎片判据演进：无点+0ticks（Chaudhary 待继承真子图被误删）→ +面积<30%中位（全宽横条面积≈中位漏网）→ **最终：无点+0ticks+窄条（min(h/w,w/h)<0.35）**——真子图近似方形留继行继承救。教训：**切分结构问题不要用过滤补丁叠补丁，正解是装饰带显式分类**（见方案）。
- **轴标题自动读取 `_axis_title_text`**（用户定稿：X 列头不能硬编码"月份/类别"——换文献是"周"必错）：X=轴线下方 6-70px 非数值长词（排除破折号字符画线——Alonso X 轴线竟是文本破折号画的）；Y=左侧竖排词簇 x2 对齐聚类+纵向链拼（tol 72px，下→上=matplotlib rotation=90 读序）——Alonso 实测拼出 'A (μmol m–2 s–1)'；读不到留空列头保持 X。写入 AxisGroup.label（列头/schema/导出共用）。
- **继承后清遗留警告**（X_NEED_TICKS/AXIS_MODEL_FAILED 在继承成功后删除，防问题中心误导）。
- 验证基线：Alonso p5 三种框法（含图例/含图名/纯图）全部 4 panel×21 点全 XY 定标；Y 列头='A (μmol m–2 s–1)'；探针 6/6、pytest 212+1 绿。
- **多图+图例/图名组合方案（已交用户，待拍板后实施）**：结构层装饰带显式分类（legend/caption/title 带不产 panel、作语义资源）+ 继承方向泛化（同列最近，上/下皆可）+ 定标页 panel 下拉切换器替代 QInputDialog。

## 方案实施（2026-10-05 深夜：多图组合方案 2+3 落地、1 回滚、双偏移重大修复）

- **【双重偏移 bug——批次 1 就在的严重错误，本轮发现】**：批次 1 重构漏删 `_build_axis_group` 后的旧 `t.pixel += sx1` 残留（engine ~538 行）与 `_shift_axis_groups_to_global` 重复偏移——**右列/下排 panel 的 X 从批次 1 起整体外推错**（如 Alonso 右列首点 -26.96 vs 真 2.85），但重取一致/自洽检查全是同向错误互相掩盖（P1 教训"自洽检验测不出同向错误"第二次应验）。被 panel 切换器暴露（切到子图 d 首行 X=-26.96）。修：删残留；**探针 [1a] 加独立真值断言**（Fig5 X∈[1,21] 月序、Y∈[-5,330]——gs 轴 0-300 边界注意 330 不是 300）。
- **方案改进 2（已落地）**：继承 donor=共享方向**距离最近**（X 上下皆可/Y 左右皆可，统一 abs 距离 min）——覆盖"X 标签在中缝上方"（Alonso Fig2）与"底行下方"（Chaudhary）两种共享方向。
- **方案改进 3（已落地）**：定标页+取点页顶部常驻「子图 x（N 点）」下拉切换器（AxisPage/PointsPage.panel_selector + panel_switch_requested 信号 + window 换 _active_panel_index），**删除 `_enter_panel_stage` 的 QInputDialog 一次性弹窗**；load 时 `_loading_panel` 抑制信号防循环。
- **方案改进 1（尝试后回滚，函数保留未接线）**：`_split_plot_bands`（marker y 分布 1D 聚类切绘图带，间隙中点分割）——Alonso 2×2 稳，但**合成图两系列 y 分离>60px 被腰斩**（p6 探针崩：双 Y 组 N、0 点）、**Chaudhary 密集散点过切**（9/16 panel vs 目标 6/9）。按"不破坏已验证场景"回滚接线；装饰带目标（图例/图名不产 panel）由碎片过滤+继承已达成。教训：**切分新方案必须同时过 全部既有探针+合成测试** 才能接线（这次先接线后跑探针的顺序差点带病上线）。
- **观察项**：探针 [1a]"轴组自洽"曾出现一次 ✗ 后自愈（无代码变化）——疑似切分/refit 轻微非确定性（Hough 投票边界），再现时深查。
- 最终回归：探针 6/6（含新真值断言）、pytest 212+1、Alonso 三框法全 4 panel、offscreen GUI 全链路（切换/虚线/圈选中/单击编辑）PASS、sim [21,21,21,21]。

## p7 柱图收尾（2026-10-05 深夜二）：柱布局直通

- **柱状图布局直通**：`_count_vector_bars(target)≥8`（矢量柱签名计数）→ 跳过 whitespace/grid/all_valleys 全部切分（柱间隙被空白谷误切、柱边/单图全框线干扰脊线判据——grid 对单子图曾把顶底框线当行边界切 5 块）→ 整框 1 panel；`_analyze_panel` 模型不足分支**先试 `_try_vector_bars` 再判死**（柱不依赖 X 锚定、Y 缺时柱顶像素先留值 None 待补刻度重取）。实测：p7 单子图框 1 panel 15 柱、全图 60 柱 ✓。
- **遗留（p7 X 组垃圾词）**：整框分析时右轴数字（'100','150'）混进 X 组 → x_value 垃圾换算——用户定标页删 2 个垃圾刻度即可用；根修（X 刻度行排除右轴带词）留后续。
- 最终全量：探针 6/6、pytest 212+1、Alonso 三框法 4 panel、offscreen GUI 全链路 PASS、sim 真值保持。

## 端到端自测与两修复（2026-10-05 深夜三：按方案 md 截图判定轮）

- **测试方法（用户要求"自己按 md 测试+截图判定，做不到就直说"）**：offscreen + `widget.grab().save()` 截图存 `C:\Users\pc\AppData\Local\Temp\sfe_shots\`；**offscreen 无中文字体（界面文字全豆腐块）——视觉判定用数据断言替代**（截图供存档）。engine 直跑与 GUI 结果差异的坑：`WorkbenchEngine()` 默认无 OCR provider → AXIS_NOT_FOUND 全空；GUI 等价构造 = `WorkbenchEngine(ocr_provider=lambda: get_ocr_engine(ctx.compute, ctx.config))`。
- **截图环境挂死坑**：`_analyze_and_register` 在 figure_no 未确认时 `_ask_figure_identity` QInputDialog 阻塞——offscreen 必 monkeypatch（且内存不动≠在干活，tasklist 看内存冻结即挂死）。
- **修复①（E1 顺序 bug）**：`_mark_significance` 分析期调用时 `target.figure_schema` 必为 None（GUI 在分析后才 build schema）→ 星号只进 warnings 丢失。修：Panel 加 `significance_marks` 字段（to_dict/from_dict 序列化），engine 分析期写 panel 层，`build_rule_schema` 收集进 `error_notation.significance_marks`。Chaudhary p9 实测 36 处进 schema ✓。
- **修复②（空 panel 挡全可定标）两连败一成**：Lyu p5 框(130,60,310,530)上半是**正文数值文字块**被切成 panel（0 点+继承来的 X ticks）→ 全可定标 False。第 1 次尝试（矢量 drawing<3 判据）**失败回滚**：Alonso Fig2 真子图区域 drawing 也可少至 1（子图含位图/文字型），误删真子图（B 4→2 panel）。第 2 次（最终方案）：`_inherit_and_refill` 继承+重取后仍 0 点且带轴组的 panel 剔除（真子图继承轴后重取即得数据）——Lyu 1 panel/143 点/全可定标 True ✓，A/C/E 零回归。
- **B 场景乌龙（非产品 bug）**：批 1 我构造的"用户场景"框 (30,240,560,560) 实际横跨左右栏框进正文+Fig5+Fig2 两图（drawing 行分布诊断：y250-350=Fig5、y400+=Fig2）。**Alonso Fig2 真身=左右双子图 1×2（非 2×2）**，正确框 (240,400,560,560) → 2 panel 41 点全可定标图号 Fig.2 ✓；用户口中"4 个子图"实为 Fig5 四象限（A 场景 4 panel ✓）。
- **测试脚本注意**：GUI 框选表格须 `create_manual_target(kind="table")`（GUI 有 `_ask_target_kind` 图表/表格选择对话框，脚本默认 chart 不是 bug）；ExtractionTarget 无 warnings 字段（panel 有），留痕用 logger。
- 批 2 数据断言全 PASS：表格 154 单元格 14×17/表头行 5/身份 Table 3；导出 6 sheets、A1='A (μmol m–2 s–1) & gs (mmol m–2 s–1) from Fig2 & Table3'、r4 表头、x 文本格式、103 行。
- 收官回归：探针 6/6、pytest 213 项（212 passed+1 skipped）exit 0 全绿。

## 用户二次实测五现象复现轮（2026-10-05 深夜四：Fig2 深挖，2 复现/1 部分/2 未复现）

- **【先纠我自己的错】Fig2 布局**：上轮我断言"Fig2 是 1×2 双子图"是错的——drawing 包络 x266-554 y274-456 + 视觉确认 **Fig2 = 2×2 四子图**（上排 ilex A/gs、下排 ballota A/gs），用户从头到尾正确；我只框 y400-560（下排）就下了全图结论。教训：**子图布局结论必须框全图验证**。
- **复现④误差=0（根因定论）**：Fig2 每点都有竖直误差棒但提取 0。E1 茎签名（独立细长 drawing w≤5pt h≥4pt）在 Fig2 找到 **0 个**——Fig2 的茎不是独立 drawing（与数据折线同 path），区内另有 397 个 'f' 小矩形（1.2×0.8pt，疑似帽/碎片）。E1 的"独立茎"形态假设只对 Chaudhary 成立，**茎藏在折线 path items 里（竖线段）的图全挂**。
- **复现②系列名脏+LLM 不触发（根因定论）**：三层叠加——①`extract_pdf_markers` 41-45 行把"type 无 s 且无曲线"路径全排除 → **fill-only ▲(3×'l')/■('re') marker 被当"注记块"扔掉**（PyMuPDF 'f'=纯填充是学术图标准 marker 画法），每子图只剩●圆点=**2/3 数据丢失**；②`frame_semantic_words` 把子图标题词(ilex/ballota)、轴单位(m–2/gs)、星号(\*)、正文断词(com-)全当图例词，SERIES_NAMED_BY_LEGEND_ORDER 按词序命名 → 系列 'ilex'/'O'/'\*'/'-----'（用户看到的字符画图例词）；③GUI workbench_window 365 行 LLM 修正触发条件 `n.startswith(("Series","Unknown"))` 把脏名挡在门外（caption 传了但条件门拦截）→ LLM 永远不被调用。
- **部分复现⑤**：F1 纯图框 (263,265,557,465) 4 panel 无越界吸入（最左点距 panel 左缘 200px，"右吸左最后一组"未复现）；但 **F2 含图名框 (263,265,557,515) 只切出上排 2 panel——下排在切分层就丢**（非过滤删除，图名文字带干扰行切分）；F4 宽框 3 panel 且正文断词成系列名。b/d 的 21 圆点被拆 3 系列×7 点（乱拆）。
- **未复现①改值跳变**：GUI 实测改 X 刻度 5→5.5：吸附仅移 4.1px、点值变化 0.03 平滑；parse_tick 对异常输入容错（'5,,'→5.0）。待用户补充具体操作（改定标刻度还是点值/改了多少/跳变表现）。
- **未复现③X=像素**：F1/F2/F4 全部 panel x_value=月序真值 [2.4,19]；`_fmt_x` 对 None 显示引导语不显示像素。待用户补充（哪个界面列/哪个 panel/是否改值之后）。
- **用户 exe=当前代码的旁证**：'-----' 类系列名当前代码可产生（图例词序命名），V1 无此机制。
- **未修任何代码（等用户拍板）**；修复方案已列：放宽 f 型 marker 判据（items 结构分类+帽/方块宽高比区分）、图例词提取过滤（数值/单字符/正文带）、LLM 触发条件放宽、误差棒茎从折线 path items 解析竖线段、含图名框切分行谷容差。

## 用户三次澄清后全根因闭环（2026-10-05 深夜五：五现象全部复现，未动代码）

- **①改值跳变（复现✓根因锁定）**：用户改取点页左下角（c）点的 Y 值→跳到右上角（b）的 Y 范围。机制链=**c/a 的 Y 组错继承**：c 的 Y 组=d 的 [0,350]（gs 范围），c 真值 A 图 0-16；用户输入 A 量级值→`apply_to`（points_page.py:67-79）改 y_value 后立即 `recompute_panel` 用**旧像素**换算**覆盖用户输入**（recompute_point:114 pixel_to_value 无条件写回）→ 值跳回 gs 范围 117-235（=右上角范围）。两个缺陷叠加：R1 取点页点值编辑缺 value→pixel 反向吸附（定标页有、取点页没有）；R2 Y 错继承。
- **⑤"右图取左图最后一组"（复现✓机制=值域撞车非点吸入）**：实测四 panel Y 组：b/d（gs）auto [0,350] 正确；**a/c（A 图真值 0-16）Y 检测失败→继承同排 gs 的 [0,350]**→ a 点 y_value [130.9,294.5]、c [117.7,235.9] 与 b/d 的 [93,300] **同范围**——左右子图数据值看起来一样，用户表述为"取到了对方数据"。跨 panel 像素重复点检测=0（无点吸入）。
- **③X 数字 vs 字母（复现✓设计缺陷）**：用户澄清=定标页 X 是字母（J F M A M...）取点页却是数字（月序 2.4/19）——底层月序数拟合正确，**显示层缺 tick.text 反查**。E5a 当初实现成"X=拟合用数值"，用户要"X=轴上刻度写的值（同类型）"。
- **【a 的 Y 检测失败根因=框选敏感】**：a 的 Y 词 '0','2'..'16' 在文本层 x≈255-262 完好，但框选左界 263>259 **把标签带切在框外**→无词可采→ready=False→错继承。此前探针框 x=240 含标签带所以全对——**"我 PASS 用户 FAIL"的完整机制=框选边界 4pt 之差**。
- **修复方案（已交用户等拍板，未动代码）**：P0-1 分析期标签采集带外扩（panel bbox 向四周 +20pt 采集轴词，panel 边界不变）；P0-2 Y 继承校验（donor 值域与 panel 点像素分布/两侧单位词矛盾→拒绝继承留 FORCED_REVIEW）；P0-3 取点页点值编辑反向吸附（value→pixel 更新像素后再 recompute）；P1-1 f 型 marker 放宽（'f' 按 items 分类 3 线=triangle/re=square/c=circle，帽用宽高比 w≥2h 区分）；P1-2 图例词过滤+LLM 触发放宽（系列名非空即触发）；P1-3 X 显示 tick.text 反查（month/category 型）；P2-1 误差茎从折线 path items 解析竖线段；P2-2 含图名框行谷切分。

## 方案审核轮（2026-10-05 深夜六：用户要求"给了就再审核"，最终版 P0×3+P1×4+P2×3，仍未动代码）

- **审核修正 2 处**：①P0-2 原判据"点贴近值域边界则拒绝"**不成立**（实测 a 的点经 gs 模型换算 130-294 在 [0,350] 内不越界）——改为**单位词矛盾为主判据**（panel 两侧单位词 'A (μmol' vs donor 'gs (mmol' 不同→拒绝；无单位词可查→默认允许但标 FORCED_REVIEW，保 Chaudhary 真共享场景）；②P0-3 补 **X 也反向吸附**（点编辑器有 x_value 字段，只修 Y 会被同款旧像素覆盖咬）。
- **补 3 条防护**：P0-1 外扩采集有跨子图污染风险（右列 Y 词在列间隙会被左列右侧外扩采到）→只采 panel 外侧紧邻带（<10pt）+词按最近边缘归属；P1-4 f 矩形下限提到 1.5pt+宽高比 0.6-1.7（挡 Fig2 那 397 个 1.2×0.8pt 碎矩形涌入）+硬断言"每子图 63±5 点"；图例带 ±20px 内符号样本剔除（防图例小▲●■被当数据点）。
- **补 3 项遗漏**：p7 柱图 X 组垃圾词 '100','150'（批次 6 遗留终于有方案=建组时剔除右侧轴带数字词，列 P1）；21 圆点乱拆 3 系列（▲■恢复后按形状聚类应自然修复，加验证断言，不修复则聚类改形状优先）；框内含 caption 时图号不匹配列 P2 观察项。
- **回归纪律**：P1-4 动矢量判据，Chaudhary(dash)/Lyu/Kinose/sim 全敏感——每项完成跑全部探针+pytest 213+sim，任何退化即回滚重审。
- **依赖用户配合**：P1-5 完成后用户配 Key 实测系列命名（"圆点为 CFA"→CFA/NFA/NFA+ 端到端）；P0-3 完成后用户按原操作（改左下角 Y 值）验证跳变消失。
- 用户工作模式：方案交付后会要求"再审核"——审核要挑自己方案的错（判据是否被实测数据支持/跨场景误杀/遗漏历史项），不是复述一遍。

**Why:** 后续开发/调试需要环境事实、版本配对、架构入口和已踩过的坑（代理/腐蚀/DLL/竖线阈值），以及第六轮方案的全部实证结论与批次计划。
**How to apply:** 命令一律用 `/d/anaconda3/envs/sfe/python.exe`；联网代码禁用系统代理；高分图记得分辨率自适应；新功能走 GUI 入口并重打 dist；取点失败先查上游（轴检测→刻度→分类），别先怀疑取点代码；实施前先读 `docs/下轮方案-20261005.md`，改坏可回滚 V1 快照；**测试入口=`G:\project\ACP\ScientificFigureExtractor\启动.exe`（源码版改代码即时生效，dist 仍是 V1）**。批次 1-7 已全部完成（见下节）。相关：[[user-double-click-exe-preference]] [[feedback-evidence-based-plan-review]]

## 全量优化执行（2026-10-06 凌晨：P0-P2 十项全部落地，收官回归全绿）

- **最终状态：探针 6/6 PASS、pytest 213 全绿、Fig2 F1 完美（4 panel/3 系列×34-43 点/Y 值域各自正确 a,c∈[5,13.5] b,d∈[63,300]/误差 11-17 点/系列名干净）、GUI 实测 P1-6 字母 X（首点显示 'D'）+ P0-3 改值保持（6.16→6.66 吸附后重算 6.66 不再被覆盖）、Lyu 1panel/143 点全可定标、p7 1panel/15 柱**。
- **P0-1 外扩采集（三轮收口形）**：只**左扩+下扩**（右/上不扩——Lyu 右邻图 Y 数字 '-0.01' 污染 P5 推断致 0 点）；外扩带只收**纯数值词与 1-2 字母词**（正文短词 'CO2'/'0.05,'/单位词 '(μmol' 全丢）；贴边判定容差 60px（>列切分 margin 偏移 15px，<列间隙之半 70px——容差 8px 时 margin 让左列块左缘 11px 越界致外扩失效）。
- **P1-4 marker（碎片聚类形）**：'f' 纯填充按 items 结构分类（re aspect 0.6-1.7=square、3线=triangle、曲线=circle、≥8线=unknown 星号天然排除）；**碎片聚类**——Alonso 每 marker=1 个 fs/f 主形状（2-2.4pt）+0-5 个 f 碎片（0.4-2pt 同色 0.137 灰度），63 个 marker 仅 ~16 有主形状；簇=3.2pt 聚合、质心加权（主形状×3）。图例带（重复+双聚集 y<80px 且 x<60%框宽 的词带）±20px marker 剔除。
- **P0-2 继承校验**：`_panel_axis_var_word`（panel 左带 1-4 字母词）vs donor label 变量——不同拒（AXIS_INHERIT_REJECTED）/panel 无词允许+FORCED_REVIEW/相同继承。`_inherit_shared_axis` 签名加 target（曾漏传 NameError）。
- **P0-3 反向吸附**：`points_page._snap_pixel_to_values`（X/Y 都做、系列自挂组、越 panel 边不吸附）；apply_to 改值后先 snap 再 recompute。
- **P1-5**：frame 级词序命名**禁用**（'ilex'/'ballota' 同排子图标题同行聚集防不住）；LegendParser 样式名门（纯符号/括号单位词不产样式；单字母保留——合成测试 'A'/'B' 图例合法，误检 'O' 靠 LLM 覆盖）；`_panel_legend_styles` 排除 panel 顶部 15% 标题带；LLM 触发放宽（系列名非空即触发）+ frame_semantic_words 喂 caption 候选词。
- **P1-6**：`_fmt_x_display`（month/category/单字母刻度型 X 组显示最近刻度 pixel 的 text 字母）。
- **P1-7**：X 刻度行剔除贴 plot 右缘 <15px 纯数字——p7 实测 X 组仍剩 ['100','150']，**未根治**（这两个词不在右缘带内，来源待查）。
- **P2-8 误差**：`_errorbars_from_polyline_segments`（折线 path 内 |Δx|<0.5pt 且 h≥2.5pt 竖线段=茎）——Fig2 误差 0→11-17 点/panel、探针 [1c] 误差重取一致（error_snapshot 需滤 None 后 sorted，探针曾崩）。
- **P2-9 列切分**：h_full（40% 宽横线）截短脊线区；margin 三重 min（6%宽/25%列宽/40% 相邻列距——73px margin 曾叠掉 140px 列间隙）；y2 收到底线+60px 裁文字带。
- **遗留（已按铁律停手）**：①F2 含图名框右下 d panel 0 点 6 轮未出（修掉 4 个真缺陷：列重叠/文字带/贴边容差/NameError；marker 43 个在块内但分析链某环节归零未定位）；②Chaudhary 全图框 panel 4-9 非确定抖动（主路径中下两排稳定 PASS）；③p7 X 组 ['100','150'] 残留；④sim 本轮未跑。

## 用户三次实测反馈修复（2026-10-06：误差覆盖/系列名"2"/LLM 预设官网化）

- **LLM 预设官网化（llm_providers.py）**：2026-10 官网 api-docs.deepseek.com 确认现行 API 模型仅 **deepseek-flash**（V4.1-Flash 服务）与 **deepseek-v4-pro**；**deepseek-chat/deepseek-reasoner 已不在官方文档**（V3/R1 时代旧 ID——用户配 reasoner 时 ping 可能通但语义调用 400/失效 → 系列命名静默失败显示 Series N）。DeepSeek base_url 官网原文 https://api.deepseek.com（无 /v1，兼容）；预设模型带说明文字。其他厂商同步官网：OpenAI gpt-5-mini/gpt-5/gpt-4o-mini、智谱 glm-4-flash(免费)/glm-4.6/glm-4.5v、Kimi kimi-k2-0905-preview/kimi-latest（moonshot-v1 移除）、OpenRouter/SiliconFlow/Ollama 模型名更新。
- **系列名"2" bug（E3b 添加图例后全变 2）**：用户框的图例区被 LegendDetector 识别成数字刻度行（'0','2','4'…），样式名门没挡纯数字 → 黑白图所有 marker 同色全归第一个样式名"2"。修：①LegendParser 样式名门加 `_is_numeric_text` 排除纯数值词；②apply_legend_selection 加**黑白防线**——styles 颜色两两距离 <30（近同色）时不做颜色重归属（无意义且全归一类），只按词序给未命名系列重命名。
- **误差覆盖 1/3→~90%**：竖线段茎检测门从 Δx<0.5pt/h≥2.5pt 放宽到 **Δx<1.2pt/h≥1.5pt**（出版商茎带轻微斜度/线宽、小误差棒段短）。Fig2 实测 32/34、39/43、32/36、40/43。
- 收官：探针 6/6、pytest 213 全绿。

## 用户四次实测修复（2026-10-06：流程顺序/重归属保序/LLM per-panel/动态列）

- **①流程顺序（用户钦定）**：框图→框图例图名（可跳过）→XY 定标→取点。`_on_legend_box` 图例应用后原直接 `_switch_stage("points")`（用户实测"跳过定标确认"）→ 改回 `_switch_stage("axis")`+axis_page.load_panel。
- **②图例重归属保序**：原逐点归属重建系列（dict 首现序=点出现序）→ 顺序混乱；改**按原系列整体映射**（系列主色→最近图例样式，色距≤60，>60 保留原名），单点不做归属；黑白防线（styles 两两色距<30）只按词序重命名未命名系列。用户"线条中间取点"=碎片聚类质心被垂直茎碎片拉偏——**P1-4 质心已用主形状×3 加权**，茎碎片（0.4-2pt 小片）权重极小，影响已大幅降低（观察项）。
- **③A LLM per-panel**：resolve_series_names 兼容 panel 语境输入 `[{"panel","panel_title_hint","series"}]`，payload 带 panels 字段，规则明示输出 "panel:series" 键；应用时按 panel 键优先。此前全局映射把 ballota 子图也标 ilex（用户 3 次实测错误）。
- **③B panel.title**：Panel 加 title 字段（to_dict/from_dict）；`_panel_title`（panel 顶部 12% 带内非数值词、居中簇 x 序拼接）——Alonso Fig2 实测 a/b='subsp. ilex'、c/d='subsp. ballota' ✓；build_rule_schema 提取为 experiment_factors（name/levels/value_source=panel_title/panel_map）。
- **③C 取点页动态列**：_apply_schema_headers 按 experiment_factors 展开因子列（"系列"+factors+X/Y/误差/...），行值 _row_values 对齐（panel_title 因子取 panel.title）；索引公式 1/2/3+nf（曾错位：factor 列被 x_name 覆盖、X 列丢失）；setColumnCount 同步（曾少"状态"列）。实测表头 ['系列','group','X','A','A-sd','误差类型','置信度','状态']、首行 ['O','subsp. ilex','F','7.226',...]。
- 收官：探针 6/6、pytest 全绿。遗留：首行系列名 'O' 单字母（LegendParser 误采，LLM 重命名覆盖）；"线条中间取点"观察项。

## V1/V2 A/B 取点对比（2026-10-06：用户五次实测全错，A/B 实锤 V2 改错三处）

- **A/B 方法**：版本备份 V1 引擎 vs V2 引擎同框选（Fig2 右上单子图+四子图框），V1 快照含第 5 轮矢量路径（批次 1 前）。
- **A/B 结果**：V1 单子图 21 点（只有●圆点，▲■从未取到=1/3 数据）但**全部贴月刻度**（中位偏差 5-6px、无假点）；V2 43 点其中 **6 个刻度间点（11-14px 偏差=线间假点）+每刻度计数大乱**（应每刻度 3 个，实测 {2:4,15:4,12:2...}），逆序对 V1 2→V2 6-7；叠图视觉确认 6-10 个红圈悬在折线间/拐点。误差：V1 无（vector_errorbars.py 是 V2 批次 4 新增）；V2 39-40 点配误差但含假茎。
- **V2 改错三处（diff 实锤）**：①P1-4 删了 V1 的 f 型判据（"纯填充须有曲线且无矩形"——只认●）——▲■ 主形状放行是对的，但**同时放进了误差棒帽的渲染碎片**（数百个 0.4-1.6pt 同色 f 小形状，我把它们误判为"marker 碎片"——实际主体是帽碎片）；②P1-4b 碎片聚类把帽碎片聚成假 marker（3.2pt 聚类门内碎片密度高）→ 线间/拐点假点+乱序；③P2-8 误差竖线段门放宽（Δx 0.5→1.2pt、h 2.5→1.5pt）把数据折线的近竖段当茎 → 乱误差。
- **核心误判**：Fig2 右上 drawing dump 里"63 marker 仅 16 主形状、数百 f 碎片"——碎片主体是**误差棒帽碎片**不是 marker 碎片（每误差棒 2 帽×63≈126 帽+渲染拆分），碎片聚类的前提就错了。
- **用户方案（取点按 V1+x 对齐误差）评估**：同意方向。V1 判据"宁可漏不乱"（●21 点位置全对）；▲■ 走主形状严格路径（f 型 3 线/re 且 1.8-3pt 真主形状尺寸带，不进碎片池）；全 marker 加**月刻度位置先验**（距最近 X 刻度 ≤8px 才收）；误差严格门（Δx<0.5pt/h≥2.5pt）+只在真 marker ±2pt 内配茎。报告已交用户，未改代码。
- **【验收方法论教训（本轮最大收获）】**：多轮未发现假点的原因=验收只断言总量指标（点数/Y 值域/误差点数），**总量上升掩盖假点混入**。今后取点类改动的验收必须含**位置正确性断言**：每点距最近 X 刻度 ≤8px、每刻度点数=系列数、叠渲染图视觉抽查。V2 四次实测修复轮（流程/保序/per-panel/动态列）本身没问题（探针 pytest 全绿），但取点核心被 P1-4b 打穿——外围全绿掩盖核心错误，回归范围必须包含用户实测路径的数据正确性。

## 取点回退裁定执行（2026-10-06：四条方案落地，V1 封板未动）

- **vector_markers.py 全量重写**：回 V1 严格判据（'fs'/'s' 带描边全认 + 'f' 纯填充只认曲线●）+ ▲■ 增量主形状路径（f 型 3线/re 且 **1.8-3.0pt 严格尺寸带**——真主形状 2.0-2.4pt，帽碎片 0.4-1.6pt 出局）；**碎片聚类彻底删除**（假点源头）。
- **月刻度位置先验**（engine._try_vector_markers）：marker 距最近 X 刻度 ≤8px 才收（X 组 ≥2 ticks 时启用），剔除数记 INFO 警告——线间/拐点假点保险丝。
- **误差严格回退**（vector_errorbars）：竖线段门回 Δx<0.5pt/h≥2.5pt；attach_errorbars x_tol 3→**2pt** + **对称校验**（茎上端≤marker中心+1、下端≥中心-1，分居两侧）；配不到留空绝不硬配。
- **验收指标升级**（此后取点类改动必跑）：①每点距最近 X 刻度 ≤8px（越界=0 才过）；②每刻度点数=系列数（异常仅允许"少"不允许"多"）；③误差只挂真点。Fig2 实测：越刻度=0、每刻度异常仅个别刻度少 1 点（宁漏勿乱）、误差 6-9 点/子图全挂真点。
- 点数现状：●全恢复+▲■部分恢复（18-21/63 每子图）——▲■ 主形状在该 PDF 仅部分 marker 有（其余 marker 确实只有碎片渲染，宁漏）。探针 6/6、pytest 全绿。

## 用户六次实测：重合漏点+误差不全 最终实证（2026-10-06，报告已交未改代码）

- **【推翻又一错误认知】"V1 只取●丢 ▲■"是错的**：▲■ 在 Alonso PDF 里是 **'fs' 带描边型**（fs+l3 / fs+re 2.0-2.4pt），V1 判据（带描边全认）**一直取得到**——V1 的 21 点本就是 7 个采样月 × ●▲■ 各 1 全对。Fig2 每子图真值=21 点不是 63（数据每 ~3 月采样 1 个）——"2/3 数据丢失"的整个叙事建立在误读上，碎片聚类的 43 点里多出的 22 个全是假货。回退判据后 marker 直出 21 与 V1 完全一致、逐点贴刻度（三层计数法定位：marker 直出 21→tracker 21→最终 20）。
- **重合漏点定位**：丢的 1 个=▲triangle 距刻度 **8.3px** 被上一轮加的 8px 刻度先验误杀（曲线交叉三符号叠处偏离半格）。修法：先验容差 8→12px（或刻度间距 25% 自适应）。
- **误差"半根棒"结构性缺陷（为什么难改的最终答案）**：PDF 里一根误差棒=**两条独立短竖线段**（marker 上下各一条，各 ~3.3pt，紧贴边缘），不是整体对象。三个连锁错误：①一段当一根完整棒配→误差只有半幅；②去重逻辑见上下两段在 marker 边缘相接（y 重叠 0.2pt）误判重复砍掉一段（21 棒→19 段）；③一对一配对（used 集合）闲置一半。此前多轮在扫描门限上摇摆（严了漏带线宽的茎、宽了把折线被拆的竖段当茎——折线下行段从 marker 外 2pt 才起笔）——根子是方向错：**不该裸扫全图配对，该以 marker 为锚**。
- **实证关键数据**：按 marker 锚定（±2pt x 带、宽门 1.5pt）**21/21 marker 上下两侧都有段（100% 结构覆盖）**——数据一直在，是取法切碎又对不上。折线段 vs 误差段区分判据：误差段紧贴 marker 边缘起笔、上下对称出现；折线段从 marker 外 2pt 起笔且不可能上下对称。
- **已交用户的方案（等拍板）**：①刻度先验 8→12px；②误差重构为 marker 锚定聚合（每 marker 上下 ±2pt 内找紧贴段，上段最高延伸端=error_upper、下段对称=error_lower，两段聚合全幅，不再全图扫描/去重/一对一分配）。验收断言：21/21 点全（含交叉重合）、贴刻度 ≤12px、误差 21/21 全幅。
- **方法论沉淀**：三层计数定位丢失环节；"以数据点为锚找误差"（用户上上轮提出的方向）才是正确形态——裸扫+配对模式在此类结构上必然顾此失彼。

## 通用性质疑与弱点全清单交底（2026-10-06 七次反馈：用户指控单文献特化，报告已交未改代码）

- **用户灵魂拷问**："你的方案适用于所有类型的图还是只适用 marker 图？"——答案：**不是通用的**（marker 锚定误差只适用矢量PDF+marker型+竖直对称棒；刻度先验只适用数据点恰落刻度线的图——**散点图/连续X轴图直接全灭，是上轮引入的最大通用性倒退**）。
- **用户实测两类新失败（V1 V2 都挂，从未做过的形态格子）**：①XY 轴只有数值没有刻度线——轴检测主路径依赖 Hough 轴脊/刻度短线，P5 标签边推断只在 Lyu 型调过且触发苛刻；②子图连在一起（共享边框/无空白缝）——whitespace 要空白谷、grid_by_spines 判据是 Chaudhary 型标定，连体边框型不匹配。
- **结构性根因三件套（已向用户交底）**：①**验收即标定**——探针断言具体文献具体数值，"过探针"="适配该文献"，通用性从未被度量；②**阈值全部硬编码**（8px/3.2pt/0.35/60px/8根…几十个魔法数字无配置层无降级提示）；③**形态覆盖矩阵只填 4 格**（{折线/marker/柱/散点}×{单图/网格/共享轴/连体/无框}×{矢量/位图}×{彩/黑白}×{误差画法}，真正验证过仅 Alonso/Chaudhary/Lyu/p7 四篇）。另：▲■主形状 1.8-3.0pt 尺寸带是 Alonso 标定（别家 3-6pt 漏收）；形状只认 ●▲■-短划四种；帽/门限皆单文献值；caption 字号门控按 Alonso 字体标定。
- **通用化出路（已列待用户拍板）**：短期=阈值收进"图表风格配置层"+检测失败明确降级提示；中期正解=**建 10-20 篇多样化文献回归集**（覆盖矩阵主要格子），任何改动验收=全回归集通过（机制性杜绝单文献特化）；两个新形态独立开发（无数值刻度线轴=数值标签带直接建组即 P5 推广不依赖右对齐假设；连体子图=按边框线/内部轴线证据切分）。用户定优先级：先建回归集还是先攻两个新场景。

## V3 通用化重构启动（2026-10-06：用户 50 条纲领，方案阶段未动代码）

- **用户裁定**：停止单论文补丁模式（实测两类新形态——无数值刻度线轴/连体子图——V1/V2 双败坐实特化）。50 条纲领：证据驱动/Candidate+Evidence 架构/控制点定标/多模型竞争/尺度归一化/Tier1-3 回归集/人机协同优先级/LLM 纯语义层。
- **审计产出**（自动化脚本 /tmp/audit_hardcode.py+JSON）：43 处文献名引用、**394 处数值阈值**（engine.py 116/chart_classifier 27/boxplot 25/marker_detector 25/legend 21）；关键 C 类（立即删）：刻度先验 ≤8px（散点图全灭）、柱布局 ≥8 根门；D 类（改自适应）：尺寸带/月字母/图例聚集/字号门控/切分谷脊判据等 12+ 处。
- **方案文档**：`docs/V3重构方案-20261006.md`——审计结论/覆盖矩阵（✗格：散点、纯线、无轴、连体、阴影带、扫描、中文轴）/Candidate 9 类结构/Evidence 10 类轴证据/控制点定标/6 模型竞争/降级机制/优先级链/Tier1≥500 合成+Tier2 20 篇真实+Tier3 对抗/指标管道（P&R/IoU/RMSE 能力雷达）/Phase1-14 计划（每 Phase 泛化出口判据）。
- **关键架构裁定**：轴定标=CalibrationControlPoint 系统（无轴线可定标，人工改控制点不改结果值）；tick 候选化（"0 10 20 30"无线也建组）；Panel 结构分割（连体=内边界+密度谷+轴重复，禁空白阈值）；ErrorbarCandidate 几何/语义分离；LLM off 必须全流程可跑。
- 待用户确认方案后进 Phase 2（Tier1 合成生成器+Tier2 选篇）。

## V3 方案二次审核修订（2026-10-06：6.1-6.6 六节补充）

- 双轨策略（用户钦定 V1 封板）：旧链继续服务启动.exe（只修崩溃不加形态补丁）；新链在 app/candidates|evidence|calibration 旁路生长 + --v3 flag 默认 off，能力雷达反超旧链基线后才切换；双轨期旧探针/pytest 每 Phase 必须全绿。
- Phase 顺序修订：Tier1 合成器（尺）先于框架重构（匠）——Phase 2a（合成器+GT+指标管道，旧代码基线雷达先行）/2b（Tier2 标注并行滞后）；4+ 阶段一律以 2a suite 为验收。
- Tier2 成本控制：GT 工具化（GUI 校核页一键导出 GT json——标注=正常提取流程+校对）；分层标注（10 全标+10 只标端到端+旧探针转 GT fixture）。
- 证据融合定案：首版证据向量+手工权重（缺失证据降总分不降维）+evidence_log（支撑 43 条解释与 44 条失败建议）；不上复杂模型。
- 局部尺度估计：text_height=OCR 词高直方图众数、line_width=stroke width 中位数、marker_size=小闭合形状尺寸中位数；估计失败 normalized_size 缺失降权不硬猜。
- 出口判据定值：旧基线实测+5% 为门槛；"阻止合并"落实为 scripts/v3_gate.py 预提交脚本（能力项下降>1% exit 1）。

## V3 方案三次审核修订（2026-10-06：§6.7 补 8 处缺口）

- 对照 50 条纲领复核：主骨架覆盖 43 条，补 8 处——①两级框选禁止条款（直接框 Panel 禁止再 Panel Detection；GUI 加「这是子图」选项）②控制点迁移（ticks→CalibrationControlPoint 一一映射，V1 工程 from_dict 兼容不回写）③全字段原始快照（original_x/original_error 等，追溯 sheet 双列）④纯折线点三级确定性（SAMPLED/NODE/UNRESOLVED 分级）⑤Unknown 误差导出中性列名（-error 非 -sd）⑥全局 CandidatePolicy（top1-top2 分差<0.05 进人工；候选不物理删除标记 REJECTED）⑦DOCX 输入（drawingML/chart XML 提取，Tier2 含 2 篇 Word）⑧尺度对抗档（合成器字体±50%/DPI 96-600 扰动验证归一化）。

## V3 节点计划（2026-10-06：用户钦定 8 节点+里程碑+人工测试项，§8）

M1 测试基线与尺（合成生成器+指标管道+旧代码能力雷达）→ M2 框架骨架（Candidate/Evidence+尺度估计+--v3 空转）→ M3 轴定标（控制点+模型竞争+无轴无刻度线，测失败案例A）→ M4 Panel 分割（连体+两级框选禁止条款，测失败案例B）→ M5 对象检测（16形状+Unknown+纯线三级+散点）→ M6 误差通用（全类型+几何语义分离+21/21 全幅）→ M7 表格+人审+LLM（扫描表格+强约束传播+LLM 差异报告）→ M8 反超切换（雷达反超旧链+v3_gate+切默认+EXE）。每节点达成即停、通知用户按测试项清单人工测试、确认后才进下一节点；M2-M7 用户测试走 --v3 新链，旧链保持对照。方案阶段完成，待用户确认后从 M1 开工。

## V3-M1 完成（2026-10-06：合成套件+基线雷达，首张泛化底数）

- **版本裁定落地**：V2 废弃不封版（方案 §9），主源码就地演进 V3，唯一禁区=V1 备份目录。
- **工具**：`scripts/v3_synth_gen.py`（matplotlib 合成生成器：axis 7 型×plot 5 型×err 5 型×layout 5 型×style×dpi 96-600×font 0.7-1.5，519/520 例+GT json；scatter 的 PathCollection 不吃 markeredgecolor——用 edgecolors）+ `scripts/v3_radar.py`（7 指标：panel_seg/panel_iou/axis_detect/tick P&R/point_recall/errbar_cover+分维度明细；评测器用 Alonso 实测自检 4/4 IoU0.9）。
- **基线雷达（519 例，radar_baseline.json）**：panel_seg 25.3% | axis_detect 48.5% | tick P 60.6%/R 61.6% | point_recall 28.9% | errbar_cover 18.6%。
- **分维度空洞（V3 重构靶点）**：layout r3x3 全灭 0%、single 85%>>多 panel；axis date 0%/no_spine 37%/no_tickline 38%（=用户实测失败案例A）/category 12%；plot line_only point 0%（纯折线全灭）、bar 多panel 4-5%、scatter point 19%；errbar band/cap_only 低。
- GT panel bbox 必须从原 fig（subplots_adjust 后）取 get_position——另建 fig 取位置会错位（曾致 IoU 全 0）。
- M1 待用户测试后进 M2（框架骨架）。

## M1 用户测试闭环（2026-10-06）

- 用户反馈：JSON 看不懂→已生成人类可读版 `v3test/tier1/radar_baseline_报告.md`（表格+空洞清单）；合成图类型存在（多样性确认）；Tier2 选篇授权我挑→20 篇定稿（方案 §10：Alonso/Chaudhary/Lyu/Kinose 锚点+1994-2025 跨年+1 中文何龙鑫）。
- M1 闭环，进 M2（Candidate/Evidence 框架骨架+局部尺度估计）。

## M1 闭环细节与 Tier2 定稿清单（2026-10-06）

- Tier2 20 篇完整清单（方案 §10）：锚点=2025-1 Alonso、2025-7 Chaudhary、20250507-2 Lyu、2025-27 Kinose；多样性=2025-22 Hassan 1994、2025-21 Guidi 2001、2025-15 Flowers 2007、2025-2 Bagrd 2008、2025-5 Calatayaud 2010、2025-13 Feng 2011、2025-24 Hoshika 2013、2025-28 Li 2016、2025-18 Gao 2017、2025-29 Li 2018、2025-4 Bhatia 2021、2025-8 Chen 2022、Picchi 2023、Jaakkola 2023、Gupta 2024、20250527-5-1 何龙鑫（中文文献——验证中文轴/标签）。
- 合成生成器两坑：matplotlib scatter 的 PathCollection 不接受 markeredgecolor（用 edgecolors）；GT panel bbox 必须从原 fig（subplots_adjust 后）取 get_position。
- v3_radar 的 tag 参数解析曾有 bug（输出固定 radar_run.json）——用 cp 副本 workaround（radar_baseline.json）。

## V3-M2 完成（2026-10-06：框架骨架，旧链零影响）

- **新目录 app/v3/**：candidates.py（Candidate 九类统一结构+五态 CandStatus+SourceTier 优先级链 5 级+Evidence 带人话 claim+ControlPoint 定标控制点+ScaleEstimate）、evidence.py（Provider 注册装饰器+加权融合 fuse：support×w−oppose×w，缺失证据不降维只降总分+evidence_log；EVIDENCE_WEIGHTS 首版手工权重，user_box=3.0/user_confirm=5.0 最高）、scale.py（estimate_scale：text_height=词高众数/line_width=stroke 中位数→Canny 兜底/marker_size=小闭合形状中位数，失败 None 降权不硬猜）、axis_providers.py（首批 3 Provider：ocr_labels 数值标签成行列→轴候选（无轴线可建）/numeric_sequence 单调等差支持度/hough_line 贴合度+build_axis_candidate 组装）。
- **冒烟验证**：单测融合/控制点 OK；集成 4 轴型（含 no_spine/no_tickline/dual_y）——**无轴线无刻度线的图轴候选照样建立**（14-18 标签 score 1.0）=失败案例 A 的框架层可行性已证。
- 回归：探针 6/6+pytest 213 绿（app/v3/ 纯新增，旧链零触碰）。
- M2 用户测试项已发，待确认进 M3（轴定标重构：控制点落地 GUI+六模型竞争）。

## V3-M3 完成（2026-10-06：控制点定标+无轴救援链，轴建组 48.5%→69.2%）

- **v3/calibration.py fit_axis**：ControlPoint 集合→四模型竞争（linear/log10/ln/datetime；datetime 仅 model_hint 声明时参与且独占——数值轴 timestamp 与 linear 数学等价会永远并列 1.0 打平；category 仅标签非纯数值时参与）；评分 0.85R²+0.15(1-6RMSE)，非单调×0.3；top1-top2 分差<0.05→conf=0.55 LOW_CONFIDENCE；输出旧链 AxisModel（GUI 零改动）；FitError frozen——整体替换不可逐字段赋值。
- **挂点教训（两轮走错）**：救援链首次挂在"双 None"分支+X_AXIS_ESTIMATED 分支都**没被走到**（date 例 x_axis_y 被刻度带兜底估出≠None）——**正确挂点=x_group is None 占位分支前**（轴位有无均可，刻度词采不到才救）；Y 同（y_left is None 前）。
- **ocr_axis_labels 重写**：行/列聚类从中位±σ 窗口改**一维间隔聚类取最大组**（多行并存时 σ 窗口全收——Y 轴带词混进 X 行的根因）；_parse_label_value 支持 YYYY-MM→月序数（date 档 0% 根因）；ticks 四元组 (pixel,value,label,kind)（曾三元组解包 ValueError 被 except 吞——异常必须透出成 warning 才查得到）。
- **效果**：雷达 axis_detect 48.5%→69.2%（linear 100%/dual_y 100%/log 93%/date 0→46%/no_spine 67%/no_tickline 48%）；tick P 60.6→54.3%（新轴组待人工确认的预期权衡）；date 例全链：7 日期标签→datetime R²=0.99→取点+位置先验正常。探针 6/6+pytest 绿。
- M3 用户测试项已发（重点=失败案例 A 在 exe 上实测）。

## M3 用户实测反馈处理（2026-10-06：Jothi et al.2024 p13/p14 复现）

- **用户报三 bug**（1×2/2×2 每子图双 X 行+四色图例 Amb/ECO2/EO/EO+CO2）：右/左列子图 Y 无、X 值错（类别兜底索引）、系列名全同串"Amb EC02EO EO+C02"。
- **系列名串机制锁定并修复**：图例行（横排 panel 顶部 12% 带内）被 _panel_title 当子图标题 join → experiment_factors.group 列整列=图例串。修：标题判据加"词数 ≤4 且总宽 <60% 子图宽"（真标题居中窄、图例行横跨全宽）。探针回归全绿。
- **剩余归 M4/M5**（节点计划内，不单篇打补丁）：左列 panel 丢（切分只出右列 b/d——panel 分割正主=M4）、X 类别兜底错行+点 1-3 个（对象检测=M5）、子图中缝 Y 轴（M4）。Jothi 入 Tier3 对抗集。
- **LLM 职责边界用户重申**：除取数值（pixel→value）外**全环节介入**——图理解/表格结构建立（多 treatment）/系列语义/单位/复杂标签；当前仅 resolve_series_names+schema 两处且用户实测未介入（触发/Key/静默失败待 M7 查）；M7 节点全量落地 LLM 语义层，数值提取保持唯一禁区。

## V3-M4 进行中（2026-10-06：结构化分割 v3_gate 首次实战回滚）

- **panel_seg.py 初版**（轴线证据+墨密度剖面谷+一维聚类切行列，全归一化参数）；接线优先位→**雷达 panel 25.3%→8.4% 大回归**（常规图密度谷/线簇切点错位把子图内部切开）；改兜底位（旧链单区时启用）→仍回归（single 85→54%、r1c2 4%——单图内部数据密度谷被当界）。
- **v3_gate 纪律首次实战**：能力下降>1% → 完全断开接线（代码保留）。恢复条件已写死在代码注释：**加"轴重复证据"二次校验**（每个切出区必须自带刻度标签行/列，否则切点无效——这是区分"真子图边界"与"子图内部密度谷"的本质判据）。
- 回滚后：抽样雷达 panel 24.1%/轴 73.7%/点 30.7%（恢复基线+），探针 6/6、pytest 绿。
- Jothi 在优先位时的积极信号（供 M4 续作参考）：左列 panel 回归+点数 1-3→14-18+V3 标签轴建立——结构化方向对，差在切点校验。
- M4 待续：轴重复校验+接线复验（含合成集 connected/r3x3 档）。

## V3-M4 阶段一收口（2026-10-06：校验版分割器安全复接）

- **轴重复校验落地**（panel_seg.py）：行级（每行底部±0.06h 带内 ≥3 数值/日期标签）+列级（每列左 0.10-0.15w 带 ≥3 标签）——共享轴兼容（标签可在行界稍下/列界稍左=邻区共享）；无文本层时退化为刻度带墨特征校验。校验失败的行/列与邻区合并（首行上扩/末行下扩）。
- **复接（兜底位）**：旧链 whitespace/grid 单区时启用。雷达：single **88%**（超基线 85——初版切坏 single 的问题被校验器根治）、connected 45%（+10）、r1c2 43%、panel 总 24.2%（基线波动带内）；探针 6/6+pytest 绿。
- **M4 未竟（阶段二清单）**：r3x3 仍 0%（行切分对共享轴网格证据不足——需"轴标题/panel 标签重复"证据增强）；connected 合成例切出 1（同因）；Jothi 完整四象限未达（我的窄框诊断不代表用户实测，待用户按其框法验证）。
- 教训沉淀：分割类改动必须"切点级校验"（密度谷≠边界），区级/行级校验都不够本质——刻度标签带才是子图存在的硬证据。

## M4 用户实测暴雷与止损（2026-10-06：兜底分割器二次回滚+位图根因）

- **用户实测**：M4 兜底分割器让 1×2 图 XY 定标从"半可用"变"全失败"；**手动框单个子图也无法定标**（证明堵点不止切分）。
- **止损**：兜底分割器接线 `if False` 关闭（代码保留；恢复条件=切点级校验重写+用户场景复现）。
- **Jothi 根因定论（用户手动框失败）**：该页子图是**位图型**（框内 PDF 文本层 0 词，OCR 提供刻度：Y='3','2','1' 3 词、X='2020-2021','2021-2022' **2 词**——用户原话"每个子图 2 个 X 刻度"实锤）；系列名串=OCR 连读（'PM130e03eC02'）。多处代码门槛要求刻度词 ≥3 才建轴——**两点即定线性轴，门槛数学上错**，已统一放宽 3→2（axis_providers+engine 救援）。放宽后该页位图轴检测仍未通（OCR 词与 AxisDetector 联调问题=M5 位图格正主，按铁律停钻）。
- **用户 LLM 布局方案采纳**：LLM 判断"上下共享 X 各自 Y/左右共享 Y 各自 X"→ 规则执行切分（LLM 不碰数值合规），列入 M7 LLM 语义层布局判断 Provider。
- 回归：探针主路径全 PASS（Chaudhary 全图框 7/9 panel 为已知非确定抖动，非本轮引入）；pytest 绿；抽样雷达 panel 23.6%/轴 78%（门槛放宽后轴 ↑）。
- 用户即时可用路径：位图子图先人工定标（定标页"图上添加刻度"点 2 个刻度即可建轴）。

## V3-M5 阶段一（2026-10-06：位图轴联调打通）

- **根因修复**：'2020-2021' 日期跨度刻度是**宽词**（宽≈plot 40%），_is_short 横宽门拒收（位图窄子图 X 全丢）。新增 `_date_span_tick_row`（正则 ^\d{4}[-/–]\d{2,4}$ + 同排对齐 + 轴线带内，**模式匹配比词宽本质**——日期跨度词必是刻度）+ 年份跨度→中点数值（'2020-2021'→2020.5；被 parse_tick 判年为 timestamp 但显示层 tick.text 反查正常，内部一致可用）。接入 X 行采集链（_nearest_tick_row 后、竖排补采前）。
- **Jothi 手动框单子图实测**：X 组 2 ticks（数值）+Y 组 3 ticks ✓ 全链通（此前 AXIS_NOT_FOUND）；取点 1-3 个（位图 CV 取点弱——M5 阶段二）。
- 回归：探针主路径全 PASS（Chaudhary 全图框 7/9 抖动=已知非确定）；pytest 绿。OCR 连读系列名（'PM130e03eC02'）待 M7 LLM 语义层修。

## V3-M5 阶段二诊断（2026-10-06：位图柱检测 4 轮停手，方案已列）

- **诊断链**：Jothi 子图=纯位图（矢量 0/整框嵌图）3 组×4 色分组柱状图（视觉确认 12 柱+带帽误差棒）；引擎图内 S>50 饱和域 12 个存在 ✓→BarChartParser 检出 0 → 根因两层：①基线锚定过滤（柱底须贴 plot.y2±12）对不精准 plot_bbox 全清空；②12 个域 y=37-345 实为**图例色块混入**（真数据柱区低饱和/色相分桶拆碎，S>50 门对科研低饱和配色过严）。
- **修复方案（三件套，下轮执行）**：①自适应饱和度门（相对背景饱和度分位而非固定 50）②图例带排除（图顶部横排色块行特征：色块+右侧词、同 y 排布）③锚定校验改"贴检测轴线上方带"而非 plot.y2；plot_bbox 用引擎真实 detection。
- 本轮交付保持 M5 阶段一（轴定标通）；回归绿。

## V3 统一交付批（2026-10-06：M5-3/M4-2/p7 收尾，回归全绿）

- **M5-3 三件套结局**：②图例带排除（顶部独立带<25%高+贴底豁免防矮柱误删）+③锚定容差 max(12, 6%plot 高)保留落地；**①自适应饱和门二分定位为合成图破坏源（双峰谷不稳）→回滚固定 50**，低饱和位图柱待分位数方案。教训：s_gate 波动把灰噪拉进候选致组变形。
- **M4-2 标签网格证据**：`_panel_label_grid`（(a)(b)(c)…连续字母完整性校验+行列聚类+间距中点切线）；接线=**强证据位**（仅标签网格成立才启用结构化分割，密度谷/线单独不触发——M4 两次回滚的安全位）。Jothi p13/p14 左列回归（2/4→3/4 panel；合成集无标签不误伤）。
- **p7 右轴词剔除**：右缘带 15px→max(15px, 8%plot宽) 落地；但 X 组类别词（WW/DS/MDS）采集失败是更深问题——遗留。
- **回归**：探针主路径全 PASS（Chaudhary 全图框 7/9=已知非确定抖动）；pytest 213 绿（一次段错误+一次 INTERNALERROR 均环境偶发重跑即过）。
- **遗留清单（如实）**：①位图柱检测（暗通道+低饱和，M5 续）②p7 类别词采集③F2 含图名右下 panel④系列名 OCR 连读（M7 LLM）⑤r3x3 合成档（Tier1 加 panel 标签选项后受益标签网格证据）。

## GitHub 仓库（2026-10-06：换机开发备份）

- **仓库**：`oniking099/ScientificFigureExtractor`（**私有**，main 分支）——V3 全部源码+519 例合成集+方案文档；首次提交=V3 重构进行时（M1-M5 阶段成果）。
- **推送要点**：本机 git 推 GitHub 必须配代理 `git config http.proxy/https.proxy http://127.0.0.1:12000`（首次 push "remote hung up" 即代理缺失）；.gitignore 已排 dist/build/logs/config/user.yaml（2.2GB dist 与用户 Key 不上传）。
- 换机开发流程：clone → conda 建 sfe 环境（requirements-gpu/cpu）→ 文献目录（数据汇总20250606）不在仓库——需另行拷贝。
- gh 账号：oniking099（keyring 认证）。

## 换机恢复方案（2026-10-06：AGENTS.md 已入仓库）

- 仓库根新增 **AGENTS.md**（ZCode/agent 自动读取的上下文入口）：环境/命令速查/六条纪律/进度快照/架构地图/git 注意——新机 clone 后开 ZCode 会话即自动接上。
- 用户如需完整记忆（含历史踩坑细节），可另拷 `C:\Users\pc\.zcode\cli\memories\projects\acp-dd460ce682075f31\memory\` 整目录到新机同路径（U盘/网盘）；不拷也能靠 AGENTS.md+方案文档开展。
