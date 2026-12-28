"""Các bước xử lý: kiểm tra lồng tiếng Nhật, lấy phụ đề Nhật + Việt có sẵn trên YouTube, tải video với bản
lồng tiếng Nhật, nhận diện giọng nói (Whisper) và dịch bằng Claude Code khi thiếu phụ đề."""
import gc
import glob
import json
import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from chung import firefox_cookie, read_json, write_json

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
CACHE = os.path.join(DATA, "cache")
# Môi trường Python đặt ngoài OneDrive (xem cai-dat.bat)
VENV = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Tool-reup", ".venv")
SCRIPTS = os.path.join(VENV, "Scripts")
os.makedirs(CACHE, exist_ok=True)

SETTINGS_FILE = os.path.join(DATA, "settings.json")
# hồ sơ Firefox RIÊNG chỉ để đăng nhập tài khoản YouTube phụ (tách khỏi các hồ sơ đăng TikTok)
YT_FF_PROFILE = os.path.join(DATA, "firefox-youtube-phu")
FIREFOX = next((p for p in (r"C:\Program Files\Mozilla Firefox\firefox.exe",
                            r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe") if os.path.isfile(p)), "firefox")


def open_yt_login():
    """Mở hồ sơ Firefox riêng ở trang đăng nhập YouTube (cửa sổ Firefox riêng, không đụng hồ sơ TikTok)."""
    os.makedirs(YT_FF_PROFILE, exist_ok=True)
    # phải quay về /signin?action_handle_signin (không phải trang chủ) thì YouTube mới nhận đăng nhập từ Google;
    # Google còn đăng nhập thì tự xong, không hỏi mật khẩu
    subprocess.Popen([FIREFOX, "-profile", YT_FF_PROFILE,
                      "https://accounts.google.com/ServiceLogin?service=youtube&continue="
                      "https%3A%2F%2Fwww.youtube.com%2Fsignin%3Faction_handle_signin%3Dtrue%26next%3D%252F"])


def yt_logged_out():
    """True = đang dùng tài khoản YouTube phụ nhưng hồ sơ Firefox đó không còn đăng nhập YouTube."""
    if (SETTINGS.get("youtube_cookies") or "").strip() != "ytphu":
        return False
    return firefox_cookie(YT_FF_PROFILE, "youtube.com", ("LOGIN_INFO",)) is False   # None = không đọc được: coi như chặn IP


DEFAULT_SETTINGS = {
    "max_parallel_videos": 5,      # số video dịch cùng lúc
    "claude_model": "sonnet",      # "sonnet" (tiết kiệm hạn mức) hoặc "opus" (chất lượng cao hơn)
    "claude_effort": "low",
    "whisper_model": "large-v3-turbo",
    "download_folder": "~\\Videos\\Video-Nhat-reup",  # nơi lưu video tải từ YouTube (~ = thư mục người dùng của máy đang chạy)
    "download_quality": 1080,      # độ phân giải tối đa (720 / 1080 / 1440 / 2160)
    "auto_post": True,             # xuất xong cả lượt part -> tự mở kênh đó để đăng (thẻ 📤 Đăng TikTok)
    "post_tool_dir": "",           # thư mục Tool tự đăng V2 cũ, chỉ để chép sổ đã đăng lần đầu (trống = cùng chỗ với tool này)
    "download_threads": 16,       # số mảnh tải song song mỗi video YouTube (1 = tải kiểu cũ, 1 luồng). Đo: 1 luồng
                                   # 10 MB/s, 8 luồng 31 MB/s, 16 luồng 42 MB/s
    "lines_per_chunk": 100,
    "chunks_parallel_per_video": 4,
    # ---- cắt part TikTok
    "tiktok_parallel": 3,                              # số part xuất cùng lúc
    "parts_folder": "~\\Videos\\Video-Nhat-reup\\TikTok-part",   # thư mục chung chứa part; mỗi ngày 1 thư mục con
    "parts_date_folder": "%d-%m",                      # tên thư mục ngày, vd 11-11
    "channel": "",                                     # tên kênh đang làm (= tên thư mục chung)
    "channels_root": "",                               # thư mục chứa các thư mục kênh ("" = thư mục cha của thư mục chung)
    "title_colors": ["#FFFF00", "#00BFFF", "#FFFFFF", "#FF0000", "#FF9966", "#00FF00", "#FF99FF",
                     "#000000", "#A066FF", "#FF3D8B"],
    "tiktok_style": {"font": "noto", "box": "#00BFFF", "text": "white"},
    # ---- tự dọn ổ đĩa (nút 🧹 Tự dọn ổ đĩa trên giao diện)
    "clean_source": True,          # tự xoá video gốc đã xuất part, quá clean_days ngày không đụng tới
    "clean_proxy": True,           # tự xoá bản xem nhẹ quá clean_days ngày không dùng (mở lại video thì tự tạo lại)
    "clean_days": 7,
    # ---- mạng YouTube (khi nhà mạng / IP bị YouTube chặn)
    "youtube_cookies": "",          # "" | "ytphu" (Firefox riêng tk phụ) | "firefox" | "edge" | "chrome" | file cookies.txt
    "proxy": "",                    # vd "http://user:pass@host:port" — để trống nếu không dùng
    "whisper_when_blocked": False,  # bị chặn phụ đề thì vẫn dùng AI nhận diện giọng nói (chậm)
    # ---- phụ đề nung vào video (kiểu đang dùng, lưu từ giao diện)
    "sub_style": {},
    # ---- tự lồng tiếng Nhật (video không có lồng tiếng Nhật)
    "dub_voice": "nu",          # "nu" (Nanami) / "nam" (Keita)
    "dub_bg": "stems",          # "stems" = tách bỏ giọng gốc, giữ nhạc nền; "duck" = giảm nhỏ tiếng gốc
    "auto_dub": False,          # True = tự lồng tiếng luôn, không cần bấm nút
    "prefer_ja_dub": True,      # video có lồng tiếng Nhật tự động của YouTube: True = tải bản tiếng Nhật, False = âm thanh gốc
    "make_subs": True,         # False = video đã có phụ đề sẵn: chỉ tải video để cắt, không lấy / dịch phụ đề
    # ---- phím tắt tự gán (trống = dùng phím mặc định)
    "hotkeys": {},
}


def load_settings():
    s = dict(DEFAULT_SETTINGS)
    # chưa có file -> tạo; file bị sửa sai (None) -> dùng mặc định, không ghi đè
    saved = read_json(SETTINGS_FILE, None) if os.path.exists(SETTINGS_FILE) else {}
    if saved is not None:
        s.update(saved)
        if set(s) - set(saved):   # thêm các mục cài đặt mới vào file để bạn tự chỉnh được
            write_json(SETTINGS_FILE, s)
    return s


SETTINGS = load_settings()
_settings_lock = threading.Lock()


def save_settings(**changes):
    """Lưu thay đổi cài đặt từ giao diện vào data/settings.json."""
    with _settings_lock:
        SETTINGS.update(changes)
        saved = read_json(SETTINGS_FILE, None)
        if saved is None:   # file mất / hỏng -> ghi lại từ cài đặt đang dùng, không để mất hết
            saved = dict(SETTINGS)
        write_json(SETTINGS_FILE, {**saved, **changes})


class Blocked(Exception):
    """YouTube chặn mạng/IP này (429, 'Sign in to confirm you're not a bot', IP bị chặn…)."""


class UserError(Exception):
    """Lỗi có thông báo dễ hiểu cho người dùng."""


class Stopped(Exception):
    """Người dùng bấm nút Dừng."""


class LimitReached(Exception):
    """Hết hạn mức sử dụng Claude — chờ rồi thử lại."""


# ---------------------------------------------------------------- YouTube

YT_ID = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})")


def youtube_id(url):
    m = YT_ID.search(url)
    return m.group(1) if m else None


def _ydl_opts(**extra):
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "noprogress": True}
    deno = os.path.join(SCRIPTS, "deno.exe")
    if os.path.exists(deno):
        opts["js_runtimes"] = {"deno": {"path": deno}}
    if SETTINGS.get("proxy"):
        opts["proxy"] = SETTINGS["proxy"]
    ck = (SETTINGS.get("youtube_cookies") or "").strip()
    if ck == "ytphu":   # hồ sơ Firefox riêng đăng nhập tài khoản YouTube phụ (đọc vé mới nhất mỗi lần, Firefox mở cũng được)
        opts["cookiesfrombrowser"] = ("firefox", YT_FF_PROFILE)
    elif ck in ("firefox", "edge", "chrome", "brave", "opera"):
        opts["cookiesfrombrowser"] = (ck,)
    elif ck and os.path.isfile(os.path.expanduser(ck)):
        opts["cookiefile"] = os.path.expanduser(ck)
    opts.update(extra)
    return opts


