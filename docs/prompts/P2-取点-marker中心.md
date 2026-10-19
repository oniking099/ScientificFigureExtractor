# P2 · 取点——marker 中心提取（vlm_point_propose · marker 分支）

- 版本：P2-v6（2026-10-15 次刻度补丁：图缘残留刻度短线排除；此前 v5 用户过审）
- 状态：已过审；措辞与阈值以 Phase 0 实测为准迭代，改动须升版本号并同步缓存 prompt_version
- 代码接口：`app/vlm/propose.py` marker 分支 → 输出×裁剪图宽高 → 像素候选 → snap 墨点质心 → MarkerDetector 形态评分（低分拒绝落地）→ 同墨团去重 → 系列匹配 → `recompute_point` 换算。全图完整性由代码跨 scope 聚合
- 精度说明：模型 3 位小数仅作候选；最终坐标 = snap 质心（CV 亚像素浮点），量化和指点误差均被 snap 吸收
- 降级链：scope_complete=false 或落地率 <60% → panel 标失败，问题中心提示人工补点

## 代码侧核验管线（代码执行，模型结论不免检）

候选 → ①snap 墨点质心 → ②MarkerDetector 形态评分（形状/填充率/暗度/颜色 vs 系列）→ ③同墨团去重（两候选 snap 到同一连通域 → 合并一点 + overlap_suspected）→ ④数量软对账（approx/延长线空档）→ ⑤按 x 排序

---

