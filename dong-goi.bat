@echo off
chcp 65001 >nul
title Dong goi tool
cd /d "%~dp0"
echo.
echo  Dong goi tool thanh file .zip - chon kieu:
echo    1 = GUI CHO NGUOI KHAC  - khong co cai dat ca nhan, proxy, so dang TikTok, lich su video
echo    2 = CHUYEN SANG MAY CUA MINH - giu du cai dat, so da dang, lich su. KHONG gui file nay cho ai
echo.
choice /c 12 /n /m " Bam 1 hoac 2: "
if errorlevel 2 (
  "%LOCALAPPDATA%\Tool-reup\.venv\Scripts\python.exe" dong_goi.py ca-nhan
) else (
  "%LOCALAPPDATA%\Tool-reup\.venv\Scripts\python.exe" dong_goi.py chia-se
)
pause