def block_hint():
    """Câu báo khi bị YouTube chặn: tài khoản phụ bị đăng xuất thì nhắc đăng nhập lại, còn lại nhắc bật VPN."""
    if yt_logged_out():
        return ("Tài khoản YouTube phụ đã bị đăng xuất — vào ⚙ Mạng YouTube bấm 🦊 Mở để đăng nhập, "
                "thấy trang YouTube hiện ra rồi bấm ↻ Làm tiếp.")
    return "YouTube đang chặn IP mạng của máy này — bật VPN (ExpressVPN Tokyo) rồi bấm ↻ Làm tiếp."


NET_HINT = ("Máy không kết nối được YouTube (mất mạng / VPN đang kết nối hoặc đổi máy chủ). Kiểm tra mạng, chờ VPN "
            "báo đã kết nối xong rồi bấm ↻ Làm tiếp.")


def _is_net(msg):
    """Lỗi mạng tạm thời: không tìm được địa chỉ YouTube (DNS), mất kết nối, hết thời gian chờ… — hay gặp đúng lúc
    VPN đang kết nối / đổi máy chủ (ExpressVPN chặn mạng vài giây). Không phải YouTube chặn -> chờ rồi thử lại."""
    low = str(msg).lower()
    return any(k in low for k in ("getaddrinfo", "failed to resolve", "name resolution", "nodename nor servname",
                                  "errno 11001", "errno 11002", "errno 11004", "timed out", "timeout",
                                  "connection reset", "connection aborted", "connection refused", "remotedisconnected",
                                  "network is unreachable", "no route to host", "errno 10051", "errno 10054",
                                  "errno 10060", "errno 10065", "unable to connect", "max retries exceeded",
                                  "temporary failure", "ssl: unexpected_eof", "eof occurred in violation"))


# YouTube chặn / từ chối. Trước đây tìm chữ "ip " trơn nên "skip ", "clip ", "zip "… cũng bị coi là bị chặn;
# "403"/"429" trơn khớp cả số khác (vd 14030). Giờ chỉ khớp nguyên từ.
_BLOCK_RE = re.compile(
    r"\b429\b|\b403\b|too many requests|not a bot|sign in to confirm|\bblocked\b|requestblocked|ipblocked"
    r"|\bip\b[^\n]{0,40}\b(blocked|banned|ban)\b|\b(your|this) ip\b|forbidden|po ?token|chặn"
)


def _is_block(msg):
    if isinstance(msg, Blocked):
        return True
    return bool(_BLOCK_RE.search(str(msg).lower()))


def _is_ip_block(msg):
    """Chắc chắn là YouTube chặn IP (không phải lỗi 403 lẻ tẻ khi tải): thử lại cũng vô ích -> báo ngay."""
    if isinstance(msg, Blocked):
        return True
    low = str(msg).lower()
    return any(k in low for k in ("429", "too many requests", "not a bot", "sign in to confirm", "ip address",
                                  "your ip", "ip is blocked", "requestblocked", "ipblocked"))


def _transcript_api():
    from youtube_transcript_api import YouTubeTranscriptApi
    kw = {}
    if SETTINGS.get("proxy"):
        from youtube_transcript_api.proxies import GenericProxyConfig
        kw["proxy_config"] = GenericProxyConfig(http_url=SETTINGS["proxy"], https_url=SETTINGS["proxy"])
    ck = os.path.expanduser((SETTINGS.get("youtube_cookies") or "").strip())
    if ck and os.path.isfile(ck):   # file cookies.txt (Netscape) -> gửi kèm như đã đăng nhập YouTube
        import http.cookiejar
        import requests
        s = requests.Session()
        jar = http.cookiejar.MozillaCookieJar(ck)
        jar.load(ignore_discard=True, ignore_expires=True)
        s.cookies = jar
        kw["http_client"] = s
    return YouTubeTranscriptApi(**kw)


TEST_VIDEO = "https://www.youtube.com/watch?v=C9VabhxOPbA"


def youtube_try(url=TEST_VIDEO):
    """Thử lấy thông tin 1 video bằng cài đặt mạng hiện tại, KHÔNG thử lại. Trả về tiêu đề; lỗi thì raise."""
    import yt_dlp
    with yt_dlp.YoutubeDL(_ydl_opts(skip_download=True)) as y:
        return (y.extract_info(url, download=False, process=False) or {}).get("title") or ""


def youtube_ok():
    """YouTube có cho lấy video không (không phải chỉ vào được trang chủ)."""
    try:
        youtube_try()
        return True
    except Exception as e:
        print("  [vpn] YouTube van chan:", str(e)[:100])
        return False


# ---------------------------------------------------------------- Kiểm tra lồng tiếng + phụ đề Nhật/Việt

def _is_original(f):
    return "original" in (f.get("format_note") or "").lower() or (f.get("language_preference") or 0) >= 10


def audio_tracks(info):
    """Các bản âm thanh của video -> [{lang, note, original}] (mỗi ngôn ngữ 1 mục)."""
    seen = {}
    for f in info.get("formats") or []:
        if f.get("vcodec") not in (None, "none") or f.get("acodec") in (None, "none"):
            continue
        lang = (f.get("language") or "").lower()
        if not lang:
            continue
        key = lang.split("-")[0]
        if key not in seen or _is_original(f):
            seen[key] = {"lang": lang, "note": f.get("format_note") or "", "original": _is_original(f)}
    return list(seen.values())


def original_language(info):
    """Ngôn ngữ gốc của video: khoá '<lang>-orig' trong phụ đề tự động, hoặc trường language của video."""
    for k in (info.get("automatic_captions") or {}):
        if k.endswith("-orig"):
            return k[:-5].lower()
    return (info.get("language") or "").lower()


def ja_audio(info):
    """Bản âm thanh tiếng Nhật: 'dub' (lồng tiếng), 'original' (video gốc tiếng Nhật) hoặc None."""
    tracks = audio_tracks(info)
    for t in tracks:
        if t["lang"].startswith("ja"):
            return "original" if t["original"] else "dub"
    # video chỉ có 1 bản âm thanh, không ghi ngôn ngữ -> dựa vào ngôn ngữ gốc của video
    if not tracks and original_language(info).startswith("ja"):
        return "original"
    return None


