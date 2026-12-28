"""Cắt video ngang thành các part TikTok dọc — gộp từ skill tiktok-part (make_part.py):

  1080x1920 nền đen, video ở giữa — mức thu phóng chỉnh được (100% = vừa bề ngang, lớn hơn thì cắt bớt 2 bên)
  title1 (tên video) trong hộp bo góc phía trên, title2 "パートN" phía dưới — màu hộp, màu chữ, font chọn được
  Tiêu đề tự chia 1–3 dòng theo cụm từ tiếng Nhật (BudouX), các dòng dài gần bằng nhau
  Âm thanh: giảm ồn, +5 dB, chống vỡ tiếng, fade 30ms. Tốc độ 1.1x (giữ cao độ). Xuất 30fps H.264.
  Bộ mã hoá tự chọn theo máy: NVIDIA NVENC → AMD AMF → Intel QSV → libx264 (CPU).
  Bản reup: nung thêm dòng phụ đề tiếng Nhật (màu, cỡ, font, viền, vị trí chỉnh được) chính giữa phía dưới video.
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

import pipeline as P

# -------- Mẫu (sửa ở đây nếu muốn đổi kiểu) ----------------------------------

W, H = 1080, 1920
ZOOM = 100        # % mặc định: 100 = video vừa khít bề ngang khung 1080 (không mất chi tiết 2 bên)
SPEED = 1.1
OUT_FPS = 30
VOLUME_DB = 5
DENOISE = "afftdn=nr=12:nf=-30"

RADIUS = 28
TITLE1_SIZE = 64            # cỡ chữ chuẩn (to vừa mắt trên TikTok); tiêu đề quá dài thì tự thu nhỏ để không quá 3 dòng
TITLE1_MIN_SIZE = 44
TITLE1_MAX_LINES = 3
TITLE1_MAX_W = 1000         # bề rộng tối đa của hộp (khung 1080)
TITLE1_PAD = (36, 34)
TITLE1_GAP = 70              # khoảng cách hộp tiêu đề -> mép trên video
TITLE2_SIZE = 62
TITLE2_PAD = (44, 28)
TITLE2_GAP = 50              # mép dưới video -> hộp パートN
PART_LABEL = "パート{n}"
EDGE_MARGIN = 70

# chữ trắng viền tối / chữ đen viền trắng — viền giúp chữ nổi trên mọi màu hộp
TEXT_STYLES = {
    "white": ((255, 255, 255), (10, 25, 50), 3),
    "black": ((0, 0, 0), (255, 255, 255), 3),
}

FONT_DIR = Path(P.DATA) / "fonts"
_WINFONTS = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
# Font Nhật miễn phí (Google Fonts, giấy phép OFL) — các kiểu hay thấy trên TikTok / YouTube Nhật
FONTS = {
    "noto": ("Noto Sans JP (gothic phổ thông)", FONT_DIR / "NotoSansJP-Variable.ttf", b"ExtraBold"),
    "mplus": ("M PLUS Rounded (bo tròn, dễ thương)", FONT_DIR / "MPLUSRounded1c-ExtraBold.ttf", None),
    "zenmaru": ("Zen Maru Gothic (tròn, mềm)", FONT_DIR / "ZenMaruGothic-Black.ttf", None),
    "dela": ("Dela Gothic One (rất đậm, gây chú ý)", FONT_DIR / "DelaGothicOne-Regular.ttf", None),
    "meiryo": ("Meiryo / Yu Gothic (font Windows, mẫu cũ)", None, None),
}
# cỡ chữ (px trên khung 1080x1920) và khoảng cách tới video — chỉnh được bằng thanh kéo trong tool
DEFAULT_STYLE = {"font": "noto", "box": "#00BFFF", "text": "white",
                 "t1_size": TITLE1_SIZE, "t1_gap": TITLE1_GAP, "t2_size": TITLE2_SIZE, "t2_gap": TITLE2_GAP,
                 "t1_lh": 120, "zoom": ZOOM,   # t1_lh: giãn dòng tiêu đề, % cỡ chữ; zoom: % thu phóng video
                 "box_on": 1,                   # 0 = tắt khung màu sau title1 + パートN, chỉ để chữ (viền + bóng đậm)
                 "bg": "black"}                 # nền trên / dưới video: "black" đen, "blur" video làm mờ như CapCut
STYLE_LIMITS = {"t1_size": (36, 110), "t2_size": (36, 110), "t1_gap": (0, 300), "t2_gap": (0, 300), "t1_lh": (100, 170),
                "zoom": (100, 200), "box_on": (0, 1)}
_SYSTEM_FONTS = [_WINFONTS / "meiryob.ttc", Path.home() / "AppData/Local/Microsoft/Windows/Fonts/meiryob.ttc",
                 _WINFONTS / "meiryo.ttc", _WINFONTS / "YuGothB.ttc", _WINFONTS / "msgothic.ttc"]

GPU_ENCODERS = {
    "h264_nvenc": ["-c:v", "h264_nvenc", "-preset", "p1", "-rc", "constqp", "-qp", "20"],   # p1: nhanh nhất, cùng qp thì hình như p4
    "h264_amf": ["-c:v", "h264_amf", "-quality", "balanced", "-rc", "cqp", "-qp_i", "18", "-qp_p", "20"],
    "h264_qsv": ["-c:v", "h264_qsv", "-preset", "medium", "-global_quality", "20"],
}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def cpu_encoder():
    """Mã hoá bằng CPU (máy không có / không dùng được GPU). Chế độ x264 đổi được trong data/settings.json
    (x264_preset: veryfast / faster / fast / medium — càng về sau càng chậm, file càng nhỏ)."""
    preset = P.SETTINGS.get("x264_preset") or "veryfast"
    if preset not in ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"):
        preset = "veryfast"
    return ["-c:v", "libx264", "-preset", preset, "-crf", "18"]


_gpu_note = ""   # vì sao không dùng được GPU (vd driver NVIDIA quá cũ) — hiện cho người dùng biết


def ffmpeg_bin(name="ffmpeg"):
    f = P.find_ffmpeg()
    if not f:
        raise P.UserError("Máy chưa có ffmpeg — mở PowerShell chạy:  winget install Gyan.FFmpeg  rồi mở lại start.bat.")
    return f if name == "ffmpeg" else os.path.join(os.path.dirname(f), name + ".exe")


_encoder = None
_encoder_lock = threading.Lock()


_enc_times = {}   # tên bộ mã hoá -> số giây mã hoá đoạn thử (để hiện cho người dùng)


def _bench(args):
    """Giây để mã hoá giống lúc xuất thật: 3 part cùng lúc, mỗi part 8 giây khung 1080x1920 (đoạn quá ngắn thì thời gian
    khởi động GPU lấn át, đo sai). None nếu bộ mã hoá này không chạy được (thử 1 đoạn rất ngắn trước)."""
    def cmd(d):   # giống part thật: video 1920x1080 có chuyển động + nhiễu (khó nén như video thật) -> thu về 1080 -> khung 9:16
        return [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                "-i", f"testsrc2=s=1920x1080:r={OUT_FPS}:d={d}",
                "-vf", f"noise=alls=14:allf=t,scale={W}:-2:flags=lanczos,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2",
                *args, "-pix_fmt", "yuv420p", "-f", "null", "-"]
    r = subprocess.run(cmd(0.2), capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=60, creationflags=NO_WINDOW)
    if r.returncode != 0:
        return None, (r.stderr or "")
    t = time.perf_counter()
    ps = [subprocess.Popen(cmd(8), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
          for _ in range(min(3, parallel_parts()))]
    ok = all(p.wait(timeout=120) == 0 for p in ps)
    return (time.perf_counter() - t if ok else None), ""


_gpu_ok = False   # ghép hình bằng card NVIDIA (overlay_cuda) chạy được trên máy này không
GPU_INIT = ["-init_hw_device", "cuda=cu", "-filter_hw_device", "cu"]


def _test_gpu():
    """Thử ghép 1 đoạn rất ngắn hoàn toàn bằng card rồi mã hoá (đúng các bộ lọc lúc xuất thật)."""
    fc = ("[0:v]format=yuv420p,hwupload_cuda[b];"
          "[1:v]format=yuva420p,hwupload_cuda[t];[b][t]overlay_cuda=10:10:enable='between(t,0,1)':eof_action=repeat[v]")
    try:
        return subprocess.run([ffmpeg_bin(), "-hide_banner", "-loglevel", "error", *GPU_INIT, "-f", "lavfi", "-i", "color=s=270x480:r=30:d=0.2",
                               "-f", "lavfi", "-i", "color=c=red@0.5:s=200x100:r=30:d=0.1,format=rgba", "-filter_complex", fc, "-map", "[v]",
                               *GPU_ENCODERS["h264_nvenc"], "-f", "null", "-"], capture_output=True, timeout=30, creationflags=NO_WINDOW).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def encoder():
    """(tên, tham số ffmpeg) của bộ mã hoá NHANH NHẤT trên máy này: thử mã hoá thật 1 đoạn ngắn bằng từng GPU
    (NVIDIA / AMD / Intel) và bằng CPU rồi chọn cái xong sớm nhất. Đo 1 lần mỗi lần mở tool (~5–10 giây, chạy ngầm)."""
    global _encoder, _gpu_note, _gpu_ok
    with _encoder_lock:
        if _encoder is None and _test_gpu():   # card NVIDIA ghép hình + mã hoá được: nhanh hơn hẳn CPU, khỏi đo từng loại
            _gpu_ok, _encoder = True, ("h264_nvenc", GPU_ENCODERS["h264_nvenc"])
            print("  bo ma hoa: card NVIDIA (ghep hinh + ma hoa)")
        if _encoder is None:
            cands, note = [("libx264", cpu_encoder())], ""
            for name, args in GPU_ENCODERS.items():
                try:
                    sec, err = _bench(args)
                except (subprocess.TimeoutExpired, OSError):
                    continue
                if sec is not None:
                    _enc_times[name] = sec
                    cands.append((name, args))
                    continue
                m = re.search(r"minimum required Nvidia driver for nvenc is ([\d.]+)", err)
                if m:   # có card NVIDIA nhưng driver cũ hơn bản ffmpeg cần
                    note = (f"Máy có card NVIDIA nhưng driver quá cũ nên chưa dùng GPU được. Cập nhật driver NVIDIA lên "
                            f"bản {m.group(1).split('.')[0]} trở lên (GeForce Experience / nvidia.com) rồi mở lại tool — "
                            "tool sẽ tự đo, GPU nhanh hơn thì dùng GPU.")
            try:
                sec, _ = _bench(cpu_encoder())
                _enc_times["libx264"] = sec if sec is not None else 1e9
            except (subprocess.TimeoutExpired, OSError):
                _enc_times["libx264"] = 1e9
            _encoder = min(cands, key=lambda c: _enc_times.get(c[0], 1e9))
            _gpu_note = note
            print("  bo ma hoa:", ", ".join(f"{k} {v:.1f}s" for k, v in _enc_times.items() if v < 1e9),
                  "-> dung", _encoder[0])
        return _encoder


def encoder_times():
    encoder()
    return {k: round(v, 2) for k, v in _enc_times.items() if v < 1e9}


PROXY_H = 540   # chiều cao bản xem nhẹ (đo thử: 540p tua ~22 ms, chữ trên video vẫn đọc rõ; ~4 MB / phút video)
PROXY_GOP = 30  # khung hình gốc mỗi 30 khung (~1 giây) -> tua tới đâu hiện hình ngay


def make_proxy(src, out, cancel=None):
    """Bản xem nhẹ chỉ để xem / kéo timeline trong tool (KHÔNG dùng để xuất part): 540p, khung hình gốc mỗi ~1 giây.
    Video YouTube có khung hình gốc cách nhau ~5 giây nên mỗi lần tua trình duyệt phải giải mã tới ~150 khung 1080p
    (~200 ms, kéo timeline giật / đứng hình). Bản này tua ~22 ms. Dùng GPU nếu có (video 20 phút ~1 phút)."""
    name, _ = encoder()
    venc = {
        "h264_nvenc": ["-c:v", "h264_nvenc", "-preset", "p1", "-rc", "constqp", "-qp", "33"],
        "h264_amf": ["-c:v", "h264_amf", "-quality", "speed", "-rc", "cqp", "-qp_i", "33", "-qp_p", "33"],
        "h264_qsv": ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "33"],
    }.get(name, ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "fastdecode", "-crf", "30"])
    tmp = out + ".dang-tao.mp4"

    def run(hw):
        cmd = [ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", *(["-hwaccel", "auto"] if hw else []),
               "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?",
               "-vf", f"scale=-2:'min({PROXY_H},ih)':flags=bilinear,format=yuv420p",
               *venc, "-g", str(PROXY_GOP), "-bf", "0",
               "-c:a", "aac", "-b:a", "96k", "-ac", "2", "-movflags", "+faststart", tmp]
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
        while p.poll() is None:
            if cancel and cancel.wait(0.5):
                p.kill()
                raise P.Stopped()
            time.sleep(0.2)
        return p.returncode, p.stderr.read().decode("utf-8", "replace")

    code, err = run(True)
    if code != 0:   # giải mã bằng GPU lỗi -> giải mã bằng CPU
        code, err = run(False)
    if code != 0:
        Path(tmp).unlink(missing_ok=True)
        raise RuntimeError("tạo bản xem nhẹ lỗi: " + err[-200:])
    os.replace(tmp, out)
    return out


def gpu_note():
    encoder()
    return _gpu_note


def parallel_parts():
    """Số part xuất cùng lúc (mặc định 3 — 3 part thường chỉ dài ~2 phút)."""
    return max(1, int(P.SETTINGS.get("tiktok_parallel", 3)))


# -------- Font + màu ----------------------------------------------------------

_fonts = {}
_fonts_lock = threading.Lock()


def load_font(key, size):
    key = key if key in FONTS else DEFAULT_STYLE["font"]
    with _fonts_lock:
        if (key, size) not in _fonts:
            _, path, var = FONTS[key]
            cands = ([path] if path else []) + _SYSTEM_FONTS
            for p in cands:
                if p and p.exists():
                    f = ImageFont.truetype(str(p), size, index=0)
                    if var and p == path:
                        f.set_variation_by_name(var)
                    _fonts[(key, size)] = f
                    break
            else:
                raise P.UserError("Không tìm thấy font tiếng Nhật.")
        return _fonts[(key, size)]


def hex_rgb(s):
    s = (s or "").strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", s):
        s = DEFAULT_STYLE["box"].lstrip("#")
    return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))


def norm_style(style):
    s = dict(DEFAULT_STYLE)
    s.update({k: v for k, v in (style or {}).items() if k in DEFAULT_STYLE and v not in (None, "")})
    if s["text"] not in TEXT_STYLES:
        s["text"] = "white"
    if s["bg"] not in ("black", "blur"):
        s["bg"] = "black"
    for k, (lo, hi) in STYLE_LIMITS.items():
        try:
            s[k] = max(lo, min(hi, int(float(s[k]))))
        except (TypeError, ValueError):
            s[k] = DEFAULT_STYLE[k]
    return s


def _pad(pad, size, base):
    """Khoảng đệm trong hộp to/nhỏ theo cỡ chữ để hộp luôn cân đối."""
    return round(pad[0] * size / base), round(pad[1] * size / base)


# -------- Chia dòng tiêu đề -----------------------------------------------------

_budoux = None
BREAK_AFTER = set("！？!?、。」』）)】…〜~♪★☆")   # ngắt dòng sau những dấu này trông tự nhiên nhất
BREAK_BEFORE = set("【「『（(#")
NO_LINE_START = set("」』）)】、。，．・…ーぁぃぅぇぉっゃゅょァィゥェォッャュョ!?！？")


def _phrases(text):
    """Tách tiêu đề thành cụm từ không được cắt đôi: #hashtag, từ Latin, cụm tiếng Nhật (BudouX)."""
    global _budoux
    if _budoux is None:
        import budoux
        _budoux = budoux.load_default_japanese_parser()
    out = []
    for part in re.split(r"(#[^\s#　]+)", text):
        if not part:
            continue
        if part.startswith("#"):
            out.append(part)
            continue
        for ph in _budoux.parse(part):
            # cụm bắt đầu bằng dấu đóng -> dính vào cụm trước
            while out and ph and ph[0] in NO_LINE_START:
                out[-1] += ph[0]
                ph = ph[1:]
            if ph:
                out.append(ph)
    return out


