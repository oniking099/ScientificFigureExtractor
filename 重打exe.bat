@echo off
chcp 65001 >nul 2>&1
title V4 一键重打 exe

echo ============================================================
echo   V4 一键重打 exe（分发用绿色包）
echo   完成后产物在 dist\ 目录——zip 后即可发给别人
echo   耗时约 10-30 分钟（含 OCR 库打包），请勿关闭本窗口
echo ============================================================
echo.

cd /d "%~dp0"

echo [1/3] 检查构建环境...
if not exist ".venv\Scripts\python.exe" (
    echo [错误] 找不到 .venv\Scripts\python.exe —— 请先在本机配好虚拟环境
    pause
    exit /b 1
)

echo [2/3] 开始打包（build_exe.py）...
".venv\Scripts\python.exe" "scripts\build_exe.py"
if errorlevel 1 (
    echo.
    echo [失败] 打包出错——请把上方错误信息发给开发者
    pause
    exit /b 1
)

echo.
echo [3/3] 打包完成！
echo   产物目录: %cd%\dist\
echo   分发方法: 把 dist\ 里的文件夹压缩成 zip 发给对方
echo   对方使用: 解压 → 双击里面的 exe 即可（首次运行自动注册 .sfeproj 双击关联）
echo.
pause