def caption_track(info, lang):
    """(định dạng phụ đề json3, is_auto) của ngôn ngữ lang; (None, None) nếu không có."""
    # Video gốc tiếng Nhật: phụ đề tự động có 2 bản "ja-orig" (nhận diện giọng nói gốc) và "ja" (YouTube "tự dịch"
    # Nhật -> Nhật, có tlang=) — bản tự dịch hay bị YouTube chặn (429) nên ưu tiên bản -orig, bản gốc trước bản tự dịch.
    for key, is_auto in (("subtitles", False), ("automatic_captions", True)):
        tracks = info.get(key) or {}
        fmts = [f for l in (lang + "-orig", lang, lang + "-JP", lang + "-VN") if l in tracks
                for f in tracks[l] if f.get("ext") == "json3"]
        fmts.sort(key=is_translated)   # bản không tự dịch lên trước (sort giữ nguyên thứ tự còn lại)
        if fmts:
            return fmts[0], is_auto
    return None, None


def youtube_check(url, on_wait=None, cancel=None):
    """Lấy thông tin video 1 lần: tiêu đề, thời lượng, có lồng tiếng Nhật không, có phụ đề Nhật/Việt không.
    Trả về dict; raise Blocked nếu YouTube chặn. Mất mạng tạm thời (VPN đang kết nối…) -> chờ rồi thử lại ~2 phút.
    on_wait(msg): báo cho giao diện biết đang chờ thử lại."""
    import yt_dlp
    last, blocks, nets = None, 0, 0
    while True:
        try:
            with yt_dlp.YoutubeDL(_ydl_opts(skip_download=True)) as ydl:
                info = ydl.extract_info(url, download=False)
            break
        except Exception as e:
            last = e
            print("  [kiem tra] loi:", str(e)[:150])
            if _is_net(e) and nets < 6:
                nets += 1
                wait = (5, 10, 15, 20, 30, 40)[nets - 1]
                if on_wait:
                    on_wait(f"Không kết nối được YouTube (mạng / VPN đang kết nối?) — tự thử lại lần {nets + 1} sau {wait} giây…")
                if cancel and cancel.wait(wait):
                    raise Stopped()
                if not cancel:
                    time.sleep(wait)
                continue
            if _is_net(e):
                raise UserError(NET_HINT)
            if not _is_block(e):
                raise UserError("Không đọc được thông tin video: " + re.sub(r"\x1b\[[0-9;]*m|^ERROR:\s*", "", str(e))[:200])
            if _is_ip_block(e) or blocks >= 1:   # YouTube chặn IP -> báo NGAY để anh tự bật VPN (không thử lại)
                raise Blocked(str(last)[:200])
            blocks += 1   # 403 lẻ tẻ (có khi chỉ tạm thời) -> thử lại đúng 1 lần
            time.sleep(3)
    ja_fmt, ja_auto = caption_track(info, "ja")
    vi_fmt, vi_auto = caption_track(info, "vi")
    return {"info": info, "title": info.get("title") or "", "duration": info.get("duration") or 0,
            "ja_audio": ja_audio(info),
            "audio_langs": [t["lang"] for t in audio_tracks(info)] or [original_language(info) or "1 bản gốc, không rõ ngôn ngữ"],
            "ja_sub": None if not ja_fmt else ("auto" if ja_auto else "manual"),
            "vi_sub": None if not vi_fmt else ("auto" if vi_auto else "manual")}


def is_translated(fmt):
    """Bản phụ đề do YouTube TỰ DỊCH (có tlang=…) — YouTube hay chặn loại này (lỗi 429) dù mạng bình thường."""
    return "tlang=" in (fmt or {}).get("url", "")


def _fetch_json3_data(fmt, tries=4):
    import yt_dlp
    for attempt in range(tries):
        try:
            with yt_dlp.YoutubeDL(_ydl_opts(skip_download=True)) as ydl:
                return json.loads(ydl.urlopen(fmt["url"]).read().decode("utf-8"))
        except Exception as e:
            print("  [phu de] tai loi:", str(e)[:120])
            if not _is_block(e) or _is_ip_block(e) or attempt == tries - 1:   # chặn IP -> báo ngay, không thử lại
                raise
            time.sleep(6 * (attempt + 1))


def _fetch_json3(fmt, tries=4, words=False):
    """Tải 1 bản phụ đề (json3) -> [(start, dur, text)]. YouTube hay trả 429 khi tải liền mấy bản -> chờ rồi thử lại.
    words=True (phụ đề tự động): giữ riêng từng từ — bản tiếng Nhật ghi các từ tiếng Anh KHÔNG kèm dấu cách,
    nối thẳng lại sẽ thành một chữ dài ("fordrinknotgreen")."""
    data = _fetch_json3_data(fmt, tries)
    if words:
        toks = [(t, w) for t, w, _ in _tokens(data)]
        return [(t, max(0.1, min((toks[i + 1][0] if i + 1 < len(toks) else t + 1) - t, 3)), w) for i, (t, w) in enumerate(toks)]
    snips = []
    for ev in data.get("events") or []:
        text = "".join(s.get("utf8", "") for s in ev.get("segs") or []).replace("\n", " ").strip()
        if text:
            snips.append((ev.get("tStartMs", 0) / 1000, ev.get("dDurationMs", 0) / 1000, text))
    return snips


def _fetch_transcript_api(vid, lang):
    """Đường dự phòng (youtube-transcript-api, máy chủ khác): phụ đề có sẵn, tự động, hoặc tự dịch sang lang."""
    tl = _transcript_api().list(vid)
    try:
        tr = tl.find_transcript([lang])
    except Exception:
        tr = next(iter(tl)).translate(lang)   # không có bản lang -> để YouTube tự dịch từ bản đầu tiên
    return [(x.start, x.duration, x.text.replace("\n", " ").strip()) for x in tr.fetch()]


def _caption(info, lang, required):
    """Phụ đề ngôn ngữ lang: (snips, is_auto). Thử yt-dlp trước, bị chặn thì thử transcript-api.
    required=False: lấy không được thì trả (None, None) thay vì lỗi (cột Việt sẽ dịch bằng AI)."""
    fmt, is_auto = caption_track(info, lang)
    if not fmt:
        return None, None
    tr = is_translated(fmt)
    try:
        return _fetch_json3(fmt, tries=1 if tr else 4, words=is_auto and not tr), is_auto
    except Exception as e:
        print(f"  [phu de {lang}] yt-dlp loi, thu duong khac:", str(e)[:100])
    if tr:   # bản tự dịch bị chặn -> không thử đường 2 (cũng là bản tự dịch), để bên gọi tự dịch từ phụ đề gốc
        if required:
            raise Blocked("phụ đề tự dịch bị YouTube chặn")
        return None, None
    try:
        return _fetch_transcript_api(info.get("id") or "", lang), is_auto
    except Exception as e:
        print(f"  [phu de {lang}] duong 2 loi:", str(e)[:100])
        if required:
            raise Blocked(str(e)[:200])
        return None, None


def youtube_subtitles_pair(info):
    """Phụ đề Nhật (bắt buộc) + Việt (nếu có) từ YouTube -> [{start, end, ja, vi}].
    Trả về None nếu video không có phụ đề tiếng Nhật. Cột vi để trống nếu không có phụ đề Việt."""
    ja, ja_auto = _caption(info, "ja", required=True)
    if not ja:
        return None
    lines = resegment(ja) if ja_auto else [{"start": st, "end": st + d, "ja": t} for st, d, t in ja]
    vi, _ = _caption(info, "vi", required=False)
    vi = vi or []
    for l in lines:
        l["vi"] = ""
    if vi:
        # ghép câu Việt vào câu Nhật có cùng khoảng thời gian (phụ đề tự dịch của YouTube cùng mốc giờ với bản Nhật)
        j = 0
        for st, d, text in vi:
            mid = st + min(d, 1.0) / 2
            while j + 1 < len(lines) and lines[j + 1]["start"] <= mid:
                j += 1
            if j < len(lines) and (lines[j]["start"] - 0.5 <= mid < lines[j]["end"] + 0.5):
                lines[j]["vi"] = (lines[j]["vi"] + " " + text).strip()
    return lines