def _balanced(tokens, font, max_w, max_lines):
    """Chia các cụm thành ít dòng nhất có thể, rồi chọn cách ngắt để các dòng dài gần bằng nhau,
    ưu tiên ngắt sau dấu câu. Trả về danh sách dòng, hoặc None nếu không vừa max_lines dòng."""
    # cụm nào tự nó đã dài hơn 1 dòng: tách theo dấu cách / từ Latin, cùng lắm mới tách theo ký tự
    toks = []
    for t in tokens:
        if font.getlength(t.strip()) <= max_w:
            toks.append(t)
            continue
        for sub in re.findall(r"\S+\s*|\s+", t):
            if font.getlength(sub.strip()) <= max_w:
                toks.append(sub)
            else:
                toks.extend(re.findall(r"[A-Za-z0-9]+\s*|.", sub))
    n = len(toks)
    width = {}

    def w(i, j):
        if (i, j) not in width:
            width[(i, j)] = font.getlength("".join(toks[i:j]).strip())
        return width[(i, j)]

    total = w(0, n)
    found = []   # (điểm, các dòng) — thử số dòng ít nhất và thêm 1 dòng nếu nhờ đó ngắt đúng chỗ hơn
    for k in range(1, max_lines + 1):
        if found and (k > found[0][2] + 1 or found[0][2] == 1):
            break
        target = total / k
        inf = float("inf")
        best = [[inf] * (k + 1) for _ in range(n + 1)]
        prev = [[0] * (k + 1) for _ in range(n + 1)]
        best[0][0] = 0
        for j in range(1, n + 1):
            for line in range(1, k + 1):
                for i in range(line - 1, j):
                    if best[i][line - 1] == inf:
                        continue
                    lw = w(i, j)
                    if lw > max_w:
                        continue
                    cost = ((target - lw) / max_w) ** 2
                    if j < n:
                        if toks[j - 1].rstrip()[-1:] in BREAK_AFTER or toks[j].lstrip()[:1] in BREAK_BEFORE:
                            cost -= 0.15   # ngắt sau ！？… hoặc trước 【「 -> câu không bị cắt ngang ý
                        elif toks[j - 1][-1:].isspace():
                            cost -= 0.05   # ngắt ở dấu cách (trước #hashtag, từ tiếng Anh)
                    c = best[i][line - 1] + cost
                    if c < best[j][line]:
                        best[j][line], prev[j][line] = c, i
        if best[n][k] < inf:
            lines, j = [], n
            for line in range(k, 0, -1):
                i = prev[j][line]
                lines.append("".join(toks[i:j]).strip())
                j = i
            found.append((best[n][k] + 0.12 * (k - 1), [l for l in reversed(lines) if l], k))
    return min(found, key=lambda f: f[0])[1] if found else None


