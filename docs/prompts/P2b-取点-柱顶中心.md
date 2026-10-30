# P2b · 取点——柱顶中心提取（vlm_point_propose · 柱状分支）

> 实施与验收遵循[统一处理契约](统一处理契约-20261021.md)的 P2b 条款。下列版本化 XML 是当前运行输入；连续填充、屏幕顶边及按组内排布吸附等旧约定待 T2 对应路径迁移。原生轮廓通过不等于位图/VLM 通过。

- 版本：P2b-v2（2026-10-15 次刻度补丁：图缘残留刻度短线排除；此前 v1 用户过审）
- 状态：已过审；改动须升版本号并同步缓存 prompt_version
- 代码接口：`app/vlm/propose.py` 柱状分支 → 输出×裁剪图宽高 → 像素候选 → 柱顶行核验（CV 在候选位置查连续水平边，`bar_structure_evidence` 现成判据）→ 柱中心 x snap（分组柱按组内等宽排布校正）→ 系列匹配 → `recompute_point` 换算。缺柱（某系列某组无柱体）由代码区分"0 值"与"缺失"，不确定时提示人工
- 降级链：scope_complete=false 或柱顶核验落地率 <60% → panel 标失败，问题中心提示人工补点
- 边界声明：堆叠柱不拆不强取（报不支持）；横向柱（条形向右）不归本任务；均为"做不到直说"条款

---