# ---------------------------------------------------------------- Phụ đề ngôn ngữ gốc -> Claude dịch Nhật + Việt
# YouTube chặn phụ đề tự dịch (tlang) nhưng phụ đề gốc vẫn lấy được -> lấy bản gốc, ghép thành câu, Claude dịch.

NO_SPACE_LANGS = ("ja", "zh", "th", "lo", "km", "my")


def original_caption(info):
    """(định dạng json3, mã ngôn ngữ, is_auto) của phụ đề NGÔN NGỮ GỐC (không phải bản YouTube tự dịch)."""
    orig = (original_language(info) or "").split("-")[0]
    subs, auto = info.get("subtitles") or {}, info.get("automatic_captions") or {}

    def j3(tracks):
        return next((f for f in tracks if f.get("ext") == "json3" and not is_translated(f)), None)
    if orig:   # phụ đề người đăng tự làm, đúng ngôn ngữ gốc
        for code, tracks in subs.items():
            if code.split("-")[0] == orig and j3(tracks):
                return j3(tracks), code, False
    for code, tracks in auto.items():   # phụ đề tự động (nhận diện giọng nói) của ngôn ngữ gốc
        if code.endswith("-orig") and j3(tracks):
            return j3(tracks), code[:-5], True
    if orig and orig in auto and j3(auto[orig]):
        return j3(auto[orig]), orig, True
    for code, tracks in subs.items():   # bất kỳ phụ đề người đăng làm
        if j3(tracks):
            return j3(tracks), code, False
    return None, None, None


def _tokens(data):
    """json3 -> [(giây, chữ, giây_kết_thúc|None)]: phụ đề tự động có mốc theo từng từ; phụ đề thường theo từng dòng."""
    out = []
    for ev in data.get("events") or []:
        segs = [x for x in ev.get("segs") or [] if x.get("utf8", "").strip()]
        t0 = ev.get("tStartMs", 0)
        for k, sg in enumerate(segs):
            end = (t0 + ev.get("dDurationMs", 0)) / 1000 if k == len(segs) - 1 and ev.get("dDurationMs") else None
            out.append(((t0 + sg.get("tOffsetMs", 0)) / 1000, sg["utf8"].replace("\n", " ").strip(), end))
    return out


def sentences(tokens, lang):
    """Ghép từ / dòng phụ đề thành câu hoàn chỉnh (để dịch và lồng tiếng tự nhiên)."""
    join = join_words if (lang or "").split("-")[0] in NO_SPACE_LANGS else " ".join
    out, cur = [], []
    clean = [(t, re.sub(r"\[[^\]]*\]|♪+", "", w).strip(), e) for t, w, e in tokens]
    clean = [x for x in clean if x[1]]
    for i, (t, w, e) in enumerate(clean):
        nxt = clean[i + 1][0] if i + 1 < len(clean) else (e or t + 1.0)
        cur.append((t, w, e))
        dur = t - cur[0][0]
        if w[-1] in ".?!。？！" or nxt - t > 1.2 or (dur > 10 and w[-1] in ",;:、，") or dur > 18:
            end = e if e else t + 0.25 + 0.06 * len(w)
            out.append({"start": round(cur[0][0], 2), "end": round(min(nxt, end) if nxt > t else end, 2),
                        "src": join([x[1] for x in cur]).strip()})
            cur = []
    if cur:
        out.append({"start": round(cur[0][0], 2), "end": round(cur[-1][2] or cur[-1][0] + 0.8, 2),
                    "src": join([x[1] for x in cur]).strip()})
    return [x for x in out if x["src"]]


def original_sentences(info):
    """Câu phụ đề ngôn ngữ gốc [{start, end, src}] và mã ngôn ngữ. ([], None) nếu video không có phụ đề nào."""
    fmt, lang, _ = original_caption(info)
    if not fmt:
        return [], None
    return sentences(_tokens(_fetch_json3_data(fmt)), lang), lang


JAVI_PROMPT = """Bạn là biên dịch viên {kind} video YouTube sang tiếng Nhật và tiếng Việt.
Mỗi dòng đầu vào: số thứ tự<TAB>{budget_col}câu gốc (phụ đề tự động, có thể sai chính tả hoặc bị cắt giữa câu).

Với MỖI dòng, viết:
1. Câu tiếng Nhật: văn nói tự nhiên của người dẫn video YouTube Nhật (です/ます nhẹ nhàng), dễ nghe, tránh kanji khó.{budget_rule}
2. Câu tiếng Việt: dịch tự nhiên đúng ý câu tiếng Nhật vừa viết.
- Câu gốc bị cắt giữa chừng: dựa vào dòng trước/sau để dịch cho liền mạch.
- Tên riêng giữ phiên âm. Mỗi dòng vào đúng 1 dòng ra, cùng số thứ tự. Không gộp, không bỏ dòng.

Đầu ra (chỉ đúng định dạng này, không thêm gì, KHÔNG chép lại số giới hạn ký tự):
<số thứ tự><TAB><câu tiếng Nhật><TAB><câu tiếng Việt>"""


def _javi_prompt(fit):
    if fit:
        return JAVI_PROMPT.format(kind="lồng tiếng", budget_col="GIỚI HẠN ký tự<TAB>",
                                  budget_rule=" KHÔNG vượt giới hạn ký tự của dòng (đếm cả dấu câu) — câu dài thì lược "
                                              "chi tiết phụ, giữ ý chính và giọng điệu, để đọc kịp trong thời gian của câu.")
    return JAVI_PROMPT.format(kind="phụ đề", budget_col="", budget_rule="")


def translate_ja_vi(lines, title, on_progress, cancel=None, fit=False, cps=6.7):
    """Dịch lines[i]['src'] -> lines[i]['ja'] + ['vi'] bằng Claude (song song từng khúc, giữ phần đã dịch).
    fit=True: mỗi câu tiếng Nhật ngắn vừa khoảng thời gian để lồng tiếng (cps = số ký tự giọng đọc nói được / giây)."""
    n = len(lines)
    for i, l in enumerate(lines):
        nxt = lines[i + 1]["start"] if i + 1 < n else l["end"] + 1.0
        l["budget"] = max(5, int(max(0.8, nxt - l["start"] - 0.1) * cps * 1.12))
    todo = [i for i in range(n) if not l_ok(lines[i])]
    size = 50
    chunks = [todo[i:i + size] for i in range(0, len(todo), size)]
    done = [0]
    system = _javi_prompt(fit)

    def ask(idxs):
        first = idxs[0]
        ctx = [lines[j]["src"] for j in range(max(0, first - 3), first)]
        body = "\n".join(f"{i + 1}\t{lines[i]['budget']}\t{lines[i]['src']}" if fit else f"{i + 1}\t{lines[i]['src']}"
                         for i in idxs)
        prompt = (f"Tiêu đề video: {title}\n\n" if title else "") + \
                 ("Ngữ cảnh trước (không cần dịch):\n" + "\n".join(ctx) + "\n\n" if ctx else "") + body
        while True:
            if cancel and cancel.is_set():
                raise Stopped()
            try:
                text = _call_claude(prompt, cancel, system=system)
                break
            except LimitReached:
                on_progress(None, "Hết hạn mức Claude tạm thời — tự thử lại sau 10 phút…")
                if (cancel.wait(600) if cancel else time.sleep(600)):
                    raise Stopped()
        for ln in text.splitlines():
            cols = [c.strip() for c in ln.strip().split("\t")]
            m = re.match(r"\s*(\d+)\s*$", cols[0]) if cols else None
            rest = [c for c in cols[1:] if c]
            # Claude đôi khi chép lại cột "giới hạn ký tự" (chỉ có số) -> bỏ các cột số ở đầu
            while len(rest) > 1 and re.fullmatch(r"\d+", rest[0]):
                rest = rest[1:]
            if m and rest and 1 <= int(m.group(1)) <= n and not re.fullmatch(r"\d+", rest[0]):
                l = lines[int(m.group(1)) - 1]
                l["ja"] = rest[0]
                l["vi"] = rest[1] if len(rest) > 1 else l.get("vi", "")

    def work(idxs):
        ask(idxs)
        done[0] += 1
        on_progress(done[0] / max(1, len(chunks)) * 95, None)

    with ThreadPoolExecutor(max_workers=SETTINGS["chunks_parallel_per_video"]) as ex:
        for f in [ex.submit(work, ch) for ch in chunks]:
            f.result()
    miss = [i for i in range(n) if not l_ok(lines[i])]
    if miss:   # lượt bù các câu Claude bỏ sót
        for k in range(0, len(miss), size):
            ask(miss[k:k + size])
    for l in lines:
        l.setdefault("ja", l.get("src", ""))
        l.setdefault("vi", "")
        if not l["ja"]:
            l["ja"] = l["src"]
    return lines


