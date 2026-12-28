"""Phiên đăng: lần lượt từng kênh vừa xuất part xong -> kiểm tra IP / VPN -> mở Firefox đúng hồ sơ vào TikTok Studio ->
mở thư mục video trong ngày -> chép sẵn địa điểm. Anh tự đăng trên TikTok. Bấm 'Xong kênh' -> video vào danh sách
chờ xác nhận (anh tick video đã đăng thật rồi mới ghi sổ), đóng Firefox + thư mục, sang kênh sau; hết kênh thì tắt VPN.
Trong lúc đăng: theo dõi VPN / mạng liên tục."""
import ctypes
import threading
import time
from datetime import date, datetime
from pathlib import Path

import vpn
from chung import read_json, write_json

from . import cuaso, firefox, thumuc
from .cauhinh import JST, LAST_IP_FILE, load_config

STEPS = ["Reset VPN", "Mở Firefox", "TikTok Studio", "Mở thư mục", "Bạn đăng"]


def copy_clipboard(text):
    """Chép chữ (cả tiếng Nhật) vào bộ nhớ tạm của Windows."""
    u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    k32.GlobalAlloc.restype = ctypes.c_void_p
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = [ctypes.c_void_p]
    k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    u32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    data = (text + "\0").encode("utf-16-le")
    for _ in range(10):
        if u32.OpenClipboard(None):
            break
        time.sleep(0.1)
    else:
        return False
    try:
        u32.EmptyClipboard()
        h = k32.GlobalAlloc(0x0002, len(data))
        p = k32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        k32.GlobalUnlock(h)
        u32.SetClipboardData(13, h)  # CF_UNICODETEXT
        return True
    finally:
        u32.CloseClipboard()


