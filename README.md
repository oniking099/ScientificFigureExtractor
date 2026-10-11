# ScientificFigureExtractor

科研论文图表数据提取与人工校核工作台（Windows EXE）。

机器负责计算，人负责判断：原文阅读 → 人工框选（或自动发现）→ XY 轴定标确认/修正
→ 自动取点 → 三联核验修正 → Raw/Final 分离导出。全程不依赖大模型（LLM 仅可选语义增强）。

从科研论文 PDF / JPG / JPEG / PNG / TIFF / BMP 中自动识别折线图、柱状图、散点图、
箱线图、多系列图、多子图、组合图、误差棒与表格（含跨页表格），重建定量数据并导出
Excel / CSV / JSON，提供人工审核界面与 Debug Overlay。

## 核心原则

- **OCR / CV / 数学 / LLM 职责严格分离**：OCR 只识别文字及位置，OpenCV/NumPy/SciPy
  负责图形结构，数学模型负责像素→数据映射，LLM 只做语义理解（可选，不可用时自动降级）
- **统一 ComputeManager**：所有模块经它获取计算设备；Auto 模式优先 CUDA，
  GPU 不可用自动回退 CPU 并提示，OOM 自动降 batch 重试
- **可追溯**：每个数据值可回溯到文件/页码/Figure/Panel/Series/bbox/坐标轴与映射过程

## 快速开始

**普通用户（推荐）**：双击项目根目录的 **`启动.exe`**。它会自动完成全部环境工作：
定位/创建 conda 环境（Python 3.11）→ 检查/安装依赖（首次约 5-15 分钟，之后秒级）→ 启动 GUI。无需任何命令行操作。

**开发者命令行方式**：

```bash
conda activate sfe                      # 或使用启动器自动创建的环境
python -m app.main --check-env          # 环境自检（不启动 GUI）
python -m app.main                      # 启动 GUI
python scripts/build_launcher.py        # 重新打包 启动.exe
```

## 运行测试

```bash
python -m pytest tests -q
```

## 打包 EXE（Phase 16）

```bash
python scripts/build_exe.py
```

## 项目结构

见 `docs/ARCHITECTURE.md`。开发阶段状态见 `docs/DEVELOPMENT_PLAN.md`。

| Phase | 内容 | 状态 |
|---|---|---|
| 1 | 骨架 / GUI / 配置 / 日志 / ComputeManager / TaskManager | ✅ |
| 2 | 输入加载 / 预处理 / OCR / OCR JSON / 双击启动器 | ✅ |
| 3-9 | 区域检测 / 坐标轴 / 图表解析 / 表格 / 跨页表格 | ✅ |
| 10-11 | 语义解析（LLM 可选）/ 校验与置信度 | ✅ |
| 12-13 | 人工审核界面 / 导出 | ✅ |
| 14-15 | GPU 优化 / 缓存 / 完整测试 | ✅ |
| 16 | PyInstaller EXE 打包 | ✅ |

## 配置

默认配置 `config/default.yaml`；用户覆盖放 `config/user.yaml`（同键深度合并）。
