"""Tự lồng tiếng Nhật theo phụ đề (cho video YouTube không có lồng tiếng Nhật).

  1. Tách giọng gốc (Demucs, tiến trình riêng — card NVIDIA nếu có, không thì CPU) -> nhạc nền + tiếng động
  2. Đọc từng câu tiếng Nhật bằng Edge TTS (nhiều câu cùng lúc)
  3. Đặt mỗi câu đúng mốc giờ; câu đọc dài hơn khoảng trống thì tăng tốc (tối đa 1.4x), vẫn thiếu thì lùi câu sau
  4. Trộn nhạc nền + giọng Nhật, ghép vào video (hình chép nguyên, không mã hoá lại -> rất nhanh)
Bước 1 chạy song song với 2–3 nên tổng thời gian ≈ bước lâu nhất.
"""
import asyncio
import hashlib
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np

import pipeline as P

SR = 44100
MAX_TEMPO = 1.4
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# file tạm nặng (giọng đọc, nhạc nền ~400 MB/video 20 phút) để ngoài OneDrive
BIG_CACHE = os.path.join(os.path.dirname(P.VENV), "cache")
TTS_DIR = os.path.join(BIG_CACHE, "tts")
# giọng đọc: (tên Edge TTS, tên hiện trên giao diện, số ký tự đọc được mỗi giây — đo thực tế)
VOICES = {
    "nu": ("ja-JP-NanamiNeural", "Nữ — Nanami", 6.7),
    "nam": ("ja-JP-KeitaNeural", "Nam — Keita", 7.4),
}
BG_MODES = {"stems": "Tách bỏ giọng gốc (giữ nhạc nền, tiếng động)", "duck": "Giảm nhỏ tiếng gốc (nhanh hơn)"}


def ffmpeg():
    f = P.find_ffmpeg()
    if not f:
        raise P.UserError("Máy chưa có ffmpeg — mở PowerShell chạy: winget install Gyan.FFmpeg rồi mở lại start.bat.")
    return f


def voice_of(key):
    return VOICES.get(key) or VOICES["nu"]


# ---------------------------------------------------------------- 1. Tách giọng (tiến trình riêng)

class Separator:
    """Chạy tach_giong.py ở tiến trình riêng. progress: 0..100; device: 'cuda'/'cpu'."""

    def __init__(self, video, out):
        self.out, self.progress, self.device, self.error = out, 0.0, "", ""
        self.done = threading.Event()
        if os.path.exists(out):   # đã tách lần trước (bấm Làm tiếp) -> dùng lại
            self.progress, self.p = 100.0, None
            self.done.set()
            return
        script = os.path.join(P.ROOT, "tach_giong.py")
        self.p = subprocess.Popen([sys.executable, "-X", "utf8", script, video, out, ffmpeg()],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                  errors="replace", creationflags=NO_WINDOW)
        self._err = []
        threading.Thread(target=lambda: self._err.extend(self.p.stderr), daemon=True).start()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for ln in self.p.stdout:
            if ln.startswith("PROG "):
                self.progress = float(ln.split()[1])
            elif ln.startswith("DEVICE "):
                self.device = ln.split()[1]
                print("  [tach giong] dung", ln[7:].strip())
        self.p.wait()
        if self.p.returncode != 0 or not os.path.exists(self.out):
            err = "".join(self._err)
            print("  [tach giong] loi:", err[-500:])
            self.error = (err.strip().splitlines() or ["không rõ"])[-1][:200]
        self.done.set()

    def kill(self):
        if self.p and self.p.poll() is None:
            self.p.kill()

    def label(self):
        return {"cuda": "card NVIDIA", "cpu": "CPU"}.get(self.device, "")


# ---------------------------------------------------------------- 2. Đọc giọng

def _tts_path(text, voice):
    h = hashlib.md5(f"{voice}|{text}".encode("utf-8")).hexdigest()[:16]
    return os.path.join(TTS_DIR, h + ".mp3")


def tts_all(texts, voice, on_progress, cancel=None, parallel=8):
    """Đọc tất cả câu (có nhớ sẵn: câu đã đọc rồi không đọc lại). Trả về danh sách file mp3 (None nếu câu trống)."""
    import edge_tts
    os.makedirs(TTS_DIR, exist_ok=True)
    paths = [_tts_path(t, voice) if t.strip() else None for t in texts]
    todo = [i for i, p in enumerate(paths) if p and not (os.path.exists(p) and os.path.getsize(p) > 0)]
    done = [len(texts) - len(todo)]

    async def run():
        sem = asyncio.Semaphore(parallel)

        async def one(i):
            async with sem:
                if cancel and cancel.is_set():
                    raise P.Stopped()
                tmp = paths[i] + ".part"
                for attempt in range(4):
                    try:
                        await edge_tts.Communicate(texts[i], voice).save(tmp)
                        os.replace(tmp, paths[i])
                        break
                    except Exception as e:
                        if attempt == 3:
                            print("  [doc giong] loi cau", i, str(e)[:100])
                            paths[i] = None
                        await asyncio.sleep(2 * (attempt + 1))
                done[0] += 1
                on_progress(done[0] / len(texts) * 100)
        await asyncio.gather(*[one(i) for i in todo])
    if todo:
        asyncio.run(run())
    if sum(1 for p in paths if p) < max(1, sum(1 for t in texts if t.strip()) * 0.8):
        raise P.UserError("Không đọc được giọng Nhật (Edge TTS) — kiểm tra mạng Internet rồi bấm ↻ Làm tiếp.")
    return paths