class Session:
    def __init__(self, log=print):
        self.log = log
        self.is_downloading = lambda: False   # phần cắt gán vào: đang có video tải dở không
        self.lock = threading.RLock()
        self.active = False
        self.order, self.idx, self.day = [], 0, None
        self.step, self.busy, self.msg = -1, False, ""
        self.closing = False       # đã bấm Xong kênh, đang đóng kênh hiện tại
        self.kenh, self.profile, self.folders, self.vids = None, None, [], []
        self.last_ip = self.ip = None
        self.alert = None          # {"luc", "msg"} khi phát hiện lỗi mạng
        self.monitor_paused = True
        threading.Thread(target=self._monitor, daemon=True).start()

    def load_last_ip(self):
        """IP của kênh đăng gần nhất (lưu ra file: tắt tool mở lại vẫn so được dải IP với kênh trước)."""
        self.last_ip = read_json(LAST_IP_FILE, {}).get("ip")

    # ------------------------------------------------------------ trạng thái cho giao diện
    def view(self):
        return {"active": self.active, "order": self.order, "idx": self.idx, "kenh": self.kenh,
                "step": self.step, "steps": STEPS, "busy": self.busy, "msg": self.msg,
                "thu_muc": [Path(f).name for f in self.folders],
                "ip": self.ip, "alert": self.alert, "ngay": self.day.isoformat() if self.day else None}

    # ------------------------------------------------------------ điều khiển
    def _run(self, fn):
        """Chạy fn ở luồng riêng. Gọi khi ĐANG GIỮ lock: busy đặt ngay nên 2 lệnh sát nhau không chạy chồng."""
        self.busy = True

        def run():
            try:
                fn()
            except Exception as e:
                self.msg = f"Lỗi: {e}"
                self.log(f"⛔ {e}")
            finally:
                self.busy = self.closing = False
        threading.Thread(target=run, daemon=True).start()

    def start(self, names, day: date):
        with self.lock:
            if self.busy:
                raise RuntimeError("Tool đang chuyển kênh, chờ chút")
            self.active, self.order, self.idx, self.day = True, list(names), 0, day
            self.alert = None
            self._run(self._open_channel)

    def add(self, names):
        """Đang đăng thì thêm kênh vào cuối hàng chờ (bỏ qua kênh đã có trong hàng chờ / đang đăng)."""
        with self.lock:
            if not self.active:
                raise RuntimeError("Phiên đăng đã kết thúc")
            waiting = set(self.order[self.idx + (1 if self.closing else 0):])   # kênh đang đóng thì xếp lại được
            new = [n for n in dict.fromkeys(names) if n and n not in waiting]
            self.order.extend(new)
        if new:
            self.log(f"＋ Thêm vào hàng chờ: {', '.join(new)} (tổng {len(self.order)} kênh)")
        return new

    def open_or_queue(self, kenh, day: date, wait=120):
        """Phần cắt vừa xuất xong 1 kênh: chưa đăng gì thì mở luôn, đang đăng kênh khác thì xếp hàng chờ.
        Đúng lúc đang đóng kênh cuối / tắt VPN thì chờ xong rồi mở (trước đây báo lỗi, phải bấm tay)."""
        end = time.time() + wait
        while True:
            with self.lock:
                if self.active:
                    if self.kenh == kenh and not self.closing:
                        return f"Đang mở kênh “{kenh}” rồi"
                    dang = self.kenh
                    return (f"Đang đăng kênh “{dang}” — đã xếp “{kenh}” vào hàng chờ (mở sau khi bấm Xong kênh)"
                            if self.add([kenh]) else f"“{kenh}” đã có trong hàng chờ đăng")
                if not self.busy:
                    self.start([kenh], day)
                    return (f"Đang mở đăng kênh “{kenh}”: kiểm tra IP → Firefox TikTok Studio (phải) + thư mục video (trái) "
                            f"+ chép {load_config()['dia_diem']}")
            if time.time() > end:
                raise RuntimeError("Tool đang bận đóng kênh trước quá lâu — bấm 📤 Mở đăng kênh này để thử lại")
            time.sleep(0.5)

    def next(self):
        with self.lock:
            if not self.active or self.busy:
                raise RuntimeError("Chưa có kênh nào đang mở hoặc tool đang bận")
            self.closing = True
            self.msg = "Đang đóng Firefox + thư mục ..."
            self._run(self._finish_and_next)

    def retry_channel(self):
        with self.lock:
            if not self.active or self.busy:
                raise RuntimeError("Không có kênh để thử lại")
            self._run(self._open_channel)

    def stop(self):
        with self.lock:
            self.active, self.monitor_paused = False, True
            self.step, self.msg = -1, "Đã dừng phiên đăng"
            self.kenh = None
        self.log("■ Đã dừng phiên đăng")

    def reopen_folder(self):
        if self.folders:
            cuaso.show_folder(self.folders[0])
            self.log(f"[{self.kenh}] Mở lại thư mục {Path(self.folders[0]).name}")

    def reopen_studio(self):
        if self.profile:
            prof, cfg = self.profile, load_config()
            firefox.open_profile(cfg, prof, cfg["trang_tiktok"])
            self.log(f"[{self.kenh}] Mở lại TikTok Studio")
            threading.Thread(target=self._place_firefox, args=(prof, 20, 0.8), daemon=True).start()

    def _place_firefox(self, prof, timeout, settle):
        """Chờ cửa sổ Firefox hiện ra, đặt sang bên phải và đưa lên trước màn hình."""
        win = cuaso.wait_window(lambda: firefox._pids(prof), timeout=timeout)
        if win:
            time.sleep(settle)   # Firefox vừa hiện còn tự chỉnh kích thước, chờ chút rồi mới đặt
            cuaso.place_right(win, float(load_config()["ti_le_thu_muc"] or 0.5))
        return bool(win)

    def copy_location(self):
        text = load_config()["dia_diem"]
        ok = copy_clipboard(text)
        self.log(f"Đã chép địa điểm '{text}'" if ok else "Không chép được địa điểm")
        return ok

    def clear_alert(self):
        self.alert = None

    # ------------------------------------------------------------ các bước
    def _open_channel(self):
        cfg = load_config()
        kenh = self.order[self.idx]
        self.kenh, self.profile, self.folders, self.step = kenh, None, [], 0
        info = thumuc.videos_for(kenh, Path(cfg["thu_muc_goc"]) / kenh, self.day)
        self.folders, self.vids = info["thu_muc"], info["video"]
        self.log(f"▶ Kênh {self.idx + 1}/{len(self.order)}: {kenh}")
        if info["du_phong"]:
            self.log(f"[{kenh}] Không có thư mục ngày {self.day:%d-%m} -> dùng thư mục ngày gần nhất "
                     f"{info['du_phong']['thu_muc']} ({info['du_phong']['so_video']} video chưa đăng)")

        # 1. VPN: đang bật sẵn ở Nhật và KHÁC dải IP kênh đăng trước -> dùng luôn; trùng dải / tắt -> reset
        #    (tạm dừng theo dõi mạng vì reset sẽ ngắt mạng vài giây)
        self.monitor_paused = True
        self.msg = "Đang kiểm tra IP / VPN Tokyo ..."
        res = vpn.check_or_reset(self.last_ip, self.log)
        if not self.active:   # bấm Dừng trong lúc đang đổi VPN
            return
        if not res:
            self._raise_alert("Không bật lại được VPN Tokyo sau khi reset")
            self.msg = "Không bật được VPN - kiểm tra ExpressVPN rồi bấm 'Thử lại kênh này'"
            return
        self.last_ip = self.ip = res["ip"]
        write_json(LAST_IP_FILE, {"ip": res["ip"], "kenh": kenh, "luc": datetime.now(JST).isoformat(timespec="seconds")})
        self.step = 1

        # 2-3. mở Firefox thật đúng hồ sơ, vào thẳng TikTok Studio
        prof = firefox.match_profile(cfg, kenh)
        if not prof:
            self.msg = f"Không có hồ sơ Firefox tên '{kenh}' - tạo hồ sơ trùng tên kênh trong about:profiles"
            self.log(f"⚠ [{kenh}] {self.msg}")
            return
        self.profile = prof["duong_dan"]
        logged_in = firefox.has_login(self.profile)
        self.msg = "Đang mở Firefox ..."
        firefox.open_profile(cfg, self.profile, cfg["trang_tiktok"])
        self.log(f"[{kenh}] Mở Firefox hồ sơ '{prof['ten']}' -> TikTok Studio")
        if not self._place_firefox(self.profile, 45, 1.5):
            self.log(f"⚠ [{kenh}] Không thấy cửa sổ Firefox hiện ra - xem ở thanh taskbar")
        if logged_in is False:
            self.log(f"⚠ [{kenh}] Hồ sơ Firefox '{prof['ten']}' CHƯA ĐĂNG NHẬP TikTok. Hãy đăng nhập 1 lần "
                     "trong cửa sổ Firefox vừa mở - những lần sau hồ sơ sẽ tự vào thẳng TikTok Studio.")
        self.step = 3

        # 4. mở thư mục video trong ngày (đưa lên trước, bên trái) + chép địa điểm
        if self.folders:
            shown = cuaso.show_folder(self.folders[0], float(cfg["ti_le_thu_muc"] or 0.5))
            self.log(f"[{kenh}] Mở thư mục {Path(self.folders[0]).name}"
                     + ("" if shown else " (không đưa lên trước được, xem ở thanh taskbar)"))
        else:
            self.log(f"⚠ [{kenh}] Không có thư mục ngày {self.day:%d-%m}")
        self.copy_location()
        self.step = 4
        self.msg = (f"Sẵn sàng: kéo {thumuc.count_new(info)} video vào TikTok Studio. Địa điểm đã chép, chỉ cần Ctrl+V."
                    if self.folders else f"Kênh này không có thư mục ngày {self.day:%d-%m}")
        if logged_in is False:
            self.msg = ("Hồ sơ Firefox này CHƯA ĐĂNG NHẬP TikTok - đăng nhập 1 lần trong Firefox (lần sau tự vào). "
                        + self.msg)
        self.monitor_paused = not self.active

    def _finish_and_next(self):
        kenh = self.kenh
        if kenh and self.vids:
            # không tự ghi cả thư mục là đã đăng: đưa vào danh sách chờ, anh tick đúng video đã đăng thật rồi mới ghi sổ
            n = thumuc.queue_confirm(kenh, self.vids, self.day)
            if n:
                self.log(f"✅ [{kenh}] Xong kênh: {n} video chờ anh xác nhận đã đăng (mục “Chờ xác nhận” ở thẻ Đăng TikTok)")
        self.monitor_paused = True
        if self.profile:
            ok = firefox.close_profile(self.profile)
            self.log(f"[{kenh}] {'Đã đóng Firefox' if ok else '⚠ Chưa đóng được Firefox, hãy tự đóng'}")
        if self.folders and cuaso.close_folders(self.folders):   # đóng luôn cửa sổ thư mục video của kênh vừa đăng
            self.log(f"[{kenh}] Đã đóng thư mục video")
        with self.lock:  # khoá để không lỡ kênh vừa được thêm vào hàng chờ đúng lúc này
            more = self.idx + 1 < len(self.order)
            if more:
                self.idx += 1
                self.kenh, self.closing = self.order[self.idx], False
            else:
                self.active, self.step, self.kenh, self.profile = False, 5, None, None
        if more:
            self._open_channel()
        else:
            self._vpn_off()   # còn kênh sau thì giữ VPN: kênh sau tự đổi IP mới khi mở
            self.msg = "Đã đăng xong"
            self.log("🎉 Đã đăng xong")

    # ------------------------------------------------------------ tắt VPN khi đăng xong
    def _vpn_off(self):
        if vpn.state() == "Disconnected":
            return
        if self.is_downloading():   # tắt giữa chừng là hỏng lượt tải -> chờ tải xong rồi tắt
            self.log("[VPN] Đang có video tải dở -> tải xong sẽ tự tắt VPN")
            threading.Thread(target=self._vpn_off_later, daemon=True).start()
            return
        self.msg = "Đang tắt VPN ..."
        self.log("[VPN] Đã tắt VPN" if vpn.disconnect() else "[VPN] ⚠ Chưa tắt được VPN, hãy tự tắt")

    def _vpn_off_later(self):
        while self.is_downloading():
            time.sleep(3)
            if self.active or self.busy:   # đã mở kênh khác để đăng -> kênh đó tự lo VPN
                return
        with self.lock:
            if not self.active and not self.busy:
                self.log("[VPN] Tải xong -> đã tắt VPN" if vpn.disconnect() else "[VPN] ⚠ Chưa tắt được VPN, hãy tự tắt")

    # ------------------------------------------------------------ theo dõi mạng
    def _raise_alert(self, msg):
        self.alert = {"luc": datetime.now(JST).strftime("%H:%M:%S"), "msg": msg}
        self.log(f"⛔ PHÁT HIỆN LỖI MẠNG: {msg}. Đừng bấm lên lịch trên TikTok lúc này.")

    def _network_problem(self, cfg):
        """Câu mô tả lỗi mạng hiện tại, None nếu ổn."""
        st = vpn.state()
        if st != "Connected":
            return f"ExpressVPN không còn kết nối (trạng thái: {st})"
        info, want = vpn.ip_info(rounds=2), cfg["vpn"]["quoc_gia"]
        if not info["ip"]:
            return "Không kiểm tra được IP - có thể đã mất mạng"
        if info["country"] != want:
            return f"IP không còn ở {want} (đang ở {info['country']})"
        self.ip = info["ip"]
        return None

    def _monitor(self):
        while True:
            time.sleep(max(5, int(load_config()["kiem_tra_mang_giay"])))
            if not self.active or self.monitor_paused:
                continue
            cfg = load_config()
            problem = self._network_problem(cfg)
            if not problem or self.monitor_paused or not self.active:
                continue
            if not self.alert:
                self._raise_alert(problem)
            self.log("[VPN] Đang tự kết nối lại Tokyo ...")
            if vpn.connect(self.log):
                time.sleep(int(cfg["vpn"]["cho_on_dinh_giay"]))
                info = vpn.ip_info()
                self.ip = info["ip"]
                self.log(f"[VPN] Đã kết nối lại: {info['ip']} ({info['country']}). "
                         "Kiểm tra video đang đăng dở rồi bấm 'Đã ổn, đăng tiếp'")
