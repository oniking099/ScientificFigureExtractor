@echo off
rem V4 - run the current workspace source for human acceptance.
cd /d "%~dp0"
if not exist "%~dp0.venv\Scripts\pythonw.exe" (
    echo Missing workspace Python: %~dp0.venv\Scripts\pythonw.exe
    pause
    exit /b 1
)
"%~dp0.venv\Scripts\pythonw.exe" -B -m app.main %*
if errorlevel 1 pause