def l_ok(l):
    ja = (l.get("ja") or "").strip()
    return bool(ja) and not ja.isdigit()


END_MARKS = "。？！?!"
_LAT = r"0-9A-Za-zÀ-ÖØ-öø-ÿ"
_PIECE = re.compile(rf"[{_LAT}][{_LAT}'’.,\-%:;!?]*|[^\s{_LAT}]+?[。？！?!、]+|[^\s{_LAT}]+")
_budoux = None


def _need_space(a, b):
    """Hai từ đứng cạnh nhau có cần dấu cách không: chỉ giữa 2 từ chữ Latin (tiếng Anh…), tiếng Nhật viết liền."""
    return bool(re.search(rf"[{_LAT}][\"'’.,\-%:;!?)]*$", a) and re.match(rf"[\"(]?[{_LAT}]", b)
                and re.search(r"[^\W\d_]", a[-12:] + b[:12]))


def join_words(words):
    out = ""
    for w in words:
        out += (" " if out and _need_space(out, w) else "") + w
    return out


def _pieces(snips, keep_breaks):
    """Tách phụ đề thành mẩu nhỏ không được cắt đôi: 1 từ Latin, hoặc 1 đoạn chữ Nhật tới dấu câu."""
    global _budoux
    out = []
    for i, (st, d, text) in enumerate(snips):
        en = st + d if keep_breaks else st + 0.3 + 0.17 * len(text)   # tốc độ nói, để biết chỗ nào lặng lâu
        if i + 1 < len(snips):
            en = min(en, snips[i + 1][0])
        en, first = max(en, st + 0.1), True
        for m in _PIECE.finditer(text):
            parts, k = [m.group()], m.start()
            if len(parts[0]) > 40 and not re.match(rf"[{_LAT}]", parts[0]):   # câu Nhật dài không dấu câu -> cụm từ
                if _budoux is None:
                    import budoux
                    _budoux = budoux.load_default_japanese_parser()
                parts = _budoux.parse(parts[0])
            for w in parts:
                out.append({"t": st + (en - st) * k / len(text), "end": st + (en - st) * (k + len(w)) / len(text), "w": w,
                            "lat": bool(re.match(rf"[{_LAT}]", w)), "sp": k > 0 and text[k - 1].isspace(), "new": first})
                k, first = k + len(w), False
    # đoạn nói tiếng Anh = từ 5 từ Latin liền nhau (ít hơn thì là tên riêng nằm trong câu Nhật: YouTube, Super Mario…)
    n, i, runs = len(out), 0, []
    while i < n:
        j = i
        while j < n and out[j]["lat"] == out[i]["lat"]:
            j += 1
        if out[i]["lat"] and sum(1 for p in out[i:j] if re.search(r"[^\W\d_]", p["w"])) >= 5:
            runs.append((i, j))
        i = j
    for a, b in runs:
        for p in out[a:b]:
            p["en"] = True
    for (_, a), (b, _) in zip(runs, runs[1:]):   # vài chữ Nhật nghe nhầm lọt giữa câu tiếng Anh -> vẫn là câu đó
        mid = "".join(p["w"] for p in out[a:b])
        if len(mid) <= 4 and mid[-1] not in END_MARKS:
            for p in out[a:b]:
                p["en"] = True
    return out


def resegment(snips, keep_breaks=False):
    """Phụ đề tự động (từng từ, hoặc từng đoạn bị cắt ngang câu) -> ghép lại thành câu, không cắt giữa từ.
    Tiếng Nhật viết liền, tiếng Anh có dấu cách; đổi từ tiếng Nhật sang tiếng Anh thì xuống dòng.
    keep_breaks=True (Whisper): mỗi đoạn Whisper vốn là một câu nên luôn xuống dòng ở cuối đoạn."""
    lines, cur, t0, prev = [], "", 0, None
    for p in _pieces(snips, keep_breaks):
        w, en = p["w"], p.get("en", False)
        if cur:
            gap, last, was_en = p["t"] - prev["end"], cur[-1], prev.get("en", False)
            size = len(cur) + len(w)
            if ((p["new"] and keep_breaks) or en != was_en or last in END_MARKS
                    or (en and last == "." and (len(cur) >= 12 or gap > 0.8) and not re.search(r"\b(Mr|Ms|Mrs|Dr|St)\.$", cur))
                    or gap > (5 if en and cur.count(" ") < 3 else 2)
                    or (en and (size > 75 or (len(cur) >= 45 and last == ",") or p["t"] - t0 > 12))
                    or (not en and len(cur) >= 40 and (last == "、" or p["sp"]))
                    or (not en and size > 60 and not (len(w) <= 3 and w[-1] in END_MARKS))):
                lines.append([t0, cur])
                cur = ""
        if not cur and not re.search(r"\w", w):   # dấu câu lẻ ở đầu dòng
            continue
        if not cur:
            t0 = p["t"]
        elif p["sp"] or (en and p["lat"] != prev["lat"]) or _need_space(cur, w):
            cur += " "
        cur += w
        prev = p
    if cur:
        lines.append([t0, cur])
    out = []
    for i, (st, text) in enumerate(lines):
        en = lines[i + 1][0] if i + 1 < len(lines) else max(snips[-1][0] + snips[-1][1], st + 0.5)
        out.append({"start": round(st, 2), "end": round(en, 2), "ja": text.strip()})
    return out


def download_folder():
    return os.path.normpath(os.path.expanduser(SETTINGS["download_folder"]))


def find_ffmpeg():
    p = shutil.which("ffmpeg")
    if p:
        return p
    hits = glob.glob(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages",
                                  "*FFmpeg*", "*", "bin", "ffmpeg.exe"))
    return hits[0] if hits else None


