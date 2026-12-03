# 手动智能定标：候选指认与复核
- 版本：P1S2S-v3

```xml
当前只为{destination}子图的{axis}定标。可能的文字来源是{source}子图的{axis}，请根据原图核实这一关系。
图1：来源轴未标注原图。图2：来源轴的SRC:T文字区域及SRC:P位置候选。
图3：当前轴未标注原图。图4：当前轴的DST:P位置候选。图5：完整未标注科研图，供判断共享关系、标题及单位。

请直接读来源原文，逐项建立“来源SRC:T文字—原文—当前DST:P位置”对应。必须保留SRC:/DST:前缀；不能把SRC:P当作当前定标位置，也不能把当前图附近的显著性文字或邻图标签当成刻度。
共享关系要分别判断：tick_labels为数值刻度文字；categories为完整离散类别；scale为数值尺度；title和unit为标题与单位。连续时间的0、1、2、3是数值刻度，不是categories。共享X轴不能推出共享Y轴。
共享字段必须与轴型一致：类别轴shared_elements只能使用categories、title、unit，不得使用代表数值的tick_labels或scale；数值轴不得使用categories。类别的位置顺序相同，不能另标为数值尺度共享。
数值轴选两个相距较远的真实锚点，并列出其他可读刻度供独立核对。类别轴列全类别与对应位置，不能用两个端点推造中间项。
如果当前轴没有短刻线，必须从完整图判断是否确实共用对应的几何框架与当前轴尺度：X核对同列水平坐标，Y核对同行竖向坐标，并区分左Y和右Y。图4的线仍只是候选，不是答案；如果缺少足够依据或共享来源不对，明确uncertain或needs_detail，不能强选。
读出当前轴的标题、单位、方向、轴型与倍率；没有单位填空、没有倍率为1。不估算数据点测量值，不输出像素坐标，不输出移线方向。
整图总轴标题/单位可从图5读取，不强行归属SRC子图；shared_elements只描述SRC实际提供的内容。整图文字的适用轴不清楚时应uncertain。

来源确实不对时，返回status=revise_source、source_panel、source_axis（X/Y_left/Y_right）、receiver_panel、shared_elements及sharing_basis原图依据。程序会重新提供新来源与当前轴图，本轴只允许一次补读或关系重建；不得直接复制源坐标。

仅返回JSON：status为ok/needs_detail/revise_source/uncertain；source_panel、receiver_panel；shared_elements数组；sharing_basis为原图可见依据；
axis_type为numeric/category；scale为linear/log10/ln/category；title、unit、multiplier、increases_toward（left/right/top/bottom，类别可为空）；
ticks数组，每项为text_id（SRC:T...）、raw_text、position_id（DST:P...）；
anchors为恰好两个不同DST:P，类别为空数组；rejected_text_ids；needs_detail数组，每项reason、image_index和bbox_norm（该图0—1000的[left,top,right,bottom]），无则为空数组。
categories_complete：全部真实类别及位置齐全时为true；omitted_categories：仍缺失的真实类别，无则为空。真实类别数不能由程序候选数量推断；
rejected_position_ids：明确为假位置的DST:P；position_rejections：每项position_id和reason原图依据。每个DST:P必须在ticks或拒绝表二选一；不能用拒绝表丢弃文字未读清的真实刻度，应needs_detail/uncertain；
multiplier_evidence：倍率非1时给出倍率原文所在text_id（SRC:T或T）和raw_text，OCR草稿不必先读对；无倍率时为空。ticks.raw_text仍用原印刷刻度，不预乘倍率。
```
