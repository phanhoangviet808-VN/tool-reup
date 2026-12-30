"""Phần đăng TikTok trong trang của tool: thẻ "📤 Đăng TikTok" (/dang/) + các lệnh mà phần cắt gọi thẳng."""
import collections
import os
import threading
import time
from datetime import date, datetime
from pathlib import Path

from flask import Blueprint, jsonify, request, send_from_directory

import vpn
from chung import pick_folder

from . import cauhinh, firefox, phimtat, thumuc
from .cauhinh import JST, load_config, save_config
from .phien import Session

bp = Blueprint("dang", __name__, url_prefix="/dang")
OLD_PORT = 8787   # cổng của "Tool tự đăng V2" bản chạy riêng


class Log:
    """Nhật ký phần đăng: in ra cửa sổ đen + giữ 1000 dòng gần nhất cho giao diện."""
    def __init__(self):
        self.rows, self.seq, self.lock = collections.deque(maxlen=1000), 0, threading.Lock()

    def __call__(self, msg):
        try:
            print("  [dang]", msg)
        except UnicodeError:   # cửa sổ đen không hiện được chữ Nhật / biểu tượng
            pass
        with self.lock:
            self.seq += 1
            self.rows.append((self.seq, datetime.now(JST).strftime("%H:%M:%S"), str(msg)))

    def since(self, n):
        with self.lock:
            return [r for r in self.rows if r[0] > n]


log = Log()
session = Session(log)
hotkey = None
waiting_old = False          # đang chờ anh đóng tool đăng cũ
on_root = lambda path: None  # phần cắt gán vào: lưu thư mục gốc chung
_ready = threading.Event()   # đã chép xong dữ liệu từ tool đăng cũ và đăng ký phím tắt


# ---------------------------------------------------------------- Khởi động

def old_tool_running():
    """Tool đăng bản cũ (cửa sổ đen riêng) còn mở -> 2 bên sẽ giành phím tắt và ghi 2 cuốn sổ khác nhau."""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{OLD_PORT}/api/state", timeout=1) as r:
            return b'"phien"' in r.read()
    except Exception:
        return False


def start(old_dir, is_downloading, root_changed):
    """Gọi 1 lần lúc mở tool. is_downloading() = đang có video tải dở (để không tắt VPN giữa chừng);
    root_changed(path) = anh đổi thư mục gốc ở thẻ Đăng TikTok -> phần cắt dùng theo."""
    global on_root
    session.is_downloading, on_root = is_downloading, root_changed
    threading.Thread(target=_boot, args=(old_dir,), daemon=True).start()


def _boot(old_dir):
    global hotkey, waiting_old
    while old_tool_running():   # chờ tool cũ tắt rồi mới chép sổ -> không sót kênh vừa đăng bên đó
        if not waiting_old:
            log("⚠ Tool đăng cũ còn đang mở — hãy đóng cửa sổ đen của nó, phần đăng ở đây sẽ tự chạy")
            waiting_old = True
        time.sleep(3)
    waiting_old = False
    try:
        done = cauhinh.migrate(old_dir)
        if done:
            log(f"Đã chép cài đặt + sổ đã đăng từ tool đăng cũ: {', '.join(done)}")
        session.load_last_ip()
        double = phimtat.DoublePress(_hotkey_done, log=log)
        hotkey = phimtat.Hotkey(lambda: double(bool(load_config()["phim_bam_2_lan"])), log=log)
        hotkey.set(load_config()["phim_xong_kenh"])
    except Exception as e:
        log(f"⚠ Khởi động phần đăng lỗi: {e}")
    _ready.set()


