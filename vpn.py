"""ExpressVPN (expressvpnctl.exe) — dùng chung cho cả tool:
  - Tải video: tool KHÔNG tự bật VPN. Chỉ có nút "Lấy IP Tokyo mới" trong ⚙ Mạng YouTube -> rotate().
  - Đăng TikTok: mở kênh thì check_or_reset() (IP phải ở Nhật và khác dải IP kênh trước), đăng xong thì disconnect().
Cài đặt (vùng, thời gian chờ…) nằm ở mục "vpn" trong data/dang/config.json."""
import json
import os
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

from dang.cauhinh import load_config

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
RECONNECTS = 3               # nút "Lấy IP Tokyo mới": kết nối lại tối đa 3 lần, mỗi lần thường được IP khác
lock = threading.RLock()     # chỉ 1 việc được bật / tắt VPN tại 1 thời điểm
_last = {"t": 0.0, "msg": ""}   # lần bấm "Lấy IP Tokyo mới" gần nhất

# ipinfo.io không dùng: bị giới hạn (429) khi gọi nhiều. Trang này lỗi -> tự sang trang sau.
IP_APIS = ["https://api.country.is/", "https://www.cloudflare.com/cdn-cgi/trace", "http://ip-api.com/json/"]


def cfg():
    return load_config()["vpn"]


def available():
    return os.path.isfile(cfg()["expressvpn_exe"])


def _ctl(*args, timeout=30):
    """(mã thoát, chữ in ra, lỗi) của expressvpnctl; không chạy được / quá giờ thì mã âm."""
    try:
        r = subprocess.run([cfg()["expressvpn_exe"], *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, creationflags=NO_WINDOW)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return -2, "", "ExpressVPN không phản hồi"
    except OSError:
        return -1, "", "Không chạy được ExpressVPN — kiểm tra đã cài chưa"


def state():
    return _ctl("get", "connectionstate", timeout=15)[1] or "Unknown"


def region():
    return _ctl("get", "region", timeout=15)[1]


def vpn_ip():
    ip = _ctl("get", "vpnip", timeout=15)[1]
    return "" if ip.lower().startswith("unknown") else ip


def status():
    """Cho hộp ⚙ Mạng YouTube."""
    if not available():
        return {"installed": False}
    return {"installed": True, "state": state(), "region": region(), "ip": vpn_ip(), "last": _last["msg"], "last_t": _last["t"]}


# ---------------------------------------------------------------- IP hiện tại

def parse_ip_text(url, text):
    text = text or ""
    try:
        if "cdn-cgi/trace" in url:
            kv = dict(l.split("=", 1) for l in text.splitlines() if "=" in l)
            ip, cc = kv.get("ip"), kv.get("loc")
        else:
            d = json.loads(text[text.find("{"):text.rfind("}") + 1])
            ip = d.get("ip") or d.get("query")
            cc = d.get("country") if len(str(d.get("country", ""))) == 2 else d.get("countryCode")
    except (ValueError, AttributeError):
        return None
    if not cc or len(cc) != 2:
        return None
    return {"ip": ip, "country": cc.upper()}


def ip_info(timeout=8, rounds=3):
    """IP / mã nước hiện tại của máy. Thử nhiều trang, hết lượt thì chờ 2 giây thử lại."""
    for rnd in range(rounds):
        for url in IP_APIS:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "curl/8"})
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    info = parse_ip_text(url, r.read().decode("utf-8", "replace"))
                if info:
                    return info
            except Exception:
                continue
        if rnd < rounds - 1:
            time.sleep(2)
    return {"ip": None, "country": ""}


def ip_prefix(ip):
    return ".".join(ip.split(".")[:3]) if ip and ip.count(".") == 3 else (ip or "")


# ---------------------------------------------------------------- Bật / tắt