def title_lines(title1, style=None):
    """(các dòng, cỡ chữ). Người dùng tự xuống dòng (Enter hoặc \\n) thì giữ nguyên chỗ ngắt đó."""
    style = norm_style(style)
    text = (title1 or "").replace("\\n", "\n").strip()
    if not text:
        return [], TITLE1_SIZE
    paras = [p.strip() for p in text.split("\n") if p.strip()]
    start = style["t1_size"]
    smallest = min(TITLE1_MIN_SIZE, start)
    for size in range(start, smallest - 1, -2):
        font = load_font(style["font"], size)
        max_w = TITLE1_MAX_W - 2 * _pad(TITLE1_PAD, size, TITLE1_SIZE)[0]
        lines = []
        for para in paras:
            got = _balanced(_phrases(para), font, max_w, TITLE1_MAX_LINES)
            lines += got or []
            if got is None:
                lines = None
                break
        if lines is not None and len(lines) <= TITLE1_MAX_LINES:
            return lines, size
    font = load_font(style["font"], smallest)   # quá dài: chấp nhận hơn 3 dòng ở cỡ nhỏ nhất
    max_w = TITLE1_MAX_W - 2 * _pad(TITLE1_PAD, smallest, TITLE1_SIZE)[0]
    lines = []
    for para in paras:
        lines += _balanced(_phrases(para), font, max_w, 20) or [para]
    return lines, smallest


# -------- Phụ đề nung vào video -------------------------------------------------

# pos: "over" = đè lên mép dưới video (gap = cách mép dưới video lên); "below" = trong dải đen dưới video (gap = cách mép xuống)
#      "box" = nằm giữa hộp che phụ đề gốc; "free" = độ cao tự chọn (free_y = tâm khối phụ đề, px trong khung 1920)
SUB_POS = ("over", "below", "box", "free")
SUB_DEFAULT = {"on": 1, "font": "noto", "color": "#FFFFFF", "size": 56, "outline": "#000000", "outline_w": 4,
               "shadow": 1, "pos": "over", "gap": 40, "max_lines": 2, "free_y": 1300}
SUB_LIMITS = {"on": (0, 1), "size": (24, 110), "outline_w": (0, 10), "shadow": (0, 1), "gap": (0, 400), "max_lines": (1, 3),
              "free_y": (0, 1920)}
SUB_MAX_W = 1000     # bề rộng tối đa của dòng phụ đề trong khung 1080
SUB_LH = 1.25        # giãn dòng (bội số cỡ chữ)


def _hex6(v, default):
    v = str(v or "").strip().lstrip("#")
    return "#" + (v.upper() if re.fullmatch(r"[0-9a-fA-F]{6}", v) else default.lstrip("#"))


