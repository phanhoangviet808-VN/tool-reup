@echo off
rem Cai dat: tao moi truong Python rieng cho tool va cai thu vien. Da du thu vien thi bo qua ngay.
rem Moi truong dat o %LOCALAPPDATA%\Tool-reup\.venv (ngoai OneDrive, duong dan khong dau) de khong bi dong bo / loi duong dan.
rem Tu long tieng: may co card NVIDIA thi cai PyTorch ban dung card (tach giong nhanh gap nhieu lan), khong thi ban CPU.
rem Moi buoc cai deu kiem tra loi: cai thieu thu vien thi BAO RO va DUNG LAI, khong mo tool roi loi giua chung.
cd /d "%~dp0"
set "VENV=%LOCALAPPDATA%\Tool-reup\.venv"
set "PY=%VENV%\Scripts\python.exe"
set "CHECK=import flask, yt_dlp, youtube_transcript_api, PIL, budoux, av, numpy, requests, faster_whisper, edge_tts, demucs, soundfile, torch, tkinter"
if exist "%PY%" goto have_venv

rem ---------------- Cai lan dau
python -c "import sys" >nul 2>nul
if errorlevel 1 goto no_python
echo.
echo  Dang cai dat lan dau - khoang 5-10 phut, can mang Internet...
if not exist "%LOCALAPPDATA%\Tool-reup" mkdir "%LOCALAPPDATA%\Tool-reup"
python -m venv "%VENV%"
if errorlevel 1 goto fail_new
"%PY%" -m pip install --quiet --upgrade pip
if errorlevel 1 goto fail_new
call :torch
if errorlevel 1 goto fail_new
"%PY%" -m pip install --quiet -r requirements.txt
if errorlevel 1 goto fail_new
call :verify
if errorlevel 1 goto fail_new
echo  Cai dat xong.
exit /b 0

rem ---------------- Da co moi truong: thieu thu vien thi cai bo sung
:have_venv
"%PY%" -c "%CHECK%" >nul 2>nul
if not errorlevel 1 exit /b 0
echo.
echo  Dang cai them thu vien con thieu - chi 1 lan, can mang Internet...
call :torch
if errorlevel 1 goto fail_keep
"%PY%" -m pip install --quiet -r requirements.txt
if errorlevel 1 goto fail_keep
call :verify
if errorlevel 1 goto fail_keep
echo  Cai bo sung xong.
exit /b 0

rem ---------------- Kiem tra lan cuoi: import thu tat ca thu vien, loi thi in ra thu vien nao hong
:verify
"%PY%" -c "%CHECK%" >nul 2>nul
if not errorlevel 1 exit /b 0
echo.
echo  [!] Van con thu vien chua dung duoc:
"%PY%" -c "%CHECK%"
exit /b 1

rem ---------------- PyTorch: phai cai TRUOC requirements.txt (neu khong pip se tu cai ban CPU)
:torch
"%PY%" -c "import torch" >nul 2>nul
if not errorlevel 1 exit /b 0
nvidia-smi >nul 2>nul
if errorlevel 1 goto torch_cpu
echo  Tim thay card NVIDIA - cai ban dung card, khoang 2.5 GB, vui long cho...
"%PY%" -m pip install --quiet torch torchaudio --index-url https://download.pytorch.org/whl/cu126
if not errorlevel 1 exit /b 0
echo  [!] Cai ban dung card loi - cai ban CPU thay the.
:torch_cpu
echo  Cai PyTorch ban CPU, khoang 300 MB...
"%PY%" -m pip install --quiet torch torchaudio --index-url https://download.pytorch.org/whl/cpu
if errorlevel 1 exit /b 1
exit /b 0

rem ---------------- Bao loi
:no_python
echo.
echo  [!] May nay chua co Python.
echo      1. Tai Python tai: https://www.python.org/downloads/
echo      2. Khi cai, nho tick o "Add python.exe to PATH" o man hinh dau tien.
echo      3. Cai xong, bam dup lai file nay.
echo.
pause
exit /b 1

:fail_new
echo.
echo  [!] Cai dat loi - xem dong bao loi phia tren. Kiem tra mang Internet roi bam dup lai file nay.
echo      Moi truong cai do da duoc xoa de lan sau cai lai tu dau.
rmdir /s /q "%VENV%" 2>nul
pause
exit /b 1

:fail_keep
echo.
echo  [!] Cai bo sung thu vien loi - xem dong bao loi phia tren. Tool CHUA mo de tranh loi giua chung.
echo      Kiem tra mang Internet roi bam dup lai start.bat. Van loi: xoa thu muc
echo      %VENV%
echo      roi bam start.bat de cai lai tu dau.
pause
exit /b 1
