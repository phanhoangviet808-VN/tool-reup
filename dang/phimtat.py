"""Phím tắt TOÀN MÁY (dùng được cả khi đang ở Firefox / thư mục video) thay cho nút "Xong kênh này".

Windows RegisterHotKey: phím phải đăng ký và nhận trong cùng 1 luồng có vòng lặp tin nhắn -> chạy 1 luồng riêng.
Đổi phím trong Cài đặt -> gửi tin nhắn sang luồng đó để đăng ký lại."""
import ctypes
import ctypes.wintypes as wt
import threading
import time

u32 = ctypes.windll.user32
k32 = ctypes.windll.kernel32
WM_HOTKEY, WM_APP_RELOAD = 0x0312, 0x8001
MOD = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8}
MOD_NOREPEAT = 0x4000
NAMED = {"space": 0x20, "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "pause": 0x13, "insert": 0x2D, "delete": 0x2E,
         "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25,
         "right": 0x27, "scrolllock": 0x91, "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, ";": 0xBA,
         "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF, "\\": 0xDC}
u32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
u32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
u32.PostThreadMessageW.argtypes = [wt.DWORD, ctypes.c_uint, wt.WPARAM, wt.LPARAM]


def parse(combo):
    """'Ctrl+Alt+D' -> (mods, mã phím) hoặc None nếu không hiểu. Phải có ít nhất 1 phím Ctrl/Alt/Shift/Win
    (trừ F1–F24), kẻo gõ chữ bình thường cũng kích hoạt."""
    parts = [p.strip().lower() for p in (combo or "").replace(" ", "").split("+") if p.strip()]
    if not parts:
        return None
    mods, key = 0, None
    for p in parts:
        if p in MOD:
            mods |= MOD[p]
        elif key is None:
            key = p
        else:
            return None
    if key is None:
        return None
    if len(key) == 1 and key.isalnum():
        vk = ord(key.upper())
    elif key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        vk = 0x70 + int(key[1:]) - 1
    elif key.startswith("num") and key[3:].isdigit() and len(key) == 4:
        vk = 0x60 + int(key[3])
    elif key in NAMED:
        vk = NAMED[key]
    else:
        return None
    if not mods and not 0x70 <= vk <= 0x87:
        return None
    return mods, vk


class Hotkey:
    def __init__(self, on_press, log=print):
        self.on_press, self.log = on_press, log
        self.combo, self.ok, self.error = "", False, ""
        self._want = ""
        self._tid = 0
        self._ready = threading.Event()
        threading.Thread(target=self._loop, daemon=True).start()
        self._ready.wait(5)

    def set(self, combo):
        """Đăng ký (lại) phím. Trả về (True, '') hoặc (False, lý do)."""
        self._want = combo or ""
        self._done = threading.Event()
        u32.PostThreadMessageW(self._tid, WM_APP_RELOAD, 0, 0)
        self._done.wait(3)
        return self.ok, self.error

    def _register(self):
        u32.UnregisterHotKey(None, 1)
        self.combo, self.ok, self.error = self._want, False, ""
        if not self._want:
            self.error = "Chưa đặt phím tắt"
            return
        pr = parse(self._want)
        if not pr:
            self.error = f"Không hiểu phím '{self._want}' (VD đúng: Ctrl+Alt+D, Ctrl+Shift+F12, F9)"
        elif not u32.RegisterHotKey(None, 1, pr[0] | MOD_NOREPEAT, pr[1]):
            self.error = f"Phím {self._want} đang bị chương trình khác dùng - chọn phím khác"
        else:
            self.ok = True
        self.log(f"⌨ Phím tắt 'Xong kênh': {self._want}" if self.ok else f"⚠ {self.error}")

    def _loop(self):
        self._tid = k32.GetCurrentThreadId()
        msg = wt.MSG()
        u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)   # tạo hàng đợi tin nhắn cho luồng này
        self._ready.set()
        while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_APP_RELOAD:
                self._register()
                if getattr(self, "_done", None):
                    self._done.set()
            elif msg.message == WM_HOTKEY and msg.wParam == 1:
                try:
                    self.on_press()
                except Exception as e:
                    self.log(f"⚠ Phím tắt lỗi: {e}")


def beep(kind="ok"):
    """Tiếng 'bíp' báo đã nhận phím (vì cửa sổ tool đang bị Firefox / thư mục che)."""
    try:
        import winsound
        winsound.Beep(1200, 120) if kind == "first" else winsound.MessageBeep(0x40 if kind == "ok" else 0x10)
    except Exception:
        pass


class DoublePress:
    """Bấm 2 lần trong `window` giây mới gọi `fn` (lần 1 chỉ bíp + nhắc)."""
    def __init__(self, fn, log=print, window=3.0):
        self.fn, self.log, self.window, self.t = fn, log, window, 0.0

    def __call__(self, need_double=True):
        now = time.time()
        if need_double and now - self.t > self.window:
            self.t = now
            beep("first")
            self.log(f"⌨ Bấm phím tắt lần nữa trong {self.window:.0f} giây để xác nhận 'Xong kênh này'")
            return
        self.t = 0.0
        self.fn()
