"""Mở tool như một app: bấm biểu tượng -> tool chạy ẩn (không cửa sổ đen) -> hiện trong cửa sổ riêng.
Tool đang chạy sẵn thì chỉ đưa cửa sổ lên trước; vừa cập nhật thì tự thay bản cũ (như start.bat).
Những gì trước đây in ra cửa sổ đen nằm ở data/tool.log. Biểu tượng tạo bằng tao-bieu-tuong.bat."""
import ctypes
import json
import msvcrt
import os
import subprocess
import sys
import time
import urllib.request
import webbrowser
import winreg
from ctypes import wintypes as wt

ROOT = os.path.dirname(os.path.abspath(__file__))
PORT = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8766
URL = f"http://localhost:{PORT}"
LOG = os.path.join(ROOT, "data", "tool.log")
with open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8") as _f:
    TITLE = _f.read(2000).split("<title>")[1].split("</title>")[0]   # tên trang = tên cửa sổ app, để nhận ra cửa sổ đang mở
u32 = ctypes.WinDLL("user32")
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]
k32.CreateFileW.restype = wt.HANDLE
u32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
for f in (u32.ShowWindow, u32.IsIconic, u32.IsWindowVisible, u32.SetForegroundWindow):
    f.argtypes = [wt.HWND] + ([ctypes.c_int] if f is u32.ShowWindow else [])


def say(msg):
    u32.MessageBoxW(None, msg, "Tool Reup TikTok", 0x30 | 0x10000 | 0x40000)   # cảnh báo, luôn nổi lên trước


def version():
    """Trả lời của tool đang chạy, None nếu chưa có tool nào."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/version", timeout=5) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- Cửa sổ app

def app_windows():
    """Cửa sổ app của tool (tab trình duyệt thường có thêm đuôi " - tên trình duyệt" nên không lẫn)."""
    out = []

    def cb(h, _):
        if u32.IsWindowVisible(h):
            t, c = ctypes.create_unicode_buffer(300), ctypes.create_unicode_buffer(100)
            u32.GetWindowTextW(wt.HWND(h), t, 300)
            u32.GetClassNameW(wt.HWND(h), c, 100)
            if t.value == TITLE and c.value.startswith("Chrome_WidgetWin"):
                out.append(h)
        return True
    u32.EnumWindows(ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)(cb), 0)
    return out


def browser():
    """Trình duyệt mở được cửa sổ app: cái đang đặt mặc định (Cốc Cốc, Chrome, Edge, Brave), không thì Edge."""
    def reg(root, path, name=""):
        try:
            with winreg.OpenKey(root, path) as k:
                return winreg.QueryValueEx(k, name)[0]
        except OSError:
            return ""
    pid = reg(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice", "ProgId")
    cmd = reg(winreg.HKEY_CLASSES_ROOT, pid + r"\shell\open\command") if pid else ""
    exe = cmd.split('"')[1] if cmd.count('"') >= 2 else cmd.split(" ")[0]
    edge = reg(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe")
    if os.path.basename(exe).lower() not in ("browser.exe", "chrome.exe", "msedge.exe", "brave.exe"):
        exe = edge
    return exe if exe and os.path.isfile(exe) else ""


def show_window(fresh):
    """fresh = tool vừa mở: cửa sổ còn sót từ lần trước giữ trang cũ -> đóng, mở cửa sổ mới."""
    old = app_windows()
    if old and not fresh:
        if u32.IsIconic(old[0]):
            u32.ShowWindow(old[0], 9)
        u32.SetForegroundWindow(old[0])
        return
    for h in old:
        u32.PostMessageW(h, 0x0010, 0, 0)   # WM_CLOSE
    exe = browser()
    if not exe:
        webbrowser.open(URL)
        return
    subprocess.Popen([exe, f"--app={URL}"])
    for _ in range(60):
        time.sleep(0.25)
        new = [h for h in app_windows() if h not in old]
        if new:
            u32.ShowWindow(new[0], 3)   # phóng to hết màn hình
            u32.SetForegroundWindow(new[0])
            return


# ---------------------------------------------------------------- Chạy tool ẩn

def open_log():
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    try:
        if os.path.getsize(LOG) > 2_000_000:   # giữ lại phần mới nhất
            with open(LOG, "rb") as f:
                f.seek(-300_000, 2)
                tail = f.read()
            with open(LOG, "wb") as f:
                f.write(tail)
    except OSError:
        pass
    # quyền "chỉ ghi nối": lúc thay bản, tool cũ và mới cùng ghi file này mà không đè chữ lên nhau
    h = k32.CreateFileW(LOG, 0x0004 | 0x00100000, 7, None, 4, 0x80, None)   # FILE_APPEND_DATA | SYNCHRONIZE, OPEN_ALWAYS
    f = os.fdopen(msvcrt.open_osfhandle(h, os.O_APPEND), "ab", buffering=0)
    f.write(time.strftime("\n===== Mo tool %d-%m-%Y %H:%M:%S =====\n").encode())
    return f


def start():
    """Chạy app.py bằng cửa sổ lệnh ẨN (không phải bỏ hẳn): ffmpeg, VPN… chạy con dùng chung nên không nháy cửa sổ đen."""
    env = {**os.environ, "PYTHONIOENCODING": "utf-8:replace", "PYTHONUNBUFFERED": "1"}
    python = os.path.join(os.path.dirname(sys.executable), "python.exe")
    with open_log() as log:
        return subprocess.Popen([python, "app.py", "--no-browser", "--port", str(PORT)], cwd=ROOT, env=env,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW)


def main():
    k32.CreateMutexW(None, False, f"tool-reup-mo-app-{PORT}")
    if ctypes.get_last_error() == 183:   # bấm đúp 2 lần liền: lần trước đang mở dở
        return
    v = version()
    if v and not v.get("stale"):
        return show_window(fresh=False)
    p = start()
    for _ in range(360):   # tối đa 90 giây
        time.sleep(0.25)
        code = p.poll()    # xem trước khi hỏi tool: app.py thoát thì câu trả lời là của bản cũ
        v = version()
        if v and not v.get("stale"):
            return show_window(fresh=True)
        if code is not None:
            break
    if v:
        say("Tool vừa được cập nhật, nhưng bản cũ đang tải / xuất part / mở kênh đăng dở nên chưa thay được.\n\n"
            "Anh cứ dùng tiếp. Xong việc thì bấm lại biểu tượng, tool tự chuyển sang bản mới.")
        return show_window(fresh=False)
    try:
        with open(LOG, encoding="utf-8", errors="replace") as f:
            tail = "".join(f.readlines()[-6:]).strip()[-500:]
    except OSError:
        tail = ""
    say("Tool không mở được. Anh thử mở bằng start.bat (nó tự cài thêm phần còn thiếu).\n\n"
        f"Chi tiết ở data\\tool.log:\n{tail}")


if __name__ == "__main__":
    main()
