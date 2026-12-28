"""Đóng gói tool thành 1 file .zip để chép sang máy khác. 2 kiểu:

  python dong_goi.py chia-se   -> GỬI CHO NGƯỜI KHÁC (mặc định): chỉ mã nguồn, giao diện, font, từ điển riêng,
                                  bộ nhớ cách dịch. KHÔNG có cài đặt cá nhân (proxy, cookie, đường dẫn thư mục, kênh),
                                  sổ đăng TikTok (data/dang), lịch sử video (Video-da-tai), nhật ký (*.log).
                                  Người nhận mở start.bat là tool tự tạo cài đặt mặc định.
  python dong_goi.py ca-nhan   -> CHUYỂN SANG MÁY CỦA MÌNH: giữ đủ cài đặt, sổ đã đăng, lịch sử video.
                                  Có thể chứa proxy kèm mật khẩu, đường dẫn máy -> KHÔNG gửi file này cho ai.

Cả 2 kiểu đều KHÔNG gồm: môi trường Python (.venv — máy mới tự cài lại), file tạm, video đã tải, và hồ sơ Firefox
đang đăng nhập tài khoản YouTube phụ (ai cầm file zip cũng vào được tài khoản đó).
"""
import os
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
MODE = "ca-nhan" if "ca-nhan" in sys.argv else "chia-se"
NAME = "Tool-reup-long-tieng-Nhat"
OUT = os.path.join(ROOT, NAME + ("-ca-nhan" if MODE == "ca-nhan" else "") + ".zip")

SKIP_DIRS = {".git", ".venv", "__pycache__", "cache", ".claude", "_mau-long-tieng", "firefox-youtube-phu"}
SKIP_FILES = {"usage.log", "tool.log", "da-don.log"}
# Bản gửi người khác: bỏ thêm mọi dữ liệu riêng của máy này
SHARE_SKIP_DIRS = {"Video-da-tai", os.path.join("data", "dang")}
SHARE_KEEP_DATA = {"fonts", "tu-dien-rieng.txt", "glossary.json"}   # trong data/ chỉ giữ những thứ này


def keep(rel):
    """rel = đường dẫn tương đối (dấu \\) của 1 file trong thư mục tool."""
    name = os.path.basename(rel)
    if name in SKIP_FILES or name.endswith((".zip", ".tmp", ".hong", ".log")):
        return False
    if MODE == "chia-se":
        parts = rel.split(os.sep)
        if parts[0] == "Video-da-tai":
            return False
        if parts[0] == "data" and (len(parts) < 2 or parts[1] not in SHARE_KEEP_DATA):
            return False
    return True


count = 0
with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
    for folder, dirs, files in os.walk(ROOT):
        rel_dir = os.path.relpath(folder, ROOT)
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS
                   and not (MODE == "chia-se" and os.path.normpath(os.path.join(rel_dir, d)) in SHARE_SKIP_DIRS)]
        for f in files:
            rel = os.path.normpath(os.path.join(rel_dir, f))
            if not keep(rel):
                continue
            z.write(os.path.join(folder, f), os.path.join(NAME, rel))
            count += 1
    if MODE == "chia-se":   # giữ thư mục trống để tool chạy được ngay
        for d in ("Video-da-tai", "data/cache", "data/dang"):
            z.writestr(f"{NAME}/{d}/", "")

kind = "GUI CHO NGUOI KHAC (khong co du lieu rieng)" if MODE == "chia-se" else "CA NHAN - chi chep sang may cua minh, KHONG gui cho ai"
print(f"\n  Kieu: {kind}")
print(f"  Da dong goi {count} file vao: {OUT}")
print(f"  Dung luong: {os.path.getsize(OUT) / 1e6:.1f} MB")
print("  Chep file .zip nay sang may kia, giai nen, roi lam theo HUONG-DAN-CAI-DAT.txt\n")
if "--no-open" not in sys.argv:
    subprocess.Popen(["explorer", "/select,", OUT])
