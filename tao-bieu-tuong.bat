@echo off
chcp 65001 >nul
title Tao bieu tuong Tool Reup TikTok
cd /d "%~dp0"
call "%~dp0cai-dat.bat" || exit /b
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tao-bieu-tuong.ps1"
pause
