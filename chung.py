"""Hàm dùng chung cho cả phần cắt và phần đăng: ghi file an toàn, hộp chọn file / thư mục, đọc cookie Firefox."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

_write_lock = threading.Lock()


def write_json(path, data, indent=2):
    """Ghi ra file tạm rồi mới thay file thật -> mất điện / tắt ngang giữa chừng vẫn còn nguyên bản cũ."""
    write_text(path, json.dumps(data, ensure_ascii=False, indent=indent))


def write_text(path, text):
    path = str(path)
    tmp = path + ".tmp"
    with _write_lock:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        for i in range(10):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:   # phần mềm diệt virus / sao lưu đang đọc file -> chờ chút
                if i == 9:
                    raise
                time.sleep(0.1)


def read_json(path, default):
    """Đọc file JSON. File hỏng -> giữ lại 1 bản .hong để cứu dữ liệu rồi trả về default (không lặng lẽ ghi đè mất)."""
    path = str(path)
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except ValueError:
        try:
            shutil.copy2(path, path + ".hong")
        except OSError:
            pass
        print(f"  [!] File hong, da giu ban sao .hong: {path}")
        return default


# ---------------------------------------------------------------- Hộp chọn file / thư mục của Windows

# chạy ở tiến trình riêng: tkinter không chạy được trong luồng của máy chủ web
_PICK = r"""
import json, sys, tkinter as tk
from tkinter import filedialog
a = json.loads(sys.argv[1])
r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True)
if a['files']:
    v = list(filedialog.askopenfilenames(title=a['title'], filetypes=[
        ('Video', '*.mp4 *.mkv *.mov *.avi *.webm *.m4v *.flv *.wmv *.ts'), ('Tất cả', '*.*')]))
else:
    v = filedialog.askdirectory(title=a['title'], initialdir=a['start'])
print(json.dumps(v))
"""


def _pick(**a):
    r = subprocess.run([sys.executable, "-c", _PICK, json.dumps(a)], capture_output=True, text=True, encoding="utf-8")
    try:
        return json.loads(r.stdout.strip())
    except ValueError:
        return None


def pick_folder(title, start=""):
    """Đường dẫn thư mục anh chọn, "" nếu bấm Huỷ."""
    p = _pick(files=False, title=title, start=start if os.path.isdir(start) else os.path.expanduser("~"))
    return os.path.normpath(p) if p else ""


def pick_videos(title):
    return [os.path.normpath(p) for p in _pick(files=True, title=title, start="") or []]


# ---------------------------------------------------------------- Cookie Firefox

def firefox_cookie(profile, host, names):
    """Hồ sơ Firefox có 1 trong các cookie `names` còn hạn của `host` không: True / False, None nếu không đọc được.
    Đọc bản sao nên Firefox đang mở vẫn xem được; chỉ xem CÓ hay KHÔNG, không lấy nội dung cookie."""
    db = os.path.join(str(profile), "cookies.sqlite")
    if not os.path.isfile(db):
        return False
    try:
        with tempfile.TemporaryDirectory(prefix="ffck_", ignore_cleanup_errors=True) as d:
            for x in ("", "-wal"):
                if os.path.isfile(db + x):
                    shutil.copy2(db + x, os.path.join(d, "c.sqlite" + x))
            con = sqlite3.connect(os.path.join(d, "c.sqlite"))
            try:
                now = int(time.time())   # Firefox bản mới ghi hạn bằng mili giây, bản cũ bằng giây
                q = ("SELECT 1 FROM moz_cookies WHERE host LIKE ? AND value != '' AND name IN (%s) AND "
                     "(expiry = 0 OR (expiry < 100000000000 AND expiry > ?) OR expiry > ?) LIMIT 1") % ",".join("?" * len(names))
                return bool(con.execute(q, ("%" + host, *names, now, now * 1000)).fetchone())
            finally:
                con.close()
    except Exception:
        return None