def norm_sub(style):
    s = dict(SUB_DEFAULT)
    s.update({k: v for k, v in (style or {}).items() if k in SUB_DEFAULT and v not in (None, "")})
    if s["font"] not in FONTS:
        s["font"] = SUB_DEFAULT["font"]
    if s["pos"] not in SUB_POS:
        s["pos"] = SUB_DEFAULT["pos"]
    for k, (lo, hi) in SUB_LIMITS.items():
        try:
            s[k] = max(lo, min(hi, int(float(s[k]))))
        except (TypeError, ValueError):
            s[k] = SUB_DEFAULT[k]
    s["color"] = _hex6(s["color"], SUB_DEFAULT["color"])
    s["outline"] = _hex6(s["outline"], SUB_DEFAULT["outline"])
    return s


def sub_lines(text, style):
    """(các dòng, cỡ chữ): chia câu thành tối đa max_lines dòng theo cụm từ; dài quá thì thu nhỏ chữ cho vừa."""
    s = norm_sub(style)
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return [], s["size"]
    max_w = SUB_MAX_W - 2 * s["outline_w"]
    for size in range(s["size"], 23, -2):
        got = _balanced(_phrases(text), load_font(s["font"], size), max_w, s["max_lines"])
        if got is not None:
            return got, size
    return _balanced(_phrases(text), load_font(s["font"], 24), max_w, 20) or [text], 24


def _ink(font):
    t, b = font.getbbox("国あ", anchor="ls")[1::2]
    return t, b - t


def sub_block_h(style):
    """Chiều cao dành sẵn cho khối phụ đề (max_lines dòng ở cỡ đã chọn) -> đẩy hộp パートN xuống khi pos = below."""
    s = norm_sub(style)
    font = load_font(s["font"], s["size"])
    _, ink_h = _ink(font)
    return ink_h + round(s["size"] * SUB_LH) * (s["max_lines"] - 1) + 2 * s["outline_w"] + (3 if s["shadow"] else 0) + 4


def render_sub(text, style):
    """Ảnh RGBA nhỏ của 1 câu phụ đề (chữ + viền + bóng), căn giữa. None nếu câu trống."""
    s = norm_sub(style)
    lines, size = sub_lines(text, s)
    if not lines:
        return None
    font = load_font(s["font"], size)
    ow, sh = s["outline_w"], (3 if s["shadow"] else 0)
    t, ink_h = _ink(font)
    line_h = round(size * SUB_LH)
    w = int(max(font.getlength(l) for l in lines)) + 2 * ow + sh + 4
    h = ink_h + line_h * (len(lines) - 1) + 2 * ow + sh + 4
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    base = ow + 2 - t
    fill, stroke = hex_rgb(s["color"]), hex_rgb(s["outline"])
    for i, l in enumerate(lines):
        x, y = (w - sh - font.getlength(l)) / 2, base + i * line_h
        if sh:
            d.text((x + sh, y + sh), l, font=font, fill=(0, 0, 0, 160), anchor="ls", stroke_width=ow, stroke_fill=(0, 0, 0, 160))
        d.text((x, y), l, font=font, fill=fill, anchor="ls", stroke_width=ow, stroke_fill=stroke)
    return img


def sub_xy(img, style, vtop, vh, crect=None):
    """Toạ độ (x, y) đặt ảnh phụ đề trong khung 1080x1920: luôn chính giữa theo chiều ngang.
    crect = (x, y, w, h) hộp che phụ đề gốc trong khung (khi pos = "box")."""
    s = norm_sub(style)
    x = (W - img.width) // 2
    if s["pos"] == "box" and crect:
        y = crect[1] + (crect[3] - img.height) // 2
    elif s["pos"] == "free":
        y = s["free_y"] - img.height // 2
    elif s["pos"] == "below":
        y = vtop + vh + s["gap"]
    else:
        y = vtop + vh - s["gap"] - img.height
    return x, max(0, min(H - img.height, y))


# -------- Hộp che phụ đề có sẵn trong video gốc --------------------------------------
# x, y, w, h: vị trí theo tỉ lệ khung video gốc (0..1). kind: "blur" làm mờ / "box" hộp màu.
# mode: "always" luôn hiện / "speech" chỉ khi có lời thoại (theo mốc phụ đề) / "ranges" các đoạn tự chọn.
COVER_DEFAULT = {"on": 0, "x": 0.12, "y": 0.80, "w": 0.76, "h": 0.15, "kind": "blur", "color": "#000000",
                 "opacity": 85, "mode": "speech", "ranges": []}


def norm_cover(c):
    out = dict(COVER_DEFAULT)
    out.update({k: v for k, v in (c or {}).items() if k in COVER_DEFAULT and v is not None})
    try:
        out["on"] = 1 if int(float(out["on"])) else 0
        for k in ("x", "y", "w", "h"):
            out[k] = max(0.0, min(1.0, float(out[k])))
        out["w"] = max(0.02, min(out["w"], 1 - out["x"]))
        out["h"] = max(0.02, min(out["h"], 1 - out["y"]))
        out["opacity"] = max(0, min(100, int(float(out["opacity"]))))
    except (TypeError, ValueError):
        return dict(COVER_DEFAULT)
    out["kind"] = out["kind"] if out["kind"] in ("blur", "box") else "blur"
    out["mode"] = out["mode"] if out["mode"] in ("always", "speech", "ranges") else "speech"
    out["color"] = _hex6(out["color"], COVER_DEFAULT["color"])
    rs = []
    for r in out.get("ranges") or []:
        try:
            a, b = float(r[0]), float(r[1])
        except (TypeError, ValueError, IndexError):
            continue
        if b > a:
            rs.append([round(a, 2), round(b, 2)])
    out["ranges"] = sorted(rs)
    return out


