"""Đóng gói tool thành 1 file .zip để chép sang máy khác.

Gồm: mã nguồn, giao diện, cài đặt, bộ nhớ cách dịch (glossary), từ điển riêng, lịch sử các video đã tải.
Không gồm: môi trường Python (.venv — máy mới tự cài lại), file tạm, video đã tải (nằm ở thư mục Videos),
hồ sơ Firefox đang đăng nhập tài khoản YouTube phụ (ai cầm file zip cũng vào được tài khoản đó).
"""
import os
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
NAME = "Tool-reup-long-tieng-Nhat"
OUT = os.path.join(ROOT, NAME + ".zip")
SKIP_DIRS = {".git", ".venv", "__pycache__", "cache", ".claude", "_mau-long-tieng", "firefox-youtube-phu"}
SKIP_FILES = {"usage.log", "tool.log"}

count = 0
with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
    for folder, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            if f in SKIP_FILES or f.endswith((".zip", ".tmp", ".hong")):
                continue
            path = os.path.join(folder, f)
            z.write(path, os.path.join(NAME, os.path.relpath(path, ROOT)))
            count += 1

print(f"\n  Da dong goi {count} file vao: {OUT}")
print(f"  Dung luong: {os.path.getsize(OUT) / 1e6:.1f} MB")
print("  Chep file .zip nay sang may kia, giai nen, roi lam theo HUONG-DAN-CAI-DAT.txt\n")
if "--no-open" not in sys.argv:
    subprocess.Popen(["explorer", "/select,", OUT])
