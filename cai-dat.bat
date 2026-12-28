@echo off
rem Cai dat lan dau: tao moi truong Python rieng cho tool va cai thu vien. Da co roi thi bo qua.
rem Moi truong dat o %LOCALAPPDATA%\Tool-reup\.venv (ngoai OneDrive, duong dan khong dau) de khong bi dong bo / loi duong dan.
rem Tu long tieng: may co card NVIDIA thi cai PyTorch ban dung card (tach giong nhanh gap nhieu lan), khong thi ban CPU.
cd /d "%~dp0"
set "VENV=%LOCALAPPDATA%\Tool-reup\.venv"
if exist "%VENV%\Scripts\python.exe" (
  "%VENV%\Scripts\python.exe" -c "import flask, yt_dlp, PIL, budoux, faster_whisper, edge_tts, demucs, torch" 2>nul && exit /b 0
  echo.
  echo  Dang cai them thu vien cho chuc nang tu long tieng Nhat - chi 1 lan, can mang Internet...
  call :torch
  "%VENV%\Scripts\python.exe" -m pip install --quiet -r requirements.txt
  exit /b 0
)
python -c "import sys" >nul 2>nul
if errorlevel 1 (
  echo.
  echo  [!] May nay chua co Python.
  echo      1. Tai Python tai: https://www.python.org/downloads/
  echo      2. Khi cai, nho tick o "Add python.exe to PATH" o man hinh dau tien.
  echo      3. Cai xong, bam dup lai file nay.
  echo.
  pause
  exit /b 1
)
echo.
echo  Dang cai dat lan dau (khoang 5-10 phut, can mang Internet)...
if not exist "%LOCALAPPDATA%\Tool-reup" mkdir "%LOCALAPPDATA%\Tool-reup"
python -m venv "%VENV%"
"%VENV%\Scripts\python.exe" -m pip install --quiet --upgrade pip
call :torch
"%VENV%\Scripts\python.exe" -m pip install --quiet -r requirements.txt
if errorlevel 1 (
  echo  [!] Cai dat loi. Kiem tra mang Internet roi bam dup lai file nay.
  rmdir /s /q "%VENV%"
  pause
  exit /b 1
)
echo  Cai dat xong.
exit /b 0

:torch
rem PyTorch phai cai TRUOC requirements.txt (neu khong pip se tu cai ban CPU)
"%VENV%\Scripts\python.exe" -c "import torch" 2>nul && exit /b 0
nvidia-smi >nul 2>nul
if errorlevel 1 (
  echo  Khong thay card NVIDIA - cai ban CPU, khoang 300 MB...
  "%VENV%\Scripts\python.exe" -m pip install --quiet torch torchaudio --index-url https://download.pytorch.org/whl/cpu
  exit /b 0
)
echo  Tim thay card NVIDIA - cai ban dung card, khoang 2.5 GB, vui long cho...
"%VENV%\Scripts\python.exe" -m pip install --quiet torch torchaudio --index-url https://download.pytorch.org/whl/cu126 && exit /b 0
echo  [!] Cai ban dung card loi - cai ban CPU thay the.
"%VENV%\Scripts\python.exe" -m pip install --quiet torch torchaudio --index-url https://download.pytorch.org/whl/cpu
exit /b 0
