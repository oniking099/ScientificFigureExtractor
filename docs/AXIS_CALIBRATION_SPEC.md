# AXIS_CALIBRATION_SPEC — XY 定标规格（核心能力）

## 机器先定标（第十二节：绝不要求用户从零手工定标）

WorkbenchEngine.analyze_target 自动完成：
轴检测（Hough+刻度带）→ 刻度筛选 → 语义解析（数值/日期/类别）→
六模型拟合选型（Linear/Log10/Ln/DateTime/Category + broken axis）→
AxisGroup（model_type/params/fit_error/confidence）。

## AxisGroup（第十五/十六节）

- 通用结构：role(x/y) × side(left/right/bottom/top)，不写死双轴
- 双 Y：plot 右侧 ≥3 数值刻度 → 自动建 Y2(right)；系列默认 Y1，
  存在 Y2 时第 2+ 系列启发式挂 Y2（待用户确认，可在 UI 换轴）
- 每组独立 ticks/model/pixel_to_value/confidence

## 用户可视化修正（第十一至十四节）

| 操作 | 入口 | 立即效果 |
|---|---|---|
| 拖动 Tick | 图中拖圆点（X 沿水平/Y 沿垂直） | 重拟合+全点重算 |
| 改 Tick 值 | 右侧表格 | 同上 |
| 添加 Tick | 「图上添加刻度」→选轴→点图→输值 | 同上 |
| 删除 Tick | 表格行删除按钮 | 同上 |
| 改坐标类型 | 下拉（linear/log10/ln/datetime/category） | 强制按该 transform 重拟合 |
| 改标签/单位 | 编辑对话框 | 元数据 |

重拟合后实时显示：模型类型/置信度/R²/nRMSE/刻度数/审核状态。
置信度阈值：≥0.85 自动通过，<0.6 强制审核（进 Problem Center）。

## 数学层

复用 AxisCalibrator（Least squares + R²/RMSE/单调性 + 模型比较 + broken
axis 分段拟合），AxisGroup ↔ AxisModel 双向转换（recalc.axis_model_of）。
Y 方向翻转由拟合参数符号天然处理（测试覆盖：像素向下增大、数值向上增大）。

## 局部重算链

Tick/模型变更 → RecalcEngine.refit_axis_group → recompute_panel
（各系列按各自 axis_group 换算，含 error_pixel_upper/lower 的误差重算）。
