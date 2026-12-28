"""Cửa sổ Windows: mở thư mục video và ĐƯA LÊN TRƯỚC màn hình (không chỉ nhấp nháy ở taskbar),
chia đôi màn hình: thư mục bên trái, Firefox (TikTok Studio) bên phải để kéo thả cho nhanh."""
import ctypes
import ctypes.wintypes as wt
import os
import time
from pathlib import Path

u32 = ctypes.windll.user32
_EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
SW_RESTORE, SWP_SHOWWINDOW, VK_MENU, KEYUP = 9, 0x0040, 0x12, 0x0002


def _windows():
    out = []

    def cb(h, _):
        if u32.IsWindowVisible(h):
            n = u32.GetWindowTextLengthW(h)
            title = ctypes.create_unicode_buffer(n + 1)
            u32.GetWindowTextW(h, title, n + 1)
            cls = ctypes.create_unicode_buffer(256)
            u32.GetClassNameW(h, cls, 256)
            pid = wt.DWORD()
            u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            out.append((h, title.value, cls.value, pid.value))
        return True

    u32.EnumWindows(_EnumProc(cb), 0)
    return out


def _work_area():
    r = wt.RECT()
    u32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA (trừ taskbar)
    return r.left, r.top, r.right - r.left, r.bottom - r.top


HWND_TOPMOST, HWND_NOTOPMOST, SWP_NOMOVE, SWP_NOSIZE = -1, -2, 0x0002, 0x0001
u32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
u32.GetForegroundWindow.restype = wt.HWND
u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]


def _bring_front(h, rect=None):
    """Đưa cửa sổ lên TRƯỚC màn hình thật sự (Windows hay chặn chương trình nền làm việc này)."""
    if u32.IsIconic(h):
        u32.ShowWindow(h, SW_RESTORE)
    u32.ShowWindow(h, 5)  # SW_SHOW
    if rect:
        u32.SetWindowPos(h, 0, rect[0], rect[1], rect[2], rect[3], SWP_SHOWWINDOW)
    # 1) nhấn nhả Alt để Windows cho phép đổi cửa sổ đang dùng
    u32.keybd_event(VK_MENU, 0, 0, 0)
    u32.keybd_event(VK_MENU, 0, KEYUP, 0)
    # 2) gắn tạm vào luồng của cửa sổ đang có focus rồi mới SetForegroundWindow
    fg = u32.GetForegroundWindow()
    cur = ctypes.windll.kernel32.GetCurrentThreadId()
    fg_t = u32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = bool(fg_t and fg_t != cur and u32.AttachThreadInput(cur, fg_t, True))
    try:
        # 3) đặt lên trên cùng tạm thời rồi bỏ -> cửa sổ nổi lên trên mọi cửa sổ khác
        u32.SetWindowPos(h, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
        u32.SetWindowPos(h, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW)
        u32.BringWindowToTop(h)
        u32.SetForegroundWindow(h)
    finally:
        if attached:
            u32.AttachThreadInput(cur, fg_t, False)


def wait_window(get_pids, timeout=45):
    """Chờ cửa sổ chính của Firefox hiện ra. `get_pids` là hàm trả về PID Firefox của hồ sơ
    (gọi lại mỗi vòng vì Firefox tự khởi động lại tiến trình khi mở). Trả về handle hoặc None."""
    end = time.time() + timeout
    while time.time() < end:
        pids = set(get_pids() or [])
        if pids:
            for h, title, cls, pid in _windows():
                if pid in pids and cls == "MozillaWindowClass" and title:
                    return h
        time.sleep(0.7)
    return None


def place_right(h, ratio=0.5):
    """Đặt cửa sổ (Firefox) ở phần bên phải màn hình và đưa lên trước."""
    if not h:
        return
    x, y, w, hgt = _work_area()
    left = int(w * ratio)
    if u32.IsZoomed(h):  # đang phóng to thì phải thu về mới đổi được kích thước
        u32.ShowWindow(h, SW_RESTORE)
    _bring_front(h, (x + left, y, w - left, hgt))


def close_folders(folders):
    """Đóng các cửa sổ thư mục (File Explorer) đang mở ĐÚNG các đường dẫn này (so cả đường dẫn, không so tên,
    nên không đóng nhầm thư mục cùng tên ngày của kênh khác). Trả về số cửa sổ đã đóng."""
    import subprocess
    paths = [os.path.normcase(os.path.normpath(str(f))) for f in folders if f]
    if not paths:
        return 0
    ps = ("$want = $env:TT_FOLDERS -split '\\|'; $n = 0; "
          "foreach ($w in @((New-Object -ComObject Shell.Application).Windows())) { "
          "  try { $p = $w.Document.Folder.Self.Path } catch { continue }; "
          "  if ($p -and ($want -contains [IO.Path]::GetFullPath($p).ToLower())) { $w.Quit(); $n++ } }; $n")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                           text=True, timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                           env={**os.environ, "TT_FOLDERS": "|".join(p.lower() for p in paths)})
        return int((r.stdout or "0").strip().splitlines()[-1] or 0)
    except Exception:
        return 0


def show_folder(folder, ratio=0.5):
    """Mở thư mục và đưa lên TRƯỚC màn hình, đặt ở phần bên trái. Trả về True nếu đưa lên được."""
    folder = str(folder)
    name = Path(folder).name
    before = {w[0] for w in _windows() if w[2] == "CabinetWClass"}
    os.startfile(folder)
    hwnd = None
    for _ in range(40):
        time.sleep(0.25)
        ws = [w for w in _windows() if w[2] == "CabinetWClass"]
        # Windows 11: "29-11 - File Explorer" / "29-11 - Trình khám phá tệp"; có thể hiện cả đường dẫn đầy đủ
        cand = [w for w in ws if w[1] in (name, folder) or w[1].endswith("\\" + name)
                or w[1].startswith(name + " - ") or w[1].startswith(folder + " - ")]
        new = [w for w in cand if w[0] not in before]
        if new or cand:
            hwnd = (new or cand)[0][0]
            break
    if not hwnd:
        return False
    x, y, w, hgt = _work_area()
    _bring_front(hwnd, (x, y, int(w * ratio), hgt))
    return True
