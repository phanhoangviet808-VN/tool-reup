"""Hồ sơ Firefox: liệt kê (about:profiles), ghép theo tên kênh, mở Firefox THẬT đúng hồ sơ vào TikTok Studio,
đóng Firefox của hồ sơ đó. Tool không điều khiển gì bên trong Firefox."""
import configparser
import os
import re
import subprocess
import time
import unicodedata
from pathlib import Path

from chung import firefox_cookie

DEFAULT_INI = Path(os.environ.get("APPDATA", "")) / "Mozilla" / "Firefox" / "profiles.ini"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def norm(s):
    s = unicodedata.normalize("NFKC", s or "").casefold()
    return re.sub(r"[\s_\-.@]+", "", s)


def find_exe(cfg):
    cands = [cfg.get("firefox_exe") or "",
             r"C:\Program Files\Mozilla Firefox\firefox.exe",
             r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe",
             str(Path(os.environ.get("LOCALAPPDATA", "")) / "Mozilla Firefox" / "firefox.exe")]
    for c in cands:
        if c and Path(c).exists():
            return c
    return None


def list_profiles(cfg):
    out, seen = [], set()
    ini = Path(cfg.get("firefox_profiles_ini") or DEFAULT_INI)
    if ini.exists():
        cp = configparser.ConfigParser(interpolation=None)
        cp.read(ini, encoding="utf-8")
        for sec in cp.sections():
            if not sec.lower().startswith("profile"):
                continue
            p = cp[sec].get("Path", "")
            path = (ini.parent / p) if cp[sec].get("IsRelative", "1") == "1" else Path(p)
            if path.exists() and str(path).casefold() not in seen:
                seen.add(str(path).casefold())
                out.append({"ten": cp[sec].get("Name", path.name), "duong_dan": str(path)})
    extra = (cfg.get("thu_muc_ho_so_firefox") or "").strip()
    if extra and Path(extra).is_dir():
        for d in sorted(Path(extra).iterdir()):
            if d.is_dir() and (d / "prefs.js").exists() and str(d).casefold() not in seen:
                seen.add(str(d).casefold())
                out.append({"ten": d.name, "duong_dan": str(d)})
    return out


def match_profile(cfg, name, profiles=None):
    want = norm(name)
    for p in profiles if profiles is not None else list_profiles(cfg):
        tail = p["duong_dan"].replace("\\", "/").rsplit("/", 1)[-1].split(".", 1)[-1]
        if norm(p["ten"]) == want or norm(tail) == want:
            return p
    return None


_LOGIN_CACHE = {}


def has_login(profile_dir):
    """Hồ sơ đã đăng nhập TikTok chưa: True / False, None nếu không đọc được. File cookie chưa đổi -> dùng lại kết quả."""
    files = [Path(profile_dir) / n for n in ("cookies.sqlite", "cookies.sqlite-wal")]
    sig = tuple(f.stat().st_mtime_ns if f.exists() else 0 for f in files)
    key = str(profile_dir).casefold()
    if _LOGIN_CACHE.get(key, (None,))[0] != sig:
        _LOGIN_CACHE[key] = (sig, firefox_cookie(profile_dir, "tiktok.com", ("sessionid", "sessionid_ss", "sid_tt")))
    return _LOGIN_CACHE[key][1]


def _pids(profile_dir):
    """Tiến trình firefox.exe đang chạy đúng hồ sơ này (tìm theo dòng lệnh)."""
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='firefox.exe'\" | "
          "Where-Object { $_.CommandLine -and $_.CommandLine.ToLower().Contains($env:FFPROF) -and "
          "$_.CommandLine -notmatch '-contentproc' } | ForEach-Object { $_.ProcessId }")
    env = dict(os.environ, FFPROF=str(Path(profile_dir)).lower())
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                           timeout=20, env=env, creationflags=NO_WINDOW)
        return [int(x) for x in r.stdout.split() if x.strip().isdigit()]
    except Exception:
        return []


def _locked(profile_dir):
    """Firefox đang chạy giữ khoá độc quyền file parent.lock của hồ sơ."""
    lock = Path(profile_dir) / "parent.lock"
    if not lock.exists():
        return False
    try:
        with open(lock, "a"):
            return False
    except OSError:
        return True


def is_open(profile_dir):
    return bool(_pids(profile_dir)) or _locked(profile_dir)


def open_profile(cfg, profile_dir, url):
    """Mở Firefox thật với hồ sơ của kênh và vào thẳng `url`. Hồ sơ đang mở sẵn thì mở thêm tab ở cửa sổ đó."""
    exe = find_exe(cfg)
    if not exe:
        raise RuntimeError("Không tìm thấy Firefox. Điền đường dẫn firefox.exe trong Cài đặt")
    args = [exe, "-profile", str(profile_dir)]
    if not is_open(profile_dir):
        args.append("-no-remote")
    subprocess.Popen(args + [url], creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))


def _close_windows(pids):
    """Gửi lệnh đóng (như bấm X) tới từng cửa sổ Firefox rồi ẩn đi -> Firefox biến khỏi màn hình ngay.
    (taskkill không /F thì Firefox lờ đi -> trước đây lần nào cũng chờ đủ 10 giây mới buộc tắt.)"""
    import ctypes
    import ctypes.wintypes as wt
    u32 = ctypes.windll.user32
    want, wins = set(pids), []
    proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    def cb(h, _):
        pid = wt.DWORD()
        u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in want and u32.IsWindowVisible(h):
            wins.append(h)
        return True

    u32.EnumWindows(proc(cb), 0)
    for h in wins:
        u32.PostMessageW(h, 0x0010, 0, 0)   # WM_CLOSE
        u32.ShowWindow(h, 0)                # SW_HIDE


def _wait_exit(pids, timeout):
    """Chờ các tiến trình thoát (đợi thẳng bằng handle, không phải chạy PowerShell mỗi giây). Trả về PID còn sống."""
    import ctypes
    k32 = ctypes.windll.kernel32
    end = time.time() + timeout
    alive = []
    for pid in pids:
        h = k32.OpenProcess(0x00100000, False, pid)   # SYNCHRONIZE
        if not h:
            continue   # đã thoát
        left = max(0, int((end - time.time()) * 1000))
        if k32.WaitForSingleObject(h, left) != 0:   # 0 = đã thoát
            alive.append(pid)
        k32.CloseHandle(h)
    return alive


def close_profile(profile_dir, timeout=3):
    """Đóng Firefox của hồ sơ này: bấm X + ẩn cửa sổ ngay (Firefox tự lưu phiên), 3 giây chưa thoát mới buộc tắt
    (vd trang TikTok Studio hỏi 'rời trang?')."""
    pids = _pids(profile_dir)
    if not pids:
        return True
    try:
        _close_windows(pids)
    except Exception:
        for pid in pids:
            subprocess.run(["taskkill", "/PID", str(pid), "/T"], capture_output=True, creationflags=NO_WINDOW)
    alive = _wait_exit(pids, timeout)
    for pid in alive:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
    return not _wait_exit(alive, 3)
