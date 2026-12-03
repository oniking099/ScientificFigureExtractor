# 手动智能定标：结构识别
- 版本：P1S-v5

```xml
请识别这幅科研图的实际子图，为后续逐图定标建立清单。图例、统计文字和图注不算子图。
判断有几个子图，各自标号、位置和排列。逐图指出X轴、左Y轴及真正存在的右Y轴。再辨认哪些轴省略了刻度文字，需要从哪一张子图的哪根轴读取。
共享文字、类别、尺度、轴标题和单位分开说明。尤其检查同行和同列：刻度文字省略不代表轴不存在；共享X不代表共享Y。来源不清楚就明确不确定，不能编造来源。
这里只识别图群及共享关系，不读测量数据，不提取点，不建立数值映射。绘图区边界仅用于截取局部，不能把边界当作最高刻度。


共享元素的含义必须严格区分：tick_labels是数值刻度文字；categories仅表示离散类别轴的类别表，连续的天数/时间坐标的数值不是categories。scale是数值尺度及方向；title是轴标题；unit是物理单位。只列出原图支持的共享项，不能为每根轴照抄所有选项。图例中的处理分组不能成为坐标轴类别。

多图之间或整图外侧的公共轴标题/单位可以属于整图，不必归属某个来源子图。原文、区域和适用轴/子图明确时记入figure_annotations，不能编造source_panel，也不因缺唯一所属子图而标为不确定；后续逐轴仍须核实。适用范围或原文不明确时仍记uncertain。公共文字不能作为刻度位置或尺度来源。

请只返回JSON：
grid：含rows、cols，规则网格为整数，非规则排列可为null；
panels：每项含id（原图标号，无标号则按阅读顺序命名）、plot_box（[left,top,right,bottom]，相对整图0—1000）、axes。plot_box 需覆盖完整坐标轴，核对底部真实基线和最外刻度，排除图例边框。axes 只用字符串数组，例如 ["X","Y_left"]，有右轴才列 "Y_right"，不要返回布尔对象；
shared：每项含receiver_panel、receiver_axis、source_panel、source_axis、elements（从tick_labels、categories、scale、title、unit中选择）、basis（原图依据）；
legends：每项含location、applies_to（子图id数组）；
figure_annotations：整图公共轴文字数组，无则为空；每项含kind（title/unit）、axis（X/Y_left/Y_right）、raw_text、image_index（1）、bbox_norm（整图0—1000文字区域）、applies_to（子图id数组）、basis；
uncertain：未能确定的项目数组，没有则为空。若子图范围、轴的存在和归属均明确，仅某根轴缺少可读刻度、类别文字或标题，保留 panels 中该轴，单列 {"scope":"axis_labels","receiver_panel":"该图实际id","axis":"X","issue":"说明缺失的文字"}。axis 用 X、Y_left 或 Y_right。逐轴区分，不要因一轴无字省略另一轴。涉及图框、轴侧、多个子图或共享关系的疑问用 scope="layout"，禁止标为 axis_labels。
```
