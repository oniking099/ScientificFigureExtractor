@echo off
rem V4 ScientificFigureExtractor 启动器（双击即可）
cd /d "%~dp0"
.venv\Scripts\python.exe -m app.main
if errorlevel 1 pause