def _wait_state(want, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if state() == want:
            return True
        time.sleep(1)
    return False


def _open_app(log):
    """App ExpressVPN chưa mở -> mở app (expressvpnctl chỉ kết nối được khi app đang chạy)."""
    gui = Path(cfg()["expressvpn_exe"]).with_name("expressvpn-client.exe")
    if not gui.exists():
        return False
    log("[VPN] App ExpressVPN đang tắt -> mở app ...")
    subprocess.Popen([str(gui)], creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    for _ in range(30):
        time.sleep(1)
        code, out, _err = _ctl("get", "connectionstate", timeout=10)
        if code == 0 and out:
            time.sleep(2)
            return True
    return False


def connect(log=print):
    v = cfg()
    with lock:
        code, out, err = _ctl("connect", v["vung"], timeout=90)
        if code != 0 and "start the ExpressVPN client" in (out + err) and _open_app(log):
            code, out, err = _ctl("connect", v["vung"], timeout=90)
        if code != 0:
            log(f"[VPN] Lỗi kết nối: {(err or out)[:200]}")
            return False
        return _wait_state("Connected", v["cho_ket_noi_giay"])


def disconnect():
    with lock:
        _ctl("disconnect")
        return _wait_state("Disconnected", 15)


# ---------------------------------------------------------------- Đăng TikTok

def check_or_reset(avoid_ip=None, log=print):
    """VPN đang bật sẵn, IP ở Nhật và KHÁC DẢI IP (3 số đầu) với kênh đăng trước -> dùng luôn.
    Trùng dải / VPN tắt / IP không ở Nhật -> reset. Trả về info IP hoặc None."""
    v = cfg()
    with lock:
        st = state()
        if st == "Connected":
            info = ip_info()
            if info["ip"] and info["country"] == v["quoc_gia"]:
                if not avoid_ip or ip_prefix(info["ip"]) != ip_prefix(avoid_ip):
                    log(f"[VPN] Đang bật sẵn, IP {info['ip']} (dải {ip_prefix(info['ip'])}.x) khác dải kênh đăng trước"
                        + (f" ({ip_prefix(avoid_ip)}.x)" if avoid_ip else "") + " -> không cần reset")
                    return info
                log(f"[VPN] IP {info['ip']} CÙNG dải {ip_prefix(info['ip'])}.x với kênh đăng trước -> reset lấy IP mới")
            else:
                log(f"[VPN] IP hiện tại không ở {v['quoc_gia']} ({info['country'] or 'không đọc được'}) -> reset")
        else:
            log(f"[VPN] VPN đang {st} -> bật Tokyo")
        return reset(avoid_ip, log)


def reset(avoid_ip=None, log=print):
    """Tắt -> bật lại Tokyo -> chờ ổn định -> kiểm tra IP Nhật. Trùng dải IP với kênh trước thì làm lại
    (tối đa so_lan_reset_toi_da). Trả về info IP hoặc None."""
    v, last = cfg(), None
    tries = max(1, int(v["so_lan_reset_toi_da"]))
    with lock:
        for i in range(tries):
            if state() != "Disconnected":
                log("[VPN] Tắt VPN ...")
                disconnect()
            log(f"[VPN] Bật {v['vung']} ...")
            if not connect(log):
                continue
            log(f"[VPN] Đã kết nối, chờ {v['cho_on_dinh_giay']} giây cho mạng ổn định ...")
            time.sleep(int(v["cho_on_dinh_giay"]))
            info = ip_info()
            if info["country"] != v["quoc_gia"]:
                log(f"[VPN] IP không ở {v['quoc_gia']} ({info['country'] or 'không đọc được'}), thử lại")
                continue
            last, same = info, bool(avoid_ip) and ip_prefix(info["ip"]) == ip_prefix(avoid_ip)
            if same and i < tries - 1:
                log(f"[VPN] IP {info['ip']} cùng dải {ip_prefix(info['ip'])}.x với kênh trước -> reset lại ({i + 2}/{tries})")
                continue
            if same:
                log(f"[VPN] ⚠ Đã đổi {tries} lần vẫn cùng dải {ip_prefix(info['ip'])}.x với kênh trước -> dùng tạm {info['ip']}")
            else:
                log(f"[VPN] ✅ IP mới: {info['ip']} (dải {ip_prefix(info['ip'])}.x)")
            return info
        if last:
            log(f"[VPN] ⚠ Lần đổi cuối không được -> đang ở {state()}, IP trước đó {last['ip']}")
        return None


# ---------------------------------------------------------------- Nút "Lấy IP Tokyo mới" (⚙ Mạng YouTube)

def rotate(youtube_ok, log=print):
    """Bật / kết nối lại Tokyo cho tới khi youtube_ok() trả True. Trả về True nếu được."""
    with lock:
        for i in range(RECONNECTS):
            if state() != "Disconnected":
                disconnect()
            log(f"[VPN] Kết nối ExpressVPN {cfg()['vung']} lấy IP mới (lần {i + 1}/{RECONNECTS}) ...")
            if not connect(log):
                continue
            time.sleep(2)   # DNS / định tuyến ổn định lại
            if youtube_ok():
                ip = vpn_ip()
                _last.update(t=time.time(), msg=f"{time.strftime('%H:%M')} {cfg()['vung']}" + (f" (IP {ip})" if ip else ""))
                return True
        _last.update(t=time.time(), msg=f"{time.strftime('%H:%M')} đã kết nối lại {RECONNECTS} lần nhưng YouTube vẫn chặn")
        return False