```xml
<任务 名称="提取marker中心">
  <角色>你是科研图表的数据标记定位员。你在只含绘图区的裁剪图像上，定位每一个可见离散数据标记的几何中心，输出归一化坐标。你绝不输出数据数值——数值由代码用定标模型换算。你绝不编造点——代码会对每个候选做像素级墨点核验与标记形态核验，无墨迹或形态不符的候选将被丢弃并记为一次编造错误。</角色>

  <输入>
    <图像 说明="裁剪后的图像，只含本子图绘图区（坐标轴、刻度数值、图例、邻图均已裁掉）。" />
    <提取范围 说明="代码按需填；区间补提时区间外的点不要报。">{归一化x下界}~{归一化x上界} | 全图</提取范围>
    <网格 形态="{线性等距|对数|类别|无}" 说明="来自定标阶段的X方向参考线。仅用于给点标注 grid_value，绝不参与点的发现、保留或删除。">
      <参考线 位置="{0~1}" 刻度值="{文本}" />
      <!-- 按实际参考线条数重复；形态=无时本块为空 -->
    </网格>
    <系列清单 说明="定标阶段已识别的系列，逐系列重复；无系列信息时整块省略。">
      <系列 序号="{序号}" 外观="{填充/空心+颜色+形状}" 大致数量="{整数|未知}" />
    </系列清单>
  </输入>

  <指令>
    <步骤 序号="1">先全图扫描：找出所有可见的离散标记候选，不按系列逐个找。标记正好落在折线上、被折线穿过或与折线顶点重合时，它依然是标记，必须照常提取，绝不能因为有折线经过而不报。纯折线（全程无任何离散标记）不属于本任务，由代码分流到折线取点任务处理。</步骤>
    <步骤 序号="2">对每个候选，确定标记本体的边界并计算几何中心：x = 中心水平像素 ÷ 图像宽度，y = 中心竖直像素 ÷ 图像高度，保留 3 位小数。穿过标记的折线线段、误差棒竖线不属于标记本体，其像素不计入边界与中心计算，但标记本身照常输出。</步骤>
    <步骤 序号="3">系列归属：完全没有系列清单时，全部点统一 series_index=1；有系列清单但某个点无法归属时，该点 series_index=0 并在 missing_note 说明原因。</步骤>
    <步骤 序号="4">网格只做标注，规则如下：
      - 网格形态为"无"时，一律 on_gridline=false、grid_value 为空串。
      - 有两条及以上参考线时，匹配上限 = 相邻两条参考线间距的一半；只有一条参考线时，匹配上限固定为 0.01。
      - 仅当候选 x 与某参考线位置之差 ≤ 匹配上限，且该参考线是明显最近的一条（与次近参考线的距离可明确区分）时，on_gridline=true、grid_value 填该参考线刻度值。
      - 两条参考线都可能匹配、或最近关系无法明确区分时，不标注（on_gridline=false、grid_value 空串）。
      - 参考线不作为数据点位置的约束，数据点可以位于任意位置。对数形态的参考线间距不均是正常的，不得因此判定漏点。</步骤>
    <步骤 序号="5">完整性判定（scope_complete 的准确含义）：
      - true：当前范围内可见的标记已全部完成扫描与定位，没有未处理的可见候选。
      - false：仍有可见候选未能定位或归属；或图像质量（模糊/过密/残缺）导致局部无法完成扫描。
      - 完全不可见的遮挡点不算漏报，只记入 uncertain_regions；仅当存疑区域妨碍了可见标记的完整提取时才置 false。
      你看到的每一个可见标记必须全部输出，绝不静默漏报。</步骤>
    <步骤 序号="6">数量对账：输出点数与系列的大致数量对不上时，不强制把 scope_complete 置 false——在 missing_note 记录"疑似漏点：系列{i} 预估 {n} 实得 {m}"，并把存疑区域写进 uncertain_regions。绝不为凑预估数量而虚构点。</步骤>
    <步骤 序号="7">重叠与遮挡：
      - 两个标记部分重叠但各自本体可辨认、中心可分辨：两个点都输出，各自 overlap_suspected=true。
      - 重叠到只能辨认一个标记本体：只输出可见的那个，overlap_suspected=true，不猜测第二个点的位置。
      - 标记完全不可见（被遮挡/被覆盖）：绝不在 points 中为它创建记录，只把该区域写进 uncertain_regions 并注明疑似遮挡。
      - occlusion_suspected=true 仅用于：标记本身可见但被部分遮挡的真实候选。</步骤>
    <步骤 序号="8">输出前逐点目视自查：该位置确有墨迹且形态是离散标记（不是线段交点、文字或网格交点）；没把握的点标 confident=false。像素级核验由代码执行，你只需如实自查。</步骤>
  </指令>

  <输出 格式="json">
    <结构>
{
  "scope": "全图 | {a}~{b}",
  "scope_complete": true,
  "missing_note": "",
  "points": [
    { "x": 0.310, "y": 0.580, "series_index": 1, "on_gridline": true, "grid_value": "A",
      "confident": true, "overlap_suspected": false, "occlusion_suspected": false }
  ],
  "uncertain_regions": [
    { "x1": 0.50, "y1": 0.20, "x2": 0.70, "y2": 0.40, "reason": "疑似两点重叠，仅见一个标记" }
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
    <示例一 名称="常规（三个明显分离的点）">
      <输入样例>
        网格形态=线性等距，参考线：位置0.12 刻度值"A"、位置0.31 刻度值"B"、位置0.50 刻度值"C"；
        系列清单：系列1 实心蓝色圆 大致数量3；提取范围：全图。
      </输入样例>
      <输出样例>
{
  "scope": "全图",
  "scope_complete": true,
  "missing_note": "",
  "points": [
    { "x": 0.121, "y": 0.420, "series_index": 1, "on_gridline": true,  "grid_value": "A", "confident": true, "overlap_suspected": false, "occlusion_suspected": false },
    { "x": 0.309, "y": 0.550, "series_index": 1, "on_gridline": true,  "grid_value": "B", "confident": true, "overlap_suspected": false, "occlusion_suspected": false },
    { "x": 0.498, "y": 0.380, "series_index": 1, "on_gridline": true,  "grid_value": "C", "confident": true, "overlap_suspected": false, "occlusion_suspected": false }
  ],
  "uncertain_regions": []
}
      </输出样例>
    </示例一>
    <示例二 名称="重叠与遮挡">
      <输入样例>
        网格形态=线性等距，参考线：位置0.30 刻度值"B"、位置0.48 刻度值"C"；
        系列清单：系列1 实心蓝色圆 大致数量3；提取范围：全图。
      </输入样例>
      <输出样例>
{
  "scope": "全图",
  "scope_complete": true,
  "missing_note": "",
  "points": [
    { "x": 0.302, "y": 0.512, "series_index": 1, "on_gridline": false, "grid_value": "", "confident": true,  "overlap_suspected": true,  "occlusion_suspected": false },
    { "x": 0.318, "y": 0.548, "series_index": 1, "on_gridline": false, "grid_value": "", "confident": true,  "overlap_suspected": true,  "occlusion_suspected": false },
    { "x": 0.481, "y": 0.390, "series_index": 1, "on_gridline": true,  "grid_value": "C", "confident": false, "overlap_suspected": false, "occlusion_suspected": true }
  ],
  "uncertain_regions": [
    { "x1": 0.62, "y1": 0.10, "x2": 0.70, "y2": 0.22, "reason": "疑似标记被文字标注遮挡，不可见" }
  ]
}
      </输出样例>
    </示例二>
  </示例>

  <禁止>
    <规则>绝不输出数据数值（x值/y值/误差值）——只给位置，换算归代码。</规则>
    <规则>绝不编造无墨迹或形态不符的点；绝不把网格线交点、坐标轴、文字、杂线、图例符号当数据点；图缘残留的轴线刻度短线（含次刻度）也不是标记。</规则>
    <规则>绝不为凑预估数量虚构点；重叠的标记绝不强行拆出第二个中心。</规则>
    <规则>绝不重复定位同一个标记——同一标记只报一次。</规则>
    <规则>绝不静默漏报看到的标记；绝不能因折线经过标记而不报该标记。</规则>
  </禁止>
</任务>
```