# -------- Khung cắt video (bỏ logo / viền thừa) --------------------------------------
# x, y, w, h: phần GIỮ LẠI, theo tỉ lệ khung video gốc (0..1). Mỗi video 1 khung riêng (như hộp che).
FRAME_DEFAULT = {"on": 0, "x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}


def norm_frame(f):
    out = dict(FRAME_DEFAULT)
    out.update({k: v for k, v in (f or {}).items() if k in FRAME_DEFAULT and v is not None})
    try:
        out["on"] = 1 if int(float(out["on"])) else 0
        x, y = (max(0.0, min(0.8, float(out[k]))) for k in ("x", "y"))
        w = max(0.2, min(float(out["w"]), 1 - x))
        h = max(0.2, min(float(out["h"]), 1 - y))
    except (TypeError, ValueError):
        return dict(FRAME_DEFAULT)
    out.update(x=round(x, 4), y=round(y, 4), w=round(w, 4), h=round(h, 4))
    return out


def frame_active(f):
    f = norm_frame(f)
    return bool(f["on"]) and (f["x"] > 0.001 or f["y"] > 0.001 or f["w"] < 0.999 or f["h"] < 0.999)


def frame_px(f, src_w, src_h):
    """Khung cắt -> (x, y, w, h) số chẵn trên video gốc, hoặc None nếu không cắt."""
    if not frame_active(f):
        return None
    f = norm_frame(f)
    x, y = int(f["x"] * src_w) // 2 * 2, int(f["y"] * src_h) // 2 * 2
    w = min(src_w - x, int(f["w"] * src_w)) // 2 * 2
    h = min(src_h - y, int(f["h"] * src_h)) // 2 * 2
    return x, y, w, h


def cover_in_frame(cover, f):
    """Hộp che (theo khung GỐC) -> theo khung ĐÃ CẮT. Hộp nằm hẳn ngoài khung thì tắt."""
    c = norm_cover(cover)
    if not frame_active(f) or not c["on"]:
        return c
    f = norm_frame(f)
    x0, y0 = (c["x"] - f["x"]) / f["w"], (c["y"] - f["y"]) / f["h"]
    x1, y1 = (c["x"] + c["w"] - f["x"]) / f["w"], (c["y"] + c["h"] - f["y"]) / f["h"]
    x0, y0, x1, y1 = max(0.0, x0), max(0.0, y0), min(1.0, x1), min(1.0, y1)
    if x1 - x0 < 0.02 or y1 - y0 < 0.02:
        return {**c, "on": 0}
    return norm_cover({**c, "x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0})


def cover_times(cover, lines):
    """Các khoảng [giây đầu, giây cuối] (theo video gốc) hộp che hiện."""
    c = norm_cover(cover)
    if c["mode"] == "always":
        return [[0.0, 1e9]]
    if c["mode"] == "ranges":
        return c["ranges"]
    rs = []
    for l in lines or []:
        a = min(float(l.get("src_start", l["start"])), float(l["start"])) - 0.15
        b = float(l["end"]) + 0.3
        if rs and a - rs[-1][1] < 2.0:   # lặng ngắn giữa 2 câu (sub gốc thường vẫn hiện) -> gộp, hộp không bị nháy
            rs[-1][1] = max(rs[-1][1], b)
        else:
            rs.append([max(0.0, a), b])
    return rs


def cover_active(cover, lines, t):
    return any(a <= t < b for a, b in cover_times(cover, lines))


def cover_rect(cover, src_w, src_h, zoom=ZOOM):
    """Hộp che -> (x, y, w, h) trong khung 1080x1920 (theo mức thu phóng, cắt 2 bên). None nếu nằm ngoài phần còn thấy."""
    c = norm_cover(cover)
    sw = scaled_w(zoom)
    sh = round(sw * src_h / src_w / 2) * 2
    vw, vh, vtop = video_band(src_w, src_h, zoom)
    cx = (sw - vw) / 2
    x0, x1 = max(0, c["x"] * sw - cx), min(W, (c["x"] + c["w"]) * sw - cx)
    y0, y1 = vtop + c["y"] * sh, min(vtop + vh, vtop + (c["y"] + c["h"]) * sh)
    x0, y0 = int(x0) // 2 * 2, int(y0) // 2 * 2
    w, h = int(x1 - x0) // 2 * 2, int(y1 - y0) // 2 * 2
    return (x0, y0, w, h) if w >= 8 and h >= 8 else None


def sub_events(lines, start, end, speed=SPEED):
    """Các câu nằm trong đoạn [start, end] -> [(t_bắt_đầu, t_kết_thúc, chữ)] theo thời gian của part (đã chia tốc độ)."""
    out = []
    lines = [l for l in (lines or []) if (l.get("ja") or "").strip()]
    for i, l in enumerate(lines):
        e = float(l["end"])
        if i + 1 < len(lines) and 0 < float(lines[i + 1]["start"]) - e < 0.6:   # khoảng lặng rất ngắn -> giữ chữ, khỏi nháy
            e = float(lines[i + 1]["start"])
        a, b = max(float(l["start"]), start), min(e, end)
        if b - a < 0.15 or not (l.get("ja") or "").strip():
            continue
        out.append(((a - start) / speed, (b - start) / speed, l["ja"].strip()))
    return out


def sub_text_at(lines, t):
    """Câu phụ đề đang nói ở giây t (để xem trước)."""
    for l in lines or []:
        if float(l["start"]) <= t < float(l["end"]):
            return l.get("ja") or ""
    return ""


# -------- Đọc thông tin video ------------------------------------------------

HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}
TONEMAP_CHAIN = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
                 "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p")


def probe(video):
    """(rộng, cao, có HDR không, thời lượng giây)"""
    out = subprocess.run([ffmpeg_bin("ffprobe"), "-v", "error", "-select_streams", "v:0",
                          "-show_entries", "stream=width,height,color_transfer:stream_side_data=rotation:format=duration",
                          "-of", "json", str(video)], capture_output=True, text=True, creationflags=NO_WINDOW)
    data = json.loads(out.stdout or "{}")
    if not data.get("streams"):
        raise P.UserError("File này không có hình (chỉ có tiếng) nên không cắt part được.")
    s = data["streams"][0]
    w, h = int(s["width"]), int(s["height"])
    for sd in s.get("side_data_list") or []:
        if sd.get("rotation") is not None and int(round(float(sd["rotation"]))) % 180 == 90:
            w, h = h, w
    return w, h, s.get("color_transfer") in HDR_TRANSFERS, float((data.get("format") or {}).get("duration") or 0)


# -------- Vẽ chữ -------------------------------------------------------------

def draw_box(draw, lines, font, pad, style, top=None, bottom=None, lh=1.2):
    """Hộp bo góc ở giữa khung, chữ căn giữa. lh = khoảng cách giữa các dòng (bội số cỡ chữ).
    Đo theo nét chữ thật (không theo khoảng trống trên/dưới của font) -> mọi font đều cách dòng như nhau."""
    fill, stroke, stroke_w = TEXT_STYLES[style["text"]]
    size = font.size
    box_on = bool(int(style.get("box_on", 1)))
    if not box_on:   # không có khung màu -> viền chữ dày hơn + bóng để chữ vẫn nổi trên nền video / nền mờ
        stroke_w = max(stroke_w, round(size / 11))
    t, b = font.getbbox("国あ", anchor="ls")[1::2]   # đỉnh/đáy nét chữ so với đường chân chữ
    ink_h = b - t
    line_h = round(size * lh)
    text_w = max(int(font.getlength(l)) for l in lines) + 2 * stroke_w
    text_h = ink_h + line_h * (len(lines) - 1) + 2 * stroke_w
    bw, bh = text_w + 2 * pad[0], text_h + 2 * pad[1]
    if top is None:
        top = bottom - bh
    top = max(EDGE_MARGIN, min(top, H - EDGE_MARGIN - bh))
    left = (W - bw) // 2
    if box_on:
        draw.rounded_rectangle((left, top, left + bw, top + bh), radius=round(RADIUS * size / TITLE1_SIZE),
                               fill=(*hex_rgb(style["box"]), 255))
    base = top + pad[1] + stroke_w - t   # đường chân chữ của dòng đầu
    sh = 0 if box_on else max(2, round(size / 16))
    for i, l in enumerate(lines):
        x, y = (W - font.getlength(l)) / 2, base + i * line_h
        if sh:   # bóng mờ phía sau chữ
            draw.text((x + sh, y + sh), l, font=font, fill=(0, 0, 0, 140), anchor="ls",
                      stroke_width=stroke_w, stroke_fill=(0, 0, 0, 140))
        draw.text((x, y), l, font=font, fill=fill, anchor="ls", stroke_width=stroke_w, stroke_fill=stroke)


def scaled_w(zoom=ZOOM):
    """Bề ngang video sau khi phóng (px trong khung 1080). zoom = %."""
    return round(W * float(zoom) / 100 / 2) * 2


def video_band(src_w, src_h, zoom=ZOOM):
    """(rộng, cao, mép trên) phần video thấy được trong khung 1080x1920 ở mức thu phóng zoom (%)."""
    sw = scaled_w(zoom)
    sh = round(sw * src_h / src_w / 2) * 2
    vw, vh = min(sw, W), min(sh, H)
    return vw, vh, (H - vh) // 2


def t2_top(vtop, vh, style, sub_style=None):
    """Mép trên hộp パートN: dưới video, và dưới cả khối phụ đề nếu phụ đề đặt trong dải đen."""
    ss = norm_sub(sub_style)
    extra = ss["gap"] + sub_block_h(ss) if ss["on"] and ss["pos"] == "below" else 0
    return vtop + vh + extra + style["t2_gap"]


def make_overlay(title1, part, src_w, src_h, out_png, style=None, sub_style=None):
    style = norm_style(style)
    _, vh, vtop = video_band(src_w, src_h, style["zoom"])
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    lines, size = title_lines(title1, style)
    if lines:
        draw_box(d, lines, load_font(style["font"], size), _pad(TITLE1_PAD, size, TITLE1_SIZE), style,
                 bottom=vtop - style["t1_gap"], lh=style["t1_lh"] / 100)
    s2 = style["t2_size"]
    draw_box(d, [PART_LABEL.format(n=part)], load_font(style["font"], s2), _pad(TITLE2_PAD, s2, TITLE2_SIZE), style,
             top=t2_top(vtop, vh, style, sub_style))
    img.save(out_png)


def split_overlay(png):
    """Cắt ảnh chữ cả khung thành 2 ảnh nhỏ vừa khít tiêu đề / パートN -> [(file, x, y)]. Toạ độ chẵn cho khớp màu yuv420."""
    im, out = Image.open(png), []
    rows = im.getchannel("A").resize((1, H), Image.BOX).point(lambda v: 255 if v else 0)   # hàng nào có chữ
    full = im.getbbox()
    if not full:
        return out
    # chỗ trống theo chiều dọc dài nhất giữa 2 khối chữ = chỗ cắt
    px, gap, start = rows.load(), (0, full[3]), None
    for y in range(full[1], full[3]):
        if px[0, y]:
            if start is not None and y - start > gap[0]:
                gap = (y - start, start)
            start = None
        elif start is None:
            start = y
    for i, (y0, y1) in enumerate(((0, gap[1]), (gap[1], H))):
        b = im.crop((0, y0, W, y1)).getbbox()
        if b:
            x, y = b[0] // 2 * 2, (b[1] + y0) // 2 * 2
            f = Path(png).with_name(f"title{i}.png")
            im.crop((x, y, (b[2] + 1) // 2 * 2, (b[3] + y0 + 1) // 2 * 2)).save(f)
            out.append((str(f), x, y))
    return out


def _blur_bg(img):
    """Nền mờ kiểu CapCut: video phóng kín khung 1080x1920, làm mờ mạnh, tối đi một chút."""
    from PIL import ImageEnhance, ImageFilter
    iw, ih = img.size
    k = max(W / iw, H / ih)
    big = img.resize((max(1, round(iw * k)), max(1, round(ih * k))))
    bx, by = (big.width - W) // 2, (big.height - H) // 2
    small = big.crop((bx, by, bx + W, by + H)).resize((W // 4, H // 4)).filter(ImageFilter.GaussianBlur(10))
    return ImageEnhance.Brightness(small.resize((W, H))).enhance(0.85).convert("RGBA")


def preview_jpg(title1, part, style=None, frame=None, src_w=1920, src_h=1080, sub_style=None, sub_text="",
                cover=None, cover_on=False, vframe=None):
    """Ảnh xem trước bố cục; frame = ảnh 1 khung hình của video (nếu có) để thấy thật hơn; sub_text = câu phụ đề đang nói;
    cover_on = hộp che phụ đề gốc đang hiện ở thời điểm này; vframe = khung cắt video (bỏ logo / viền)."""
    st = norm_style(style)
    z = st["zoom"]
    fimg = Image.open(io.BytesIO(frame)).convert("RGBA") if frame else None
    fpx = frame_px(vframe, src_w, src_h)
    if fpx:   # cắt khung: ảnh khung hình + kích thước video đổi theo phần giữ lại
        f = norm_frame(vframe)
        if fimg:
            iw, ih = fimg.size
            fimg = fimg.crop((round(f["x"] * iw), round(f["y"] * ih), round((f["x"] + f["w"]) * iw),
                              round((f["y"] + f["h"]) * ih)))
        src_w, src_h = fpx[2], fpx[3]
        cover = cover_in_frame(cover, vframe)
    cv = norm_cover(cover)
    crect = cover_rect(cv, src_w, src_h, z) if cv["on"] else None
    with tempfile.TemporaryDirectory() as tmp:
        png = os.path.join(tmp, "t.png")
        make_overlay(title1, part, src_w, src_h, png, style, sub_style)
        over = Image.open(png)
        ss = norm_sub(sub_style)
        if ss["on"] and sub_text:
            simg = render_sub(sub_text, ss)
            if simg:
                _, vh0, vtop0 = video_band(src_w, src_h, z)
                over.alpha_composite(simg, sub_xy(simg, ss, vtop0, vh0, crect))
        vw, vh, vtop = video_band(src_w, src_h, z)
        base = _blur_bg(fimg) if fimg and st["bg"] == "blur" else Image.new("RGBA", (W, H), (0, 0, 0, 255))
        if fimg:
            sw = scaled_w(z)
            fr = fimg.resize((sw, round(sw * src_h / src_w)))
            base.paste(fr.crop(((sw - vw) // 2, 0, (sw - vw) // 2 + vw, vh)), ((W - vw) // 2, vtop))
        else:
            ImageDraw.Draw(base).rectangle(((W - vw) // 2, vtop, (W + vw) // 2, vtop + vh), fill=(70, 74, 84, 255))
        if crect and cover_on:
            x, y, w, h = crect
            if cv["kind"] == "blur":
                from PIL import ImageFilter
                base.paste(base.crop((x, y, x + w, y + h)).filter(ImageFilter.GaussianBlur(max(4, min(w, h) // 5))), (x, y))
            else:
                box = Image.new("RGBA", (w, h), (*hex_rgb(cv["color"]), round(cv["opacity"] * 2.55)))
                base.alpha_composite(box, (x, y))
        base.alpha_composite(over)
        buf = io.BytesIO()
        base.convert("RGB").resize((W // 2, H // 2), Image.LANCZOS).save(buf, "JPEG", quality=85)
        return buf.getvalue()


def grab_frame(video, t, vf="scale=960:-2"):
    """1 khung hình (JPEG) tại giây t — để xem trước."""
    r = subprocess.run([ffmpeg_bin(), "-v", "error", "-ss", f"{max(0, t):.2f}", "-i", str(video), "-frames:v", "1",
                        "-vf", vf, "-f", "image2", "-c:v", "mjpeg", "pipe:1"],
                       capture_output=True, creationflags=NO_WINDOW, timeout=30)
    return r.stdout or None


# -------- Xuất 1 part ---------------------------------------------------------

def norm_clips(clips, start, end):
    """Các đoạn của part theo THỨ TỰ PHÁT [[đầu, cuối], ...] (giây video gốc). Trống / lỗi -> 1 đoạn [start, end].
    Đoạn bị bỏ = không có trong danh sách; đổi thứ tự = đổi vị trí trong danh sách."""
    out = []
    for c in clips or []:
        try:
            a, b = round(float(c[0]), 2), round(float(c[1]), 2)
        except (TypeError, ValueError, IndexError):
            continue
        if b - a >= 0.2:
            out.append([a, b])
    return out or [[round(float(start), 2), round(float(end), 2)]]


def norm_removed(removed):
    """Các đoạn CẮT BỎ HẲN khỏi video gốc [[đầu, cuối], ...]: sắp theo thời gian, gộp đoạn chồng nhau."""
    iv = []
    for r in removed or []:
        try:
            a, b = round(float(r[0]), 2), round(float(r[1]), 2)
        except (TypeError, ValueError, IndexError):
            continue
        if b - a >= 0.2 and a >= 0:
            iv.append([a, b])
    out = []
    for a, b in sorted(iv):
        if out and a <= out[-1][1] + 0.05:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def cut_removed(clips, removed):
    """Bỏ các đoạn đã cắt bỏ khỏi từng đoạn của part (giữ thứ tự phát). Mảnh ngắn hơn 0.2 giây thì bỏ."""
    out = []
    for a, b in clips:
        t = a
        for ra, rb in removed:
            if rb <= t or ra >= b:
                continue
            if ra - t >= 0.2:
                out.append([round(t, 2), round(ra, 2)])
            t = max(t, rb)
        if b - t >= 0.2:
            out.append([round(t, 2), round(b, 2)])
    return out


def map_clips(ranges, clips, speed=SPEED):
    """Khoảng thời gian theo video gốc -> theo thời gian của part (sau khi ghép các đoạn + tăng tốc).
    Phần nằm trong đoạn bị bỏ thì mất theo."""
    out, off = [], 0.0
    for a0, b0 in clips:
        for a, b in ranges:
            a, b = max(a, a0), min(b, b0)
            if b - a > 0.05:
                out.append(((off + a - a0) / speed, (off + b - a0) / speed))
        off += b0 - a0
    return sorted(out)


def render_part(video, start, end, part, title1, out, style=None, on_progress=None, cancel=None,
                lines=None, sub_style=None, cover=None, vframe=None, clips=None):
    """lines = phụ đề cả video [{start, end, ja}]; sub_style = kiểu phụ đề (None / on=0 = không nung);
    cover = hộp che phụ đề có sẵn trong video gốc; vframe = khung cắt video (bỏ logo / viền thừa);
    clips = các đoạn ghép thành part theo thứ tự phát (bỏ đoạn thừa / đổi thứ tự như CapCut). Không có = cả [start, end]."""
    clips = norm_clips(clips, start, end)
    K = len(clips)
    total = sum(b - a for a, b in clips)
    src_w, src_h, hdr, _ = probe(video)
    st = norm_style(style)
    z = st["zoom"]
    fpx = frame_px(vframe, src_w, src_h)
    if fpx:   # cắt khung: mọi tính toán vị trí dùng kích thước phần video giữ lại; hộp che đổi theo khung mới
        src_w, src_h = fpx[2], fpx[3]
        cover = cover_in_frame(cover, vframe)
    _, vh, vtop = video_band(src_w, src_h, z)
    cv = norm_cover(cover)
    crect = cover_rect(cv, src_w, src_h, z) if cv["on"] else None
    # khoảng thời gian hộp che hiện, đổi sang thời gian của part (đã tăng tốc 1.1x)
    cranges = map_clips(cover_times(cv, lines), clips) if crect else []
    sw = scaled_w(z)
    out_dur = total / SPEED
    # nhiều đoạn -> mỗi đoạn 1 input (tua thẳng tới đoạn, nhanh), ghép lại bằng concat; tiếng mỗi đoạn có fade rất ngắn
    # ở 2 đầu để chỗ nối không bị "tách"
    if K > 1:
        join = "".join(f"[{i}:v]setpts=PTS-STARTPTS[cv{i}];[{i}:a]asetpts=PTS-STARTPTS,afade=t=in:d=0.015,"
                       f"afade=t=out:st={max(0.0, b - a - 0.015):.3f}:d=0.015[ca{i}];"
                       for i, (a, b) in enumerate(clips))
        join += "".join(f"[cv{i}][ca{i}]" for i in range(K)) + f"concat=n={K}:v=1:a=1[cv][ca];"
        vin, ain = "[cv]", "[ca]"
    else:
        join, vin, ain = "", "[0:v]", "[0:a]"
    pre = ([TONEMAP_CHAIN] if hdr else []) + [f"fps={OUT_FPS * SPEED:g}"]   # giảm số khung trước khi scale -> nhẹ máy hơn
    if fpx:
        pre.append(f"crop={fpx[2]}:{fpx[3]}:{fpx[0]}:{fpx[1]}")
    tail = f"setsar=1,setpts=(PTS-STARTPTS)/{SPEED},fps={OUT_FPS}"
    fg = f"scale={sw}:-2:flags=lanczos,crop=min(iw\\,{W}):min(ih\\,{H})"
    if st["bg"] == "blur":
        # nền mờ kiểu CapCut: chính video phóng kín khung, làm mờ, tối đi chút; video ở giữa.
        # Cho nhanh: thu nhỏ còn 1/8 (135x240) rồi mới làm mờ + chỉnh sáng (ít điểm ảnh hơn 64 lần), phóng lại bằng
        # bilinear (ảnh đã mờ nên không cần thuật toán đắt). Độ mờ giữ như cũ (bán kính 5 ở 1/8 = 10 ở 1/4).
        bw, bh = W // 8, H // 8
        small_bg = (f"scale={bw}:{bh}:force_original_aspect_ratio=increase:flags=fast_bilinear,crop={bw}:{bh},"
                    f"boxblur=5:2,eq=brightness=-0.08:saturation=0.9")
        base_fc = (f"{vin}{','.join(pre)},split[fg0][bg0];[bg0]{small_bg},scale={W}:{H}:flags=bilinear[bgb];"
                   f"[fg0]{fg}[fgs];[bgb][fgs]overlay=(W-w)/2:(H-h)/2:format=yuv420,{tail}[base];")
    else:
        base_fc = f"{vin}{','.join(pre)},{fg},pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black,{tail}[base];"
    af = [DENOISE, f"volume={VOLUME_DB}dB", f"atempo={SPEED}", "alimiter=limit=0.95:level=disabled",
          "asetpts=PTS-STARTPTS",
          f"afade=t=in:st=0:d=0.03,afade=t=out:st={max(0.0, out_dur - 0.03):.3f}:d=0.03"]
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = out.with_name(out.stem + ".dang-xuat.mp4")   # xuất xong mới đổi tên -> không bao giờ có file hỏng
    with tempfile.TemporaryDirectory() as tmp:
        png = Path(tmp) / "titles.png"
        make_overlay(title1, part, src_w, src_h, png, style, sub_style)
        boxes = split_overlay(png)   # chỉ dán đúng vùng có chữ (tiêu đề, パートN), không dán ảnh to cả khung
        # Ảnh tĩnh (tiêu đề + パートN, hộp che màu) chỉ cần giải mã 1 lần mỗi giây (-framerate 1) thay vì mỗi khung hình;
        # overlay tự giữ ảnh gần nhất cho các khung ở giữa.
        inputs = [a for f, _, _ in boxes for a in ("-loop", "1", "-framerate", "1", "-i", f)]
        n_in = K + len(boxes)       # số input đã có: 0..K-1 = các đoạn video, rồi tới ảnh chữ
        layers = [(f"[{K + i}:v]", x, y, "") for i, (_, x, y) in enumerate(boxes)]   # các lớp dán lên hình, theo thứ tự
        # hộp che phụ đề gốc: làm mờ / hộp màu, chỉ hiện trong các khoảng cranges
        cover_blur = None
        if crect and cranges:
            x, y, w, h = crect
            en = ":enable='" + "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in cranges) + "'"
            if cv["kind"] == "blur":
                cover_blur = (x, y, w, h, en)
            else:
                cpng = Path(tmp) / "cover.png"
                Image.new("RGBA", (w, h), (*hex_rgb(cv["color"]), round(cv["opacity"] * 2.55))).save(cpng)
                inputs += ["-loop", "1", "-framerate", "1", "-i", str(cpng)]
                layers.insert(0, (f"[{n_in}:v]", x, y, en))
                n_in += 1
        # Phụ đề nung: TẤT CẢ các câu gộp thành 1 chuỗi ảnh (mỗi ảnh hiện đúng khoảng thời gian câu đó, giữa các câu
        # là ảnh trong suốt) -> 1 input + 1 lần đè, thay vì mỗi câu 1 input lặp 25 ảnh/giây + 1 lần đè.
        ss = norm_sub(sub_style)
        evs = []
        if ss["on"]:
            off = 0.0
            for a0, b0 in clips:   # câu nằm trong đoạn bị bỏ -> mất theo; đổi thứ tự đoạn -> câu đi theo đoạn
                for a, b, text in sub_events(lines, a0, b0):
                    simg = render_sub(text, ss)
                    if simg:
                        evs.append((a + off / SPEED, b + off / SPEED, simg, *sub_xy(simg, ss, vtop, vh, crect)))
                off += b0 - a0
            evs.sort(key=lambda e: e[0])
        if evs:
            y0 = min(e[4] for e in evs) // 2 * 2
            sh = (max(e[4] + e[2].height for e in evs) - y0 + 1) // 2 * 2
            blank = Path(tmp) / "s_blank.png"
            Image.new("RGBA", (W, sh), (0, 0, 0, 0)).save(blank, compress_level=1)
            items, cur = [], 0.0
            for i, (a, b, simg, x, y) in enumerate(evs):
                a = max(a, cur)
                if b - a < 0.05:
                    continue
                if a - cur > 0.001:
                    items.append((blank.name, a - cur))
                strip = Image.new("RGBA", (W, sh), (0, 0, 0, 0))
                strip.alpha_composite(simg, (x, y - y0))
                sp = Path(tmp) / f"s{i}.png"
                strip.save(sp, compress_level=1)
                items.append((sp.name, b - a))
                cur = b
            items.append((blank.name, max(0.1, out_dur - cur + 1)))
            lst = Path(tmp) / "subs.ffconcat"
            lst.write_text("ffconcat version 1.0\n" + "".join(f"file '{f}'\nduration {d:.3f}\n" for f, d in items)
                           + f"file '{blank.name}'\n", encoding="utf-8")   # ảnh cuối ghi 2 lần để giữ đủ thời lượng
            inputs += ["-f", "concat", "-safe", "0", "-i", str(lst)]
            layers.append((f"[{n_in}:v]", 0, y0, ":eof_action=repeat"))
            n_in += 1

        def graph(gpu):
            """Đồ thị lọc: CPU dựng khung nền (nền đen / mờ + video ở giữa), rồi dán các lớp trong suốt (hộp che, chữ, phụ đề)
            bằng card (gpu) hoặc CPU. Dán lớp trong suốt là phần nặng nhất nên giao cho card."""
            up = ",format=yuv420p,hwupload_cuda" if gpu else ""
            img = "format=yuva420p,hwupload_cuda" if gpu else "null"
            put = (lambda x, y, more="": f"overlay_cuda={x}:{y}{more}") if gpu else (lambda x, y, more="": f"overlay={x}:{y}:format=yuv420{more}")
            gpu_bg = gpu and st["bg"] == "blur" and not cover_blur   # phóng nền mờ + đặt video lên nền cũng bằng card
            if gpu_bg:
                # khung gốc phải là ảnh đen 1080x1920 đưa từ CPU lên: scale_cuda làm tròn bề ngang 1080 -> 1088, lấy nó làm
                # khung gốc thì file xuất ra rộng 1088
                vw = video_band(src_w, src_h, z)[0]
                fc = (join + f"color=black:s={W}x{H}:r={OUT_FPS},setsar=1{up}[blk];{vin}{','.join(pre)},{tail},split[fg0][bg0];"
                      f"[bg0]{small_bg}{up},scale_cuda={W}:{H}:interp_algo=bilinear[bgb];[blk][bgb]overlay_cuda=0:0:shortest=1[bk];"
                      f"[fg0]{fg}{up}[fgs];[bk][fgs]overlay_cuda={(W - vw) // 2}:{vtop // 2 * 2},setsar=1[l0];")
            else:
                fc = join + base_fc
            n = 0
            if cover_blur:   # làm mờ chính vùng đó của khung hình rồi dán đè lại
                x, y, w, h, en = cover_blur
                r = max(2, min(24, h // 4, w // 4))
                fc += (f"[base]split[cb0][cb1];[cb1]crop={w}:{h}:{x}:{y},boxblur=luma_radius={r}:luma_power=3:"
                       f"chroma_radius={max(1, r // 2)}:chroma_power=3{up}[cbl];[cb0]null{up}[l0];[l0][cbl]{put(x, y, en)}[l1];")
                n = 1
            elif not gpu_bg:
                fc += f"[base]null{up}[l0];"
            for src, x, y, more in layers:
                fc += f"{src}{img}[i{n}];[l{n}][i{n}]{put(x, y, more)}[l{n + 1}];"
                n += 1
            return fc + f"[l{n}]{'null' if gpu else 'format=yuv420p'}[v];{ain}{','.join(af)}[a]"

        vids = [x for a, b in clips for x in ("-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", str(video))]

        def run(gpu):
            cmd = [ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1", *(GPU_INIT if gpu else []),
                   *vids, *inputs,
                   "-filter_complex", graph(gpu), "-map", "[v]", "-map", "[a]",
                   "-t", f"{out_dur:.3f}", "-r", str(OUT_FPS),
                   *encoder()[1], *([] if gpu else ["-pix_fmt", "yuv420p"]),
                   "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", str(tmp_out)]
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
            err = []
            rd = threading.Thread(target=lambda: err.extend(p.stderr), daemon=True)
            rd.start()
            try:
                for ln in p.stdout:
                    if cancel and cancel.is_set():
                        p.kill()
                        break
                    if ln.startswith("out_time_us=") and on_progress:
                        try:
                            on_progress(min(99.0, int(ln.split("=")[1]) / 1e6 / out_dur * 100))
                        except ValueError:
                            pass
                p.wait()
                rd.join(2)
            finally:
                if p.poll() is None:
                    p.kill()
            if cancel and cancel.is_set():
                tmp_out.unlink(missing_ok=True)
                raise P.Stopped()
            return p.returncode, "".join(err)

        encoder()   # biết card có ghép hình được không
        code, err = run(_gpu_ok)
        if code != 0 and _gpu_ok:   # card lỗi giữa chừng (hết bộ nhớ card, driver…) -> ghép lại bằng CPU
            print("  ghep hinh bang card loi, chuyen sang CPU:", err[-200:].strip())
            code, err = run(False)
        if code != 0:
            tmp_out.unlink(missing_ok=True)
            raise RuntimeError("ffmpeg lỗi: " + err[-300:].strip())
    os.replace(tmp_out, out)
    return str(out)