def _hotkey_done():
    """Phím tắt 'Xong kênh' (bấm được cả khi đang ở Firefox / thư mục, không cần mở lại trang tool)."""
    if session.busy:   # đã nhận lần bấm trước, hoặc đang mở kênh -> không phải lỗi
        log("⌨ Phím tắt 'Xong kênh': tool đang mở / đóng kênh, chờ chút")
        return
    if not session.active or not session.kenh:
        phimtat.beep("bad")
        log("⌨ Phím tắt 'Xong kênh': chưa có kênh nào đang mở")
        return
    phimtat.beep("ok")
    log(f"⌨ Phím tắt: Xong kênh {session.kenh}")
    session.next()


# ---------------------------------------------------------------- Phần cắt gọi thẳng

def open_channel(channel_dir, day):
    """Xuất part xong -> mở kênh đó để đăng (thư mục kênh = <thư mục gốc>\\<tên kênh>). Trả về câu báo cho giao diện."""
    if not _ready.wait(10):
        raise RuntimeError("Tool đăng cũ còn đang mở — đóng cửa sổ đen của nó rồi bấm 📤 Mở đăng kênh này")
    kenh, root = os.path.basename(channel_dir), os.path.dirname(channel_dir)
    cfg = load_config()
    goc = os.path.normpath(cfg["thu_muc_goc"]) if cfg["thu_muc_goc"] else ""
    if not goc:
        set_root(root)
    elif os.path.normcase(goc) != os.path.normcase(root):
        raise RuntimeError(f"Kênh “{kenh}” nằm ở {root}, nhưng thư mục gốc bên thẻ Đăng TikTok là {goc} "
                           "— chỉnh cho trùng nhau thì mới mở đăng tự động được")
    return session.open_or_queue(kenh, day)


def set_root(path):
    """Thư mục gốc (chứa các thư mục kênh) dùng chung cho cắt và đăng."""
    with cauhinh.lock:
        cfg = load_config()
        if os.path.normcase(cfg["thu_muc_goc"]) == os.path.normcase(path):
            return
        if session.active or session.busy:
            raise RuntimeError("Đang mở kênh để đăng — bấm Xong kênh (hoặc Dừng) rồi hãy đổi thư mục gốc")
        cfg["thu_muc_goc"] = path
        save_config(cfg)


def brief():
    """Trạng thái ngắn gọn cho nút thẻ 📤 Đăng TikTok ở trang chính."""
    return {"active": session.active, "busy": session.busy, "kenh": session.kenh, "alert": bool(session.alert),
            "cho_tool_cu": waiting_old}


def posted_parts(parts):
    return thumuc.posted_parts(parts)


def hotkey_get():
    cfg = load_config()
    return {"phim": cfg["phim_xong_kenh"], "bam_2_lan": bool(cfg["phim_bam_2_lan"]),
            "ok": bool(hotkey and hotkey.ok), "loi": hotkey.error if hotkey else ""}


def hotkey_set(phim, bam_2_lan):
    """Đổi phím Xong kênh, dùng được ngay. Phím không dùng được -> giữ phím cũ và báo lỗi."""
    if not hotkey:
        raise RuntimeError("Tool đăng cũ còn đang mở — đóng cửa sổ đen của nó rồi thử lại")
    phim = (phim or "").strip()
    with cauhinh.lock:
        cfg = load_config()
        ok, err = hotkey.set(phim)
        if phim and not ok:
            hotkey.set(cfg["phim_xong_kenh"])
            raise RuntimeError(err)
        cfg["phim_xong_kenh"], cfg["phim_bam_2_lan"] = phim, bool(bam_2_lan)
        save_config(cfg)
    return hotkey_get()


# ---------------------------------------------------------------- API của thẻ Đăng TikTok

@bp.errorhandler(RuntimeError)
def _err(e):
    return jsonify(error=str(e)), 400


@bp.before_request
def _wait_old_tool():
    if request.method == "POST" and not _ready.wait(5):
        raise RuntimeError("Tool đăng cũ còn đang mở — đóng cửa sổ đen của nó trước")


def body():
    return request.get_json(silent=True) or {}


def parse_day(s):
    try:
        return date.fromisoformat(s)
    except (TypeError, ValueError):
        return datetime.now(JST).date()


