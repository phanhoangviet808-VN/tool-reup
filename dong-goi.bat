@echo off
chcp 65001 >nul
title Dong goi tool
cd /d "%~dp0"
"%LOCALAPPDATA%\Tool-reup\.venv\Scripts\python.exe" dong_goi.py
pause
