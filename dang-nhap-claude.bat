@echo off
chcp 65001 >nul
title Dang nhap Claude
cd /d "%~dp0"
call "%~dp0cai-dat.bat" || exit /b
"%LOCALAPPDATA%\Tool-reup\.venv\Scripts\python.exe" dang_nhap.py
pause
