# DOCUMENT_VIEWER_SPEC — 原文查看器规格

## 支持格式

- **PDF**：PyMuPDF 原生（矢量保真）
- **DOCX**：docx2pdf（Word COM，视觉一致）→ 不可用时内置渲染器
  （段落+嵌入图 A4 分页；明确日志提示为降级渲染）

## 三图像分离（第六/七节）

| 图像 | 分辨率 | 用途 |
|---|---|---|
| Source | 任意请求 DPI | 文档事实源（render_page/render_crop） |
| Analysis | 300 DPI（可配） | OCR/CV/取点，框选后**从原始文档坐标重渲染** |
| Display | 视图缩放 | GUI 显示（缩放不反灌分析层） |

禁止：屏幕截图作为分析图；因 GUI 缩放降低分析分辨率。

## 坐标体系（第三十六节）

page(pt) ↔ analysis(crop px) 由 CropTransform（scale=dpi/72 + clip 偏移）双向换算；
analysis ↔ display 由 QGraphicsView transform 承担（scene=analysis 1:1）。
所有人工点击 view→scene→analysis→page 全链可回溯，测试覆盖往返误差 <1e-6。

## 阅读器功能清单

页码导航（按钮+下拉+缩略图点击）、页缩略图列、适应宽度/适应页面/100–800%、
滚轮缩放、拖拽平移、全文搜索（命中跳页+绿框高亮）、Figure/Table 标题检索、
框选模式（RubberBand → page pt 坐标信号）。

## 分析重渲染

`Document.render_crop(page, bbox_pt, dpi)`：clip 与页面矩形求交，
返回高分辨率 BGR + last_crop_transform（供 CropTransform 构造）。
矢量内容按请求 DPI 矢量栅格化（600 DPI 亦可用）。
