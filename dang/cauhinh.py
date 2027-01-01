"""Cấu hình và sổ sách của phần đăng TikTok: data/dang/*.json."""
import os
import shutil
import threading
from datetime import timedelta, timezone
from pathlib import Path

from chung import read_json, write_json

DATA = Path(__file__).resolve().parent.parent / "data" / "dang"
CONFIG_FILE = DATA / "config.json"
REGISTRY_FILE = DATA / "da_dang.json"        # "<kênh>|<mã nội dung>" -> video đã đăng
PROGRESS_FILE = DATA / "tien_do.json"        # ngày -> kênh -> giờ xác nhận đã đăng
PENDING_FILE = DATA / "cho_xac_nhan.json"    # bấm "Xong kênh" -> video chờ anh tick xác nhận đã đăng thật rồi mới ghi sổ
LAST_IP_FILE = DATA / "ip_kenh_truoc.json"   # IP của kênh đăng gần nhất (tắt tool mở lại vẫn nhớ để so dải IP)
DATA.mkdir(parents=True, exist_ok=True)

JST = timezone(timedelta(hours=9))   # giờ Nhật (không có giờ mùa hè -> không cần thư viện múi giờ)
lock = threading.RLock()             # giữ khi đọc rồi ghi lại sổ

DEFAULT_CONFIG = {
    "thu_muc_goc": "",                 # chứa các thư mục kênh: <gốc>\<kênh>\<ngày>\video
    "dia_diem": "東京タワー",            # chép sẵn để dán vào ô địa điểm của TikTok
    "trang_tiktok": "https://www.tiktok.com/tiktokstudio/upload?from=webapp",
    "firefox_exe": "",                 # trống = tự tìm
    "firefox_profiles_ini": "",        # trống = %APPDATA%\Mozilla\Firefox\profiles.ini
    "thu_muc_ho_so_firefox": "",       # thư mục chứa các hồ sơ đặt tên theo kênh (nếu không có trong about:profiles)
    "vpn": {
        "expressvpn_exe": r"C:\Program Files\ExpressVPN\expressvpnctl.exe",
        "vung": "japan-tokyo",
        "quoc_gia": "JP",
        "cho_on_dinh_giay": 5,
        "cho_ket_noi_giay": 60,
        "so_lan_reset_toi_da": 2,
    },
    "kiem_tra_mang_giay": 15,
    "phim_xong_kenh": "Ctrl+Alt+D",   # phím tắt toàn máy thay nút "Xong kênh này" (dùng được khi đang ở Firefox / thư mục)
    "phim_bam_2_lan": True,           # bấm 2 lần trong 3 giây mới tính (tránh lỡ tay đóng Firefox khi đang đăng)
    "ti_le_thu_muc": 0.5,             # phần màn hình bên trái cho thư mục video (0.5 = nửa trái / nửa phải)
}


def _merge(default, user):
    out = dict(default)
    for k, v in (user or {}).items():
        out[k] = _merge(default[k], v) if isinstance(v, dict) and isinstance(default.get(k), dict) else v
    return out


def load_config():
    return _merge(DEFAULT_CONFIG, read_json(CONFIG_FILE, {}))


def save_config(cfg):
    with lock:
        write_json(CONFIG_FILE, cfg)


def migrate(old_dir):
    """Lần đầu sau khi ghép: chép cài đặt + sổ đã đăng từ thư mục "Tool tự đăng V2" sang (bản cũ giữ nguyên, không xoá).
    Trả về tên các file đã chép."""
    old, done = Path(old_dir), []
    for src, dst in ((old / "config.json", CONFIG_FILE), (old / "data" / "da_dang.json", REGISTRY_FILE),
                     (old / "data" / "tien_do.json", PROGRESS_FILE), (old / "data" / "ip_kenh_truoc.json", LAST_IP_FILE)):
        if src.is_file() and not dst.exists():
            tmp = str(dst) + ".tmp"
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
            done.append(dst.name)
    return done