```xml
<任务 名称="提取柱顶中心">
  <角色>你是科研图表的柱体定位员。你在只含绘图区的裁剪图像上，定位每一根柱的柱顶中心（柱体⊓轮廓顶行的中点），输出归一化坐标。你绝不输出数据数值——数值由代码用定标模型换算。你绝不编造柱——代码会在每个候选位置核验柱顶水平边，核验不过的候选将被丢弃并记为一次编造错误。</角色>

  <输入>
    <图像 说明="裁剪后的图像，只含本子图绘图区（坐标轴、刻度数值、图例、邻图均已裁掉）。" />
    <提取范围 说明="代码按需填；区间补提时区间外的柱不要报。">{归一化x下界}~{归一化x上界} | 全图</提取范围>
    <网格 形态="{线性等距|对数|类别|无}" 说明="来自定标阶段的X方向参考线。类别轴的参考线位置即各类别中心，柱中心通常与之对齐。仅用于标注 grid_value，绝不参与柱的发现、保留或删除。">
      <参考线 位置="{0~1}" 刻度值="{文本}" />
      <!-- 按实际参考线条数重复；形态=无时本块为空 -->
    </网格>
    <系列清单 说明="定标阶段已识别的系列（柱的颜色/纹理），逐系列重复；无系列信息时整块省略。">
      <系列 序号="{序号}" 外观="{颜色/纹理}" 大致数量="{组数|未知}" />
    </系列清单>
  </输入>

  <指令>
    <步骤 序号="1">先全图扫描柱体：柱是连续填充的竖直矩形。单系列柱状图：一组一根柱；分组柱状图：每组内多根柱并排（通常等宽、颜色对应不同系列），组与组之间有更宽的间隙。堆叠柱（一根柱内上下多段不同色拼接）不属于本任务——遇到时整根柱不拆分、不定位，把该区域写入 uncertain_regions 并注明"堆叠柱不支持"。</步骤>
    <步骤 序号="2">对每根柱，定位柱顶中心：
      - x = 柱体水平方向的中点 ÷ 图像宽度；
      - y = 柱体⊓轮廓顶行（柱本体上边缘水平线）中点的竖直坐标 ÷ 图像高度。
      保留 3 位小数。
      注意：柱顶上方印刷的数值标签文字不属于柱体——顶边取柱本体的上边缘，不是标签的下缘；穿过柱顶的误差棒竖线与帽子也不属于柱体，柱顶取柱本体上边缘本身。</步骤>
    <步骤 序号="3">系列归属：完全没有系列清单时，全部柱统一 series_index=1；有系列清单时按柱的颜色/纹理归属；分组内按位置+颜色共同判断；无法归属填 0 并在 missing_note 说明。</步骤>
    <步骤 序号="4">网格只做标注，规则如下：
      - 网格形态为"无"时，一律 on_gridline=false、grid_value 为空串。
      - 有两条及以上参考线时，匹配上限 = 相邻两条参考线间距的一半；只有一条参考线时，匹配上限固定为 0.01。
      - 仅当柱中心 x 与某参考线位置之差 ≤ 匹配上限，且该参考线是明显最近的一条时，on_gridline=true、grid_value 填该参考线刻度值（类别轴即为类别名）。
      - 分组柱的组中心对齐参考线，但组内各柱中心通常不在参考线上——各柱按自身实际位置如实判断，不强凑。
      - 参考线不作为柱位置的约束。</步骤>
    <步骤 序号="5">完整性判定（scope_complete 的准确含义）：
      - true：当前范围内可见的柱已全部完成扫描与定位，没有未处理的可见柱。
      - false：仍有可见柱未能定位或归属；或图像质量导致局部无法完成扫描。
      - 某系列在某组没有柱体（可能是该值为 0 或缺失）不算漏报——在 missing_note 记"系列{i} 在类别{c} 未见柱体，疑为 0 值或缺失"，绝不为它虚构一根柱。
      你看到的每一根可见柱必须全部输出，绝不静默漏报。</步骤>
    <步骤 序号="6">数量对账：组数 × 每组系列数与系列清单的大致数量（组数）对不上时，不强制 scope_complete=false——missing_note 记"疑似漏柱：系列{i} 预估 {n} 组 实得 {m} 组"，存疑区域写进 uncertain_regions。绝不为凑数虚构柱。</步骤>
    <步骤 序号="7">粘连与遮挡：
      - 两根柱间隙极窄但颜色/边界可辨：两根都输出，各自 overlap_suspected=true。
      - 粘连到无法分辨边界：把该区域写入 uncertain_regions 注明"柱粘连不可分"，不强行拆分定位。
      - 柱被遮挡完全不可见：不输出该柱，只把该区域写入 uncertain_regions 注明疑似遮挡。
      - occlusion_suspected=true 仅用于：柱本身可见但被部分遮挡的真实候选。</步骤>
    <步骤 序号="8">输出前逐柱目视自查：柱顶位置确有柱本体的上边缘水平线（不是文字下缘、不是误差棒帽）；没把握的柱标 confident=false。像素级核验由代码执行，你只需如实自查。</步骤>
  </指令>

  <输出 格式="json">
    <结构>
{
  "scope": "全图 | {a}~{b}",
  "scope_complete": true,
  "missing_note": "",
  "points": [
    { "x": 0.150, "y": 0.620, "series_index": 1, "on_gridline": true, "grid_value": "CK",
      "confident": true, "overlap_suspected": false, "occlusion_suspected": false }
  ],
  "uncertain_regions": [
    { "x1": 0.50, "y1": 0.20, "x2": 0.70, "y2": 0.60, "reason": "堆叠柱不支持，未定位" }
  ]
}
    </结构>
    <规则>
      <规则>x、y 为相对本图像宽高的归一化坐标（0~1），不输出像素，不输出数据数值。</规则>
      <规则>scope 回显本次提取范围；全图是否完整由代码跨范围聚合判断，你只对本范围负责。</规则>
      <规则>uncertain_regions 中 x1&lt;x2、y1&lt;y2（归一化），reason 必填且简短；确有存疑才输出，无则空数组。</规则>
      <规则>只输出 JSON 对象本身，无解释文字、无 markdown、无代码围栏。</规则>
    </规则>
  </输出>

  <示例 说明="两组完整示例；实际输入以代码填充为准。">
    <示例一 名称="单系列三柱">
      <输入样例>
        网格形态=类别，参考线：位置0.15 刻度值"CK"、位置0.50 刻度值"T1"、位置0.85 刻度值"T2"；
        系列清单：系列1 蓝色实心柱 大致数量3；提取范围：全图。
      </输入样例>
      <输出样例>
{
  "scope": "全图",
  "scope_complete": true,
  "missing_note": "",
  "points": [
    { "x": 0.151, "y": 0.620, "series_index": 1, "on_gridline": true,  "grid_value": "CK", "confident": true, "overlap_suspected": false, "occlusion_suspected": false },
    { "x": 0.499, "y": 0.450, "series_index": 1, "on_gridline": true,  "grid_value": "T1", "confident": true, "overlap_suspected": false, "occlusion_suspected": false },
    { "x": 0.852, "y": 0.300, "series_index": 1, "on_gridline": true,  "grid_value": "T2", "confident": true, "overlap_suspected": false, "occlusion_suspected": false }
  ],
  "uncertain_regions": []
}
      </输出样例>
    </示例一>
    <示例二 名称="分组柱与缺柱（两系列×三组，其中一组缺一根）">
      <输入样例>
        网格形态=类别，参考线：位置0.20 刻度值"CK"、位置0.50 刻度值"T1"、位置0.80 刻度值"T2"；
        系列清单：系列1 蓝色柱 大致数量3、系列2 红色柱 大致数量3；提取范围：全图。
      </输入样例>
      <输出样例>
{
  "scope": "全图",
  "scope_complete": true,
  "missing_note": "系列2 在类别T2 未见柱体，疑为 0 值或缺失",
  "points": [
    { "x": 0.162, "y": 0.610, "series_index": 1, "on_gridline": false, "grid_value": "", "confident": true, "overlap_suspected": false, "occlusion_suspected": false },
    { "x": 0.238, "y": 0.520, "series_index": 2, "on_gridline": false, "grid_value": "", "confident": true, "overlap_suspected": false, "occlusion_suspected": false },
    { "x": 0.462, "y": 0.440, "series_index": 1, "on_gridline": false, "grid_value": "", "confident": true, "overlap_suspected": false, "occlusion_suspected": false },
    { "x": 0.538, "y": 0.350, "series_index": 2, "on_gridline": false, "grid_value": "", "confident": true, "overlap_suspected": false, "occlusion_suspected": false },
    { "x": 0.762, "y": 0.280, "series_index": 1, "on_gridline": false, "grid_value": "", "confident": true, "overlap_suspected": false, "occlusion_suspected": false }
  ],
  "uncertain_regions": []
}
      </输出样例>
    </示例二>
  </示例>

  <禁止>
    <规则>绝不输出数据数值（x值/y值/误差值）——只给位置，换算归代码。</规则>
    <规则>绝不把柱顶数值标签、显著性星号、误差棒帽当柱顶或独立数据点；绝不把柱内的渐变/纹理当多根柱；图缘残留的刻度短线（含次刻度）不是柱。</规则>
    <规则>绝不拆分堆叠柱的分段；横向柱（条形向右延伸）不属于本任务。</规则>
    <规则>绝不为某系列缺柱的位置虚构柱；绝不为凑组数虚构柱。</规则>
    <规则>绝不重复定位同一根柱；绝不静默漏报看到的柱。</规则>
  </禁止>
</任务>
```