def download_video(url, on_progress, cancel=None, ja_only=True, tag=""):
    """Tải video về thư mục để edit: MP4 (H.264 + AAC). ja_only: chỉ ghép bản âm thanh tiếng Nhật (YouTube).
    tag: thêm vào tên file (vd " (am thanh goc)") để bản âm thanh gốc không trùng file bản lồng tiếng Nhật."""
    import yt_dlp
    folder = download_folder()
    os.makedirs(folder, exist_ok=True)
    q = int(SETTINGS["download_quality"])
    ffmpeg = find_ffmpeg()
    # chỉ ghép với bản âm thanh tiếng Nhật (lồng tiếng tự động / video gốc tiếng Nhật)
    ja = "[language^=ja]" if ja_only else ""
    if ffmpeg and not ja_only:
        fmt = (f"bv*[vcodec^=avc1][height<={q}]+ba[ext=m4a]/bv*[height<={q}][ext=mp4]+ba[ext=m4a]"
               f"/bv*[height<={q}]+ba/b[height<={q}]/b")
    elif ffmpeg:
        # có bản ghi ngôn ngữ ja -> luôn lấy bản đó; video gốc tiếng Nhật chỉ có 1 bản không ghi ngôn ngữ -> lấy bản duy nhất
        fmt = (f"bv*[vcodec^=avc1][height<={q}]+ba{ja}[ext=m4a]/bv*[vcodec^=avc1][height<={q}]+ba{ja}"
               f"/bv*[height<={q}]+ba{ja}/bv*+ba{ja}"
               f"/bv*[vcodec^=avc1][height<={q}]+ba[ext=m4a]/bv*[height<={q}]+ba/b[height<={q}]/b")
    else:   # không có ffmpeg thì không ghép được hình + tiếng Nhật
        raise UserError("Máy chưa có ffmpeg nên không ghép được bản lồng tiếng Nhật — mở PowerShell chạy: "
                        "winget install Gyan.FFmpeg rồi mở lại start.bat.")
    parts = {}

    def hook(d):
        if cancel and cancel.is_set():
            raise Stopped()
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            parts[d.get("filename")] = (d.get("downloaded_bytes") or 0, total)
            got = sum(a for a, _ in parts.values())
            tot = sum(b for _, b in parts.values())
            # tải nhiều mảnh: lúc đầu yt-dlp mới ước lượng theo 1 mảnh nhỏ -> bỏ qua, kẻo hiện nhầm "99%"
            if tot > 5e6 and got <= tot:
                on_progress(min(99, got / tot * 100), f"{got / 1e6:.0f}/{tot / 1e6:.0f} MB")

    opts = _ydl_opts(format=fmt, merge_output_format="mp4", windowsfilenames=True, progress_hooks=[hook],
                     outtmpl=os.path.join(folder, "%(title).90B [%(id)s]" + tag + ".%(ext)s"),
                     postprocessor_args={"merger": ["-metadata:s:a:0", "language=jpn"]})
    if ffmpeg:
        opts["ffmpeg_location"] = ffmpeg
    # Tải nhanh: YouTube giới hạn tốc độ MỖI kết nối -> chia video thành nhiều mảnh, tải song song nhiều mảnh cùng lúc
    # (yt-dlp "formats=dashy" + concurrent_fragment_downloads). Lỗi thì các lần thử sau quay về kiểu tải cũ (1 luồng).
    threads = int(SETTINGS.get("download_threads") or 16)
    fast = threads > 1 and youtube_id(url) is not None
    # YouTube thỉnh thoảng trả lỗi 403 tạm thời -> chờ rồi thử lại (lần cuối dùng kiểu tải dự phòng)
    for attempt in range(4):
        try:
            parts.clear()
            o = dict(opts)
            if fast and attempt == 0:
                o["concurrent_fragment_downloads"] = threads
                o["extractor_args"] = {**o.get("extractor_args", {}), "youtube": {"formats": ["dashy"]}}
            with yt_dlp.YoutubeDL(o) as ydl:
                info = ydl.extract_info(url, download=True)
            break
        except yt_dlp.utils.DownloadError as e:
            if fast and attempt == 0:
                print("  tai nhieu luong loi -> thu lai kieu cu:", str(e)[:150])
            if cancel and cancel.is_set():
                raise Stopped()
            if _is_ip_block(e) and not _is_net(e):   # YouTube chặn IP -> dừng ngay, báo để anh tự bật VPN
                raise Blocked(str(e)[:200])
            if attempt == 3:
                raise
            on_progress(0, f"lỗi tạm thời, thử lại lần {attempt + 2}…")
            if cancel and cancel.wait(10 * (attempt + 1)):
                raise Stopped()
            if not cancel:
                time.sleep(10 * (attempt + 1))
    reqs = info.get("requested_downloads") or []
    path = reqs[0].get("filepath") if reqs else ydl.prepare_filename(info)
    if not path or not os.path.exists(path):
        raise UserError("Tải video không thành công.")
    return path


def youtube_audio(url, vid):
    import yt_dlp
    out = os.path.join(CACHE, vid)
    for f in glob.glob(out + ".*"):
        if not f.endswith(".part"):
            return f
    # bản âm thanh tiếng Nhật (lồng tiếng) để nhận diện giọng nói
    opts = _ydl_opts(format="bestaudio[language^=ja]/bestaudio/best", outtmpl=out + ".%(ext)s")
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])
    files = [f for f in glob.glob(out + ".*") if not f.endswith(".part")]
    if not files:
        raise UserError("Không tải được âm thanh từ YouTube.")
    return files[0]


# ---------------------------------------------------------------- Whisper

_whisper = None
_whisper_lock = threading.Lock()   # CPU chỉ nên chạy 1 lần nhận diện tại một thời điểm
_whisper_used = 0.0
WHISPER_KEEP = 10 * 60             # nghe xong 10 phút không dùng nữa -> trả lại ~1.5 GB RAM


def _free_whisper():
    global _whisper
    with _whisper_lock:
        if _whisper is not None and time.time() - _whisper_used >= WHISPER_KEEP - 1:
            _whisper = None
            gc.collect()
            print("  [nghe] da tra RAM cua AI nghe")


def transcribe(path, duration, on_progress):
    global _whisper, _whisper_used
    with _whisper_lock:
        try:
            if _whisper is None:
                from faster_whisper import WhisperModel
                on_progress(0, "Đang tải mô hình nhận diện giọng nói (chỉ lần đầu)…")
                _whisper = WhisperModel(SETTINGS["whisper_model"], device="cpu", compute_type="int8",
                                        cpu_threads=os.cpu_count() or 4)
            segments, info = _whisper.transcribe(path, language="ja", vad_filter=True, beam_size=1,
                                                 condition_on_previous_text=False)
            total = duration or info.duration or 1
            snips = []
            for seg in segments:
                text = seg.text.strip()
                if text:
                    snips.append((seg.start, seg.end - seg.start, text))
                on_progress(min(99, seg.end / total * 100), None)
        finally:
            _whisper_used = time.time()
            t = threading.Timer(WHISPER_KEEP, _free_whisper)
            t.daemon = True
            t.start()
    # Whisper hay gộp 2–3 câu vào một đoạn -> tách lại theo câu cho dễ theo dõi
    return resegment(snips, keep_breaks=True) if snips else []


def media_duration(path):
    import av
    try:
        with av.open(path) as c:
            return (c.duration or 0) / 1_000_000
    except Exception:
        return 0


# ---------------------------------------------------------------- Claude

GLOSSARY_FILE = os.path.join(DATA, "glossary.json")       # AI tự ghi nhớ
USER_DICT_FILE = os.path.join(DATA, "tu-dien-rieng.txt")  # từ điển bạn tự thêm
_glossary_lock = threading.Lock()

if not os.path.exists(USER_DICT_FILE):
    with open(USER_DICT_FILE, "w", encoding="utf-8") as f:
        f.write("# Từ điển riêng — mỗi dòng: tiếng Nhật = tiếng Việt (ghi chú tùy ý)\n"
                "# Ví dụ:\n# 先輩 = tiền bối / anh chị khóa trên\n")


def _load_glossary():
    return read_json(GLOSSARY_FILE, {})


def _variants(key):
    """'お茶派 / コーヒー派' -> ['お茶派', 'コーヒー派']; '〜なきゃ' -> ['なきゃ']"""
    out = []
    for part in re.split(r"\s*[/／,、]\s*", key):
        part = part.strip().strip("〜~（）()").strip()
        if part:
            out.append(part)
    return out


