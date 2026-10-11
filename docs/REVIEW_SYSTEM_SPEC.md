# REVIEW_SYSTEM_SPEC — 审核系统规格

## 两层审核界面

1. **工作台核验页**（新主路径）：三联视图（原图 / 标注图 / 数据表）
   - 表格选中行 → 两图自动 centerOn 该点并画黄色高亮环
   - 图上点击点 → 表格滚动定位（点击/双击交互）
2. **批量模式审核窗口**（旧路径保留）：完成后从任务列表进入

## 点编辑能力（第二十八至三十节）

| 操作 | 交互 | 结果 |
|---|---|---|
| 添加点 | 「图上添加点」→ 点击 marker 中心 → 输值 | 像素→轴换算入表，source=manual |
| 移动点 | 直接拖动图中圆点 | 像素更新 → 自动重算 X/Y/Error |
| 精确编辑 | 双击表格行 → Point Editor | 改 Y/误差/类型/系列；original 保留 |
| 删除点 | 选中行 → 删除 | 记入 Corrections（field=__delete__） |
| 系列 | 系列过滤下拉；批量改名（批量模式） | 全程留痕 |

## Problem Center（第三十一节）

来源：轴置信度 <0.6、点置信度 <0.6、Panel 警告、Validation 异常。
每条记录 target/panel/point 三级定位键；点击 → WorkbenchWindow 切到对应
阶段页并高亮对应对象。

## 状态机（每点/每系列/每轴）

AUTO_PASSED → (用户查看) → CONFIRMED
PENDING / FORCED_REVIEW → 人工处理 → CONFIRMED 或 MANUAL_CORRECTED
MANUAL_CORRECTED 永远保留 original_*，导出双列对照。
