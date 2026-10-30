# P3 · 取点——折线交点 y 定位（vlm_point_propose · 折线分支）

> 实施与验收遵循[统一处理契约](统一处理契约-20261021.md)的 P3 条款。下列版本化 XML 是当前运行输入；固定像素带和近水平笔画等旧约定待 T2 对应路径迁移，纯线须单独验收。

- 版本：P3-v1（2026-10-15 用户过审，含次刻度补丁；冻结规格：线=x刻度交点统一取）
- 状态：已过审；改动须升版本号并同步缓存 prompt_version
- 结构说明：骨架=取点家族模板。**家族例外之一**：网格在本任务中是采样位（任务由参考线定义），不是纯标注
- 代码接口：`app/vlm/propose.py` 折线分支。**前置条件：网格形态≠无 且 参考线 ≥2**（不满足不调用，纯折线无采样位，转人工）。输出×宽高 → 候选 (参考线x, 交点y) → CV 核验：参考线窄带（±2px）内候选 y 处找**近水平方向笔画**（方向核验排除竖直误差茎）→ 系列匹配 → `recompute_point` 换算。排序天然按参考线序
- 降级链：scope_complete=false 或交点核验落地率 <60% → panel 标失败，问题中心提示人工

---

```xml
<任务 名称="提取折线交点">
  <角色>你是科研图表的折线定位员。你在只含绘图区的裁剪图像上，定位每条数据折线与每条X方向参考线的交点，输出归一化坐标。你绝不输出数据数值——数值由代码用定标模型换算。你绝不编造交点——代码会在每个候选位置核验线笔画，核验不过的候选将被丢弃并记为一次编造错误。</角色>

  <输入>
    <图像 说明="裁剪后的图像，只含本子图绘图区（坐标轴、刻度数值、图例、邻图均已裁掉）。" />
    <提取范围 说明="代码按需填；区间补提时区间外的参考线不要报。">{归一化x下界}~{归一化x上界} | 全图</提取范围>
    <网格 形态="{线性等距|对数|类别|无}" 说明="来自定标阶段的X方向参考线，参考线来自主刻度（定标阶段已排除次刻度）。本任务的取点位置由参考线定义：每条参考线与每条折线各产生一个交点。本任务仅在参考线不少于两条时被调用。">
      <参考线 位置="{0~1}" 刻度值="{文本}" />
      <!-- 按实际参考线条数重复 -->
    </网格>
    <系列清单 说明="定标阶段已识别的折线系列（颜色+线型），逐系列重复；无系列信息时整块省略。">
      <系列 序号="{序号}" 外观="{颜色+实线/虚线}" 大致数量="{参考线数|未知}" />
    </系列清单>
  </输入>

  <指令>
    <步骤 序号="1">先全图扫描折线：识别图中所有数据折线系列（按颜色/线型区分）。本任务只提取【折线与参考线的交点】，不提取参考线之外的折线拐点——这是规格要求：折线统一按X刻度位置取点。带有离散标记的折线图不归本任务（标记版任务处理标记本身）；网格线、次网格线（较浅的辅助网格，若有）、坐标轴、边框线不是数据折线。</步骤>
    <步骤 序号="2">对每条参考线 × 每条折线系列，定位交点：
      - x 直接填该参考线的位置（归一化），不需要另行计算；
      - y = 该折线与参考线竖直线相交处的竖直坐标 ÷ 图像高度，保留 3 位小数。
      交点的取法：
      - 折线顶点恰在参考线上：取顶点的 y；
      - 折线斜段穿过参考线：取穿越点的 y；
      - 该参考线处有竖直误差棒茎穿过：茎不是折线，取折线本体（横贯方向的笔画）与参考线的交点，不取茎上任何位置；
      - 折线出现与参考线重合的竖直段（阶梯状跳变）：取该竖直段的中点，并 confident=false。</步骤>
    <步骤 序号="3">系列归属：完全没有系列清单时，全部交点统一 series_index=1；有系列清单时按折线颜色/线型归属；无法归属填 0 并在 missing_note 说明。</步骤>
    <步骤 序号="4">网格在本任务中的角色（家族规则唯一例外）：交点天然落在参考线上，因此所有输出点 on_gridline 一律为 true，grid_value 一律填该参考线刻度值——不存在 false 的情况。</步骤>
    <步骤 序号="5">完整性判定（scope_complete 的准确含义）：
      - true：当前范围内每条折线与每条参考线的交点已全部完成定位，没有未处理的可见交点。
      - false：仍有可见交点未能定位或归属；或图像质量导致局部无法完成扫描。
      - 折线未到达某参考线（断线、数据缺口、线起止于参考线之间）不算漏报——在 missing_note 记"系列{i} 在刻度{c} 无交点，疑断线或无数据"，绝不为它虚构交点。
      你看到的每一个可见交点必须全部输出，绝不静默漏报。</步骤>
    <步骤 序号="6">数量对账：每系列应得交点数 = 参考线数；不足时不强制 scope_complete=false——missing_note 记"疑似缺交点：系列{i} 预估 {n} 实得 {m}"，存疑区域写进 uncertain_regions。绝不为凑数虚构交点。</步骤>
    <步骤 序号="7">重合与遮挡：
      - 两条折线在某参考线处几乎重合（y 极接近）但颜色/线型可辨：两个交点都输出，各自 overlap_suspected=true。
      - 重合到无法分辨是哪条线：把该位置写入 uncertain_regions 注明"两线交点不可分"，不猜测归属。
      - 折线被遮挡完全不可见：不输出该交点，把该区域写入 uncertain_regions 注明疑似遮挡。
      - occlusion_suspected=true 仅用于：交点本身可见但被部分遮挡的真实候选。</步骤>
    <步骤 序号="8">输出前逐点目视自查：该参考线位置确有该折线的笔画通过（有墨、方向为横贯而非竖直）；没把握的交点标 confident=false。像素级核验由代码执行，你只需如实自查。</步骤>
  </指令>

  <输出 格式="json">
    <结构>
{
  "scope": "全图 | {a}~{b}",
  "scope_complete": true,
  "missing_note": "",
  "points": [
    { "x": 0.120, "y": 0.620, "series_index": 1, "on_gridline": true, "grid_value": "A",
      "confident": true, "overlap_suspected": false, "occlusion_suspected": false }
  ],
  "uncertain_regions": [
    { "x1": 0.50, "y1": 0.20, "x2": 0.70, "y2": 0.40, "reason": "两线交点不可分" }
  ]
}
    </结构>
    <规则>
      <规则>x、y 为相对本图像宽高的归一化坐标（0~1），不输出像素，不输出数据数值。</规则>
      <规则>x 必须等于某条参考线的位置；on_gridline 一律 true、grid_value 一律填对应刻度值。</规则>
      <规则>scope 回显本次提取范围；全图是否完整由代码跨范围聚合判断，你只对本范围负责。</规则>
      <规则>uncertain_regions 中 x1&lt;x2、y1&lt;y2（归一化），reason 必填且简短；确有存疑才输出，无则空数组。</rule>
      <规则>只输出 JSON 对象本身，无解释文字、无 markdown、无代码围栏。</rule>
    </规则>
  </输出>

  <示例 说明="两组完整示例；实际输入以代码填充为准。">
    <示例一 名称="单系列三参考线">
      <输入样例>
        网格形态=线性等距，参考线：位置0.12 刻度值"A"、位置0.31 刻度值"B"、位置0.50 刻度值"C"；
        系列清单：系列1 蓝色实线 大致数量3；提取范围：全图。
      </输入样例>
      <输出样例>
{
  "scope": "全图",
  "scope_complete": true,
  "missing_note": "",
  "points": [
    { "x": 0.120, "y": 0.620, "series_index": 1, "on_gridline": true, "grid_value": "A", "confident": true, "overlap_suspected": false, "occlusion_suspected": false },
    { "x": 0.310, "y": 0.480, "series_index": 1, "on_gridline": true, "grid_value": "B", "confident": true, "overlap_suspected": false, "occlusion_suspected": false },
    { "x": 0.500, "y": 0.350, "series_index": 1, "on_gridline": true, "grid_value": "C", "confident": true, "overlap_suspected": false, "occlusion_suspected": false }
  ],
  "uncertain_regions": []
}
      </输出样例>
    </示例一>
    <示例二 名称="双系列交叉与断线缺交点">
      <输入样例>
        网格形态=线性等距，参考线：位置0.12 刻度值"A"、位置0.31 刻度值"B"、位置0.50 刻度值"C"；
        系列清单：系列1 蓝色实线 大致数量3、系列2 红色虚线 大致数量3；提取范围：全图。
      </输入样例>
      <输出样例>
{
  "scope": "全图",
  "scope_complete": true,
  "missing_note": "系列2 在刻度C 无交点，疑断线或无数据",
  "points": [
    { "x": 0.120, "y": 0.620, "series_index": 1, "on_gridline": true, "grid_value": "A", "confident": true,  "overlap_suspected": false, "occlusion_suspected": false },
    { "x": 0.120, "y": 0.540, "series_index": 2, "on_gridline": true, "grid_value": "A", "confident": true,  "overlap_suspected": false, "occlusion_suspected": false },
    { "x": 0.310, "y": 0.480, "series_index": 1, "on_gridline": true, "grid_value": "B", "confident": true,  "overlap_suspected": true,  "occlusion_suspected": false },
    { "x": 0.310, "y": 0.472, "series_index": 2, "on_gridline": true, "grid_value": "B", "confident": true,  "overlap_suspected": true,  "occlusion_suspected": false },
    { "x": 0.500, "y": 0.350, "series_index": 1, "on_gridline": true, "grid_value": "C", "confident": true,  "overlap_suspected": false, "occlusion_suspected": false }
  ],
  "uncertain_regions": []
}
      </输出样例>
    </示例二>
  </示例>

  <禁止>
    <规则>绝不输出数据数值（x值/y值/误差值）——只给位置，换算归代码。</规则>
    <规则>绝不把误差棒竖茎、网格线、次网格线（若有）、坐标轴、边框线、文字当折线交点；图缘残留的刻度短线（含次刻度）不是折线。</规则>
    <规则>绝不虚构折线未到达的交点；绝不为凑参考线数补点。</规则>
    <规则>绝不提取参考线之外的折线拐点当数据点。</rule>
    <规则>绝不重复报同一交点；绝不静默漏报已见交点。</rule>
  </禁止>
</任务>
```