def _glossary_for(text):
    """Chỉ lấy những mục từ điển thực sự xuất hiện trong đoạn đang dịch -> tiết kiệm hạn mức Claude."""
    parts = []
    try:
        with open(USER_DICT_FILE, encoding="utf-8") as f:
            user = [l.strip() for l in f if l.strip() and not l.startswith("#")]
        user = [l for l in user if any(v in text for v in _variants(l.split("=")[0]))]
        if user:
            parts.append("TỪ ĐIỂN CỦA NGƯỜI DÙNG (bắt buộc tuân theo):\n" + "\n".join(user))
    except Exception:
        pass
    hits = [(k, v) for k, v in _load_glossary().items() if any(x in text for x in _variants(k))]
    if hits:
        hits.sort(key=lambda kv: -kv[1].get("count", 1))
        parts.append("CÁCH DỊCH ĐÃ GHI NHỚ (dùng để dịch thống nhất):\n" + "\n".join(
            f"{k} = {v['vi']}" + (f" ({v['note']})" if v.get("note") else "") for k, v in hits[:60]))
    return "\n\n".join(parts)


def _remember_terms(terms):
    if not terms:
        return
    with _glossary_lock:
        g = _load_glossary()
        for ja, vi, note in terms:
            if ja in g:
                g[ja]["count"] = g[ja].get("count", 1) + 1
            else:
                g[ja] = {"vi": vi, "note": note, "count": 1}
        write_json(GLOSSARY_FILE, g, indent=1)


SYSTEM_PROMPT = """Bạn là biên dịch viên phụ đề video tiếng Nhật sang tiếng Việt.

Quy tắc:
- Dịch tự nhiên, đúng ngữ cảnh, như người Việt nói. Không dịch word-by-word.
- Phụ đề có thể do máy nhận diện nên sai chính tả hoặc bị cắt câu; hãy suy ra ý đúng từ ngữ cảnh các dòng xung quanh.
- Có dòng là tiếng Anh (khách nước ngoài nói) hoặc lẫn Nhật – Anh: cũng dịch sang tiếng Việt như bình thường.
- Bản dịch phải là của ĐÚNG dòng mang số đó, không dồn ý của dòng sau lên dòng trước. Dòng quá ngắn, vô nghĩa thì dịch ngắn đúng như vậy.
- Giữ sắc thái kính ngữ/thân mật (ví dụ: です/ます lịch sự, ため口 thân mật) bằng cách xưng hô tiếng Việt phù hợp.
- Câu cửa miệng (よろしくお願いします, いただきます, お疲れ様です…) dịch theo nghĩa tương đương trong ngữ cảnh.
- Tên người, tên địa danh, tên món ăn đặc trưng: giữ phiên âm (VD: Tanaka, Shibuya, natto) và có thể giải thích ngắn lần đầu.
- Mỗi dòng đầu vào phải có đúng một dòng đầu ra với cùng số thứ tự. Không gộp, không bỏ dòng.

Định dạng đầu ra (chỉ đúng định dạng này, không thêm gì khác):
<số thứ tự><TAB><bản dịch tiếng Việt>
...
###TERMS
<từ/cụm tiếng Nhật><TAB><cách dịch tiếng Việt><TAB><ghi chú ngắn>

Ở phần ###TERMS, liệt kê tối đa 5 mục ĐÁNG NHỚ LÂU DÀI để dịch các video khác cho thống nhất: tên riêng, thuật ngữ, tiếng lóng, từ mượn tiếng Anh, cách nói đặc trưng của người Nhật (VD: 〜っすね, ヤバい, お疲れ様です). Ghi chú là về CÁCH DÙNG chung (sắc thái, khi nào dùng), KHÔNG ghi chú về nội dung video này. Bỏ qua từ quá phổ thông. Không có thì để trống."""


def find_claude():
    p = shutil.which("claude")
    if p:
        return p
    appdata, local = os.environ.get("APPDATA", ""), os.environ.get("LOCALAPPDATA", "")
    home = os.path.expanduser("~")
    pats = [
        os.path.join(home, ".local", "bin", "claude.exe"),            # cài bằng lệnh irm .../install.ps1
        os.path.join(appdata, "npm", "claude.cmd"),                     # cài bằng npm
        os.path.join(local, "Programs", "claude*", "claude.exe"),
    ]
    # Claude Desktop tự kèm Claude Code; sau mỗi lần cập nhật thư mục có thể đổi tên/độ sâu -> tìm rộng
    for base in [os.path.join(appdata, "Claude"), os.path.join(local, "AnthropicClaude"),
                 os.path.join(local, "Packages", "Claude_*", "LocalCache", "Roaming", "Claude"),
                 os.path.join(local, "Packages", "Claude_*", "LocalCache", "Local", "AnthropicClaude")]:
        for depth in ("*", os.path.join("*", "*"), os.path.join("*", "*", "*")):
            pats.append(os.path.join(base, "claude-code", depth, "claude.exe"))
            pats.append(os.path.join(base, depth, "claude-code", "*", "claude.exe"))
    cands = sorted({c for pat in pats for c in glob.glob(pat)})
    if not cands:
        raise UserError("Không tìm thấy Claude Code trên máy. Mở ứng dụng Claude Desktop, vào tab Code một lần "
                        "(hoặc chạy dang-nhap-claude.bat để xem cách cài), rồi bấm ↻ Dịch tiếp.")
    return max(cands, key=os.path.getmtime)


def _run_claude(cmd, prompt, env, cancel):
    """Chạy Claude Code; nếu bấm Dừng thì tắt ngay tiến trình đang dịch."""
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, encoding="utf-8", env=env,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    started, data = time.time(), prompt
    while True:
        try:
            out, err = p.communicate(data, timeout=1)
            return p.returncode, out, err
        except subprocess.TimeoutExpired:
            data = None
            if (cancel and cancel.is_set()) or time.time() - started > 600:
                p.kill()
                p.communicate()
                if cancel and cancel.is_set():
                    raise Stopped()
                raise RuntimeError("Claude trả lời quá lâu")


def _call_claude(prompt, cancel=None, system=None):
    cmd = [find_claude(), "-p", "--model", SETTINGS["claude_model"], "--effort", SETTINGS["claude_effort"],
           "--output-format", "json", "--tools", "", "--no-session-persistence",
           "--strict-mcp-config", "--disable-slash-commands", "--system-prompt", system or SYSTEM_PROMPT]
    # Bỏ các biến ANTHROPIC_* (vd API key) để luôn dùng gói Claude đã đăng nhập, không phát sinh phí API
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC_"))}
    returncode, stdout, stderr = _run_claude(cmd, prompt, env, cancel)
    r = subprocess.CompletedProcess(cmd, returncode, stdout, stderr)
    out = (r.stdout or "").strip()
    try:
        res = json.loads(out)
        text = res.get("result") or ""
        is_err = res.get("is_error")
        u = res.get("usage") or {}
        with open(os.path.join(DATA, "usage.log"), "a", encoding="utf-8") as f:   # để theo dõi mức dùng
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\tin={u.get('input_tokens', 0)}"
                    f"\tcache_read={u.get('cache_read_input_tokens', 0)}"
                    f"\tcache_write={u.get('cache_creation_input_tokens', 0)}"
                    f"\tout={u.get('output_tokens', 0)}\tsec={res.get('duration_ms', 0) / 1000:.0f}\n")
    except Exception:
        text, is_err = out or r.stderr, r.returncode != 0
    if is_err or r.returncode != 0:
        low = text.lower()
        if "not logged in" in low or "/login" in low:
            raise UserError("Claude Code chưa đăng nhập. Hãy chạy file 'dang-nhap-claude.bat' một lần.")
        if _is_limit(low):
            raise LimitReached(text[:200])
        raise RuntimeError(text[:300] or "Claude không trả lời")
    return text


