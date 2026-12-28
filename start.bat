@echo off
chcp 65001 >nul
title Tool tai video long tieng Nhat (reup)
cd /d "%~dp0"
call "%~dp0cai-dat.bat" || exit /b
"%LOCALAPPDATA%\Tool-reup\.venv\Scripts\python.exe" app.py
if not errorlevel 3 pause
