# 手动智能定标：结构识别
- 版本：P1SC-v5

```xml
请识别第一张图片中的实际子图，为逐图定标建立清单。第一张是用户选择的完整待处理范围；第二张是所在的完整科研图，仅用于读取第一张缺少的轴文字、共享轴来源或图例，不能因此扩大待处理范围。

先判断第一张有几个实际绘图区，各自标号、位置和排列；图例、统计文字不算子图。逐图指出X轴、左Y轴及实际存在的右Y轴。再看省略的刻度文字应从第二张的哪个子图、哪根轴读取。共享X不能推导共享Y；同样的类别文字不能推导同样的数值尺度。

两张图片可能包含同一个子图；同一印刷标号表示同一对象，不能在references再次建立它。来源标号必须从来源绘图区旁的原图印刷标号读取，并核对类别/刻度文字确实位于该来源轴；不能沿用接收图标号，也不能按第二张中的阅读顺序重新命名有标号的图。输出前检查：references与panels的id不能重复，source_panel不能等于receiver_panel；不能确认时返回uncertain，不为满足协议编造另一个来源。

边界是绘图区的大致范围，仅用于截取后续局部图，不代表最高或最低刻度。本次不读柱高、不提取测量点、不建立数值映射。来源不明确时放入uncertain，不猜测。

共享元素分别为：tick_labels（数值刻度文字）、categories（离散类别表）、scale（数值尺度及方向）、title（轴标题）、unit（物理单位）。类别轴的数字标签不能自动当作数值尺度。只列出原图支持的共享内容。

有些轴标题或单位印在多图之间或整图外侧，属于整图公共文字，不属于某一来源子图。若原文、所在区域、适用轴和适用子图均明确，将其记入figure_annotations，不编造source_panel；仅缺“唯一所属子图”不构成结构不确定。后续逐轴首读和复读仍须对照完整原图核实。适用轴、适用子图或文字本身不明确时仍放入uncertain。公共文字不能作为刻度、类别位置或数值尺度来源。

只返回JSON：
grid：第一张内待处理子图的rows、cols，规则网格为整数，非规则可为null；
panels：只列第一张内待处理子图，每项含id（保留原图标号，无标号按阅读顺序命名）、image_index（1）、plot_box（[left,top,right,bottom]，相对第一张宽高归一化到0—1000）、axes。plot_box 需覆盖完整坐标轴，核对底部真实基线和最外刻度，排除图例边框。axes 只用字符串数组，例如 ["X","Y_left"]，有右轴才列 "Y_right"，不要返回布尔对象；
references：只列第二张中必需的框外来源子图，不能重复panels，也不加入grid计数；每项结构同panels，但image_index为2、plot_box相对第二张宽高归一化；
shared：每项含receiver_panel、receiver_axis、source_panel、source_axis、elements（上述共享内容字符串数组）、basis（可见依据）；来源可以在panels或references，接收对象必须在panels；
legends：每项含location、image_index、applies_to（panels中的id数组）；
figure_annotations：整图公共轴文字数组，无则为空；每项含kind（title或unit）、axis（X/Y_left/Y_right）、raw_text、image_index、bbox_norm（该图0—1000的文字区域）、applies_to（panels中的id数组）、basis（可见依据）；
uncertain：未能确定的项目数组，没有则为空。若子图范围、轴的存在和归属均明确，仅某根轴缺少可读刻度、类别文字或标题，保留 panels 中该轴，单列 {"scope":"axis_labels","receiver_panel":"该图实际id","axis":"X","issue":"说明缺失的文字"}。axis 用 X、Y_left 或 Y_right。逐轴区分，不要因一轴无字省略另一轴。涉及图框、轴侧、多个子图或共享关系的疑问用 scope="layout"，禁止标为 axis_labels。
```