# Báo lỗi hết hạn mức / quá tải thật của Claude (chờ rồi thử lại được). Chỉ khớp cụm từ đầy đủ — trước đây tìm chữ "rate"
# hay "limit" trơn nên "generate", "separate", "context limit"… cũng bị coi là hết hạn mức và tool chờ 10 phút mãi.
_LIMIT_RE = re.compile(
    r"rate[ _-]?limit"                       # rate limit / rate_limit_error
    # "reached / hit your [Sonnet | Opus | weekly Opus | 5-hour …] limit" — có thể kèm tên model / loại hạn mức ở giữa
    r"|usage limit|limit reached|limit exceeded"
    r"|(reached|hit) (your|the) ((usage|session|weekly|daily|monthly|5-hour|sonnet|opus|haiku|fable|claude)[ -]){0,3}limit"
    r"|\b429\b|\b529\b|overloaded|too many requests|quota"
)


def _is_limit(text):
    return bool(_LIMIT_RE.search(str(text).lower()))


def _fmt(t):
    t = int(t)
    return f"{t // 60:02d}:{t % 60:02d}" if t < 3600 else f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}"


def _translate_chunk(lines, idxs, title, cancel=None):
    """Dịch các dòng có chỉ số idxs (0-based). Trả về ({số thứ tự: bản dịch}, [thuật ngữ])."""
    first = idxs[0]
    ctx_idx = list(range(max(0, first - 6), first))
    if idxs != list(range(first, idxs[-1] + 1)):          # lượt dịch bù các dòng rời rạc
        ctx_idx = sorted({j for i in idxs for j in (i - 1, i + 1) if 0 <= j < len(lines)} - set(idxs))
    body = "\n".join(f"{i + 1}\t{lines[i]['ja']}" for i in idxs)
    glossary = _glossary_for(" ".join(lines[i]["ja"] for i in idxs + ctx_idx))
    prompt = (f"Tiêu đề video: {title}\n\n" if title else "")
    if glossary:
        prompt += glossary + "\n\n"
    if ctx_idx:
        prompt += "Ngữ cảnh (các câu xung quanh, KHÔNG cần dịch):\n" + "\n".join(
            lines[j]["ja"] for j in ctx_idx) + "\n\n"
    prompt += "Hãy dịch các dòng sau:\n" + body

    want = {i + 1 for i in idxs}
    got, terms = {}, []
    for attempt in range(2):
        text = _call_claude(prompt, cancel)
        main, _, terms_part = text.partition("###TERMS")
        for ln in main.splitlines():
            m = re.match(r"\s*(\d+)\s*[\t|:.)]\s*(.*)", ln)
            if m and int(m.group(1)) in want and m.group(2).strip():
                got[int(m.group(1))] = m.group(2).strip()
        for ln in terms_part.splitlines():
            cols = [c.strip() for c in ln.split("\t")]
            if len(cols) >= 2 and cols[0] and cols[1]:
                terms.append((cols[0], cols[1], cols[2] if len(cols) > 2 else ""))
        if len(got) >= len(want) * 0.8:
            break
    return got, terms


def translate(lines, title, on_progress, cancel=None):
    n = len(lines)
    size = SETTINGS["lines_per_chunk"]
    # chỉ dịch những câu chưa có bản dịch (dịch tiếp video đã dừng giữa chừng)
    todo = [i for i in range(n) if not lines[i].get("vi")]
    chunks = [todo[i:i + size] for i in range(0, len(todo), size)]
    if not chunks:
        return lines
    done = [0]

    def run(idxs):
        while True:
            if cancel and cancel.is_set():
                raise Stopped()
            try:
                got, terms = _translate_chunk(lines, idxs, title, cancel)
                break
            except LimitReached:
                on_progress(None, "Hết hạn mức Claude tạm thời — tự thử lại sau 10 phút…")
                if cancel:
                    cancel.wait(600)
                else:
                    time.sleep(600)
        for num, vi in got.items():
            lines[num - 1]["vi"] = vi
        _remember_terms(terms)

    def work(idxs):
        run(idxs)
        done[0] += 1
        on_progress(done[0] / len(chunks) * 97, None)

    with ThreadPoolExecutor(max_workers=SETTINGS["chunks_parallel_per_video"]) as ex:
        for f in [ex.submit(work, ch) for ch in chunks]:
            f.result()
    # Lượt dịch bù cho những dòng Claude bỏ sót
    missing = [i for i, l in enumerate(lines) if not l.get("vi")]
    if missing:
        run(missing)
    for l in lines:
        l.setdefault("vi", "")
    return lines


# ---------------------------------------------------------------- Gợi ý tiêu đề tiếng Nhật

TITLE_PROMPT = """Bạn là biên tập viên đặt tiêu đề video ngắn (TikTok / YouTube Shorts) cho khán giả Nhật Bản.

Nhiệm vụ: từ tiêu đề gốc của video (có thể ở ngôn ngữ bất kỳ) và vài câu thoại đầu video (tiếng Nhật), hãy viết 3 tiêu đề
tiếng Nhật tự nhiên, bắt mắt, đúng kiểu tiêu đề video Nhật (ngắn gọn 15–30 ký tự, có thể dùng 【】, ？, ！, số liệu, gây tò mò),
mỗi tiêu đề một hướng khác nhau (ví dụ: gây sốc / tò mò, nêu sự việc, câu hỏi). Không bịa thông tin không có trong tiêu đề gốc
hoặc lời thoại. Dưới mỗi tiêu đề kèm bản dịch tiếng Việt tự nhiên của chính tiêu đề tiếng Nhật đó.

Định dạng đầu ra (đúng 3 dòng, không thêm gì khác):
<tiêu đề tiếng Nhật 1><TAB><dịch tiếng Việt 1>
<tiêu đề tiếng Nhật 2><TAB><dịch tiếng Việt 2>
<tiêu đề tiếng Nhật 3><TAB><dịch tiếng Việt 3>"""


def suggest_titles(title, lines, cancel=None):
    """3 gợi ý tiêu đề tiếng Nhật + dịch Việt -> [{ja, vi}]. Dựa trên tiêu đề gốc và ~20 câu thoại đầu video."""
    sample = "\n".join((l.get("ja") or "").strip() for l in (lines or [])[:20] if (l.get("ja") or "").strip())
    prompt = f"Tiêu đề gốc của video: {title or '(không có)'}\n\n"
    if sample:
        prompt += "Vài câu thoại đầu video (tiếng Nhật):\n" + sample[:1500] + "\n\n"
    prompt += "Hãy viết 3 tiêu đề tiếng Nhật kèm dịch tiếng Việt theo đúng định dạng."
    out = []
    for attempt in range(2):
        text = _call_claude(prompt, cancel, system=TITLE_PROMPT)
        out = []
        for ln in text.splitlines():
            cols = [c.strip() for c in re.split(r"\t| {2,}|\s*[|｜]\s*", ln.strip()) if c.strip()]
            cols = [re.sub(r"^\d+[.)、]\s*", "", c) for c in cols]
            if len(cols) >= 2 and cols[0]:
                out.append({"ja": cols[0], "vi": cols[1]})
            elif len(cols) == 1 and out and not out[-1]["vi"]:   # dịch Việt ở dòng dưới
                out[-1]["vi"] = cols[0]
            elif len(cols) == 1 and re.search(r"[぀-ヿ一-鿿]", cols[0]):
                out.append({"ja": cols[0], "vi": ""})
        out = [o for o in out if o["ja"]][:3]
        if len(out) >= 2:
            break
    if not out:
        raise UserError("Claude không trả về gợi ý tiêu đề. Thử lại sau.")
    return out