@bp.get("/")
def index():
    return send_from_directory(Path(__file__).resolve().parent.parent / "static", "dang.html")


@bp.get("/api/state")
def state():
    cfg = load_config()
    return jsonify(gio_nhat=datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S"), phien=session.view(),
                   thu_muc_goc=cfg["thu_muc_goc"], dia_diem=cfg["dia_diem"], phim_tat=hotkey_get(),
                   cho_tool_cu=waiting_old,
                   da_dang=thumuc.progress(date.today()), cho_xac_nhan=thumuc.pending())


@bp.post("/api/confirm")
def confirm_posted():
    """Anh tick video đã đăng thật của 1 kênh -> ghi sổ; video không tick thì lượt sau lại được đăng."""
    b = body()
    kenh, n, left = thumuc.confirm(str(b.get("id") or ""), b.get("hashes") or [])
    log(f"📒 [{kenh}] Ghi sổ {n} video đã đăng" + (f" · {left} video chưa đăng (lượt sau đăng tiếp được)" if left else ""))
    return jsonify(ok=True, ghi=n, con_lai=left)


@bp.get("/api/vpn")
def vpn_state():
    st = vpn.state()
    info = vpn.ip_info(rounds=1) if st in ("Connected", "Disconnected") else {"ip": None, "country": ""}
    return jsonify(state=st, **info)


@bp.get("/api/videos")
def videos():
    kenh = request.args.get("kenh", "")
    d = Path(load_config()["thu_muc_goc"]) / kenh
    if not kenh or not d.is_dir():
        raise RuntimeError("Không có kênh này")
    info = thumuc.videos_for(kenh, d, parse_day(request.args.get("ngay")))
    for v in info["video"]:
        v.pop("hash", None)
    return jsonify(info)


@bp.post("/api/session/<action>")
def session_action(action):
    fn = {"next": session.next, "stop": session.stop, "retry": session.retry_channel, "folder": session.reopen_folder,
          "studio": session.reopen_studio, "location": session.copy_location, "clear-alert": session.clear_alert}.get(action)
    if not fn:
        return jsonify(error="Không có lệnh này"), 404
    try:
        fn()
    except OSError as e:
        raise RuntimeError(str(e))
    return jsonify(ok=True)


@bp.route("/api/config", methods=["GET", "POST"])
def config():
    if request.method == "GET":
        cfg = load_config()
        return jsonify(cfg | {"_firefox_tim_thay": firefox.find_exe(cfg), "_ho_so": firefox.list_profiles(cfg)})
    b = body()
    if str(b.get("thu_muc_goc") or "").strip():
        root = os.path.normpath(str(b["thu_muc_goc"]).strip().strip('"'))
        set_root(root)
        on_root(root)
    with cauhinh.lock:
        cfg = load_config()
        for k in ("dia_diem", "firefox_exe", "firefox_profiles_ini", "thu_muc_ho_so_firefox", "trang_tiktok"):
            if k in b:
                cfg[k] = str(b[k]).strip()
        if "ti_le_thu_muc" in b:
            try:
                cfg["ti_le_thu_muc"] = min(0.8, max(0.2, float(b["ti_le_thu_muc"])))
            except (TypeError, ValueError):
                pass
        save_config(cfg)
        if "phim_xong_kenh" in b or "phim_bam_2_lan" in b:
            hotkey_set(b.get("phim_xong_kenh", cfg["phim_xong_kenh"]), b.get("phim_bam_2_lan", cfg["phim_bam_2_lan"]))
    log("Đã lưu cài đặt")
    return jsonify(ok=True)


@bp.post("/api/pick-folder")
def pick():
    return jsonify(path=pick_folder(body().get("tieu_de") or "Chọn thư mục", load_config()["thu_muc_goc"]))


@bp.get("/api/logs")
def logs():
    return jsonify([{"n": n, "t": t, "s": s} for n, t, s in log.since(request.args.get("since", 0, type=int))])