def decode(path, af=None):
    cmd = [ffmpeg(), "-v", "error", "-i", path]
    if af:
        cmd += ["-af", af]
    cmd += ["-f", "f32le", "-ac", "1", "-ar", str(SR), "pipe:1"]
    return np.frombuffer(subprocess.run(cmd, capture_output=True, check=True, creationflags=NO_WINDOW).stdout,
                         dtype=np.float32)


def trim(a, thr=0.01):
    idx = np.where(np.abs(a) > thr)[0]
    if not len(idx):
        return a[:0]
    return a[max(0, idx[0] - int(0.02 * SR)): idx[-1] + int(0.06 * SR)]


# ---------------------------------------------------------------- 3. Đặt câu đúng mốc giờ

def place(lines, paths, total):
    """Ghép các câu vào 1 rãnh giọng (mono). Cập nhật lines[i]['start'/'end'] theo lúc giọng Nhật thật sự nói
    để phụ đề khớp tiếng. Trả về (rãnh giọng, số câu phải tăng tốc, độ trễ lớn nhất)."""
    clips = {}

    def load(i):
        return i, trim(decode(paths[i]))
    with ThreadPoolExecutor(max_workers=8) as ex:
        for i, c in ex.map(load, [i for i, p in enumerate(paths) if p]):
            clips[i] = c
    n = int(total * SR) + SR
    dub = np.zeros(n, np.float32)
    prev_end, fast, late = 0.0, 0, 0.0
    for i, l in enumerate(lines):
        l.setdefault("src_start", l["start"])
        if i not in clips or not len(clips[i]):
            continue
        clip = clips[i]
        start = max(l["src_start"], prev_end + 0.06)
        nxt = lines[i + 1].get("src_start", lines[i + 1]["start"]) if i + 1 < len(lines) else total
        room = max(0.4, nxt - start - 0.06)
        if len(clip) / SR > room:
            tempo = min(MAX_TEMPO, len(clip) / SR / room)
            clip = trim(decode(paths[i], af=f"atempo={tempo:.3f}"))
            fast += 1
        s = int(start * SR)
        if s >= n:
            break
        e = min(n, s + len(clip))
        dub[s:e] += clip[: e - s]
        cd = len(clip) / SR
        late = max(late, start - l["src_start"])
        l["start"] = round(start, 2)
        l["end"] = round(min(max(start + cd + 0.25, start + 1.0), max(nxt, start + cd)), 2)
        prev_end = start + cd
    return dub[: int(total * SR)], fast, late


# ---------------------------------------------------------------- 4. Trộn + ghép video

def mix(video, dub, bg, out, duration):
    """bg = file .f32 nhạc nền (đã tách giọng) hoặc None (giảm nhỏ tiếng gốc khi giọng Nhật đang nói)."""
    tmpdir = os.path.dirname(out)
    dub_f = out + ".dub.f32"
    dub.astype(np.float32).tofile(dub_f)
    ins = ["-i", video, "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", dub_f]
    if bg:
        ins += ["-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", bg]
        fc = ("[1:a]pan=stereo|c0=c0|c1=c0[d];[2:a]volume=0.9[b];"
              "[b][d]amix=inputs=2:normalize=0:duration=longest,alimiter=limit=0.95:level=disabled[a]")
    else:
        fc = ("[0:a]aresample=44100,aformat=channel_layouts=stereo[o];[1:a]pan=stereo|c0=c0|c1=c0,asplit[d1][d2];"
              "[o][d1]sidechaincompress=threshold=0.008:ratio=20:attack=10:release=450:makeup=1[od];"
              "[od][d2]amix=inputs=2:normalize=0:duration=longest,alimiter=limit=0.95:level=disabled[a]")
    tmp = out + ".dang-ghep.mp4"
    cmd = [ffmpeg(), "-y", "-v", "error", *ins, "-filter_complex", fc, "-map", "0:v:0", "-map", "[a]",
           "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-metadata:s:a:0", "language=jpn",
           "-t", f"{duration:.3f}", "-movflags", "+faststart", tmp]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
                       cwd=tmpdir)
    try:
        os.remove(dub_f)
    except OSError:
        pass
    if r.returncode != 0:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise RuntimeError("Ghép âm thanh lỗi: " + r.stderr[-300:])
    os.replace(tmp, out)
    return out


def dub_path(video):
    base, _ = os.path.splitext(video)
    return base + " [JA].mp4"


def bg_path(vid):
    os.makedirs(BIG_CACHE, exist_ok=True)
    return os.path.join(BIG_CACHE, f"{vid}_nhac-nen.f32")
